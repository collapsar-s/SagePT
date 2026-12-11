package mcp

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// guardFixture 是一份"门卫 + 放行后返回 ok"的最小装置。
// 门卫的判据全部来自回调，所以端口/令牌都能在测试里随时改 —— 这正是
// "改端口后 Host 校验必须跟着变"（断言 A-11）能被确定性验证的前提。
type guardFixture struct {
	token string
	port  int
	// rejected 收集 onReject 报上来的原因代号（新增：让"被挡在门外"可见）。
	rejected []string
}

func (f *guardFixture) guard() *Guard {
	return NewGuard(
		func() string { return f.token },
		func() int { return f.port },
		func(reason string) { f.rejected = append(f.rejected, reason) },
	)
}

func (f *guardFixture) do(t *testing.T, req *http.Request) *httptest.ResponseRecorder {
	t.Helper()
	rec := httptest.NewRecorder()
	next := http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	})
	f.guard().Wrap(next).ServeHTTP(rec, req)
	return rec
}

func requestWith(t *testing.T, host, auth, origin string) *http.Request {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/mcp", strings.NewReader("{}"))
	req.Host = host
	if auth != "" {
		req.Header.Set("Authorization", auth)
	}
	if origin != "" {
		req.Header.Set("Origin", origin)
	}
	return req
}

const testToken = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

// A-1：令牌不对 → 401。四种"不对"必须**都**拒：没带 / 不是 Bearer / 错串 / 空令牌。
func TestGuardRejectsBadToken(t *testing.T) {
	f := &guardFixture{token: testToken, port: 9701}
	host := "127.0.0.1:9701"

	cases := []struct {
		name string
		auth string
		want int
	}{
		{"没带令牌", "", http.StatusUnauthorized},
		{"不是 Bearer", "Basic " + testToken, http.StatusUnauthorized},
		{"错的令牌", "Bearer " + strings.Repeat("f", 64), http.StatusUnauthorized},
		{"令牌前缀正确但整体不对", "Bearer " + testToken[:63], http.StatusUnauthorized},
		{"正确令牌", "Bearer " + testToken, http.StatusOK},
		{"Bearer 大小写不敏感", "bearer " + testToken, http.StatusOK},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := f.do(t, requestWith(t, host, c.auth, "")).Code; got != c.want {
				t.Fatalf("%s：期望 %d，实际 %d", c.name, c.want, got)
			}
		})
	}
}

// fail-closed：服务没启动 / 令牌还没生成时，内存里的令牌是空串。
// 这时**必须一律拒**，绝不能把"空 == 空"判成通过 —— 那等于端口一开就无认证。
func TestGuardFailsClosedWhenTokenEmpty(t *testing.T) {
	f := &guardFixture{token: "", port: 9701}
	rec := f.do(t, requestWith(t, "127.0.0.1:9701", "Bearer ", ""))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("空令牌应 401，实际 %d", rec.Code)
	}
	rec = f.do(t, requestWith(t, "127.0.0.1:9701", "", ""))
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("空令牌 + 不带 Authorization 应 401，实际 %d", rec.Code)
	}
}

// A-2：Host 不是本机当前端口 → 403（这一条是 DNS rebinding 的唯一防线）。
func TestGuardRejectsForeignHost(t *testing.T) {
	f := &guardFixture{token: testToken, port: 9701}
	auth := "Bearer " + testToken

	cases := []struct {
		name string
		host string
		want int
	}{
		{"恶意域名", "evil.com:9701", http.StatusForbidden},
		{"恶意域名 + 正确端口也算外来", "evil.com", http.StatusForbidden},
		{"本机但端口不对", "127.0.0.1:9702", http.StatusForbidden},
		{"不带端口", "127.0.0.1", http.StatusForbidden},
		{"局域网地址", "192.168.1.10:9701", http.StatusForbidden},
		{"IPv6 回环（我们不听那里）", "[::1]:9701", http.StatusForbidden},
		{"本机正确端口", "127.0.0.1:9701", http.StatusOK},
		{"localhost 正确端口", "localhost:9701", http.StatusOK},
		{"localhost 大写", "LOCALHOST:9701", http.StatusOK},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if got := f.do(t, requestWith(t, c.host, auth, "")).Code; got != c.want {
				t.Fatalf("%s：期望 %d，实际 %d", c.name, c.want, got)
			}
		})
	}
}

// A-11：**改端口后 Host 校验必须跟着用新端口**。
// 写死 9701 的症状是"服务显示运行中、客户端全 403"，比没起来更难查。
func TestGuardHostFollowsCurrentPort(t *testing.T) {
	f := &guardFixture{token: testToken, port: 9701}
	auth := "Bearer " + testToken

	if got := f.do(t, requestWith(t, "127.0.0.1:9701", auth, "")).Code; got != http.StatusOK {
		t.Fatalf("改端口前应放行，实际 %d", got)
	}
	f.port = 8123
	if got := f.do(t, requestWith(t, "127.0.0.1:8123", auth, "")).Code; got != http.StatusOK {
		t.Fatalf("改端口后新端口应放行，实际 %d", got)
	}
	if got := f.do(t, requestWith(t, "127.0.0.1:9701", auth, "")).Code; got != http.StatusForbidden {
		t.Fatalf("改端口后旧端口必须被拒，实际 %d", got)
	}
}

// A-3：请求里出现 Origin 就拒 —— 且**任何响应都不许带 CORS 头**。
// 设了 CORS 就等于邀请浏览器跨站调用本机端口。
func TestGuardRejectsAnyOriginAndNeverSetsCORS(t *testing.T) {
	f := &guardFixture{token: testToken, port: 9701}
	auth := "Bearer " + testToken

	for _, origin := range []string{"https://evil.com", "null", "http://127.0.0.1:9701"} {
		rec := f.do(t, requestWith(t, "127.0.0.1:9701", auth, origin))
		if rec.Code != http.StatusForbidden {
			t.Fatalf("Origin=%s 应 403，实际 %d", origin, rec.Code)
		}
	}

	// 通过请求（不带 Origin）也不许出现任何 CORS 响应头。
	rec := f.do(t, requestWith(t, "127.0.0.1:9701", auth, ""))
	if rec.Code != http.StatusOK {
		t.Fatalf("正常请求应放行，实际 %d", rec.Code)
	}
	for k := range rec.Header() {
		if strings.HasPrefix(http.CanonicalHeaderKey(k), "Access-Control-") {
			t.Fatalf("不许出现 CORS 响应头，出现了 %s", k)
		}
	}
}

// 门卫的短路顺序：Host 不对时**不能**先回 401。
// 否则 401/403 的差别就成了"这个端口上有没有服务"的探针。
func TestGuardChecksHostBeforeToken(t *testing.T) {
	f := &guardFixture{token: testToken, port: 9701}
	// 外来 Host + 没有令牌 → 必须是 403（Host 先短路），不是 401。
	if got := f.do(t, requestWith(t, "evil.com:9701", "", "")).Code; got != http.StatusForbidden {
		t.Fatalf("外来 Host 应先判 403，实际 %d", got)
	}
}

// 被挡在门外必须能说清"为什么"（2026-10-20）。
//
// 三种原因的处理动作完全不同：令牌错要重抄令牌、Host 不对是地址/端口填错、
// 带 Origin 说明有网页在试。只记"被拒过"等于让人从头猜。
func TestGuardReportsRejectReason(t *testing.T) {
	f := &guardFixture{token: "good", port: 9701}
	cases := []struct {
		name       string
		host, auth string
		origin     string
		want       string
	}{
		{"Host 不对", "evil.com:9701", "Bearer good", "", RejectReasonHost},
		{"带 Origin", "127.0.0.1:9701", "Bearer good", "http://evil.com", RejectReasonOrigin},
		{"令牌错", "127.0.0.1:9701", "Bearer bad", "", RejectReasonToken},
	}
	for _, c := range cases {
		f.rejected = nil
		rec := f.do(t, requestWith(t, c.host, c.auth, c.origin))
		if rec.Code == http.StatusOK {
			t.Fatalf("%s：应被拒，实际放行", c.name)
		}
		if len(f.rejected) != 1 || f.rejected[0] != c.want {
			t.Fatalf("%s：应报原因 %q 各一次，实际 %v", c.name, c.want, f.rejected)
		}
	}

	// 放行**不许**被记成拒绝 —— 否则界面上会显示"有人在试"，而其实是你自己连上了。
	f.rejected = nil
	if rec := f.do(t, requestWith(t, "127.0.0.1:9701", "Bearer good", "")); rec.Code != http.StatusOK {
		t.Fatalf("合法请求应放行，实际 %d", rec.Code)
	}
	if len(f.rejected) != 0 {
		t.Fatalf("放行的请求不该记拒绝，实际 %v", f.rejected)
	}
}
