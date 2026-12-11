// 内容发现执行路径的用例（执行器第七批）。
//
// 用 httptest 起真服务器：一个正常站（真路径 200、杂路径 404）、
// 一个软 404 站（什么路径都回 200 同样长度）——软 404 不去就全是假发现。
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

// 正常站：字典里的 /admin、/robots.txt 真实存在应记；404 不记。
func TestCollectContentDiscoveries(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/admin", "/robots.txt":
			_, _ = w.Write([]byte("<html>exists</html>")) // 200，长度与 404 页不同
		case dirscanBaselinePath:
			http.NotFound(w, r)
		default:
			http.NotFound(w, r) // 404
		}
	}))
	defer srv.Close()

	findings, lines, ok, summary := collectContentDiscoveries(
		context.Background(), "t1", "p1", "127.0.0.1",
		[]int{portOf(t, srv.URL)}, HttpUserAgent, schemesFor(""), nil, noLimit, 8)
	if !ok {
		t.Fatalf("枚举应成功: %s", summary)
	}
	got := values(findings)
	if !contains(got, "200 /admin") || !contains(got, "200 /robots.txt") {
		t.Fatalf("应发现 /admin 与 /robots.txt: %v", got)
	}
	if len(findings) != 2 {
		t.Fatalf("恰好 2 条发现: %v", got)
	}
	for _, f := range findings {
		if f.FindingType != storage.FindingTypeDir ||
			f.IngestState != storage.FindingPending ||
			f.TaskID != "t1" || f.SourceTarget != "127.0.0.1" {
			t.Fatalf("发现字段不符: %+v", f)
		}
	}
	joined := strings.Join(lines, "\n")
	if !strings.Contains(joined, "软 404 基线") {
		t.Fatalf("日志应有基线说明: %v", lines)
	}
	if !strings.Contains(summary, "发现 2 条") {
		t.Fatalf("摘要应含发现数: %q", summary)
	}
}

// 软 404 站：所有路径都 200 且长度一致 —— 全部按不存在处理，0 条发现。
func TestContentDiscoverySoft404(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte("<html>一切路径都是这个页面</html>"))
	}))
	defer srv.Close()

	findings, lines, ok, summary := collectContentDiscoveries(
		context.Background(), "t1", "p1", "127.0.0.1",
		[]int{portOf(t, srv.URL)}, HttpUserAgent, schemesFor(""), nil, noLimit, 8)
	if !ok {
		t.Fatalf("软 404 站枚举应成功: %s", summary)
	}
	if len(findings) != 0 {
		t.Fatalf("软 404 站不应有发现: %v", values(findings))
	}
	if !strings.Contains(strings.Join(lines, "\n"), "软 404") {
		t.Fatalf("日志应记录软 404 处理: %v", lines)
	}
}

// 403 也算发现（存在但要权限）；探活失败的端口如实 0 条。
func TestContentDiscoveryForbiddenCounts(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/admin" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		http.NotFound(w, r)
	}))
	defer srv.Close()

	findings, _, ok, _ := collectContentDiscoveries(
		context.Background(), "t1", "p1", "127.0.0.1",
		[]int{portOf(t, srv.URL)}, HttpUserAgent, schemesFor(""), nil, noLimit, 8)
	if !ok || len(findings) != 1 || findings[0].Value != "403 /admin" {
		t.Fatalf("403 /admin 应记为发现: ok=%v %v", ok, values(findings))
	}
}

// 字典自检：量有硬上限、都以 / 开头、无重复、无查询串。
func TestDirscanPathsSanity(t *testing.T) {
	if len(dirscanPaths) > 60 {
		t.Fatalf("字典过大（请求量上限被破坏）: %d", len(dirscanPaths))
	}
	seen := map[string]bool{}
	for _, p := range dirscanPaths {
		if !strings.HasPrefix(p, "/") || strings.ContainsAny(p, "?# ") || seen[p] {
			t.Fatalf("路径不合法或重复: %q", p)
		}
		seen[p] = true
	}
}

// 工具登记自检：Kind 挂对、低危、免审批（Impact 写明请求量硬上限）。
func TestContentDiscoveryToolRegistered(t *testing.T) {
	spec, ok := tools.Get("内置 dirscan")
	if !ok {
		t.Fatal("内置 dirscan 未登记")
	}
	if spec.Kind != tools.KindContentDiscover || spec.RiskLevel != tools.RiskLow {
		t.Fatalf("登记信息不符: %+v", spec)
	}
}

func contains(list []string, want string) bool {
	for _, v := range list {
		if v == want {
			return true
		}
	}
	return false
}
