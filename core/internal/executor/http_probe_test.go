// HTTP 探测执行路径的用例（执行器第四批）。
//
// 用 httptest 起真服务器（只听 127.0.0.1 随机端口），验"真的建连、
// 真的取到状态码与标题"；无应答与标题截断用纯函数用例覆盖。
package executor

import (
	"context"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// 真建连：HTTP 服务应答 200，端点记为发现（带状态码与标题）。
func TestHttpProbeRecordsEndpoint(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write([]byte("<html><head><title>验收页面</title></head><body>ok</body></html>"))
	}))
	defer srv.Close()

	// srv.URL 形如 http://127.0.0.1:port —— 取出端口当授权端口
	port := portOf(t, srv.URL)
	findings, lines, ok, summary := collectHttpProbes(
		context.Background(), "t1", "p1", "127.0.0.1", []int{port}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok {
		t.Fatalf("探测应成功: %s", summary)
	}
	if len(findings) != 1 {
		t.Fatalf("应恰好 1 条发现（HTTPS 失败后 HTTP 成功只记一条）: %v", values(findings))
	}
	f := findings[0]
	want := "200 http://127.0.0.1:" + itoa(port) + " ｜ 标题 验收页面"
	if f.Value != want {
		t.Fatalf("发现内容不符:\n got %q\nwant %q", f.Value, want)
	}
	if f.FindingType != storage.FindingTypeHttpEndpoint ||
		f.IngestState != storage.FindingPending ||
		f.TaskID != "t1" || f.ProjectID != "p1" || f.SourceTarget != "127.0.0.1" {
		t.Fatalf("发现字段不符: %+v", f)
	}
	if !strings.Contains(strings.Join(lines, "\n"), "→ 200") {
		t.Fatalf("日志应有状态码明细: %v", lines)
	}
}

// 端口没有 Web 服务 = 真结果：成功、0 条发现。
func TestHttpProbeUnreachablePortIsRealResult(t *testing.T) {
	closed := closedPort(t)
	findings, _, ok, summary := collectHttpProbes(
		context.Background(), "t1", "p1", "127.0.0.1", []int{closed}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok || len(findings) != 0 {
		t.Fatalf("无应答应成功 0 条: ok=%v n=%d", ok, len(findings))
	}
	if !strings.Contains(summary, "0 个端点") {
		t.Fatalf("摘要应写明 0 端点: %q", summary)
	}
}

// 证书：HTTPS 应答里**复用这次握手**把对端证书也记一条发现（2026-10-08 证书批）。
//
// 判据落在"真的从握手拿到了证书内容"（值里带指纹段），**不断言 CN / 颁发者的
// 具体值** —— 那是 httptest 自签证书的内部细节，绑死它会让用例在 Go 换证书时无辜变红。
func TestHttpProbeRecordsCertificateFromHandshake(t *testing.T) {
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("<html><head><title>证书页</title></head></html>"))
	}))
	defer srv.Close()

	port := portOf(t, srv.URL)
	findings, lines, ok, summary := collectHttpProbes(
		context.Background(), "t1", "p1", "127.0.0.1", []int{port}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok {
		t.Fatalf("探测应成功: %s", summary)
	}
	certs := findingsOfType(findings, storage.FindingTypeCertificate)
	if len(certs) != 1 {
		t.Fatalf("应恰好 1 条证书发现，实际 %d 条（全部：%v）", len(certs), values(findings))
	}
	c := certs[0]
	if !strings.Contains(c.Value, "sha256 ") {
		t.Fatalf("证书发现值应带指纹段（去重键要用它）: %q", c.Value)
	}
	if c.FindingType != storage.FindingTypeCertificate ||
		c.IngestState != storage.FindingPending ||
		c.TaskID != "t1" || c.ProjectID != "p1" {
		t.Fatalf("证书发现字段不符: %+v", c)
	}
	if !strings.Contains(strings.Join(lines, "\n"), "→ 证书") {
		t.Fatalf("日志应有证书明细: %v", lines)
	}
	// ⚠️ 端点数不能被证书撑大：证书也进 findings，拿 len(findings) 当端点数会多算。
	//    （本用例里端点是 2 条：TLS 服务对明文那一次请求也会回一个 400 —— 那是
	//     真实的应答，本来就该记一条端点发现。所以这里比的是**端点类发现的条数**，
	//     不是写死的 1。）
	eps := len(findingsOfType(findings, storage.FindingTypeHttpEndpoint))
	if !strings.Contains(summary, itoa(eps)+" 个 Web 端点") ||
		!strings.Contains(summary, "1 张证书") {
		t.Fatalf("摘要口径不符（端点与证书要分开数）: %q（端点类发现 %d 条）", summary, eps)
	}
}

// 反向对照：**明文 HTTP** 服务不产生证书发现（握手根本没走 TLS）。
// 这条与上一条成对 —— 只测"HTTPS 有证书"挡不住"每条都无脑塞一张证书"。
func TestHttpProbePlainHTTPHasNoCertificateFinding(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("<html><head><title>明文页</title></head></html>"))
	}))
	defer srv.Close()

	port := portOf(t, srv.URL)
	findings, _, ok, summary := collectHttpProbes(
		context.Background(), "t1", "p1", "127.0.0.1", []int{port}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok {
		t.Fatalf("探测应成功: %s", summary)
	}
	if n := len(findingsOfType(findings, storage.FindingTypeCertificate)); n != 0 {
		t.Fatalf("明文 HTTP 不该有证书发现，实际 %d 条", n)
	}
}

// 页面标题只取前 64KB、截断到 80 字，没有标题就留空。
func TestExtractTitle(t *testing.T) {
	if got := extractTitle(strings.NewReader("<TITLE>  大 写 标签 </TITLE>")); got != "大 写 标签" {
		t.Fatalf("标题解析不符: %q", got)
	}
	if got := extractTitle(strings.NewReader("<html>没有标题</html>")); got != "" {
		t.Fatalf("无标题应为空: %q", got)
	}
	long := strings.Repeat("长", 200)
	got := extractTitle(strings.NewReader("<title>" + long + "</title>"))
	if n := len([]rune(got)); n != 81 { // 80 字 + 省略号
		t.Fatalf("长标题应截断到 80 字: %d", n)
	}
	if !strings.HasSuffix(got, "…") {
		t.Fatalf("截断应有省略号: %q", got)
	}
}

// 工具登记自检：Kind 挂对、低危、免审批（与端口扫描同档的轻量建连）。
func TestHttpProbeToolRegistered(t *testing.T) {
	spec, ok := tools.Get("内置 httpx")
	if !ok {
		t.Fatal("内置 httpx 未登记")
	}
	if spec.Kind != tools.KindHttpProbe || spec.RiskLevel != tools.RiskLow {
		t.Fatalf("登记信息不符: %+v", spec)
	}
}

// ---- 小工具 ----

// closedPort 找一个当前没人听的本地端口（探测"无应答"用）。
func closedPort(t *testing.T) int {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("占位端口失败: %v", err)
	}
	addr := l.Addr().String()
	_ = l.Close() // 先占住拿到端口号，随即释放 —— 有极小概率被别人抢用，可接受
	idx := strings.LastIndex(addr, ":")
	port := 0
	for _, c := range addr[idx+1:] {
		port = port*10 + int(c-'0')
	}
	return port
}

// noLimit = 单测里的"不限速"闸门（nil）。
//
// ⚠️ **命名而不是直接写 `nil`**：`collect*` 的末尾连着两个 nil（onProgress / limit），
// 下一位改签名时很容易把参数传错位置 —— 传错了不会编译报错，
// 只会让"不限速"变成"每次发包都等下一个人"，症状是测试莫名变慢。
// 与生产无关：这些用例验的是解析与落账，不是限速（限速由 ratelimit 包与端到端覆盖）。
var noLimit limitGate

func portOf(t *testing.T, rawURL string) int {
	t.Helper()
	idx := strings.LastIndex(rawURL, ":")
	if idx < 0 {
		t.Fatalf("无法从地址取端口: %q", rawURL)
	}
	port := 0
	for _, c := range rawURL[idx+1:] {
		if c < '0' || c > '9' {
			t.Fatalf("无法从地址取端口: %q", rawURL)
		}
		port = port*10 + int(c-'0')
	}
	return port
}

// findingsOfType 挑出某一类发现（HTTP 探测一次会产出端点 + 证书两类，
// 断言必须按类型取，不能按下标 —— 下标会随产出顺序变）。
func findingsOfType(fs []storage.FindingRow, ftype string) []storage.FindingRow {
	out := []storage.FindingRow{}
	for _, f := range fs {
		if f.FindingType == ftype {
			out = append(out, f)
		}
	}
	return out
}

func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	digits := []byte{}
	for n > 0 {
		digits = append([]byte{byte('0' + n%10)}, digits...)
		n /= 10
	}
	return string(digits)
}
