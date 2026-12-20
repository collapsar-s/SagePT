package tools

import (
	"encoding/json"
	"testing"
)

// resolve_test.go —— 唯一工具解析入口（`Resolve`）的语义，四条结论各钉一条
// （E-1 收口，2026-09-22）。
//
// ⚠️ 这些用例不只是"函数能跑"：它们把**判据的顺序**写死 —— 下次有人想改
// "先查谁、什么算可用"，必须先改这里，不能顺手在调用点另写一份。
//
// 调用方那一侧（建任务的拒绝话术、执行器的能不能跑）在各自的包里有行为用例：
//   - server/tools_task_test.go：未登记 / 已禁用两种拒绝的提示语不同；
//   - executor：Start 与 run 的纵深防御。

// resolveTestRaw 造一份 settings 里 external_tools 键的原文。
func resolveTestRaw(t *testing.T, entries ...ExternalEntry) string {
	t.Helper()
	b, err := json.Marshal(entries)
	if err != nil {
		t.Fatalf("造登记原文失败：%v", err)
	}
	return string(b)
}

// 内置工具：命中编译进核心的静态表，且**不带**外部登记条目。
func TestResolveBuiltin(t *testing.T) {
	spec, entry, verdict := Resolve("", BuiltinPortScan)
	if verdict != VerdictOK {
		t.Fatalf("内置工具应解析成功，实际 verdict=%v", verdict)
	}
	if spec.Name != BuiltinPortScan || spec.Kind != KindPortScan {
		t.Fatalf("应取到内置 Spec，实际 %+v", spec)
	}
	if entry != (ExternalEntry{}) {
		t.Fatalf("内置工具不应带外部登记条目，实际 %+v", entry)
	}
}

// 外部登记（启用中）：按 id 与按名称都认 —— 与 ResolveExternal 的老口径一致
// （tasks.tool 存的是 id，但使用者给工具起的名字也要能解析）。
func TestResolveExternalEnabled(t *testing.T) {
	raw := resolveTestRaw(t, ExternalEntry{
		ID: "t-1", Name: "我的 nmap", Kind: "nmap", Command: "/usr/bin/nmap", Enabled: true,
	})
	for _, ident := range []string{"t-1", "我的 nmap"} {
		spec, entry, verdict := Resolve(raw, ident)
		if verdict != VerdictOK {
			t.Fatalf("启用中的外部登记（%s）应解析成功，实际 verdict=%v", ident, verdict)
		}
		if spec.Kind != KindExternal || spec.RiskLevel != RiskHigh {
			t.Fatalf("外部工具应走 KindExternal / RiskHigh，实际 %+v", spec)
		}
		if entry.ID != "t-1" {
			t.Fatalf("应带出那条外部登记，实际 %+v", entry)
		}
	}
}

// 已禁用：结论必须是 VerdictDisabled，且**带出那条登记** —— 调用方靠它点名，
// 使用者才知道该去启用哪一个（这正是"未登记"与"已禁用"要分开的原因）。
func TestResolveExternalDisabled(t *testing.T) {
	raw := resolveTestRaw(t, ExternalEntry{
		ID: "t-2", Name: "被关掉的 httpx", Kind: "httpx", Command: "/usr/bin/httpx", Enabled: false,
	})
	_, entry, verdict := Resolve(raw, "t-2")
	if verdict != VerdictDisabled {
		t.Fatalf("已禁用的登记应得到 VerdictDisabled，实际 %v", verdict)
	}
	if entry.Name != "被关掉的 httpx" {
		t.Fatalf("要带出那条登记供调用方点名，实际 %+v", entry)
	}
}

// 未登记：没这个名字。空登记、空名字都不能 panic，也不能被误判成"已禁用"。
func TestResolveUnknown(t *testing.T) {
	raw := resolveTestRaw(t, ExternalEntry{
		ID: "t-3", Name: "我的 subfinder", Kind: "subfinder", Enabled: true,
	})
	cases := []struct {
		name  string
		raw   string
		ident string
	}{
		{"什么都没登记", "", "不存在的工具"},
		{"登记了别的工具", raw, "不存在的工具"},
		{"空名字", raw, ""},
		// 登记数据损坏（raw 非空但解析不出）：当成"没有可用登记"，
		// 不在这里报错也不放行 —— 判据与旧口径逐字一致。
		{"登记数据损坏", "这不是 JSON", "不存在的工具"},
	}
	for _, c := range cases {
		_, entry, verdict := Resolve(c.raw, c.ident)
		if verdict != VerdictUnknown {
			t.Fatalf("%s：raw=%q ident=%q 应得到 VerdictUnknown，实际 %v",
				c.name, c.raw, c.ident, verdict)
		}
		if entry != (ExternalEntry{}) {
			t.Fatalf("%s：未登记不应带出条目，实际 %+v", c.name, entry)
		}
	}
}

// 类型不在白名单：登记存在且启用，但类型不认识 → **按不可用处理**（fail-closed）。
//
// 正常写路径拦得住（RegisterExternalTool 验白名单），只有手工改库、或某种类型
// 被下线后留下的历史登记才会走到这里。⚠️ 这条结论是 E-1 收口时**统一下来**的：
// 建任务侧原本就拒它，执行侧原本不查类型 —— 收口后两边同为"不可用"。
func TestResolveBadKind(t *testing.T) {
	raw := resolveTestRaw(t, ExternalEntry{
		ID: "t-9", Name: "过气工具", Kind: "已下线的类型", Command: "/usr/bin/old", Enabled: true,
	})
	_, entry, verdict := Resolve(raw, "t-9")
	if verdict != VerdictBadKind {
		t.Fatalf("类型不在白名单应得到 VerdictBadKind，实际 %v", verdict)
	}
	if entry.Kind != "已下线的类型" {
		t.Fatalf("要带出那条登记供调用方说清是哪个类型，实际 %+v", entry)
	}
}

// 顺序断言：内置优先于外部登记。
//
// 外部登记的 id 是 `t-xxxx`，正常撞不上内置代号；但"先内置后外部"是既有判据，
// 收口时**不能悄悄换序**（换了的话，一个手工塞进 settings 的同名登记就能
// 顶掉内置实现，而内置实现是编译进核心、跑起来才生效的那一个）。
func TestResolvePrefersBuiltinOverExternal(t *testing.T) {
	raw := resolveTestRaw(t, ExternalEntry{
		ID: BuiltinPortScan, Name: "影子 portscan", Kind: "nmap",
		Command: "/usr/bin/nmap", Enabled: true,
	})
	spec, entry, verdict := Resolve(raw, BuiltinPortScan)
	if verdict != VerdictOK {
		t.Fatalf("应解析成功，实际 %v", verdict)
	}
	if spec.Kind != KindPortScan || entry != (ExternalEntry{}) {
		t.Fatalf("内置应优先于同名外部登记，实际 spec=%+v entry=%+v", spec, entry)
	}
}
