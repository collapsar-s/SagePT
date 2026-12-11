package report

// render.go —— 报告排版：结构化内容块 → A4 分页绘制 → 完整 PDF 字节。
//
// 排版口径（设计方案 §6.2.6 生成链的最后一步）：
//
//	结构化块（标题/小节/段落/列表/表格/证据块）→ 逐块分页排版 → PDF。
//	换行按宽度贪心（CJK 逐字可断，拉丁按词），表格/代码块跨页按行断开，
//	页脚带页码，第二页起页眉重复报告标题。
//
// 内容组装在界面侧（红线：报告在界面侧生成），本包只负责"画"。

import (
	"fmt"
	"strings"
	"sync"
	"time"

	_ "embed"
)

//go:embed fonts/NotoSansSC-Regular.ttf
var fontRegularTTF []byte

//go:embed fonts/NotoSansSC-Bold.ttf
var fontBoldTTF []byte

var (
	fontRegularOnce sync.Once
	fontRegularVal  *Font
	fontRegularErr  error
	fontBoldOnce    sync.Once
	fontBoldVal     *Font
	fontBoldErr     error
)

func regularFont() (*Font, error) {
	fontRegularOnce.Do(func() { fontRegularVal, fontRegularErr = ParseFont(fontRegularTTF) })
	return fontRegularVal, fontRegularErr
}

func boldFont() (*Font, error) {
	fontBoldOnce.Do(func() { fontBoldVal, fontBoldErr = ParseFont(fontBoldTTF) })
	return fontBoldVal, fontBoldErr
}

// Block 的一种内容块。Kind 与 Python 侧组装（export.py）约定，取值见各常量。
type Block struct {
	Kind      string // heading / sub / para / bullet / meta / rule / table / code
	Text      string
	Code      string // kind=code：正文内容
	CodeTitle string
	Table     *Table
}

// Table 一张表格（等宽列；单元格自动换行，行跨页可断）。
type Table struct {
	Columns []string
	Rows    [][]string
}

// Doc 一份报告的结构化内容。
type Doc struct {
	Title     string
	MetaLines []string // 抬头的键值行（生成时间 / 项目编号 / 授权依据…）
	Blocks    []Block
}

// 版式常量（pt）。A4 竖版。
const (
	pageW    = 595.28
	pageH    = 841.89
	marginL  = 48
	marginR  = 48
	marginT  = 54
	marginB  = 58
	availW   = pageW - marginL - marginR
	bodySize = 10.5
	lineRate = 1.62
)

// 打印配色（报告落在白纸上，固定浅色，不跟界面主题走 —— 与 HTML 报告同一口径）。
var (
	cText   = [3]float64{0.122, 0.161, 0.216} // #1F2937
	cSubtle = [3]float64{0.42, 0.45, 0.50}    // #6B7280
	cBorder = [3]float64{0.82, 0.84, 0.86}    // #D1D5DB
	cBgSub  = [3]float64{0.96, 0.97, 0.98}    // #F5F7FA
	cAccent = [3]float64{0.055, 0.60, 0.42}   // 青绿（与界面 accent 同族）
)

type engine struct {
	fonts [2]*Font
	pages [][]op
	cur   []op
	y     float64
	title string
}

func (e *engine) newPage(first bool) {
	if !first {
		e.pages = append(e.pages, e.cur)
	}
	e.cur = e.cur[:0]
	e.y = pageH - marginT
}

// ensure 空间不够就翻页（翻页后调用方重画被拆开的结构线）。
func (e *engine) ensure(h float64) {
	if e.y-h < marginB {
		e.pages = append(e.pages, e.cur)
		e.cur = e.cur[:0]
		e.y = pageH - marginT
	}
}

func (e *engine) lineH(size float64) float64 { return size * lineRate }

// wrapRunes 按宽度贪心换行：CJK 逐字可断，拉丁按词，硬换行尊重 \n。
func (e *engine) wrapRunes(f int, text []rune, size, maxW float64) [][]rune {
	var lines [][]rune
	var line []rune
	var word []rune // 当前拉丁词（含宽度缓存）
	wordW := 0.0
	lineW := 0.0

	flushWord := func() {
		if len(word) == 0 {
			return
		}
		if lineW+wordW > maxW && len(line) > 0 {
			lines = append(lines, line)
			line = nil
			lineW = 0
		}
		line = append(line, word...)
		lineW += wordW
		word = nil
		wordW = 0
	}
	pushRune := func(r rune) {
		if lineW+e.fonts[f].textWidth([]rune{r}, size) > maxW && len(line) > 0 {
			lines = append(lines, line)
			line = nil
			lineW = 0
		}
		line = append(line, r)
		lineW += e.fonts[f].textWidth([]rune{r}, size)
	}
	for _, r := range text {
		switch {
		case r == '\n':
			flushWord()
			lines = append(lines, line)
			line = nil
			lineW = 0
		case r == ' ' || r == '\t':
			flushWord()
			if len(line) > 0 {
				pushRune(' ')
			}
		case r < 0x2E80: // 拉丁 / 半角标点：攒词
			word = append(word, r)
			wordW += e.fonts[f].textWidth([]rune{r}, size)
		default: // CJK 与全角：逐字可断
			flushWord()
			pushRune(r)
		}
	}
	flushWord()
	if len(line) > 0 {
		lines = append(lines, line)
	}
	if len(lines) == 0 {
		lines = [][]rune{{}}
	}
	return lines
}

// drawLines 画多行文本，返回占用的总高度。行已预折好。
func (e *engine) drawLines(lines [][]rune, f int, size float64, color [3]float64, x, indent float64) float64 {
	h := e.lineH(size)
	for _, ln := range lines {
		e.ensure(h)
		e.cur = append(e.cur, op{kind: opText, x: x + indent, y: e.y - size, font: f, size: size, color: color, text: ln})
		e.y -= h
	}
	return h
}

func (e *engine) drawHeading(text string) {
	size := 15.0
	e.ensure(size * 2.2)
	e.y -= 8
	e.drawLines(e.wrapRunes(1, []rune(text), size, availW), 1, size, cText, marginL, 0)
	e.ensure(6)
	e.cur = append(e.cur, op{kind: opLine, x: marginL, y: e.y - 4, x2: pageW - marginR, y2: e.y - 4, color: cAccent, weight: 1.2})
	e.y -= 12
}

func (e *engine) drawSub(text string) {
	size := 12.0
	e.ensure(size * 2)
	e.y -= 4
	e.drawLines(e.wrapRunes(1, []rune(text), size, availW), 1, size, cText, marginL, 0)
	e.y -= 3
}

func (e *engine) drawPara(text string) {
	e.drawLines(e.wrapRunes(0, []rune(text), bodySize, availW), 0, bodySize, cText, marginL, 0)
	e.y -= 4
}

func (e *engine) drawBullet(text string) {
	e.ensure(e.lineH(bodySize))
	bullet := []rune("•")
	e.cur = append(e.cur, op{kind: opText, x: marginL + 2, y: e.y - bodySize, font: 0, size: bodySize, color: cAccent, text: bullet})
	lines := e.wrapRunes(0, []rune(text), bodySize, availW-16)
	e.drawLines(lines, 0, bodySize, cText, marginL, 16)
	e.y -= 2
}

func (e *engine) drawMeta(text string) {
	size := 9.5
	e.drawLines(e.wrapRunes(0, []rune(text), size, availW), 0, size, cSubtle, marginL, 0)
}

func (e *engine) drawRule() {
	e.ensure(14)
	e.y -= 6
	e.cur = append(e.cur, op{kind: opLine, x: marginL, y: e.y, x2: pageW - marginR, y2: e.y, color: cBorder, weight: 0.7})
	e.y -= 8
}

// drawTable 表格：等宽列、表头浅底加粗、格线、行按行粒度跨页。
func (e *engine) drawTable(t *Table) {
	cols := len(t.Columns)
	if cols == 0 {
		return
	}
	pad := 4.0
	size := 9.0
	colW := availW / float64(cols)
	cellW := colW - 2*pad

	// 预折行：每格一个 lines 切片。
	wrap := func(s string, bold bool) [][]rune {
		f := 0
		if bold {
			f = 1
		}
		return e.wrapRunes(f, []rune(s), size, cellW)
	}
	headLines := make([][][]rune, cols)
	for i, c := range t.Columns {
		headLines[i] = wrap(c, true)
	}
	rowLines := make([][][][]rune, len(t.Rows))
	for r, row := range t.Rows {
		cells := make([][][]rune, cols)
		for i := 0; i < cols; i++ {
			text := ""
			if i < len(row) {
				text = row[i]
			}
			cells[i] = wrap(text, false)
		}
		rowLines[r] = cells
	}

	rowH := func(lines [][][]rune) float64 {
		max := 1
		for _, l := range lines {
			if len(l) > max {
				max = len(l)
			}
		}
		return float64(max)*e.lineH(size) + 2*pad
	}

	// 表头（整行原子：列数少、文字短，跨页断表头得不偿失）。
	hh := rowH(headLines)
	e.ensure(hh + e.lineH(size))
	top := e.y
	e.cur = append(e.cur, op{kind: opRect, x: marginL, y: top - hh, w: availW, h: hh, color: cBgSub})
	for i, lines := range headLines {
		x := marginL + float64(i)*colW + pad
		y := top - pad - size
		for _, ln := range lines {
			e.cur = append(e.cur, op{kind: opText, x: x, y: y, font: 1, size: size, color: cText, text: ln})
			y -= e.lineH(size)
		}
	}
	e.y -= hh
	e.hlines(marginL, e.y, availW, 2)
	e.y -= 0.5

	// 数据行：行内按"最大行数"对齐；放不下且放得下至少一行 → 拆到下页。
	for _, cells := range rowLines {
		maxLines := 1
		for _, l := range cells {
			if len(l) > maxLines {
				maxLines = len(l)
			}
		}
		line := 0
		for line < maxLines {
			// 本页能画几行？
			availLines := int((e.y - marginB - 2*pad) / e.lineH(size))
			if availLines < 1 {
				e.ensure(e.lineH(size) + 2*pad)
				availLines = int((e.y - marginB - 2*pad) / e.lineH(size))
			}
			take := maxLines - line
			if take > availLines {
				take = availLines
			}
			fragH := float64(take)*e.lineH(size) + 2*pad
			top := e.y
			for i, lines := range cells {
				x := marginL + float64(i)*colW + pad
				y := top - pad - size
				for k := 0; k < take && line+k < len(lines); k++ {
					e.cur = append(e.cur, op{kind: opText, x: x, y: y, font: 0, size: size, color: cText, text: lines[line+k]})
					y -= e.lineH(size)
				}
			}
			e.y -= fragH
			line += take
			e.hlines(marginL, e.y, availW, cols+1)
			if line < maxLines {
				// 续页重画表格顶边。
				e.ensure(e.lineH(size) + 2*pad)
				e.cur = append(e.cur, op{kind: opLine, x: marginL, y: e.y, x2: pageW - marginR, y2: e.y, color: cBorder, weight: 0.7})
				e.y -= 0.5
			}
		}
	}
	e.y -= 8
}

// hlines 一条水平线 + n+1 条竖线（表格网格；跨页续段没有竖线会散架）。
func (e *engine) hlines(x, y, w float64, vcols int) {
	e.cur = append(e.cur, op{kind: opLine, x: x, y: y, x2: x + w, y2: y, color: cBorder, weight: 0.6})
	if vcols > 1 {
		cw := w / float64(vcols-1)
		for i := 0; i < vcols; i++ {
			vx := x + float64(i)*cw
			e.cur = append(e.cur, op{kind: opLine, x: vx, y: y + 0.01, x2: vx, y2: y - 0.01, color: cBorder, weight: 0.6})
		}
	}
}

// drawCode 证据 / 命令块：浅底整块 + 小标题，按行跨页。
func (e *engine) drawCode(title, code string) {
	size := 8.6
	pad := 6.0
	lines := e.wrapRunes(0, []rune(code), size, availW-2*pad)
	line := 0
	first := true
	for line < len(lines) {
		availLines := int((e.y - marginB - 2*pad) / e.lineH(size))
		if availLines < 2 {
			e.ensure(3 * e.lineH(size))
			availLines = int((e.y - marginB - 2*pad) / e.lineH(size))
		}
		take := len(lines) - line
		if take > availLines {
			take = availLines
		}
		h := float64(take)*e.lineH(size) + 2*pad
		if first && title != "" {
			h += e.lineH(size)
		}
		e.ensure(h)
		top := e.y
		e.cur = append(e.cur, op{kind: opRect, x: marginL, y: top - h, w: availW, h: h, color: cBgSub})
		e.cur = append(e.cur, op{kind: opLine, x: marginL, y: top - h, x2: marginL, y2: top, color: cAccent, weight: 2})
		y := top - pad
		if first && title != "" {
			e.cur = append(e.cur, op{kind: opText, x: marginL + pad + 4, y: y - size, font: 1, size: size, color: cText, text: []rune(title)})
			y -= e.lineH(size)
		}
		for k := 0; k < take; k++ {
			e.cur = append(e.cur, op{kind: opText, x: marginL + pad + 4, y: y - size, font: 0, size: size, color: cText, text: lines[line+k]})
			y -= e.lineH(size)
		}
		e.y -= h + 2
		line += take
		first = false
	}
	e.y -= 4
}

// finishFooter 每页补页脚（页码需要总页数，所以最后画）。
func (e *engine) finishFooter() {
	total := len(e.pages) + 1 // cur 是最后一页（还没入 pages）
	e.pages = append(e.pages, e.cur)
	e.cur = nil
	for i, page := range e.pages {
		num := i + 1
		// 白底垫在最底层（PDF 页面本身无背景，垫白让所有查看器/截图一致）。
		page = append(page, op{kind: opRect, x: 0, y: 0, w: pageW, h: pageH, color: [3]float64{1, 1, 1}})
		if num > 1 && e.title != "" {
			page = append(page, op{kind: opText, x: marginL, y: pageH - marginT + 22, font: 0, size: 8.5, color: cSubtle, text: []rune(e.title)})
			page = append(page, op{kind: opLine, x: marginL, y: pageH - marginT + 16, x2: pageW - marginR, y2: pageH - marginT + 16, color: cBorder, weight: 0.6})
		}
		page = append(page, op{kind: opLine, x: marginL, y: marginB - 14, x2: pageW - marginR, y2: marginB - 14, color: cBorder, weight: 0.6})
		page = append(page, op{kind: opText, x: marginL, y: marginB - 28, font: 0, size: 8.5, color: cSubtle, text: []rune("SagePT 生成")})
		label := fmt.Sprintf("第 %d 页 / 共 %d 页", num, total)
		w := e.fonts[0].textWidth([]rune(label), 8.5)
		page = append(page, op{kind: opText, x: pageW - marginR - w, y: marginB - 28, font: 0, size: 8.5, color: cSubtle, text: []rune(label)})
		e.pages[i] = page
	}
}

// Render 把结构化内容渲染成完整 PDF。
func Render(doc Doc) ([]byte, error) {
	regular, err := regularFont()
	if err != nil {
		return nil, fmt.Errorf("正文字体解析失败: %w", err)
	}
	bold, err := boldFont()
	if err != nil {
		return nil, fmt.Errorf("标题字体解析失败: %w", err)
	}
	e := &engine{fonts: [2]*Font{regular, bold}, title: doc.Title}
	e.newPage(true)

	// 封面抬头。
	if doc.Title != "" {
		size := 20.0
		for _, ln := range e.wrapRunes(1, []rune(doc.Title), size, availW) {
			e.cur = append(e.cur, op{kind: opText, x: marginL, y: e.y - size, font: 1, size: size, color: cText, text: ln})
			e.y -= e.lineH(size)
		}
		e.y -= 6
		e.cur = append(e.cur, op{kind: opLine, x: marginL, y: e.y, x2: pageW - marginR, y2: e.y, color: cAccent, weight: 1.5})
		e.y -= 14
	}
	for _, meta := range doc.MetaLines {
		e.drawMeta(meta)
	}
	e.y -= 6

	for _, blk := range doc.Blocks {
		switch blk.Kind {
		case "heading":
			e.drawHeading(blk.Text)
		case "sub":
			e.drawSub(blk.Text)
		case "para":
			e.drawPara(blk.Text)
		case "bullet":
			e.drawBullet(blk.Text)
		case "meta":
			e.drawMeta(blk.Text)
		case "rule":
			e.drawRule()
		case "table":
			if blk.Table != nil {
				e.drawTable(blk.Table)
			}
		case "code":
			e.drawCode(blk.CodeTitle, blk.Code)
		}
	}
	e.finishFooter()

	return e.serialize(doc.Title, time.Now())
}

// serialize 把排版结果组装成 PDF 对象结构。
func (e *engine) serialize(title string, now time.Time) ([]byte, error) {
	p := newPDFWriter()
	regularUsed := map[uint16]bool{0: true}
	boldUsed := map[uint16]bool{0: true}
	regularRunes := map[rune]bool{}
	boldRunes := map[rune]bool{}
	// collectUsed 把一页里真实画出来的字符记进对应字体的集合（子集化只带
	// 这些字形；ToUnicode 用字符集反推）。finishFooter 已把 cur 并进 pages。
	collectUsed := func(fontIdx int, ops []op) {
		gids := regularUsed
		runes := regularRunes
		if fontIdx == 1 {
			gids = boldUsed
			runes = boldRunes
		}
		for _, o := range ops {
			if o.kind != opText || o.font != fontIdx {
				continue
			}
			for _, r := range o.text {
				runes[r] = true
				if g, ok := e.fonts[fontIdx].GID(r); ok {
					gids[g] = true
				}
			}
		}
	}
	for _, page := range e.pages {
		collectUsed(0, page)
		collectUsed(1, page)
	}

	regSub, err := e.fonts[0].Subset(regularUsed)
	if err != nil {
		return nil, fmt.Errorf("正文字体子集化失败: %w", err)
	}
	boldSub, err := e.fonts[1].Subset(boldUsed)
	if err != nil {
		return nil, fmt.Errorf("标题字体子集化失败: %w", err)
	}
	f1 := fontObjects(p, e.fonts[0], regSub, regularRunes, "NotoSansSC-Regular")
	f2 := fontObjects(p, e.fonts[1], boldSub, boldRunes, "NotoSansSC-Bold")

	var pageRefs []string
	var contents []int
	for _, page := range e.pages {
		data := serializeOps(e.fonts, page)
		contents = append(contents, p.stream("<< /Length {{LEN}} >>", data))
	}
	for _, c := range contents {
		pageRefs = append(pageRefs, fmt.Sprintf(
			"<< /Type /Page /Parent PAGES 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> /Contents %d 0 R >>",
			pageW, pageH, f1, f2, c))
	}
	// Pages 对象在全部 Page 对象之后创建：先算出它的对象号供各 Page 回填。
	pagesNum := len(p.offs) + len(pageRefs) + 1
	for _, ref := range pageRefs {
		body := strings.Replace(ref, "PAGES 0 R", fmt.Sprint(pagesNum)+" 0 R", 1)
		p.obj(body)
	}
	kids := make([]string, len(contents))
	for i := range contents {
		// Page 对象号从 pagesNum-len(contents) 开始连续排。
		kids[i] = fmt.Sprintf("%d 0 R", pagesNum-len(contents)+i)
	}
	pagesObj := p.obj(fmt.Sprintf("<< /Type /Pages /Kids [%s] /Count %d >>",
		strings.Join(kids, " "), len(kids)))
	if pagesObj != pagesNum {
		return nil, fmt.Errorf("页对象编号错位（期望 %d 实际 %d）", pagesNum, pagesObj)
	}
	catalog := p.obj(fmt.Sprintf("<< /Type /Catalog /Pages %d 0 R >>", pagesObj))
	info := p.obj(fmt.Sprintf("<< /Title %s /Producer (SagePT) /Creator (SagePT) /CreationDate (%s) >>",
		pdfHexString(title), pdfDateString(now)))
	return p.finish(catalog, info), nil
}
