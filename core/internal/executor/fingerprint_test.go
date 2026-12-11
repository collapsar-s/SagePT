// 指纹识别执行路径的用例（执行器第六批）。
//
// 用 httptest 起真服务器（只听 127.0.0.1 随机端口），验"真的识别、
// 真的带证据"；签名表本身用纯函数用例覆盖。
package executor

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// 页面带 WordPress 特征 + Server 头 + PHPSESSID：三处特征都要认出来，去重。
func TestCollectFingerprints(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.SetCookie(w, &http.Cookie{Name: "PHPSESSID", Value: "abc"})
		w.Header().Set("Server", "nginx/1.25.3")
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write([]byte("<html><body><link href='/wp-content/themes/a.css'>" +
			"<script src='/jquery-3.7.js'></script></body></html>"))
	}))
	defer srv.Close()

	findings, lines, ok, summary := collectFingerprints(
		context.Background(), "t1", "p1", "127.0.0.1",
		[]int{portOf(t, srv.URL)}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok {
		t.Fatalf("识别应成功: %s", summary)
	}
	got := values(findings)
	for _, want := range []string{
		"nginx（Server 响应头）",
		"PHP（PHPSESSID 会话 Cookie）",
		"WordPress（页面引用 wp-content/wp-includes）",
		"jQuery（页面引用 jQuery）",
	} {
		found := false
		for _, v := range got {
			if v == want {
				found = true
			}
		}
		if !found {
			t.Fatalf("缺指纹 %q: %v", want, got)
		}
	}
	// 同一组件去重：PHP 由 Cookie 认出，不再因其它特征重复记
	phpCount := 0
	for _, v := range got {
		if strings.HasPrefix(v, "PHP（") {
			phpCount++
		}
	}
	if phpCount != 1 {
		t.Fatalf("PHP 应只记一条: %v", got)
	}
	for _, f := range findings {
		if f.FindingType != storage.FindingTypeFingerprint ||
			f.IngestState != storage.FindingPending ||
			f.TaskID != "t1" || f.SourceTarget != "127.0.0.1" {
			t.Fatalf("发现字段不符: %+v", f)
		}
	}
	if !strings.Contains(strings.Join(lines, "\n"), "识别出") {
		t.Fatalf("日志应有识别明细: %v", lines)
	}
	if !strings.Contains(summary, "识别出 4 项") {
		t.Fatalf("摘要应含指纹数: %q", summary)
	}
}

// 什么特征都没有 = 真结果：成功、0 条。
func TestFingerprintsNoMatchIsRealResult(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("<html><body>plain</body></html>"))
	}))
	defer srv.Close()

	findings, _, ok, summary := collectFingerprints(
		context.Background(), "t1", "p1", "127.0.0.1",
		[]int{portOf(t, srv.URL)}, HttpUserAgent, schemesFor(""), nil, noLimit)
	if !ok || len(findings) != 0 {
		t.Fatalf("无可识别特征应成功 0 条: ok=%v n=%d", ok, len(findings))
	}
	if !strings.Contains(summary, "0 项指纹") {
		t.Fatalf("摘要应写明 0 项: %q", summary)
	}
}

// 签名表自检：每条都要有组件名、位置、规则与证据，位置只允许三处。
func TestFingerprintSigsSanity(t *testing.T) {
	valid := map[string]bool{"header": true, "body": true, "cookie": true}
	for _, sig := range fingerprintSigs {
		if sig.Name == "" || sig.Evidence == "" || !valid[sig.Where] {
			t.Fatalf("签名不完整: %+v", sig)
		}
		if sig.Where == "header" && sig.Header == "" {
			t.Fatalf("响应头签名缺头名: %+v", sig)
		}
	}
}

// 工具登记自检：Kind 挂对、低危、免审批。
func TestFingerprintToolRegistered(t *testing.T) {
	spec, ok := tools.Get("内置 fingerprint")
	if !ok {
		t.Fatal("内置 fingerprint 未登记")
	}
	if spec.Kind != tools.KindFingerprint || spec.RiskLevel != tools.RiskLow {
		t.Fatalf("登记信息不符: %+v", spec)
	}
}
