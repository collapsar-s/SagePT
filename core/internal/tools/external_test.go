package tools

import (
	"encoding/json"
	"testing"
)

// 白名单里每一种类型都必须有版本探测参数 —— 少一处就是"能登记但检测不了版本"。
//
// 这条断言的用途是**加类型时拦住漏改**：T-07-C 加 nuclei 时就要同时改
// ① 白名单 ② 版本参数 ③ 执行器里"拿它做什么"的分支。①②在本包，用这条守住；
// ③ 在 executor 包，那边另有断言。
func TestEveryExternalKindHasVersionArgs(t *testing.T) {
	for _, k := range ExternalKinds {
		if _, ok := versionArgs[k]; !ok {
			t.Errorf("外部工具类型「%s」没有配版本探测参数（versionArgs）—— 登记后检测不出状态", k)
		}
	}
}

// 脚本型 POC 是红线，但**外部工具类型**是另一件事：nuclei 是白名单里的**正规成员**
// （T-07-C 加的）。这条断言把"加了"这件事钉住，免得哪天被顺手删掉。
func TestNucleiIsAWelcomedExternalKind(t *testing.T) {
	if !ValidExternalKind("nuclei") {
		t.Fatalf("nuclei 应当在外部工具白名单里（T-07-C 加的）")
	}
	if len(versionArgs["nuclei"]) == 0 {
		t.Fatalf("nuclei 要有版本探测参数")
	}
}

// 按类型找登记：只认**启用中**的。
func TestResolveExternalByKind(t *testing.T) {
	entries := []ExternalEntry{
		{ID: "t-1", Name: "我的 nuclei", Kind: "nuclei", Command: "/usr/local/bin/nuclei", Enabled: true},
		{ID: "t-2", Name: "另一个 nuclei", Kind: "nuclei", Command: "/opt/nuclei", Enabled: false},
	}
	raw, _ := json.Marshal(entries)

	got, ok := ResolveExternalByKind(string(raw), "nuclei")
	if !ok || got.ID != "t-1" {
		t.Fatalf("应取到**第一条启用**的 nuclei 登记，实际 ok=%v entry=%+v", ok, got)
	}
	if _, ok := ResolveExternalByKind(string(raw), "httpx"); ok {
		t.Fatalf("没登记的 kind 不该被找到")
	}
	if _, ok := ResolveExternalByKind("", "nuclei"); ok {
		t.Fatalf("空登记不该被找到")
	}
	if _, ok := ResolveExternalByKind(string(raw), ""); ok {
		t.Fatalf("空 kind 不该被找到")
	}
	// 全禁用 → 找不到（"未登记"与"已禁用"在这一点上同一结论：不可用）
	disabled, _ := json.Marshal([]ExternalEntry{
		{ID: "t-3", Kind: "nuclei", Enabled: false},
	})
	if _, ok := ResolveExternalByKind(string(disabled), "nuclei"); ok {
		t.Fatalf("已禁用的登记不该被找到")
	}
}
