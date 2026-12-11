package storage

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// 竖切最短路：登记一条声明式 POC → 读回来逐字段一致（含两个 JSON 数组列）。
//
// JSON 数组列单独钉住：它们在 DDL 里是 `NOT NULL DEFAULT '[]'`，
// 空切片给 NULL 会直接撞约束 —— 这一条抓的就是那种错。
func TestPocCreateThenGetRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	def := "id: demo\nsteps: []\n"
	hash, herr := PocHash(def, "")
	if herr != nil {
		t.Fatalf("算哈希失败: %v", herr)
	}
	p := NewPoc("演示 POC", "CVE-2026-1234", PocTypeDeclarativeHTTP, def, "",
		[]int{80, 443}, VulnSeverityHigh, []string{"demo", "http"}, hash)
	if err := s.CreatePoc(ctx, p); err != nil {
		t.Fatalf("写入 POC 失败: %v", err)
	}

	got, serr := s.GetPoc(ctx, p.ID)
	if serr != nil {
		t.Fatalf("读取 POC 失败: %v", serr)
	}
	if got.Name != p.Name || got.Type != PocTypeDeclarativeHTTP || got.Cve != "CVE-2026-1234" {
		t.Fatalf("基本字段回读不一致: %+v", got)
	}
	if got.Sha256 != hash {
		t.Fatalf("哈希回读不一致: %q != %q", got.Sha256, hash)
	}
	if len(got.ScopePorts) != 2 || got.ScopePorts[0] != 80 || got.ScopePorts[1] != 443 {
		t.Fatalf("声明端口回读不一致: %v", got.ScopePorts)
	}
	if len(got.Tags) != 2 || got.Tags[0] != "demo" {
		t.Fatalf("标签回读不一致: %v", got.Tags)
	}
}

// 空数组列也要能存进去（NOT NULL DEFAULT '[]' 的列，空切片必须给 `[]` 而不是 NULL）。
func TestPocEmptyArraysAreNotNull(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	hash, _ := PocHash("id: bare", "")
	p := NewPoc("空数组 POC", "", PocTypeDeclarativeTCP, "id: bare", "",
		nil, "", nil, hash)
	if err := s.CreatePoc(ctx, p); err != nil {
		t.Fatalf("空数组的 POC 应该能存进去，实际失败: %v", err)
	}
	got, serr := s.GetPoc(ctx, p.ID)
	if serr != nil {
		t.Fatalf("读取失败: %v", serr)
	}
	if len(got.ScopePorts) != 0 || len(got.Tags) != 0 {
		t.Fatalf("空数组回读应为空: ports=%v tags=%v", got.ScopePorts, got.Tags)
	}
}

// 哈希的语义：声明式 POC 哈希**定义内容**，同样内容哈希必须一致（可复现）。
func TestPocHashIsContentHash(t *testing.T) {
	a, err := PocHash("id: same", "")
	if err != nil {
		t.Fatalf("算哈希失败: %v", err)
	}
	b, err := PocHash("id: same", "")
	if err != nil {
		t.Fatalf("算哈希失败: %v", err)
	}
	c, err := PocHash("id: changed", "")
	if err != nil {
		t.Fatalf("算哈希失败: %v", err)
	}
	if a != b {
		t.Fatalf("同样内容哈希应一致: %q != %q", a, b)
	}
	if a == c {
		t.Fatalf("内容变了哈希必须变 —— 不然这条护栏就是摆设")
	}
}

// 哈希的语义：nuclei 型哈希**模板文件内容** —— 文件改了哈希就变。
// 这正是"模板哈希登记"的用途（发现模板被人动过）。
func TestPocHashFollowsTemplateFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "demo.yaml")
	if err := os.WriteFile(path, []byte("id: t1\n"), 0o600); err != nil {
		t.Fatalf("准备模板文件失败: %v", err)
	}
	before, err := PocHash("", path)
	if err != nil {
		t.Fatalf("算哈希失败: %v", err)
	}
	if err := os.WriteFile(path, []byte("id: t2\n"), 0o600); err != nil {
		t.Fatalf("改写模板文件失败: %v", err)
	}
	after, err := PocHash("", path)
	if err != nil {
		t.Fatalf("算哈希失败: %v", err)
	}
	if before == after {
		t.Fatalf("模板文件改了，哈希必须跟着变")
	}
}

// 两者都空 → 拒绝：没有内容就无从计算哈希，这种 POC 不该进库。
func TestPocHashRequiresContent(t *testing.T) {
	if _, err := PocHash("", ""); err == nil {
		t.Fatalf("既没有定义也没有模板路径时应当拒绝")
	}
	if _, err := PocHash("  ", "  "); err == nil {
		t.Fatalf("只有空白字符同样应当拒绝")
	}
}

// 模板文件不存在 → 拒绝（而不是存一条哈希为空的记录）。
func TestPocHashRejectsMissingTemplate(t *testing.T) {
	if _, err := PocHash("", filepath.Join(t.TempDir(), "不存在.yaml")); err == nil {
		t.Fatalf("模板文件读不到时应当拒绝")
	}
}

// 列表：按类型 / 严重程度 / 关键词过滤，按创建时间倒序。
func TestPocListFilters(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	seed := func(name, pocType, severity string, tags []string) {
		t.Helper()
		def := "id: " + name
		hash, _ := PocHash(def, "")
		p := NewPoc(name, "", pocType, def, "", nil, severity, tags, hash)
		if err := s.CreatePoc(ctx, p); err != nil {
			t.Fatalf("写入 %s 失败: %v", name, err)
		}
	}
	seed("http-注入", PocTypeDeclarativeHTTP, VulnSeverityHigh, []string{"注入"})
	seed("tcp-弱口令", PocTypeDeclarativeTCP, VulnSeverityLow, []string{"弱口令"})

	all, total, err := s.ListPocs(ctx, "", "", "", 50, 0)
	if err != nil {
		t.Fatalf("列 POC 失败: %v", err)
	}
	if total != 2 || len(all) != 2 {
		t.Fatalf("应有 2 条，实际 total=%d len=%d", total, len(all))
	}

	onlyHTTP, _, err := s.ListPocs(ctx, PocTypeDeclarativeHTTP, "", "", 50, 0)
	if err != nil {
		t.Fatalf("按类型过滤失败: %v", err)
	}
	if len(onlyHTTP) != 1 || onlyHTTP[0].Name != "http-注入" {
		t.Fatalf("类型过滤不对: %v", onlyHTTP)
	}

	onlyHigh, _, err := s.ListPocs(ctx, "", VulnSeverityHigh, "", 50, 0)
	if err != nil {
		t.Fatalf("按严重程度过滤失败: %v", err)
	}
	if len(onlyHigh) != 1 || onlyHigh[0].Severity != VulnSeverityHigh {
		t.Fatalf("严重程度过滤不对: %v", onlyHigh)
	}

	// 关键词命中标签（tags 是 JSON 文本，LIKE 也能命中）
	byTag, _, err := s.ListPocs(ctx, "", "", "弱口令", 50, 0)
	if err != nil {
		t.Fatalf("关键词过滤失败: %v", err)
	}
	if len(byTag) != 1 || byTag[0].Name != "tcp-弱口令" {
		t.Fatalf("关键词过滤不对: %v", byTag)
	}
}

// 取不存在的 id → NotFound（而不是空结构体）。
func TestPocGetMissingIsNotFound(t *testing.T) {
	s := openTestStore(t)
	if _, err := s.GetPoc(context.Background(), "不存在"); err == nil {
		t.Fatalf("取不存在的 POC 应当返回错误")
	}
}

// 类型白名单：**脚本型一律不认**（裁定 D-10 的红线）。
//
// 这条断言的价值不在于"现在对不对"，而在于**将来有人想加 `script` 时会被拦下** ——
// 加了就等于开一个任意代码执行入口。
func TestPocTypeRejectsScript(t *testing.T) {
	for _, bad := range []string{"script", "python", "shell", ""} {
		if ValidPocType(bad) {
			t.Fatalf("「%s」不该是合法 POC 类型（脚本型是 D-10 明令不做的）", bad)
		}
	}
	for _, ok := range PocTypes() {
		if !ValidPocType(ok) {
			t.Fatalf("PocTypes() 列出的「%s」必须合法", ok)
		}
	}
	if len(PocTypes()) != 3 {
		t.Fatalf("设计 §6.2.5 只定义三种类型，实际 %d 种: %v", len(PocTypes()), PocTypes())
	}
}
