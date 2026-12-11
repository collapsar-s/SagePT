package report

// render_test.go —— 字体试验（G6）与渲染冒烟。
//
// G6 的三个判据都在这里真测：①中文一个不缺（常用样例字符全部能映射字形）；
// ②100 页报告耗时与体积可接受；③子集化后文件不膨胀（子集 << 整字体）。
// "打开能不能看"由 e2e 用 pymupdf 真解析验证（Go 侧不引第三方解析器）。

import (
	"bytes"
	"fmt"
	"strings"
	"testing"
	"time"
)

// 常用汉字 + ASCII + 全角标点的覆盖样例（报告正文会出现的形状）。
var glyphSample = []rune("项目报告测试中文字体嵌入·一二三四五六七八九十安全扫描漏洞资产风险统计授权依据附录明细修复建议覆盖范围任务执行时间状态名称编号描述，。；：、！？（）【】《》——……0123456789ABCdefGHIjklMNOpqrsTUVwxyz ABC")

func TestParseFonts(t *testing.T) {
	regular, err := regularFont()
	if err != nil {
		t.Fatalf("正文字体解析失败: %v", err)
	}
	bold, err := boldFont()
	if err != nil {
		t.Fatalf("标题字体解析失败: %v", err)
	}
	for _, f := range []*Font{regular, bold} {
		if f.upem <= 0 || f.numGlyphs == 0 {
			t.Fatalf("字体元数据异常: upem=%v numGlyphs=%d", f.upem, f.numGlyphs)
		}
		missing := 0
		for _, r := range glyphSample {
			if _, ok := f.GID(r); !ok {
				missing++
				t.Errorf("字形缺失: %q (U+%04X)", r, r)
			}
		}
		if missing > 0 {
			t.Fatalf("共缺 %d 个样例字形", missing)
		}
	}
}

func TestSubsetRoundTrip(t *testing.T) {
	regular, err := regularFont()
	if err != nil {
		t.Fatalf("解析失败: %v", err)
	}
	seeds := map[uint16]bool{}
	for _, r := range glyphSample {
		if g, ok := regular.GID(r); ok {
			seeds[g] = true
		}
	}
	sub, err := regular.Subset(seeds)
	if err != nil {
		t.Fatalf("子集化失败: %v", err)
	}
	if len(sub) >= len(regular.data) {
		t.Fatalf("子集没有变小: 子集 %d >= 原 %d", len(sub), len(regular.data))
	}
	parsed, err := ParseFont(sub)
	if err != nil {
		t.Fatalf("子集字体不能再解析（结构非法）: %v", err)
	}
	if parsed.numGlyphs != regular.numGlyphs {
		t.Fatalf("子集字体 numGlyphs 必须不变（Identity CID=GID 前提）: %d vs %d", parsed.numGlyphs, regular.numGlyphs)
	}
	for _, r := range glyphSample {
		want, okWant := regular.GID(r)
		got, okGot := parsed.GID(r)
		if okWant != okGot || want != got {
			t.Fatalf("子集前后字形编号漂移: %q 原=(%d,%v) 新=(%d,%v)", r, want, okWant, got, okGot)
		}
	}
	t.Logf("子集体积: %d 字节（原 %d，压缩比 %.1f%%）",
		len(sub), len(regular.data), 100*float64(len(sub))/float64(len(regular.data)))
}

func TestRenderSmoke(t *testing.T) {
	doc := testDoc()
	data, err := Render(doc)
	if err != nil {
		t.Fatalf("渲染失败: %v", err)
	}
	if !bytes.HasPrefix(data, []byte("%PDF-1.4")) {
		t.Fatalf("缺 PDF 头")
	}
	if !bytes.Contains(data[len(data)-64:], []byte("%%EOF")) {
		t.Fatalf("缺 EOF")
	}
	if len(data) > 4<<20 {
		t.Fatalf("两页小报告不该超过 4MB（子集化失效？）: %d", len(data))
	}
	t.Logf("两页样例报告: %d 字节", len(data))
}

// TestRender100Pages G6 关键判据：100 页耗时与体积。
func TestRender100Pages(t *testing.T) {
	var blocks []Block
	para := strings.Repeat("这是一段用于撑页数的中文报告正文，包含风险统计、资产清单与漏洞明细的典型内容，验证长文档的排版、换行与分页行为都保持稳定。", 3)
	for i := 0; i < 240; i++ {
		blocks = append(blocks,
			Block{Kind: "heading", Text: fmt.Sprintf("第 %d 节 · 资产与风险明细", i+1)},
			Block{Kind: "para", Text: para},
			Block{Kind: "table", Table: &Table{
				Columns: []string{"资产名称", "IP 地址", "类型", "状态", "风险等级"},
				Rows: [][]string{
					{"web-frontend-01", "10.10.14.5", "Web 服务", "在线", "高危"},
					{"db-primary", "10.10.14.6", "数据库", "在线", "中危"},
					{"edge-firewall", "10.10.14.1", "网络设备", "离线", "低危"},
				},
			}},
			Block{Kind: "code", CodeTitle: "证据 · HTTP 请求", Code: "GET /admin/login HTTP/1.1\nHost: target.example.com\nAuthorization: Bearer eyJhbGciOi...\n\n响应：200 OK（页面标题：后台管理）"},
		)
	}
	// 每 5 节约 2 页 → 40 节 ≈ 100+ 页；用实际页数说话。
	start := time.Now()
	data, err := Render(Doc{
		Title:     "项目报告 · 字体试验（100 页基准）",
		MetaLines: []string{"生成时间：试验用", "项目编号：SPIKE-100P"},
		Blocks:    blocks,
	})
	elapsed := time.Since(start)
	if err != nil {
		t.Fatalf("渲染失败: %v", err)
	}
	pages := bytes.Count(data, []byte("/Type /Page ")) + bytes.Count(data, []byte("/Type /Page\n"))
	if pages < 100 {
		t.Fatalf("样例没撑到 100 页（当前 %d），加内容再测", pages)
	}
	mb := float64(len(data)) / (1 << 20)
	t.Logf("G6 基准：%d 页，耗时 %v，体积 %.2f MB，每页 %.1f KB", pages, elapsed, mb, mb*1024/float64(pages))
	if elapsed > 30*time.Second {
		t.Fatalf("100 页渲染太慢: %v（上限 30s）", elapsed)
	}
	if mb > 30 {
		t.Fatalf("100 页体积失控: %.2f MB（上限 30MB）", mb)
	}
}

// TestRenderSpecialChars 空文本 / 未收录字符 / 超长不换行串都不崩。
func TestRenderSpecialChars(t *testing.T) {
	data, err := Render(Doc{
		Title:     "报告 · 边界",
		MetaLines: []string{"行1"},
		Blocks: []Block{
			{Kind: "para", Text: ""},
			{Kind: "para", Text: "\U0001F600 emoji 缺字形不崩"},
			{Kind: "para", Text: strings.Repeat("A", 3000)},
			{Kind: "table", Table: &Table{Columns: []string{"列"}, Rows: [][]string{{""}, {"值"}}}},
		},
	})
	if err != nil {
		t.Fatalf("边界渲染失败: %v", err)
	}
	if len(data) == 0 {
		t.Fatalf("产出为空")
	}
}

func testDoc() Doc {
	return Doc{
		Title: "项目报告 · 示例项目",
		MetaLines: []string{
			"生成时间：2026-10-01 12:00",
			"项目编号：PRJ-001",
			"授权依据 · 编号：未填写",
		},
		Blocks: []Block{
			{Kind: "heading", Text: "测试范围与覆盖"},
			{Kind: "para", Text: "本报告仅覆盖上列任务实际执行过的目标、端口与能力；未发起的任务对应的目标与端口不在本次测试范围内。"},
			{Kind: "sub", Text: "覆盖说明"},
			{Kind: "bullet", Text: "资产模型当前仅含「端口」与「子域名」两类。"},
			{Kind: "table", Table: &Table{
				Columns: []string{"任务名称", "类型", "状态"},
				Rows:    [][]string{{"端口扫描", "端口扫描", "已完成"}, {"子域名收集", "子域名", "已完成"}},
			}},
			{Kind: "rule"},
			{Kind: "code", CodeTitle: "证据 · 请求响应", Code: "GET / HTTP/1.1\nHost: example.com\n\nHTTP/1.1 200 OK"},
			{Kind: "heading", Text: "风险统计"},
			{Kind: "para", Text: "严重程度 · 高危：2 条；状态 · 已确认：1 条。"},
		},
	}
}
