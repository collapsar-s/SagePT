package executor

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// performHTTPRequest 的用例（HTTP/API 节点批，2026-10-11）。
//
// 用 httptest 起真服务（只听 127.0.0.1 随机端口）—— 与 http_probe_test
// 同一条纪律：请求本体用真服务器打，落库/审计收尾（runHTTPRequest 全路径）
// 由端到端覆盖。
//
// ⚠️ 成功语义的钉子：**拿到 HTTP 响应 = 成功**（404/500 也算）—— 状态码是
// 产出，交下游分支判断；连接不上才是失败。

func TestPerformHTTPRequestGetsStatusAndBody(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" || r.URL.Path != "/api" {
			t.Errorf("应发出 GET /api，实际 %s %s", r.Method, r.URL.Path)
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	defer srv.Close()

	result, summary, _, ok := performHTTPRequest(context.Background(), srv.URL+"/api", httpRequestConfig{}, noLimit)
	if !ok {
		t.Fatalf("应成功: %s", summary)
	}
	if result["status_code"] != 200 {
		t.Fatalf("状态码应为 200，实际 %v", result["status_code"])
	}
	if result["body"] != `{"ok":true}` {
		t.Fatalf("响应体应原样带回，实际 %v", result["body"])
	}
	if result["content_type"] != "application/json" {
		t.Fatalf("Content-Type 应带回，实际 %v", result["content_type"])
	}
	if result["method"] != "GET" {
		t.Fatalf("方法应记 GET，实际 %v", result["method"])
	}
	if !strings.Contains(summary, "HTTP 200") {
		t.Fatalf("摘要应带状态码: %q", summary)
	}
}

// POST 带体：体**原样发出**（静默丢体就是说谎），方法记 POST。
func TestPerformHTTPRequestPostsBody(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		buf := make([]byte, 4096)
		n, _ := r.Body.Read(buf)
		if string(buf[:n]) != `{"a":1}` {
			t.Errorf("请求体应原样到达，实际 %q", string(buf[:n]))
		}
		if r.Header.Get("X-Token") != "abc" {
			t.Errorf("自定义请求头应透传，实际 %q", r.Header.Get("X-Token"))
		}
		if r.Host == "evil" {
			t.Error("Host 是保留头，不应被调用方配置改掉")
		}
		_, _ = w.Write([]byte("created"))
	}))
	defer srv.Close()

	// ⚠️ 直调 performHTTPRequest 绕过 loadHTTPConfig —— headers 用归一后的
	// HeaderMap 传（文本→map 的归一由 TestLoadHTTPConfigAcceptsBothHeaderShapes 钉）。
	result, _, _, ok := performHTTPRequest(context.Background(), srv.URL, httpRequestConfig{
		Method:    "POST",
		HeaderMap: map[string]string{"X-Token": "abc", "Host": "evil"},
		Body:      `{"a":1}`,
	}, noLimit)
	if !ok {
		t.Fatal("POST 应成功")
	}
	if result["method"] != "POST" || result["body"] != "created" {
		t.Fatalf("产出不符: %v", result)
	}
}

// 404 也是"拿到响应 = 成功"：状态码是产出，不是失败。
func TestPerformHTTPRequest404IsStillSuccess(t *testing.T) {
	srv := httptest.NewServer(http.NotFoundHandler())
	defer srv.Close()

	result, _, _, ok := performHTTPRequest(context.Background(), srv.URL, httpRequestConfig{}, noLimit)
	if !ok || result["status_code"] != 404 {
		t.Fatalf("404 应算成功且状态码=404（下游要按它分岔）: ok=%v %v", ok, result)
	}
}

// 不跟随跳转：3xx 停在第一跳（跳转目标没经过授权，跟出去就是越界请求）。
func TestPerformHTTPRequestDoesNotFollowRedirect(t *testing.T) {
	followed := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/hop" {
			followed = true
		}
		http.Redirect(w, r, "/hop", http.StatusFound)
	}))
	defer srv.Close()

	result, _, _, ok := performHTTPRequest(context.Background(), srv.URL, httpRequestConfig{}, noLimit)
	if !ok {
		t.Fatal("3xx 应算拿到响应")
	}
	if result["status_code"] != http.StatusFound {
		t.Fatalf("应停在 302 第一跳，实际 %v", result["status_code"])
	}
	if followed {
		t.Fatal("跳转目标被跟过去了 —— 越界请求")
	}
}

// 坏目标与方法白名单：失败要**在发包之前**说清原因。
func TestPerformHTTPRequestRejectsBadTargetAndMethod(t *testing.T) {
	for _, c := range []struct {
		target, method, want string
	}{
		{"127.0.0.1:1", "GET", "HTTP/HTTPS"},
		{"ftp://x", "GET", "HTTP/HTTPS"},
		{"http://127.0.0.1:1", "TRACE", "方法"},
	} {
		_, summary, _, ok := performHTTPRequest(context.Background(), c.target, httpRequestConfig{Method: c.method}, noLimit)
		if ok || !strings.Contains(summary, c.want) {
			t.Fatalf("%s + %s 应失败并说「%s」，实际 ok=%v summary=%q",
				c.target, c.method, c.want, ok, summary)
		}
	}
}

// headers 两种形状（★ 2026-10-26 AI 全参数化）：AI 经 tool.invoke 直传的是
// **JSON 对象**，工作流渲染进 config 的是 **JSON 文本** —— loadHTTPConfig
// 归一成同一份键值对；值不是字符串 / 形状不是对象 → 如实拒绝（丢头 = 假请求）。
func TestLoadHTTPConfigAcceptsBothHeaderShapes(t *testing.T) {
	objectForm := `{"method":"POST","headers":{"X-Token":"abc"},"body":"hi"}`
	textForm := `{"method":"POST","headers":"{\"X-Token\":\"abc\"}","body":"hi"}`
	for _, raw := range []string{objectForm, textForm} {
		cfg, bad := loadHTTPConfig(raw)
		if bad != nil {
			t.Fatalf("%s 应归一成功，实际被拒: %s", raw, *bad)
		}
		if cfg.HeaderMap["X-Token"] != "abc" {
			t.Fatalf("%s 的 X-Token 应为 abc，实际 %v", raw, cfg.HeaderMap)
		}
	}
	for _, raw := range []string{
		`{"headers":{"X-Token":123}}`, // 值不是字符串
		`{"headers":["X-Token"]}`,     // 形状不是对象
		`{"headers":"这不是 JSON"}`,      // 文本形状里不是合法 JSON
	} {
		if _, bad := loadHTTPConfig(raw); bad == nil {
			t.Fatalf("%s 应被如实拒绝（静默丢头 = 假请求）", raw)
		}
	}
	// 空 config / 空 headers：不报错，方法回落 GET
	cfg, bad := loadHTTPConfig("")
	if bad != nil || cfg.Method != "GET" {
		t.Fatalf("空 config 应回落 GET，实际 %v %v", cfg, bad)
	}
}
