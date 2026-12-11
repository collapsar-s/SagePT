package executor

import (
	"net/http"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
)

// 一条设计 §6.2.5 原文给的多步示例（改写成合法 YAML）—— 解析必须过得去。
func TestParsePocDocAcceptsDesignExample(t *testing.T) {
	def := `
id: CVE-2024-5678
type: declarative-http
severity: high
scope_ports: [80, 443]
steps:
  - name: get_token
    request: { method: GET, path: "/login" }
    extract: { csrf: { from: body_regex, pattern: 'name="csrf" value="([^"]+)"' } }
  - name: exploit
    request:
      method: POST
      path: "/api/upload"
      body: '{"token":"{{csrf}}","file":"test"}'
    match:
      - { type: status, value: 200 }
      - { type: body_regex, value: '"success"\s*:\s*true' }
`
	doc, err := parsePocDoc(def)
	if err != nil {
		t.Fatalf("设计里给的示例应当能解析，实际失败: %v", err)
	}
	if doc.ID != "CVE-2024-5678" || doc.Severity != "high" {
		t.Fatalf("基本字段解析不对: %+v", doc)
	}
	if len(doc.Steps) != 2 || len(doc.Steps[1].Match) != 2 {
		t.Fatalf("步骤 / 匹配条件数不对: %d 步", len(doc.Steps))
	}
	if len(doc.ScopePorts) != 2 || doc.ScopePorts[0] != 80 {
		t.Fatalf("声明端口解析不对: %v", doc.ScopePorts)
	}
}

// 解析**严格**：字段认不得就报错，不静默忽略 ——
// 一条规则写错了却"跑起来像没命中"，比直接报错难查得多。
func TestParsePocDocIsStrict(t *testing.T) {
	cases := []struct {
		name string
		def  string
	}{
		{"未知字段", "id: x\nsteps:\n  - match: [{type: status, value: 200}]\n  typo_field: 1\n"},
		{"没有步骤", "id: x\nsteps: []\n"},
		{"步骤既没 request 也没 send", "id: x\nsteps:\n  - match: [{type: status, value: 200}]\n"},
		{"步骤既不判命中也不提取（白跑一步）", "id: x\nsteps:\n  - request: { method: GET, path: / }\n"},
		{"extract 的 from 不认识", "id: x\nsteps:\n  - request: { method: GET, path: / }\n    extract: { a: { from: 玄学 } }\n"},
		{"match 类型不认识", "id: x\nsteps:\n  - request: { method: GET, path: / }\n    match: [{type: 玄学, value: 1}]\n"},
		{"空定义", "   \n"},
	}
	for _, c := range cases {
		if _, err := parsePocDoc(c.def); err == nil {
			t.Errorf("%s：应当报错，实际通过了", c.name)
		}
	}
}

// 步骤数超上限 → 拒绝（防一条规则把任务拖死）。
func TestParsePocDocRejectsTooManySteps(t *testing.T) {
	var b strings.Builder
	b.WriteString("id: x\nsteps:\n")
	for i := 0; i <= pocMaxSteps; i++ {
		b.WriteString("  - request: { method: GET, path: / }\n    match: [{type: status, value: 200}]\n")
	}
	if _, err := parsePocDoc(b.String()); err == nil {
		t.Fatalf("步骤数超过 %d 应当被拒绝", pocMaxSteps)
	}
}

// ⚠️ **POC 转义**（设计 §13.1 Phase 3 的前置门禁）：代进去的值来自**目标的响应**，
// 是不可信内容。值里有换行 → 直接拒绝，否则响应能往我们的请求里注入头。
func TestSubstituteRejectsInjectedNewline(t *testing.T) {
	vars := map[string]string{"csrf": "abc\r\nX-Injected: 1"}
	if _, err := substitute(`{"token":"{{csrf}}"}`, vars); err == nil {
		t.Fatalf("变量值里有换行时**必须拒绝** —— 否则就是头注入")
	}
	vars["csrf"] = "abc\nX-Injected: 1"
	if _, err := substitute(`{"token":"{{csrf}}"}`, vars); err == nil {
		t.Fatalf("LF 同样必须拒绝")
	}
}

func TestSubstituteHappyPath(t *testing.T) {
	vars := map[string]string{"csrf": "tok-123"}
	out, err := substitute(`{"token":"{{csrf}}"}`, vars)
	if err != nil {
		t.Fatalf("正常替换不该失败: %v", err)
	}
	if out != `{"token":"tok-123"}` {
		t.Fatalf("替换结果不对: %q", out)
	}
}

// 有占位符没被替换掉 → 报错（不把 `{{x}}` 原样发出去）。
func TestSubstituteRejectsLeftoverPlaceholder(t *testing.T) {
	if _, err := substitute(`{"token":"{{nope}}"}`, map[string]string{}); err == nil {
		t.Fatalf("没被替换的占位符应当报错")
	}
}

// 四种匹配类型各判一次。
func TestMatchOne(t *testing.T) {
	h := http.Header{}
	h.Set("X-Powered-By", "PHP/8.1")
	body := `{"success":true,"name":"demo"}`
	cases := []struct {
		name string
		rule pocRule
		want bool
	}{
		{"status 命中", pocRule{Type: "status", Value: 200}, true},
		{"status 不命中", pocRule{Type: "status", Value: 404}, false},
		{"body_regex 命中", pocRule{Type: "body_regex", Value: `"success"\s*:\s*true`}, true},
		{"body_regex 不命中", pocRule{Type: "body_regex", Value: `"failed"`}, false},
		{"contains 命中", pocRule{Type: "contains", Value: "+PONG"}, false},
		{"header_regex 命中", pocRule{Type: "header_regex", Value: `PHP/\d`, Header: "X-Powered-By"}, true},
		{"header_regex 头不存在", pocRule{Type: "header_regex", Value: `.*`, Header: "X-Absent"}, false},
	}
	for _, c := range cases {
		if got := matchOne(c.rule, 200, h, body); got != c.want {
			t.Errorf("%s：期望 %v，实际 %v", c.name, c.want, got)
		}
	}
	// TCP 场景：应答里有 +PONG 才算命中。
	if !matchOne(pocRule{Type: "contains", Value: "+PONG"}, 0, http.Header{}, "+PONG\r\n") {
		t.Errorf("contains 应当命中 +PONG")
	}
}

// 提取：正则带捕获组时取第一组（设计示例里就是这么写的）。
func TestExtractValue(t *testing.T) {
	body := `<input name="csrf" value="tok-9">`
	got, err := extractValue(pocRule{From: "body_regex", Pattern: `name="csrf" value="([^"]+)"`}, body, http.Header{})
	if err != nil {
		t.Fatalf("提取失败: %v", err)
	}
	if got != "tok-9" {
		t.Fatalf("应当取到捕获组里的值，实际 %q", got)
	}
	if _, err := extractValue(pocRule{From: "body_regex", Pattern: `找不到`}, body, http.Header{}); err == nil {
		t.Fatalf("没匹配到应当报错（而不是给空串让后面的步骤继续跑）")
	}
	if _, err := extractValue(pocRule{From: "玄学"}, body, http.Header{}); err == nil {
		t.Fatalf("from 不认识应当报错")
	}
}

// 端口相交：空 = 没声明（任何端口都试）；声明了就要求有交集。
func TestPortsIntersect(t *testing.T) {
	if !portsIntersect(nil, []int{80}) {
		t.Fatalf("没声明端口 → 任何端口都该试")
	}
	if !portsIntersect([]int{443, 80}, []int{80, 8080}) {
		t.Fatalf("有交集就该跑")
	}
	if portsIntersect([]int{6379}, []int{80, 443}) {
		t.Fatalf("没有交集就不该跑（这条规则只对 6379 有意义）")
	}
}

// ---------------------------------------------------------------- nuclei（T-07-C）

// nuclei 的 JSONL 一行 → 一条漏洞（带证据与规则归属）。
func TestParseNucleiJSONL(t *testing.T) {
	line := `{"template-id":"CVE-2026-1234","template-path":"/tmp/t.yaml",` +
		`"matched-at":"http://10.0.0.1/x","request":"GET /x HTTP/1.1",` +
		`"response":"HTTP/1.1 200 OK","info":{"name":"演示漏洞","severity":"high"}}`
	byPath := map[string]storage.PocRow{"/tmp/t.yaml": {ID: "poc-1", Name: "演示规则"}}
	task := storage.TaskRow{ID: "t1", ProjectID: "p1", Target: "10.0.0.1"}

	vulns, parsed, bad := parseNucleiJSONL(line, task, byPath)
	if parsed != 1 || bad != 0 || len(vulns) != 1 {
		t.Fatalf("应解析出 1 条：parsed=%d bad=%d vulns=%d", parsed, bad, len(vulns))
	}
	v := vulns[0]
	if v.Title != "演示漏洞" || v.Severity != storage.VulnSeverityHigh {
		t.Fatalf("标题 / 严重程度不对: %+v", v)
	}
	if v.Source != "scan" || v.Status != "discovered" {
		t.Fatalf("扫描来源必须是 scan + discovered: source=%q status=%q", v.Source, v.Status)
	}
	if v.PocID != "poc-1" {
		t.Fatalf("规则归属没按模板路径反查到: pocID=%q", v.PocID)
	}
	if v.Evidence == "" {
		t.Fatalf("证据必须带上（否则这条漏洞没法往「待确认」推进）")
	}
}

// 坏行只计数、不中断；认不得的严重程度按 info 记（**不猜更高的档**）。
func TestParseNucleiJSONLToleratesGarbage(t *testing.T) {
	out := strings.Join([]string{
		"不是 JSON",
		`{"template-id":"a","info":{"name":"甲","severity":"critical"}}`,
		`{"broken":`,
		`{"info":{"name":"乙","severity":"玄学档"}}`,
		`{"foo":1}`, // 既没 template-id 也没 name → 算坏行
	}, "\n")
	task := storage.TaskRow{ID: "t1", ProjectID: "p1"}
	vulns, parsed, bad := parseNucleiJSONL(out, task, nil)
	if len(vulns) != 2 || parsed != 2 {
		t.Fatalf("应解析出 2 条，实际 %d（parsed=%d）", len(vulns), parsed)
	}
	if bad != 2 {
		t.Fatalf("坏行应计 2 条，实际 %d", bad)
	}
	if vulns[1].Severity != storage.VulnSeverityInfo {
		t.Fatalf("认不得的严重程度应按 info 记，实际 %q", vulns[1].Severity)
	}
	// 模板路径对不上任何规则 → **留空**，不猜
	if vulns[0].PocID != "" {
		t.Fatalf("反查不到规则时应留空，实际 %q", vulns[0].PocID)
	}
}

// 目标摊成 URL：443 走 https、其余走 http；没端口就给裸主机。
func TestNucleiTargets(t *testing.T) {
	got := nucleiTargets("10.0.0.1", []int{443, 8080})
	want := []string{"https://10.0.0.1:443", "http://10.0.0.1:8080"}
	if len(got) != 2 || got[0] != want[0] || got[1] != want[1] {
		t.Fatalf("端口摊平不对: %v", got)
	}
	if bare := nucleiTargets("example.com", nil); len(bare) != 1 || bare[0] != "example.com" {
		t.Fatalf("没端口时应给裸主机: %v", bare)
	}
}
