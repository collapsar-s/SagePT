package workflow

import (
	"strings"
	"testing"
)

// ============================================================================
// 汇聚策略的单测（P1-⑤）
//
// 判据全部落在**行为**上：
//
//	· MergeUpstreams 是纯函数 —— 同样输入永远同样输出（确定性的根）；
//	· 真跑一张汇聚图：all_merge / last / first_non_empty 各自让汇聚点
//	  看到该看到的数据（{{previous.*}} 的取值就是判据）；
//	· fail_fast：上游失败 → 汇聚点**自己判失败**且人话点名，下游整支跳过；
//	· 非 fail_fast 策略遇到失败上游 → 汇聚点跳过（不带病合并）；
//	· 被剪掉的分支（条件没走到）**不进**合并 —— 剪边是"这条路这次不走"，
//	  不是"这条路的数据是空的"。
// ============================================================================

// joinDef：两条工具岔路汇进一个数据转换节点（n4），再走到结束。
// 连线顺序是判据的一部分：g.In[n4] = [n2, n3]（按定义顺序）。
const joinDef = `{"nodes":[
  {"id":"n1","type":"start","title":"开始"},
  {"id":"n2","type":"tool","title":"扫描甲","config":{"tool":"测试用假工具"}},
  {"id":"n3","type":"tool","title":"扫描乙","config":{"tool":"测试用假工具"}},
  {"id":"n4","type":"transform","title":"汇聚","config":{"expression":"{{previous.who}}","key":"seen"}},
  {"id":"n5","type":"end","title":"结束"}],
 "edges":[["n1","n2"],["n1","n3"],["n2","n4"],["n3","n4"],["n4","n5"]]}`

func joinRunner() *fakeRunner {
	r := newFakeRunner()
	r.outputs["n2"] = map[string]any{"who": "甲", "count": 2}
	r.outputs["n3"] = map[string]any{"who": "乙", "count": 1}
	return r
}

// joinWith 跑一张把 n4 的表达式与汇聚策略换成给定值的图。
func joinWith(t *testing.T, strategy, expression string, runner *fakeRunner) RunResult {
	t.Helper()
	raw := strings.Replace(joinDef,
		`"expression":"{{previous.who}}","key":"seen"`,
		`"expression":"`+expression+`","key":"seen","join_strategy":"`+strategy+`"`, 1)
	res, _ := runChain(t, raw, map[string]any{"target": "127.0.0.1"}, runner)
	return res
}

// transformValueOf 从运行结果里取 joinID 节点的 key 字段值。
func transformValueOf(t *testing.T, res RunResult, joinID, key string) any {
	t.Helper()
	for _, n := range res.Nodes {
		if n.NodeID != joinID {
			continue
		}
		if n.Status != NodeSucceeded {
			t.Fatalf("汇聚节点应当成功，得到 %s（%s / %s）", n.Status, n.Error, n.Reason)
		}
		v, ok := n.Output[key]
		if !ok {
			t.Fatalf("汇聚节点输出里没有 %q：%v", key, n.Output)
		}
		return v
	}
	t.Fatalf("结果里没有 %s", joinID)
	return nil
}

func TestMergeUpstreamsIsDeterministic(t *testing.T) {
	ups := []JoinUpstream{
		{NodeID: "n2", Title: "扫描甲", Output: map[string]any{"who": "甲", "count": 2}},
		{NodeID: "n3", Title: "扫描乙", Output: map[string]any{"who": "乙", "count": 1}},
	}
	a := MergeUpstreams(JoinAllMerge, ups)
	b := MergeUpstreams(JoinAllMerge, ups)
	if len(a["output"].([]any)) != 2 {
		t.Fatalf("all_merge 应当带上两条上游产出：%v", a["output"])
	}
	// 纯函数：同样的输入两次合并，顶层 first-wins 的值必须一致。
	if a["who"] != b["who"] {
		t.Fatalf("两次合并结果不一致（确定性破了）：%v vs %v", a["who"], b["who"])
	}
	if a["who"] != "甲" {
		t.Fatalf("first-wins 应当取第一条活路的 who，得到 %v", a["who"])
	}
	// 保留键不被上游信封覆盖：信封的"说明书"必须完整。
	if a["strategy"] != JoinAllMerge || a["kind"] != "join" {
		t.Fatalf("保留键被覆盖了：%v", a)
	}
	if last := MergeUpstreams(JoinLast, ups); last["who"] != "乙" {
		t.Fatalf("last 应当取连线顺序最后一条活路，得到 %v", last["who"])
	}
	if fne := MergeUpstreams(JoinFirstNonEmpty, ups); fne["who"] != "甲" {
		t.Fatalf("first_non_empty 应当取第一个非空，得到 %v", fne["who"])
	}
	// 都空 → 退回第一个（有明确结论，不猜）。
	empty := []JoinUpstream{{NodeID: "x", Output: map[string]any{}}, {NodeID: "y", Output: map[string]any{}}}
	if fne := MergeUpstreams(JoinFirstNonEmpty, empty); fne == nil || len(fne) != 0 {
		t.Fatalf("都空时应当退回第一个（空信封），得到 %v", fne)
	}
	if MergeUpstreams(JoinAllMerge, nil) != nil {
		t.Fatalf("没有活路上游应当返回 nil")
	}
}

func TestJoinStrategyDefaultsAndValidation(t *testing.T) {
	node := Node{ID: "n4", Type: NodeTransform}
	if JoinStrategy(node) != JoinAllMerge {
		t.Fatalf("空配置应当默认 all_merge")
	}
	for _, s := range []string{JoinAllMerge, JoinLast, JoinFirstNonEmpty, JoinFailFast} {
		node.Config = map[string]any{"join_strategy": s}
		if JoinStrategy(node) != s {
			t.Fatalf("策略 %s 读回来不对", s)
		}
		if err := ValidateJoinStrategy(node); err != nil {
			t.Fatalf("合法策略 %s 不该报错：%s", s, err.Message)
		}
	}
	node.Config = map[string]any{"join_strategy": "看心情"}
	if err := ValidateJoinStrategy(node); err == nil {
		t.Fatalf("未知策略应当在保存时被拒")
	}
}

func TestSchedulerJoinAllMergeAndLast(t *testing.T) {
	// all_merge：{{previous.who}} 走顶层 first-wins = 第一条活路的 who。
	res := joinWith(t, JoinAllMerge, "{{previous.who}}", joinRunner())
	if v := transformValueOf(t, res, "n4", "seen"); v != "甲" {
		t.Fatalf("all_merge 的 first-wins 应当看到 甲，得到 %v", v)
	}
	// last：连线顺序最后一条活路 = n3。
	res = joinWith(t, JoinLast, "{{previous.who}}", joinRunner())
	if v := transformValueOf(t, res, "n4", "seen"); v != "乙" {
		t.Fatalf("last 应当看到 乙，得到 %v", v)
	}
	// first_non_empty：第一个非空 = n2。
	res = joinWith(t, JoinFirstNonEmpty, "{{previous.who}}", joinRunner())
	if v := transformValueOf(t, res, "n4", "seen"); v != "甲" {
		t.Fatalf("first_non_empty 应当看到 甲，得到 %v", v)
	}
}

func TestSchedulerJoinSeesMergedEnvelope(t *testing.T) {
	// all_merge 的信封里应当能读到 strategy 与上游清单（复盘"合了什么"靠它）。
	res := joinWith(t, JoinAllMerge, "{{previous.strategy}}", joinRunner())
	if v := transformValueOf(t, res, "n4", "seen"); v != JoinAllMerge {
		t.Fatalf("合并信封应当带 strategy=all_merge，得到 %v", v)
	}
}

func TestSchedulerJoinFailFastFailsAtJoin(t *testing.T) {
	runner := joinRunner()
	runner.fail["n2"] = "目标不可达"
	res := joinWith(t, JoinFailFast, "{{previous.who}}", runner)
	if res.Status != RunFailed {
		t.Fatalf("fail_fast 下运行应当失败，得到 %s（%s）", res.Status, res.ErrText)
	}
	n4 := statusOf(res, "n4")
	if n4 != NodeFailed {
		t.Fatalf("汇聚点应当**自己判失败**（不是跳过），得到 %s", n4)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && !strings.Contains(n.Error, "扫描甲") {
			t.Fatalf("失败原因应当人话点名失败的上游，得到 %q", n.Error)
		}
	}
	// 下游整支跳过（失败传播照旧）。
	if statusOf(res, "n5") != NodeSkipped {
		t.Fatalf("汇聚点失败后下游应当跳过，得到 %s", statusOf(res, "n5"))
	}
}

func TestSchedulerJoinSkipsOnFailedUpstreamWithoutFailFast(t *testing.T) {
	runner := joinRunner()
	runner.fail["n2"] = "目标不可达"
	res := joinWith(t, JoinAllMerge, "{{previous.who}}", runner)
	if statusOf(res, "n4") != NodeSkipped {
		t.Fatalf("非 fail_fast 遇到失败上游应当跳过（不带病合并），得到 %s", statusOf(res, "n4"))
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && n.Reason != "上游节点失败" {
			t.Fatalf("跳过原因应当与普通下游同一句人话，得到 %q", n.Reason)
		}
	}
}

func TestSchedulerJoinExcludesCutBranch(t *testing.T) {
	// 条件成立 → 「否」分支被剪：汇聚点只该看到「是」路上的产出。
	raw := `{"nodes":[
	  {"id":"n1","type":"start","title":"开始"},
	  {"id":"n2","type":"condition","title":"有目标吗","config":{"expression":"{{input.flag}}"}},
	  {"id":"n3","type":"tool","title":"扫描甲","config":{"tool":"测试用假工具"}},
	  {"id":"n4","type":"tool","title":"扫描乙","config":{"tool":"测试用假工具"}},
	  {"id":"n5","type":"transform","title":"汇聚","config":{"expression":"{{previous.who}}","key":"seen","join_strategy":"all_merge"}},
	  {"id":"n6","type":"end","title":"结束"}],
	 "edges":[["n1","n2"],["n2","n3","是"],["n2","n4","否"],["n3","n5"],["n4","n5"],["n5","n6"]]}`
	runner := newFakeRunner()
	// 角色对准：n3 是「是」路上的活上游（甲），n4 在「否」路上（乙，会被剪）。
	runner.outputs["n3"] = map[string]any{"who": "甲", "count": 2}
	runner.outputs["n4"] = map[string]any{"who": "乙", "count": 1}
	res, _ := runChain(t, raw, map[string]any{"target": "127.0.0.1", "flag": true}, runner)
	if res.Status != RunSucceeded {
		t.Fatalf("应当成功，得到 %s（%s）", res.Status, res.ErrText)
	}
	if v := transformValueOf(t, res, "n5", "seen"); v != "甲" {
		t.Fatalf("被剪的「否」分支不该进合并：first-wins 应当是活路的 甲，得到 %v", v)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && n.Status != NodeSkipped {
			t.Fatalf("「否」分支应当被剪成跳过，得到 %s", n.Status)
		}
	}
}

// skipBranch 落定时必须把出边入度**当场销掉**（10-27 bug 审查 #5）：被跳过
// 的节点永远不会"送货"，不销账下游汇聚点就等一个永远不会来的上游，卡到
// 被兜底扫成"运行已停止"，跳过原因说错。此处：n2 失败 → n3 被整支跳过 →
// 汇聚点 n4（另一条腿 n5 健康）应带着活路进派发、按"上游节点被跳过"
// 如实跳过 —— 而不是卡死被扫成"运行已停止"。
const skipBranchDef = `{"nodes":[
  {"id":"n1","type":"start","title":"开始"},
  {"id":"n2","type":"tool","title":"扫描甲","config":{"tool":"测试用假工具"}},
  {"id":"n3","type":"tool","title":"扫描丙","config":{"tool":"测试用假工具"}},
  {"id":"n5","type":"tool","title":"扫描乙","config":{"tool":"测试用假工具"}},
  {"id":"n4","type":"transform","title":"汇聚","config":{"expression":"{{previous.who}}","key":"seen","join_strategy":"all_merge"}},
  {"id":"n6","type":"end","title":"结束"}],
 "edges":[["n1","n2"],["n1","n5"],["n2","n3"],["n3","n4"],["n5","n4"],["n4","n6"]]}`

func TestSchedulerSkipBranchReleasesJoin(t *testing.T) {
	runner := newFakeRunner()
	runner.fail["n2"] = "目标不可达"
	res, _ := runChain(t, skipBranchDef, map[string]any{"target": "127.0.0.1"}, runner)
	if statusOf(res, "n3") != NodeSkipped {
		t.Fatalf("失败节点的下游应被整支跳过，得到 %s", statusOf(res, "n3"))
	}
	if statusOf(res, "n4") != NodeSkipped {
		t.Fatalf("汇聚点应按活路结算成跳过，得到 %s", statusOf(res, "n4"))
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && n.Reason != "上游节点被跳过" {
			t.Fatalf("汇聚点跳过原因应如实说上游被跳过，得到 %q（错标=运行已停止）", n.Reason)
		}
	}
}

// 悬空节点连进主干（10-27 bug 审查 #5 的"假成功"现场）：起点走不到的
// 节点被前置跳过时，它的出边入度必须当场销掉 —— 否则主干收点等一个
// 永远不会来的上游，卡死被兜底扫成"运行已停止"，而运行整体没有任何
// 节点失败还报成功 = 主干压根没跑却"绿"了。
const danglingDef = `{"nodes":[
  {"id":"n1","type":"start","title":"开始"},
  {"id":"n3","type":"tool","title":"画一半的节点","config":{"tool":"测试用假工具"}},
  {"id":"n2","type":"tool","title":"主干","config":{"tool":"测试用假工具"}},
  {"id":"n4","type":"end","title":"结束"}],
 "edges":[["n1","n2"],["n3","n2"],["n2","n4"]]}`

func TestSchedulerDanglingIntoTrunkStillRuns(t *testing.T) {
	res, _ := runChain(t, danglingDef, map[string]any{"target": "127.0.0.1"}, newFakeRunner())
	if statusOf(res, "n3") != NodeSkipped {
		t.Fatalf("起点走不到的节点应被前置跳过，得到 %s", statusOf(res, "n3"))
	}
	if statusOf(res, "n2") != NodeSucceeded {
		for _, n := range res.Nodes {
			if n.NodeID == "n2" {
				t.Fatalf("主干节点应照常执行（悬空邻居的入度已销），得到 %s（%s）", n.Status, n.Reason)
			}
		}
		t.Fatalf("主干节点应照常执行，结果里没有 n2")
	}
	if res.Status != RunSucceeded {
		t.Fatalf("运行应成功，得到 %s（%s）", res.Status, res.ErrText)
	}
}
