package executor

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// 「默认协议」的取值规则（★ 2026-10-13 核心配置通路第二批）。
//
// ⚠️ 这几条钉的是**唯一取值入口** `e.schemes()`：三处调用点
// （`http_probe` / `fingerprint` / `content_discovery`）全部走它。
// 哪一处绕开、直连写死的 `[]string{"https", "http"}`，那一处就**永远改不动** ——
// 而"改不动"只有**真机扫描**才会暴露（单测与端到端都换桩，不会发真请求）。
func TestProtocolFallsBackToFactoryDefault(t *testing.T) {
	got := schemesFor("")
	want := []string{"https", "http"}
	if strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("没配过时应回出厂默认（先 HTTPS 后 HTTP），得到 %v", got)
	}
}

// 出厂默认 == **改造前写死在执行器里的那个顺序** —— 这条保证"接了配置但不改变现有行为"。
// 它一旦变了，等于悄悄改了所有已有部署的扫描行为（本项目最忌讳的那种变更）。
func TestFactoryDefaultProtocolIsExactlyTheHardcodedOrderBefore(t *testing.T) {
	if ProtocolHttpsFirst != "https_first" {
		t.Fatalf("出厂默认的代号被改动：%q", ProtocolHttpsFirst)
	}
	got := schemesFor(ProtocolHttpsFirst)
	if got[0] != "https" || got[1] != "http" {
		t.Fatalf("出厂默认必须仍是 https 优先（改造前的写死顺序），得到 %v", got)
	}
}

func TestProtocolHttpFirstSwapsTheOrder(t *testing.T) {
	got := schemesFor(ProtocolHttpFirst)
	if len(got) != 2 || got[0] != "http" || got[1] != "https" {
		t.Fatalf("http_first 应为 http → https，得到 %v", got)
	}
}

func TestProtocolHttpsOnlyDropsHttpEntirely(t *testing.T) {
	got := schemesFor(ProtocolHttpsOnly)
	if len(got) != 1 || got[0] != "https" {
		t.Fatalf("https_only 应只试 https（不回落 http），得到 %v", got)
	}
}

// 配了**不认识的值**时按出厂默认处理（与 `GetSettingWithDefault` 同款语义：缺省不等于错误），
// **不猜、也不崩** —— 手改库改错了不该让扫描起不来。
func TestUnknownProtocolFallsBackInsteadOfGuessing(t *testing.T) {
	for _, bad := range []string{"tls_only", "HTTPS_FIRST", " ", "https-first"} {
		got := schemesFor(bad)
		if len(got) != 2 || got[0] != "https" || got[1] != "http" {
			t.Fatalf("不认识的值 %q 应回出厂默认，得到 %v", bad, got)
		}
	}
}

// 键名是**跨语言契约**：Python 侧 `app/core/core_settings.py::KEY_PROTOCOL` 必须同值。
// 改这里就要同改那边（并在 `tests/unit/test_core_settings_contract.py` 里对齐），
// 否则界面写的键核心读不到 —— 症状是"改了不生效"，且不报任何错。
func TestSettingKeyProtocolIsStable(t *testing.T) {
	if SettingKeyProtocol != "scan.protocol" {
		t.Fatalf("键名被改动：%q —— 必须同改 Python 侧常量与跨语言断言", SettingKeyProtocol)
	}
}

// 所有决定协议顺序的地方都必须走**唯一取值入口** `e.schemes()`。
//
// ⚠️ 这条是"守门的东西"：协议顺序原先在三个文件里各写了一遍
// （`http_probe` 的两次 `probe()` 调用、`fingerprint` 与 `content_discovery` 的
// `range []string{"https", "http"}`）。哪一处绕开 —— 又写死一个字面量、
// 或者调用时自己拼一份 —— 那一处就**永远改不动**。
//
// 判据两条：
//  1. 写死的顺序字面量**只允许**留在 `executor.go`（`schemesFor` 的本体）；
//  2. 三个 `collect*` 的**调用点**必须显式传 `e.schemes()`。
func TestEveryProtocolOrderGoesThroughTheSingleEntry(t *testing.T) {
	dir, err := os.Getwd()
	if err != nil {
		t.Fatalf("取工作目录失败: %v", err)
	}
	files, err := filepath.Glob(filepath.Join(dir, "*.go"))
	if err != nil {
		t.Fatalf("列文件失败: %v", err)
	}
	targets := []string{"collectHttpProbes", "collectFingerprints", "collectContentDiscoveries"}
	var (
		offenders []string
		callers   int
	)
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue // 测试文件里自己拼顺序是允许的（用例要覆盖各档位）
		}
		src, rerr := os.ReadFile(f)
		if rerr != nil {
			t.Fatalf("读 %s 失败: %v", f, rerr)
		}
		base := filepath.Base(f)
		lines := strings.Split(string(src), "\n")
		for i, line := range lines {
			if strings.HasPrefix(strings.TrimSpace(line), "//") {
				continue
			}
			if strings.Contains(line, `[]string{"https", "http"}`) ||
				strings.Contains(line, `[]string{"http", "https"}`) {
				if base != "executor.go" {
					offenders = append(offenders,
						fmt.Sprintf("%s:%d 写死了协议顺序（应走 e.schemes()）", base, i+1))
				}
				continue
			}
			if strings.HasPrefix(strings.TrimSpace(line), "func ") {
				continue // 函数定义行不算调用点
			}
			for _, tgt := range targets {
				if !strings.Contains(line, tgt+"(") {
					continue
				}
				callers++
				// ⚠️ 调用是**跨行**的（参数换行），所以要按"语句窗口"看，
				//    不能只看这一行 —— 上一版就是这么误报的。
				end := i + 6
				if end > len(lines) {
					end = len(lines)
				}
				if !strings.Contains(strings.Join(lines[i:end], "\n"), "e.schemes()") {
					offenders = append(offenders,
						fmt.Sprintf("%s:%d 调用 %s 时没传 e.schemes()", base, i+1, tgt))
				}
			}
		}
	}
	if len(offenders) > 0 {
		t.Fatalf("这些地方没走唯一取值入口（改了也不会生效）：%v", offenders)
	}
	// 自检：断言本身别因为重构而"扫不到东西却报绿"。
	if callers != 3 {
		t.Fatalf("期望扫到 3 个 collect* 调用点，实际 %d —— 这条断言可能已经失效", callers)
	}
}
