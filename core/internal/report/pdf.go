package report

// pdf.go —— PDF 文件的最小写出器：对象 / xref / 内容流 / Type0 字体。
//
// 这是按 PDF 1.4 规范手写的最小实现（零第三方依赖），只做报告需要的形状：
// 文本（Identity-H 的 CID 直排）、矩形、直线、嵌入 TrueType 子集。
// 压缩用标准库 compress/zlib。

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"fmt"
	"sort"
	"strings"
	"time"
)

// pdfWriter 按序追加对象，记录偏移供 xref 使用。
type pdfWriter struct {
	w    bytes.Buffer
	offs []int // 对象号从 1 开始，offs[objnum-1] = 该对象在文件里的字节偏移
}

// newPDFWriter 先把文件头写进缓冲区 —— 这样后面记录的对象偏移天然就是
// 绝对偏移（xref 要求从文件头算起；此前偏移漏算文件头，查看器被迫走修复
// 路径，这是那批 "syntax error" 的根源）。
func newPDFWriter() *pdfWriter {
	p := &pdfWriter{}
	p.w.WriteString("%PDF-1.4\n%\xE2\xE3\xCF\xD3\n")
	return p
}

func (p *pdfWriter) obj(body string) int {
	objnum := len(p.offs) + 1
	p.offs = append(p.offs, p.w.Len())
	fmt.Fprintf(&p.w, "%d 0 obj\n%s\nendobj\n", objnum, body)
	return objnum
}

func (p *pdfWriter) stream(dict string, data []byte) int {
	compressed := zlibBytes(data)
	dict = strings.Replace(dict, "{{LEN}}", fmt.Sprint(len(compressed)), 1)
	// ⚠️ 数据一律 zlib 压缩：调用方字典里没写 /Filter 就自动补上，
	// 否则查看器把压缩字节当原文解析（整页 "syntax error" 的根源）。
	if !strings.Contains(dict, "/Filter") {
		dict = strings.Replace(dict, ">>", " /Filter /FlateDecode >>", 1)
	}
	return p.obj(fmt.Sprintf("%s\nstream\n", dict) + string(compressed) + "\nendstream")
}

func (p *pdfWriter) finish(root, info int) []byte {
	var out bytes.Buffer
	out.Write(p.w.Bytes())
	xref := out.Len()
	fmt.Fprintf(&out, "xref\n0 %d\n0000000000 65535 f \n", len(p.offs)+1)
	for _, off := range p.offs {
		fmt.Fprintf(&out, "%010d 00000 n \n", off)
	}
	fmt.Fprintf(&out,
		"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n",
		len(p.offs)+1, root, info, xref)
	return out.Bytes()
}

func zlibBytes(data []byte) []byte {
	var buf bytes.Buffer
	zw := zlib.NewWriter(&buf)
	_, _ = zw.Write(data)
	_ = zw.Close()
	return buf.Bytes()
}

// opTypes：页面绘制操作的三种形状。
type opKind int

const (
	opText opKind = iota
	opRect
	opLine
)

type op struct {
	kind   opKind
	x, y   float64 // text: 基线左端；rect: 左下角；line: 起点
	w, h   float64
	x2, y2 float64 // line 终点
	font   int     // 0 = regular, 1 = bold
	size   float64
	color  [3]float64
	text   []rune
	weight float64 // line 宽
}

// serializeOps 把一页的操作变成内容流。
func serializeOps(f [2]*Font, ops []op) []byte {
	var b strings.Builder
	for _, o := range ops {
		switch o.kind {
		case opRect:
			fmt.Fprintf(&b, "%.3f %.3f %.3f rg %.3f %.3f %.3f %.3f re f\n",
				o.color[0], o.color[1], o.color[2], o.x, o.y, o.w, o.h)
		case opLine:
			fmt.Fprintf(&b, "%.3f %.3f %.3f RG %.3f w %.3f %.3f m %.3f %.3f l S\n",
				o.color[0], o.color[1], o.color[2], o.weight, o.x, o.y, o.x2, o.y2)
		case opText:
			hex := cidHex(f[o.font], o.text)
			if hex == "" {
				continue
			}
			fmt.Fprintf(&b, "BT /F%d %.3f Tf %.3f %.3f %.3f rg %.3f %.3f Td <%s> Tj ET\n",
				o.font+1, o.size, o.color[0], o.color[1], o.color[2], o.x, o.y, hex)
		}
	}
	return []byte(b.String())
}

// cidHex 把一串字符映射成 Identity-H 的十六进制 CID 串（未收录的字符跳过）。
func cidHex(f *Font, text []rune) string {
	var b strings.Builder
	for _, r := range text {
		gid, ok := f.GID(r)
		if !ok {
			continue
		}
		fmt.Fprintf(&b, "%04X", gid)
	}
	return b.String()
}

// fontObjects 为一份字体建全套 PDF 对象（Type0 → Descendant → Descriptor →
// FontFile2 → ToUnicode），返回 Type0 对象号。usedRunes 是该字体真实画过的字符。
func fontObjects(p *pdfWriter, f *Font, subset []byte, usedRunes map[rune]bool, name string) int {
	upem := f.Upem()
	scale := 1000.0 / upem

	// FontFile2（子集字体，zlib 压缩）。
	fontFile := p.stream("<< /Length {{LEN}} /Length1 "+fmt.Sprint(len(subset))+" /Filter /FlateDecode >>", subset)

	// head / hhea 里取度量（缩放到 1000 单位）。
	head := f.tables["head"]
	hhea := f.tables["hhea"]
	i16 := func(b []byte, off int) float64 {
		v := int16(binary.BigEndian.Uint16(b[off : off+2]))
		return float64(v) * scale
	}
	bbox := fmt.Sprintf("[%d %d %d %d]",
		int(i16(head, 36)), int(i16(head, 38)), int(i16(head, 40)), int(i16(head, 42)))
	ascent := int(i16(hhea, 4))
	descent := int(i16(hhea, 6))

	descriptor := p.obj("<< /Type /FontDescriptor /FontName /" + name + " /Flags 4 /FontBBox " + bbox +
		" /ItalicAngle 0 /Ascent " + fmt.Sprint(ascent) + " /Descent " + fmt.Sprint(descent) +
		" /CapHeight 700 /StemV 80 /FontFile2 " + itoa(fontFile) + " 0 R >>")

	// W 数组：用到的 CID 按连续段给宽度（1000 单位字形空间）。
	// CID 集合从字符集正向派生（GID(rune)），与内容流里的编码严格一致。
	gids := make([]int, 0, len(usedRunes))
	for r := range usedRunes {
		if g, ok := f.GID(r); ok {
			gids = append(gids, int(g))
		}
	}
	sortInts(gids)
	var wArr strings.Builder
	for i := 0; i < len(gids); {
		j := i
		for j+1 < len(gids) && gids[j+1] == gids[j]+1 {
			j++
		}
		fmt.Fprintf(&wArr, "%d [%s]", gids[i], func() string {
			var parts strings.Builder
			for k := i; k <= j; k++ {
				fmt.Fprintf(&parts, " %d", int(f.Advance(uint16(gids[k]))*scale))
			}
			return parts.String()
		}())
		i = j + 1
	}

	descendant := p.obj("<< /Type /Font /Subtype /CIDFontType2 /BaseFont /" + name +
		" /CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >>" +
		" /FontDescriptor " + itoa(descriptor) + " 0 R /DW 1000 /W [" + wArr.String() +
		"] /CIDToGIDMap /Identity >>")

	toUnicodeStream := p.stream("<< /Length {{LEN}} >>", toUnicodeCMap(f, usedRunes))

	type0 := p.obj("<< /Type /Font /Subtype /Type0 /BaseFont /" + name +
		" /Encoding /Identity-H /DescendantFonts [" + itoa(descendant) + " 0 R] /ToUnicode " +
		itoa(toUnicodeStream) + " 0 R >>")
	return type0
}

// toUnicodeCMap 生成 CID → Unicode 的映射（查看器复制文本 / 检索都要它）。
// 直接按**实际用到的字符**正向反推：每个用到的 rune 调一次 GID()，
// 得到的映射就是正向查找的精确逆 —— 字体常把部首与汉字统一到同一字形
// （如 U+2F6C 与 U+76EE 同形），静态反查表注定有歧义，只有这条路保真。
// 用到的字符只有几百个，线性扫段的查找代价可忽略。
func toUnicodeCMap(f *Font, usedRunes map[rune]bool) []byte {
	rev := make(map[uint16]rune, len(usedRunes))
	for r := range usedRunes {
		if g, ok := f.GID(r); ok {
			rev[g] = r
		}
	}

	gids := make([]int, 0, len(rev))
	for g := range rev {
		gids = append(gids, int(g))
	}
	sortInts(gids)
	var entries []string
	for _, g := range gids {
		entries = append(entries, fmt.Sprintf("<%04X> <%s>", g, utf16Hex(rev[uint16(g)])))
	}
	var b strings.Builder
	b.WriteString("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n")
	b.WriteString("/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n")
	b.WriteString("/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n")
	b.WriteString("1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n")
	const perBlock = 100
	for i := 0; i < len(entries); i += perBlock {
		j := i + perBlock
		if j > len(entries) {
			j = len(entries)
		}
		// ⚠️ beginbfchar 声明的条数必须与实际行数一致 —— 查看器按声明数
		// 逐行读，缺一行就会把 endbfchar 当条目解析（hex 语法错）。
		fmt.Fprintf(&b, "%d beginbfchar\n", j-i)
		for _, line := range entries[i:j] {
			b.WriteString(line)
			b.WriteByte('\n')
		}
		b.WriteString("endbfchar\n")
	}
	b.WriteString("endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
	return []byte(b.String())
}

// utf16Hex 一个字符的 UTF-16BE 十六进制（BMP 外用代理对）。
func utf16Hex(r rune) string {
	if r < 0x10000 {
		return fmt.Sprintf("%04X", r)
	}
	r -= 0x10000
	hi := 0xD800 + (r >> 10)
	lo := 0xDC00 + (r & 0x3FF)
	return fmt.Sprintf("%04X%04X", hi, lo)
}

func sortInts(a []int) { sort.Slice(a, func(i, j int) bool { return a[i] < a[j] }) }

func itoa(n int) string { return fmt.Sprint(n) }

// pdfDateString PDF Info 里的时间格式（D:YYYYMMDDHHmmSS，UTC）。
func pdfDateString(t time.Time) string {
	return "D:" + t.UTC().Format("20060102150405") + "Z"
}

// pdfHexString 字符串对象的 UTF-16BE 十六进制写法（标题等元数据用）。
func pdfHexString(s string) string {
	var b strings.Builder
	b.WriteString("<FEFF")
	for _, r := range s {
		if r > 0xFFFF {
			b.WriteString(utf16Hex(r))
			continue
		}
		fmt.Fprintf(&b, "%04X", r)
	}
	b.WriteString(">")
	return b.String()
}
