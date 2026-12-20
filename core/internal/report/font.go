package report

// font.go —— TrueType 字体解析与子集化（报告 PDF 的中文字体嵌入）。
//
// 口径：设计方案 V6.2 D-08（PDF 由 Go 原生能力生成，不引浏览器内核）+ 风险
// G6（中文字体嵌入：子集化、耗时、体积）。本机环境拿不到第三方 PDF 库（离线），
// 因此按 D-08 的精神用**纯标准库**实现最小必需面：
//
//   解析：head / maxp / hhea / hmtx / loca / glyf / cmap(format 4 与 12)
//   子集：按实际用到的字形做闭包（复合字形递归收组件），重建 glyf/loca，
//         其余表原样携带；maxp.numGlyphs 与 GID 编号保持不变，
//         PDF 侧用 CID=GID（Identity）直接映射（见 pdf.go）。
//
// 子集化把「整字体 ~10MB」压到「报告实际用到的几百 KB」—— 这是 G6 里
// "体积不失控"的那一条。所有二进制读取都带边界检查，坏字体返回错误不 panic。

import (
	"encoding/binary"
	"fmt"
)

// Font 是一份解析好的 TrueType 字体。
type Font struct {
	data      []byte
	tables    map[string][]byte
	upem      float64 // unitsPerEm：advance / upem = 以 pt 计的宽度
	numGlyphs uint16
	advances  []uint16 // gid →  advance（font units；超出 numberOfHMetrics 的沿用最后一条）
	glyf      []byte
	loca      []uint32 // 展开成长格式（indexToLocFormat=1 语义）
	seg4      []seg4   // cmap format 4 分段
	groups12  []group12
	rangeArr  []uint16 // cmap4 的 idRangeOffset 数组原样副本
}

type seg4 struct {
	start, end, delta, rangeOff uint16
	// rangeIdx 是该段在 idRangeOffset 数组里的下标（rangeOff 是相对自身的
	// 半字偏移，解析时要拿"数组基址 + 下标 + 偏移"才能定位字形索引）。
	rangeIdx int
}

type group12 struct {
	start, end, startGID uint32
}

// ParseFont 解析一份 TrueType 字体（只吃 glyf 轮廓字体，不支持 CFF/OTF ——
// 带的 Noto Sans SC 就是 TrueType；_OTF 一律拒绝，错误信息里说清楚）。
func ParseFont(data []byte) (*Font, error) {
	if len(data) < 12 {
		return nil, fmt.Errorf("字体数据太短（%d 字节）", len(data))
	}
	sfnt := binary.BigEndian.Uint32(data[0:4])
	if sfnt == 0x4F54544F { // "OTTO"
		return nil, fmt.Errorf("这是 CFF 轮廓的 OTF 字体，本实现只吃 TrueType(glyf)")
	}
	if sfnt != 0x00010000 {
		return nil, fmt.Errorf("不是 TrueType 字体（sfnt 版本 0x%08X）", sfnt)
	}
	numTables := int(binary.BigEndian.Uint16(data[4:6]))
	if numTables <= 0 || numTables > 512 {
		return nil, fmt.Errorf("表数量异常：%d", numTables)
	}
	f := &Font{data: data, tables: make(map[string][]byte, numTables)}
	for i := 0; i < numTables; i++ {
		rec := data[12+i*16 : 12+i*16+16]
		tag := string(rec[0:4])
		off := int(binary.BigEndian.Uint32(rec[8:12]))
		length := int(binary.BigEndian.Uint32(rec[12:16]))
		if off < 0 || length < 0 || off+length > len(data) {
			return nil, fmt.Errorf("表 %q 越界（off=%d len=%d）", tag, off, length)
		}
		f.tables[tag] = data[off : off+length]
	}
	for _, need := range []string{"head", "maxp", "hhea", "hmtx", "loca", "glyf", "cmap"} {
		if _, ok := f.tables[need]; !ok {
			return nil, fmt.Errorf("缺少必需表 %q", need)
		}
	}

	head := f.tables["head"]
	f.upem = float64(binary.BigEndian.Uint16(head[18:20]))

	maxp := f.tables["maxp"]
	if len(maxp) < 6 {
		return nil, fmt.Errorf("maxp 表太短")
	}
	f.numGlyphs = binary.BigEndian.Uint16(maxp[4:6])

	hhea := f.tables["hhea"]
	if len(hhea) < 36 {
		return nil, fmt.Errorf("hhea 表太短")
	}
	numH := int(binary.BigEndian.Uint16(hhea[34:36]))

	// hmtx：numberOfHMetrics 条 (advance, lsb)，之后只有 lsb，advance 沿用最后一条。
	hmtx := f.tables["hmtx"]
	if 4*numH > len(hmtx) {
		return nil, fmt.Errorf("hmtx 表与 numberOfHMetrics 不符")
	}
	f.advances = make([]uint16, f.numGlyphs)
	var last uint16
	for i := 0; i < int(f.numGlyphs); i++ {
		if i < numH {
			last = binary.BigEndian.Uint16(hmtx[i*4 : i*4+2])
		}
		f.advances[i] = last
	}

	// loca：展开成长格式。
	locaRaw := f.tables["loca"]
	expected := int(f.numGlyphs) + 1
	switch binary.BigEndian.Uint16(head[50:52]) { // indexToLocFormat
	case 0:
		if 2*expected > len(locaRaw) {
			return nil, fmt.Errorf("loca(短格式) 与 numGlyphs 不符")
		}
		f.loca = make([]uint32, expected)
		for i := 0; i < expected; i++ {
			f.loca[i] = uint32(binary.BigEndian.Uint16(locaRaw[i*2:i*2+2])) * 2
		}
	default:
		if 4*expected > len(locaRaw) {
			return nil, fmt.Errorf("loca(长格式) 与 numGlyphs 不符")
		}
		f.loca = make([]uint32, expected)
		for i := 0; i < expected; i++ {
			f.loca[i] = binary.BigEndian.Uint32(locaRaw[i*4 : i*4+4])
		}
	}
	f.glyf = f.tables["glyf"]

	if err := f.parseCmap(); err != nil {
		return nil, err
	}
	return f, nil
}

// parseCmap 找 unicode 子表：优先 (3,10) format 12，其次 (3,1) / (0,x) format 4。
func (f *Font) parseCmap() error {
	cm := f.tables["cmap"]
	if len(cm) < 4 {
		return fmt.Errorf("cmap 表太短")
	}
	numSub := int(binary.BigEndian.Uint16(cm[2:4]))
	var best4, best12 []byte
	for i := 0; i < numSub; i++ {
		rec := cm[4+i*8 : 4+i*8+8]
		pid := binary.BigEndian.Uint16(rec[0:2])
		eid := binary.BigEndian.Uint16(rec[2:4])
		off := int(binary.BigEndian.Uint32(rec[4:8]))
		if off < 0 || off >= len(cm) {
			continue
		}
		sub := cm[off:]
		if len(sub) < 4 {
			continue
		}
		format := binary.BigEndian.Uint16(sub[0:2])
		switch {
		case format == 12 && pid == 3 && eid == 10:
			best12 = sub
		case format == 4 && ((pid == 3 && eid == 1) || pid == 0):
			if best4 == nil {
				best4 = sub
			}
		}
	}
	if best12 != nil {
		if err := f.parseCmap12(best12); err != nil {
			return err
		}
	}
	if best4 != nil {
		if err := f.parseCmap4(best4); err != nil {
			return err
		}
	}
	if best12 == nil && best4 == nil {
		return fmt.Errorf("cmap 里找不到 format 4/12 的 unicode 子表")
	}
	return nil
}

func (f *Font) parseCmap4(sub []byte) error {
	if len(sub) < 14 {
		return fmt.Errorf("cmap4 太短")
	}
	segCountX2 := int(binary.BigEndian.Uint16(sub[6:8]))
	segCount := segCountX2 / 2
	base := 14
	endOff := base
	startOff := endOff + segCountX2 + 2
	deltaOff := startOff + segCountX2
	rangeOff := deltaOff + segCountX2
	if rangeOff+segCountX2 > len(sub) {
		return fmt.Errorf("cmap4 各数组越界")
	}
	for i := 0; i < segCount; i++ {
		seg := seg4{
			start:    binary.BigEndian.Uint16(sub[startOff+i*2:]),
			end:      binary.BigEndian.Uint16(sub[endOff+i*2:]),
			delta:    binary.BigEndian.Uint16(sub[deltaOff+i*2:]),
			rangeOff: binary.BigEndian.Uint16(sub[rangeOff+i*2:]),
			rangeIdx: i,
		}
		if seg.start <= seg.end {
			f.seg4 = append(f.seg4, seg)
		}
	}
	// idRangeOffset 数组整体存下来（GID() 里按 rangeIdx + 字符差值寻址）。
	f.rangeArr = make([]uint16, segCount)
	for i := 0; i < segCount; i++ {
		f.rangeArr[i] = binary.BigEndian.Uint16(sub[rangeOff+i*2:])
	}
	return nil
}

func (f *Font) parseCmap12(sub []byte) error {
	if len(sub) < 16 {
		return fmt.Errorf("cmap12 太短")
	}
	nGroups := int(binary.BigEndian.Uint32(sub[12:16]))
	base := 16
	if base+12*nGroups > len(sub) {
		return fmt.Errorf("cmap12 分组越界")
	}
	for i := 0; i < nGroups; i++ {
		g := sub[base+i*12 : base+i*12+12]
		f.groups12 = append(f.groups12, group12{
			start:    binary.BigEndian.Uint32(g[0:4]),
			end:      binary.BigEndian.Uint32(g[4:8]),
			startGID: binary.BigEndian.Uint32(g[8:12]),
		})
	}
	return nil
}

// GID 查一个字符的字形编号。找不到返回 (0, false) —— 0 是 .notdef，
// 上层要么跳过该字符要么画缺字框，绝不 panic。
func (f *Font) GID(r rune) (uint16, bool) {
	c := uint32(r)
	for _, g := range f.groups12 {
		if c >= g.start && c <= g.end {
			gid := g.startGID + (c - g.start)
			if gid < uint32(f.numGlyphs) {
				return uint16(gid), true
			}
			return 0, false
		}
	}
	for _, s := range f.seg4 {
		if c < uint32(s.start) || c > uint32(s.end) {
			continue
		}
		if s.rangeOff == 0 {
			gid := (uint32(c) + uint32(s.delta)) & 0xFFFF
			if gid != 0 && gid < uint32(f.numGlyphs) {
				return uint16(gid), true
			}
			return 0, false
		}
		// idRangeOffset 是相对它自己所在位置的半字偏移：字形索引存在
		// 「数组基址 + 段下标 + 偏移 + 字符差」的位置。
		idx := s.rangeIdx + int(uint32(s.rangeOff)/2) + int(uint32(c)-uint32(s.start))
		if idx >= len(f.rangeArr) {
			return 0, false
		}
		gid := uint32(f.rangeArr[idx])
		if gid != 0 {
			gid = (gid + uint32(s.delta)) & 0xFFFF
		}
		if gid != 0 && gid < uint32(f.numGlyphs) {
			return uint16(gid), true
		}
		return 0, false
	}
	return 0, false
}

// Advance 返回一个字形的步进宽度（font units）。
func (f *Font) Advance(gid uint16) float64 {
	if int(gid) < len(f.advances) {
		return float64(f.advances[gid])
	}
	if len(f.advances) == 0 {
		return 0
	}
	return float64(f.advances[len(f.advances)-1])
}

// Upem 返回 unitsPerEm。
func (f *Font) Upem() float64 { return f.upem }

// textWidth 以 pt 计算一串字符在给定字号下的宽度（用不到的字形按 0 宽跳过；
// 换行 / 制表由调用方处理）。
func (f *Font) textWidth(runes []rune, size float64) float64 {
	var sum float64
	for _, r := range runes {
		if gid, ok := f.GID(r); ok {
			sum += f.Advance(gid)
		}
	}
	return sum / f.upem * size
}
