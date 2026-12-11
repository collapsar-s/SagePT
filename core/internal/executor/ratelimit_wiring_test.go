package executor

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// 「限速接真」的接线守门（★ 2026-10-13 第四批）。
//
// ## 为什么必须有这组断言
//
// 限速是一个**跨全部出站路径**的东西：少接一条路径，那一条就**永远不受限**。
// 而"少接一条"在正常运行下**完全没有症状**：
//
//   - 单测会绿（用例大多只打某一条路径）；
//   - 端到端也会绿（速率调高时本来就感觉不到限速）；
//   - 只有"把速率调低 + 恰好走了那条没接的路径"才看得出来 —— 那是最不容易复现的组合。
//
// 所以只能靠**扫源码**钉住"所有出站点都经过统一入口"。
// 这与 `TestEveryProtocolOrderGoesThroughTheSingleEntry` 是同一条思路。
//
// ⚠️ 本组断言自己也要能被反向对照咬红（把某一处绕过 / 把 client.Do 写回来）。

// httpRequestEntry 是**唯一的 HTTP 请求入口**，它必须只出现在 executor.go。
const httpRequestEntry = "client.Do("

// dialEntry 是唯一的 TCP 拨号入口；每个调用点之前必须先等限速放行。
const dialEntry = "Proxy.DialChecked("

// collectTargets 是"拿得到 limitGate 就发包"的包级函数 —— 调用点必须显式传 `e.limitWait`。
var collectTargets = []string{
	"collectHttpProbes",
	"collectFingerprints",
	"collectContentDiscoveries",
	"performHTTPRequest",
}

// sourceFiles 列出被扫的生产源码（不含测试、不含生成物）。
func sourceFiles(t *testing.T) map[string][]string {
	t.Helper()
	dir, err := os.Getwd()
	if err != nil {
		t.Fatalf("取工作目录失败: %v", err)
	}
	files, err := filepath.Glob(filepath.Join(dir, "*.go"))
	if err != nil {
		t.Fatalf("列文件失败: %v", err)
	}
	out := map[string][]string{}
	for _, f := range files {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		src, rerr := os.ReadFile(f)
		if rerr != nil {
			t.Fatalf("读 %s 失败: %v", f, rerr)
		}
		out[filepath.Base(f)] = strings.Split(string(src), "\n")
	}
	if len(out) == 0 {
		t.Fatal("一个源码文件都没扫到 —— 断言本身失效了")
	}
	return out
}

func isComment(line string) bool {
	return strings.HasPrefix(strings.TrimSpace(line), "//")
}

// ① `client.Do(` 只许出现在 executor.go（`doHTTPWith` 的本体）。
func TestEveryHTTPRequestGoesThroughTheSingleEntry(t *testing.T) {
	var (
		offenders []string
		callers   int
	)
	for base, lines := range sourceFiles(t) {
		for i, line := range lines {
			if isComment(line) || !strings.Contains(line, httpRequestEntry) {
				continue
			}
			callers++
			if base != "executor.go" {
				offenders = append(offenders,
					fmt.Sprintf("%s:%d 直接调 client.Do —— 绕开了唯一 HTTP 请求入口，限速对这条路径不生效", base, i+1))
			}
		}
	}
	if len(offenders) > 0 {
		t.Fatalf("这些地方绕开了唯一 HTTP 请求入口：%v", offenders)
	}
	// 自检：扫不到任何一个直接调用点，说明断言已经失效（例如全改成 var 传递了）。
	if callers != 1 {
		t.Fatalf("期望扫到 1 处 `client.Do(`（唯一入口本体），实际 %d —— 这条断言可能已失效", callers)
	}
}

// ② 每个 `Proxy.DialChecked(` 调用点**之前**必须先等限速放行。
//
// 判据用一个"语句窗口"（调用点往前 25 行内含 `limitWait()`）：
// 等待与拨号之间允许夹注释与地址拼装，但不允许隔开一整段逻辑。
func TestEveryDialWaitsForTheRateGate(t *testing.T) {
	var (
		offenders []string
		callers   int
	)
	for base, lines := range sourceFiles(t) {
		for i, line := range lines {
			if isComment(line) || !strings.Contains(line, dialEntry) {
				continue
			}
			callers++
			start := i - 25
			if start < 0 {
				start = 0
			}
			window := strings.Join(lines[start:i], "\n")
			if !strings.Contains(window, "limitWait()") {
				offenders = append(offenders,
					fmt.Sprintf("%s:%d 拨号前没有等限速放行（应调 limitWait）", base, i+1))
			}
		}
	}
	if len(offenders) > 0 {
		t.Fatalf("这些拨号点绕开了限速：%v", offenders)
	}
	if callers != 2 {
		t.Fatalf("期望扫到 2 处拨号点（端口扫描 / POC TCP），实际 %d —— 这条断言可能已失效", callers)
	}
}

// ③ 拿到 `limitGate` 的包级函数，调用点必须显式传 `e.limitWait`。
func TestEveryPacketSendingCallerPassesTheGate(t *testing.T) {
	var (
		offenders []string
		callers   int
	)
	for base, lines := range sourceFiles(t) {
		for i, line := range lines {
			trimmed := strings.TrimSpace(line)
			if isComment(line) || strings.HasPrefix(trimmed, "func ") {
				continue // 函数定义行不算调用点
			}
			for _, tgt := range collectTargets {
				if !strings.Contains(line, tgt+"(") {
					continue
				}
				callers++
				end := i + 8
				if end > len(lines) {
					end = len(lines)
				}
				if !strings.Contains(strings.Join(lines[i:end], "\n"), "e.limitWait") {
					offenders = append(offenders,
						fmt.Sprintf("%s:%d 调用 %s 时没传 e.limitWait", base, i+1, tgt))
				}
			}
		}
	}
	if len(offenders) > 0 {
		t.Fatalf("这些调用点没把限速入口传下去（那一条路径会绕开限速）：%v", offenders)
	}
	if callers != 4 {
		t.Fatalf("期望扫到 4 个调用点，实际 %d —— 这条断言可能已失效", callers)
	}
}

// 「全平台速率上限」的解析规则（★ 2026-10-13 第四批）。
//
// ⚠️ 这里最要紧的一条是 **"0 = 关闭"** —— 限速器内部 `rate <= 0` 的语义是**全禁**，
// 与"关闭"正好相反。这一层转换错了，症状是"使用者关掉了限速，结果一张包都发不出去"，
// 而且**只有真机扫描才看得出来**（单测换桩、不会真发包）。
func TestRateLimitGateParsing(t *testing.T) {
	// 0 = 关闭限速（nil 闸门 = 不限速）。**只有 "0"** ——
	// 空串走的是"没设过 → 出厂默认"（与 User-Agent / 协议同款语义），不是"关闭"。
	for _, off := range []string{"0", " 0 ", "00"} {
		if g := RateLimitGate(off); g != nil {
			t.Fatalf("%q 应表示关闭限速（nil 闸门），实际拿到非 nil", off)
		}
	}

	// 正整数 = 真的限速（非 nil 闸门）
	for _, on := range []string{"1", "20", "500", " 300 "} {
		if g := RateLimitGate(on); g == nil {
			t.Fatalf("%q 应表示启用限速，实际拿到 nil（= 不限速）", on)
		}
	}

	// 空串 / 认不出 / 负数 → 出厂默认（缺省不等于错误；也**不许**静默变成"不限速"）
	for _, bad := range []string{"", "abc", "-1", "1.5x", "每秒五下"} {
		if RateLimitGate(bad) == nil {
			t.Fatalf("认不出的值 %q 必须回出厂默认（= 启用限速），不许静默变成不限速", bad)
		}
	}
}

// 出厂默认必须真的"是一个限速档位"，且**不许比改造前的实际速度更宽**
// （默认值越大 = 越接近不限速；这条钉的是"默认值不许被悄悄放宽"）。
func TestRateGlobalDefaultIsSanity(t *testing.T) {
	if RateGlobalDefault <= 0 {
		t.Fatalf("出厂默认必须 > 0（否则等于默认关闭限速，与界面文案不符）：%d", RateGlobalDefault)
	}
	if RateGlobalDefault > 1000 {
		t.Fatalf("出厂默认不能大到形同虚设（> 1000/s 就等于没限）：%d", RateGlobalDefault)
	}
	// 跨语言契约：Python 侧必须同值（由 tests/unit/test_core_settings_contract.py 扫这里比对）。
	if SettingKeyRateGlobal != "scan.rate.global" {
		t.Fatalf("键名被改动：%q —— 必须同改 Python 侧常量与跨语言断言", SettingKeyRateGlobal)
	}
}
