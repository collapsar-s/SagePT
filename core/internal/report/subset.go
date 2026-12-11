package report

// subset.go —— 按用到的字形做**子集字体**（G6 的"体积不失控"）。
//
// 思路：PDF 里用 Identity 编码（CID=GID），所以子集字体必须**保留原 GID 编号**
// —— 没用到的字形在 loca 里指空（零长度），用到的原样搬运；maxp/hmtx/cmap
// 等表原样携带（编号语义不变），真正变小的是 glyf。复合字形的组件引用要
// 递归收进来，否则装到的字会缺件（偏旁部首拼不出来）。

import (
	"encoding/binary"
	"sort"
)

// composite glyph 的 flags（glyf 表复合字形定义，spec 5.3）。
const (
	compArgsAreWords = 0x0001
	compMoreComps    = 0x0020
	compHaveScale    = 0x0008
	compHaveXYScale  = 0x0040
	compHave2x2      = 0x0080
)

// closure 从一组种子 GID 出发，把复合字形引用的组件全部收进来（BFS，
// visited 防环——坏字体的自引用不允许挂死渲染路径）。
func (f *Font) closure(seeds map[uint16]bool) map[uint16]bool {
	used := map[uint16]bool{0: true} // .notdef 永远带着
	for g := range seeds {
		used[g] = true
	}
	queue := make([]uint16, 0, len(used))
	for g := range used {
		queue = append(queue, g)
	}
	for len(queue) > 0 {
		gid := queue[len(queue)-1]
		queue = queue[:len(queue)-1]
		for _, comp := range f.components(gid) {
			if !used[comp] {
				used[comp] = true
				queue = append(queue, comp)
			}
		}
	}
	return used
}

// components 解析一个字形的复合引用（简单字形返回 nil）。
func (f *Font) components(gid uint16) []uint16 {
	if int(gid)+1 >= len(f.loca) {
		return nil
	}
	start, end := f.loca[gid], f.loca[gid+1]
	if start >= end || end > uint32(len(f.glyf)) {
		return nil
	}
	g := f.glyf[start:end]
	if len(g) < 10 {
		return nil
	}
	numContours := int16(binary.BigEndian.Uint16(g[0:2]))
	if numContours >= 0 {
		return nil // 简单字形，无组件
	}
	var out []uint16
	pos := 10
	for {
		if pos+4 > len(g) {
			break
		}
		flags := binary.BigEndian.Uint16(g[pos : pos+2])
		comp := binary.BigEndian.Uint16(g[pos+2 : pos+4])
		pos += 4
		out = append(out, comp)
		if flags&compArgsAreWords != 0 {
			pos += 4
		} else {
			pos += 2
		}
		switch {
		case flags&compHaveScale != 0:
			pos += 2
		case flags&compHaveXYScale != 0:
			pos += 4
		case flags&compHave2x2 != 0:
			pos += 8
		}
		if flags&compMoreComps == 0 {
			break
		}
	}
	return out
}

// Subset 生成只含 usedGIDs（自动补复合闭包与 .notdef）的字体文件。
// 返回的新字体里 GID 编号与原字体完全一致。
func (f *Font) Subset(seeds map[uint16]bool) ([]byte, error) {
	used := f.closure(seeds)

	// glyf / loca 重建：没带上的字形指空（offset 相等 = 零长度）。
	glyf := make([]byte, 0, 1<<16)
	loca := make([]uint32, int(f.numGlyphs)+1)
	for gid := uint16(0); int(gid) < int(f.numGlyphs); gid++ {
		loca[gid] = uint32(len(glyf))
		if used[gid] && int(gid)+1 < len(f.loca) {
			start, end := f.loca[gid], f.loca[gid+1]
			if start < end && end <= uint32(len(f.glyf)) {
				glyf = append(glyf, f.glyf[start:end]...)
				// 4 字节对齐（spec 建议；齐了某些查看器才不挑刺）。
				for len(glyf)%4 != 0 {
					glyf = append(glyf, 0)
				}
			}
		}
	}
	loca[f.numGlyphs] = uint32(len(glyf))
	locaBytes := make([]byte, 4*len(loca))
	for i, off := range loca {
		binary.BigEndian.PutUint32(locaBytes[i*4:], off)
	}

	head := cloneBytes(f.tables["head"])
	if len(head) < 54 {
		return nil, errShortTable("head")
	}
	binary.BigEndian.PutUint16(head[50:52], 1) // indexToLocFormat = 长格式

	// 表清单：glyf/loca 换新，head 打过补丁，其余原样（编号语义不变）。
	tables := map[string][]byte{
		"cmap": f.tables["cmap"],
		"glyf": glyf,
		"head": head,
		"hhea": f.tables["hhea"],
		"hmtx": f.tables["hmtx"],
		"loca": locaBytes,
		"maxp": f.tables["maxp"],
		"name": f.tables["name"],
		"OS/2": f.tables["OS/2"],
		"post": f.tables["post"],
	}
	if tables["name"] == nil {
		delete(tables, "name")
	}
	if tables["OS/2"] == nil {
		delete(tables, "OS/2")
	}
	if tables["post"] == nil {
		delete(tables, "post")
	}
	return buildTrueType(tables)
}

type errShortTable string

func (e errShortTable) Error() string { return "表 " + string(e) + " 太短" }

// buildTrueType 按 sfnt 结构把一组表拼成字体文件（含表目录、校验和、
// head.checkSumAdjustment）。
func buildTrueType(tables map[string][]byte) ([]byte, error) {
	if _, ok := tables["head"]; !ok {
		return nil, errShortTable("head")
	}
	names := make([]string, 0, len(tables))
	for tag := range tables {
		names = append(names, tag)
	}
	sort.Strings(names)
	n := len(names)

	numTables := uint16(n)
	pow2 := 1
	entrySelector := 0
	for pow2*2 <= n {
		pow2 *= 2
		entrySelector++
	}
	searchRange := pow2 * 16
	rangeShift := n*16 - searchRange

	total := 12 + n*16
	offsets := make(map[string]int, n)
	for _, tag := range names {
		length := len(tables[tag])
		offsets[tag] = total
		total += length
		if pad := length % 4; pad != 0 {
			total += 4 - pad
		}
	}
	out := make([]byte, total)

	binary.BigEndian.PutUint32(out[0:4], 0x00010000)
	binary.BigEndian.PutUint16(out[4:6], numTables)
	binary.BigEndian.PutUint16(out[6:8], uint16(searchRange))
	binary.BigEndian.PutUint16(out[8:10], uint16(entrySelector))
	binary.BigEndian.PutUint16(out[10:12], uint16(rangeShift))

	for i, tag := range names {
		rec := out[12+i*16 : 12+i*16+16]
		copy(rec[0:4], tag)
		binary.BigEndian.PutUint32(rec[4:8], tableChecksum(tables[tag]))
		binary.BigEndian.PutUint32(rec[8:12], uint32(offsets[tag]))
		binary.BigEndian.PutUint32(rec[12:16], uint32(len(tables[tag])))
		copy(out[offsets[tag]:], tables[tag])
	}

	// head.checkSumAdjustment = 0xB1B0AFBA - 全文件校验和（adjustment 字段按 0 计）。
	headOff := offsets["head"]
	binary.BigEndian.PutUint32(out[headOff+8:headOff+12], 0)
	sum := wholeChecksum(out)
	binary.BigEndian.PutUint32(out[headOff+8:headOff+12], 0xB1B0AFBA-sum)
	return out, nil
}

func tableChecksum(b []byte) uint32 {
	var sum uint32
	for i := 0; i < len(b); i += 4 {
		var word uint32
		for j := 0; j < 4 && i+j < len(b); j++ {
			word |= uint32(b[i+j]) << (8 * (3 - j))
		}
		sum += word
	}
	return sum
}

// wholeChecksum 与 tableChecksum 相同公式；独立命名是为了读起来分得清
// "表的校验和"和"整文件校验和"。
func wholeChecksum(b []byte) uint32 { return tableChecksum(b) }

func cloneBytes(b []byte) []byte {
	out := make([]byte, len(b))
	copy(out, b)
	return out
}
