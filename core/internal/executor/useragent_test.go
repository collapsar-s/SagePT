package executor

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// 「默认 User-Agent」的取值规则（★ 2026-10-13）。
//
// ⚠️ 这几条钉的是**唯一取值入口** `e.ua()`：5 个调用点（`http_probe` / `fingerprint` /
// `content_discovery` ×2 / `vuln_scan`）全部走它。哪一处绕开、直连 `deps.UserAgent`，
// 那一处就**永远改不动** —— 而"改不动"只有真机扫描才会暴露（单测与端到端都换桩）。
func TestUserAgentFallsBackToFactoryDefault(t *testing.T) {
	e := New(Deps{})
	if got := e.ua(); got != HttpUserAgent {
		t.Fatalf("没配过时应回出厂默认 %q，得到 %q", HttpUserAgent, got)
	}
}

func TestUserAgentUsesConfiguredValue(t *testing.T) {
	custom := "MyScanner/9.9 (authorized-test)"
	e := New(Deps{UserAgent: custom})
	if got := e.ua(); got != custom {
		t.Fatalf("配过时应回配置值 %q，得到 %q", custom, got)
	}
}

// 空串的语义 = **没配过**（与 `GetSettingWithDefault` 一致），**不是**"发一个空 UA"。
// 发出空 User-Agent 会让目标侧无法识别是本工具的授权测试流量 —— 那是另一回事。
func TestUserAgentEmptyStringMeansFactoryDefaultNotBlank(t *testing.T) {
	e := New(Deps{UserAgent: ""})
	got := e.ua()
	if got != HttpUserAgent {
		t.Fatalf("空串应回出厂默认，得到 %q", got)
	}
	if got == "" {
		t.Fatal("绝不能发出空 User-Agent")
	}
}

// 键名是**跨语言契约**：Python 侧 `app/core/core_settings.py::KEY_USER_AGENT` 必须同值。
// 改这里就要同改那边（并在 `tests/unit/test_core_settings_contract.py` 里对齐），
// 否则界面写的键核心读不到 —— 症状是"改了不生效"，且不报任何错。
func TestSettingKeyUserAgentIsStable(t *testing.T) {
	if SettingKeyUserAgent != "scan.user_agent" {
		t.Fatalf("键名被改动：%q —— 必须同改 Python 侧常量与跨语言断言", SettingKeyUserAgent)
	}
}

// 所有设置 User-Agent 的地方都必须走**唯一取值入口**。
//
// ⚠️ 这条是"守门的东西"：`ua()` 收敛了 **5 处**（散在 4 个文件）。
// 哪一处绕开 —— 直连 `deps.UserAgent`、或者又写死一个字面量 ——
// 那一处就**永远改不动**，而"改不动"只有**真机扫描**才会暴露
// （单测与端到端都换桩，不会发真请求）。所以只能**扫源码**把它钉住。
//
// 允许的两种形态：
//   - `e.ua()` —— 在 `*Executor` 方法里；
//   - `ua`     —— 包级函数拿不到执行器，由调用方显式传参（`content_discovery` 那两处）。
func TestEveryUserAgentHeaderGoesThroughTheSingleEntry(t *testing.T) {
	dir, err := os.Getwd()
	if err != nil {
		t.Fatalf("取工作目录失败: %v", err)
	}
	files, err := filepath.Glob(filepath.Join(dir, "*.go"))
	if err != nil {
		t.Fatalf("列文件失败: %v", err)
	}
	var offenders []string
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue // 测试文件里不设请求头
		}
		src, rerr := os.ReadFile(f)
		if rerr != nil {
			t.Fatalf("读 %s 失败: %v", f, rerr)
		}
		for i, line := range strings.Split(string(src), "\n") {
			if !strings.Contains(line, `"User-Agent"`) || !strings.Contains(line, "Header.Set") {
				continue
			}
			if strings.Contains(line, "e.ua()") || strings.Contains(line, ", ua)") {
				continue
			}
			offenders = append(offenders, fmt.Sprintf("%s:%d", filepath.Base(f), i+1))
		}
	}
	if len(offenders) > 0 {
		t.Fatalf("这些地方没走唯一取值入口（e.ua() / 传入的 ua），改了也不会生效：%v", offenders)
	}
}
