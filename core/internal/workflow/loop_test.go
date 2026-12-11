package workflow

import (
	"context"
	"fmt"
	"strings"
	"testing"
)

// ============================================================================
// 循环节点 · A 形遍历（循环批，2026-10-11）
//
// 判据复述（与实现一一对应）：
//   - max_iterations 与 truncate_policy **必填**（§5.6.4②"必须显式"）；
//   - 截断：first 取前 N / sample 确定性均匀抽样（首尾必含、严格递增）；
//   - `{{loop.item}}` / `{{loop.index}}` 进**每项自己的求值视图**（拷贝 vars，
//     不动共享的）；
//   - fail-fast：第 i 项失败节点失败并点名第几项；
//   - 聚合产出 items/count/covered/total/truncated。
// ============================================================================

func TestTruncateItems(t *testing.T) {
	list := []any{"a", "b", "c", "d", "e"}

	// 不超限原样返回（skipped 为空）
	got, skipped := truncateItems(list, 5, LoopTruncateFirst)
	if len(skipped) != 0 || len(got) != 5 {
		t.Fatalf("不超限应原样返回且无剩余: %v %v", got, skipped)
	}
	// first 取前 N，剩余按序返回（分批续跑的原料，2026-10-26）
	got, skipped = truncateItems(list, 3, LoopTruncateFirst)
	if fmt.Sprint(got) != "[a b c]" || fmt.Sprint(skipped) != "[d e]" {
		t.Fatalf("first 应取前 3 + 剩余 [d e]: %v %v", got, skipped)
	}
	// sample 确定性均匀抽样：首尾必含、严格递增、可复现；剩余=没被抽中的
	got, skipped = truncateItems(list, 3, LoopTruncateSample)
	if fmt.Sprint(got) != "[a c e]" || fmt.Sprint(skipped) != "[b d]" {
		t.Fatalf("sample 对 5 取 3 应是 [a c e] + 剩余 [b d]，实际 %v %v", got, skipped)
	}
	again, _ := truncateItems(list, 3, LoopTruncateSample)
	if fmt.Sprint(again) != fmt.Sprint(got) {
		t.Fatalf("sample 必须确定性（同一输入同一批）: %v vs %v", again, got)
	}
	// max=1 的 sample 也合法（只取首项，不除零）
	got, _ = truncateItems(list, 1, LoopTruncateSample)
	if len(got) != 1 || got[0] != "a" {
		t.Fatalf("sample max=1 应取首项，实际 %v", got)
	}
}

const loopRawTpl = `{"nodes":[
  {"id":"n1","type":"start"},
  {"id":"n2","type":"tool","config":{"tool":"测试用假工具","target":"127.0.0.1"}},
  {"id":"n3","type":"loop","config":{%s}},
  {"id":"n4","type":"end"}],
 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`

func loopDef(over, maxIter, policy, tool, target string) string {
	return fmt.Sprintf(`{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"loop","config":{"over":%s,"max_iterations":%s,
	    "truncate_policy":%s,"tool":%s,"target":%s,"ports":"{{loop.item}}"}}],
	 "edges":[["n1","n2"]]}`,
		over, maxIter, policy, tool, target)
}

func TestValidateLoopNode(t *testing.T) {
	cases := []struct {
		name, cfg, code string
	}{
		{"没有 over", `"max_iterations":3,"truncate_policy":"first","tool":"x"`, CodeMissingParam},
		{"没有 max_iterations", `"over":"{{input.items}}","truncate_policy":"first","tool":"x"`, CodeMissingParam},
		{"max_iterations 不是正整数", `"over":"{{input.items}}","max_iterations":0,"truncate_policy":"first","tool":"x"`, CodeInvalid},
		{"没有截断策略", `"over":"{{input.items}}","max_iterations":3,"tool":"x"`, CodeMissingParam},
		{"截断策略不认识", `"over":"{{input.items}}","max_iterations":3,"truncate_policy":"random","tool":"x"`, CodeInvalid},
		{"没有循环体工具", `"over":"{{input.items}}","max_iterations":3,"truncate_policy":"first"`, CodeMissingParam},
	}
	for _, c := range cases {
		raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"loop","config":{` + c.cfg + `}}],"edges":[["n1","n2"]]}`
		if rep := Validate(mustParse(t, raw), nil, nil); !hasCode(rep, c.code) {
			t.Fatalf("%s 应报 %s，实际 %v", c.name, c.code, rep.Issues)
		}
	}
	// 循环体工具没登记 → 与工具节点同一判据（CodeUnknownTool）
	raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"loop","config":{` +
		`"over":"{{input.items}}","max_iterations":3,"truncate_policy":"first","tool":"没这工具"}}],"edges":[["n1","n2"]]}`
	if rep := Validate(mustParse(t, raw), fakeChecker(map[string]ToolVerdict{
		"测试用假工具": okTool("low"),
	}), nil); !hasCode(rep, CodeUnknownTool) {
		t.Fatalf("循环体工具没登记应报 %s，实际 %v", CodeUnknownTool, rep.Issues)
	}
	// 合法通过
	ok := loopDef(`"{{input.items}}"`, "3", `"first"`, `"内置 portscan"`, `"127.0.0.1"`)
	if rep := Validate(mustParse(t, ok), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": okTool("low"),
	}), nil); !rep.OK() {
		t.Fatalf("合法循环节点不该报错：%v", rep.Issues)
	}
}

// 真跑：对列表逐项调用，`{{loop.item}}`/`{{loop.index}}` 真的进了每项的
// 目标 / 端口渲染；产出是聚合信封。
func TestRunLoopNodeIterates(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "10", `"first"`, `"测试用假工具"`, `"host-{{loop.index}}"`))
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{
		"items": []any{"80", "443", "8080"},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("循环应跑成功：%s %s", res.Status, res.ErrText)
	}
	runner.mu.Lock()
	calls := append([]ToolRequest(nil), runner.calls...)
	runner.mu.Unlock()
	if len(calls) != 3 {
		t.Fatalf("应逐项调用 3 次，实际 %d", len(calls))
	}
	// 目标按 {{loop.index}} 渲染、端口按 {{loop.item}} 渲染 —— 循环变量真的进了求值视图。
	wantPorts := []int{80, 443, 8080}
	for i, c := range calls {
		if c.Target != fmt.Sprintf("host-%d", i) {
			t.Fatalf("第 %d 项目标应 host-%d，实际 %q", i, i, c.Target)
		}
		if len(c.Ports) != 1 || c.Ports[0] != wantPorts[i] {
			t.Fatalf("第 %d 项端口应来自 {{loop.item}}（%d），实际 %v", i, wantPorts[i], c.Ports)
		}
	}
	var loopOut map[string]any
	for _, ns := range res.Nodes {
		if ns.NodeID == "n2" {
			loopOut = ns.Output
		}
	}
	if loopOut["count"] != float64(3) || loopOut["covered"] != float64(3) ||
		loopOut["total"] != float64(3) || loopOut["truncated"] != false {
		t.Fatalf("聚合信封不符：%v", loopOut)
	}
	items, _ := loopOut["items"].([]any)
	if len(items) != 3 {
		t.Fatalf("items 应有 3 项：%v", loopOut["items"])
	}
	first, _ := items[0].(map[string]any)
	if first["loop_index"] != float64(0) || first["loop_item"] != "80" {
		t.Fatalf("逐项信封应带 loop_index/loop_item：%v", first)
	}
}

// 截断：5 项 max=3 —— first 覆盖 3/5 且 truncated=true（§5.6.4② 不许默默截断）。
func TestRunLoopNodeTruncatesWithFirst(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "3", `"first"`, `"测试用假工具"`, `"h"`))
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{
		"items": []any{"1", "2", "3", "4", "5"},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("应成功：%s %s", res.Status, res.ErrText)
	}
	if got := len(runner.calledNodes()); got != 3 {
		t.Fatalf("截断后应只跑 3 项，实际 %d", got)
	}
	var loopOut map[string]any
	for _, ns := range res.Nodes {
		if ns.NodeID == "n2" {
			loopOut = ns.Output
		}
	}
	if loopOut["truncated"] != true || loopOut["covered"] != float64(3) || loopOut["total"] != float64(5) {
		t.Fatalf("覆盖统计应如实（covered=3 total=5 truncated=true）：%v", loopOut)
	}
}

// sample 抽样端到端：5 取 3 应跑到第 0/2/4 项（首尾必含）。
func TestRunLoopNodeSamplesDeterministically(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "3", `"sample"`, `"测试用假工具"`, `"host-{{loop.item}}"`))
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{
		"items": []any{"1", "2", "3", "4", "5"},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("应成功：%s %s", res.Status, res.ErrText)
	}
	runner.mu.Lock()
	var targets []string
	for _, c := range runner.calls {
		targets = append(targets, c.Target)
	}
	runner.mu.Unlock()
	if strings.Join(targets, ",") != "host-1,host-3,host-5" {
		t.Fatalf("sample 应抽到第 0/2/4 项，实际 %v", targets)
	}
}

// fail-fast：第 2 项失败 → 节点失败并点名第几项；不许带着半截结果装成功。
func TestRunLoopNodeFailsFastNamingItem(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "10", `"first"`, `"测试用假工具"`, `"h"`))
	runner := newFakeRunner()
	runner.fail = map[string]string{} // 按调用次序失败做不到 —— 用 outputs 差异
	// fakeRunner 按节点 id 取失败原因（同一节点共用），这里让第 2 次调用失败：
	// 用一个会数调用次数的包装。
	runner2 := &countingFailingRunner{inner: runner, failAt: 2}
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner2,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{
		"items": []any{"1", "2", "3"},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunFailed {
		t.Fatalf("第 2 项失败应让节点失败，实际 %s", res.Status)
	}
	if !strings.Contains(res.ErrText, "第 2 项") {
		t.Fatalf("失败要点名第几项：%q", res.ErrText)
	}
	if got := len(runner2.seen); got != 2 {
		t.Fatalf("fail-fast 应停在失败项（调了 2 次），实际 %d", got)
	}
}

// countingFailingRunner 包一层：第 failAt 次（1 起）调用返回失败。
type countingFailingRunner struct {
	inner  ToolRunner
	failAt int
	seen   []ToolRequest
}

func (r *countingFailingRunner) RunTool(ctx context.Context, req ToolRequest) (ToolOutcome, error) {
	r.seen = append(r.seen, req)
	if len(r.seen) == r.failAt {
		return ToolOutcome{Status: "failed", Error: "扫描炸了"}, nil
	}
	return r.inner.RunTool(ctx, req)
}

// over 渲染出非列表 → 如实失败（不静默当空列表空转）。
func TestRunLoopNodeRejectsNonListOver(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.target}}"`, "3", `"first"`, `"测试用假工具"`, `"h"`))
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "127.0.0.1"})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunFailed || !strings.Contains(res.ErrText, "不是列表") {
		t.Fatalf("非列表 over 应失败并说明： got=%s %q", res.Status, res.ErrText)
	}
	if got := len(runner.calledNodes()); got != 0 {
		t.Fatalf("不该碰执行通道，实际 %d 次", got)
	}
}

// 试运行：零副作用 + 占位统计（计划项数）+ 占位信封。
func TestRunLoopNodeDryRun(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "2", `"first"`, `"内置 portscan"`, `"127.0.0.1"`))
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:   fakeChecker(map[string]ToolVerdict{"内置 portscan": okTool("low")}),
		Runner:  runner,
		Options: Options{DryRun: true},
	})
	st := NewRunState("dry-run", "", map[string]any{
		"items": []any{"80", "443", "8080"},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("试运行应成功：%s %s", res.Status, res.ErrText)
	}
	if got := len(runner.calledNodes()); got != 0 {
		t.Fatalf("试运行不许碰执行通道，实际 %d 次", got)
	}
	var loopOut map[string]any
	for _, ns := range res.Nodes {
		if ns.NodeID == "n2" {
			loopOut = ns.Output
		}
	}
	if loopOut == nil || loopOut["_dry_run"] != true {
		t.Fatalf("占位信封应带 _dry_run 标记：%v", loopOut)
	}
	if loopOut["covered"] != float64(2) || loopOut["total"] != float64(3) || loopOut["truncated"] != true {
		t.Fatalf("占位统计应按计划（covered=2 total=3 truncated）：%v", loopOut)
	}
}

// 分批续跑（§5.6.4②，2026-10-26）：LoopOverrides 替换该节点的清单 ——
// 本轮只跑覆盖给的那些项，信封记 continued=true；剩余仍超限会再次截断
// （链式续跑不是绕过截断声明的后门）。同时验证上一轮的 skipped 就是原料。
func TestRunLoopNodeContinuesWithOverride(t *testing.T) {
	def := mustParse(t, loopDef(`"{{input.items}}"`, "3", `"first"`, `"测试用假工具"`, `"h"`))
	all := []any{"1", "2", "3", "4", "5"}

	// 第一轮：5 项 max=3 → 截断，skipped=[d e]（信封里带出来）
	first := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: newFakeRunner(),
	})
	res1 := first.Run(context.Background(), def,
		NewRunState("run-1", "proj-1", map[string]any{"items": all}), Hooks{})
	if res1.Status != RunSucceeded {
		t.Fatalf("第一轮应成功：%s %s", res1.Status, res1.ErrText)
	}
	var env1 map[string]any
	for _, ns := range res1.Nodes {
		if ns.NodeID == "n2" {
			env1 = ns.Output
		}
	}
	skipped, _ := env1["skipped"].([]any)
	if env1["truncated"] != true || fmt.Sprint(skipped) != "[4 5]" ||
		env1["continued"] != false || env1["policy"] != "first" {
		t.Fatalf("第一轮信封应记截断与剩余项：%v", env1)
	}

	// 第二轮（续跑）：清单覆盖 = 上一轮的 skipped → 只跑 d/e，continued=true。
	runner2 := newFakeRunner()
	second := NewEngine(Deps{
		Tools:   fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner:  runner2,
		Options: Options{LoopOverrides: map[string][]any{"n2": skipped}},
	})
	res2 := second.Run(context.Background(), def,
		NewRunState("run-2", "proj-1", map[string]any{"items": all}), Hooks{})
	if res2.Status != RunSucceeded {
		t.Fatalf("续跑应成功：%s %s", res2.Status, res2.ErrText)
	}
	runner2.mu.Lock()
	calls := append([]ToolRequest(nil), runner2.calls...)
	runner2.mu.Unlock()
	if len(calls) != 2 {
		t.Fatalf("续跑只该跑剩余 2 项，实际 %d 次", len(calls))
	}
	var env2 map[string]any
	for _, ns := range res2.Nodes {
		if ns.NodeID == "n2" {
			env2 = ns.Output
		}
	}
	if env2["continued"] != true || env2["truncated"] != false ||
		env2["count"] != float64(2) {
		t.Fatalf("续跑信封应记 continued=true 且本轮无截断：%v", env2)
	}
}

// 信封的 skipped 有帽（loopSkipCap=200）：超帽记 skipped_truncated=true，
// 界面据此禁用「分批续跑」（缺原料的按钮比没有按钮更糟）。
func TestLoopEnvelopeSkippedCap(t *testing.T) {
	big := make([]any, 450)
	for i := range big {
		big[i] = i
	}
	env := loopEnvelope(big[:200], big[200:], "first", false)
	if env["skipped_truncated"] != true {
		t.Fatalf("超帽应记 skipped_truncated: %v", env["skipped_truncated"])
	}
	if sk := env["skipped"].([]any); len(sk) != 200 {
		t.Fatalf("skipped 应封顶 200，实际 %d", len(sk))
	}
	if env["total"] != float64(450) {
		t.Fatalf("total 仍应记全量 450（帽只限 skipped 原文），实际 %v", env["total"])
	}
}
