package tools

import "testing"

// TestListCoversRegistry 盯着「登记了却列不出来」这个洞。
//
// 起因：`List()` 靠 `listOrder` 定顺序（map 迭代顺序随机，不能直接遍历），
// 于是就有了"往 registry 加了工具、忘了加进 listOrder"的可能 ——
// 那种情况下工具**登记了却列不出来**：界面上看不见，但执行器照样能跑它，
// 使用者不知道平台还有这个能力。这条断言把它变成一条红单测。
func TestListCoversRegistry(t *testing.T) {
	got := List()
	if len(got) != len(registry) {
		t.Fatalf("List() 返回 %d 条，registry 有 %d 条 —— 有工具没被列出来（检查 listOrder）",
			len(got), len(registry))
	}
	seen := make(map[string]bool, len(got))
	for _, s := range got {
		if seen[s.Name] {
			t.Fatalf("List() 出现重复条目：%s", s.Name)
		}
		seen[s.Name] = true
		if _, ok := registry[s.Name]; !ok {
			t.Fatalf("List() 返回了 registry 里没有的工具：%s", s.Name)
		}
	}
}

// TestListOrderStable 断言顺序稳定：连调两次结果逐条一致。
//
// 这条挡的是"界面列表自己跳" —— map 直接遍历会随机排序，行序每次都变，
// 界面看着在闪，验收断言也没法逐行比对。
func TestListOrderStable(t *testing.T) {
	a, b := List(), List()
	if len(a) != len(b) {
		t.Fatalf("两次调用长度不同：%d vs %d", len(a), len(b))
	}
	for i := range a {
		if a[i].Name != b[i].Name {
			t.Fatalf("第 %d 条不一致：%s vs %s", i, a[i].Name, b[i].Name)
		}
	}
}

// TestRegistryKeyMatchesName 断言 map 键与 Spec.Name 一致。
//
// 两者不一致 = `Get(落库代号)` 查不到、而 `List()` 列出来的代号又存不进
// `tasks.tool` —— 这是"工具解析"这条链上最容易埋的雷
// （同类问题在本项目已出过两次，根因都是"只查内置注册表"）。
func TestRegistryKeyMatchesName(t *testing.T) {
	for key, s := range registry {
		if key != s.Name {
			t.Errorf("registry 键 %q 与 Spec.Name %q 不一致", key, s.Name)
		}
	}
}

// TestSpecFieldsComplete 断言每条登记的关键字段都填满了。
//
// 这些字段是**调度与执行的判据**：Kind 决定执行器走哪条路，RiskLevel 与
// FullPorts 决定界面上怎么提示风险。少一个就是执行链上的空转点，
// 而且界面上会显示成一行空白 —— 没人会注意到。
func TestSpecFieldsComplete(t *testing.T) {
	for _, s := range List() {
		switch {
		case s.DisplayName == "":
			t.Errorf("%s 的 DisplayName 为空（界面会显示空白行）", s.Name)
		case s.Kind == "":
			t.Errorf("%s 的 Kind 为空（执行器无法调度）", s.Name)
		case s.RiskLevel == "":
			t.Errorf("%s 的 RiskLevel 为空（界面无法提示风险）", s.Name)
		case s.Description == "":
			t.Errorf("%s 的 Description 为空", s.Name)
		case s.Impact == "":
			t.Errorf("%s 的 Impact 为空（使用者看不到它对目标做什么）", s.Name)
		}
	}
}
