package workflow

import (
	"context" // 调度器的取消入口
	"fmt"     // 造测试数据
	"strings" // 断言文案
	"sync"    // 假执行通道的并发保护
	"testing" // 本包测试
	"time"    // 超时用例
)

// ============================================================================
// 调度器与节点执行的单测
//
// 判据刻意落在**行为**上（不是"函数返回了个结构体"）：
//
//	· 一个 5 节点链路真的按顺序跑完，且每个节点都有终态与痕迹；
//	· 条件不成立 → 下游整支 skipped（**不是 failed**，也不是"照样跑"）；
//	· 失败传播 skip / stop 两种策略行为不同；
//	· 多上游并发时"完成即唤醒"真的发生了（顺序 + 并发度可观察）；
//	· 全局超时与取消都能收尾（**不许留在运行中**）。
//
// fakeRunner 是工具通道的替身：本包不认识 storage / 执行器，
// 所以测试也不该把真执行器拉进来 —— 那就不叫纯逻辑包的测试了。
// ============================================================================

type fakeRunner struct {
	mu      sync.Mutex
	calls   []ToolRequest
	outputs map[string]map[string]any
	fail    map[string]string
	delay   time.Duration
	block   chan struct{} // 非 nil 时阻塞到它被关闭（测并发/超时用）
}

func newFakeRunner() *fakeRunner {
	return &fakeRunner{outputs: map[string]map[string]any{}, fail: map[string]string{}}
}

func (f *fakeRunner) RunTool(ctx context.Context, req ToolRequest) (ToolOutcome, error) {
	f.mu.Lock()
	f.calls = append(f.calls, req)
	out := f.outputs[req.NodeID]
	reason := f.fail[req.NodeID]
	delay := f.delay
	block := f.block
	f.mu.Unlock()

	if delay > 0 {
		select {
		case <-time.After(delay):
		case <-ctx.Done():
			return ToolOutcome{Status: "cancelled", Error: "任务被取消"}, nil
		}
	}
	if block != nil {
		select {
		case <-block:
		case <-ctx.Done():
			return ToolOutcome{Status: "cancelled", Error: "任务被取消"}, nil
		}
	}
	if reason != "" {
		return ToolOutcome{Status: "failed", Error: reason}, nil
	}
	if out == nil {
		// 默认产出**按「内置 portscan」的字段表给全**：goodChain 用的是真登记
		// 的工具，运行期 Schema 校验会逐字段对照 —— 假产出必须像真的。
		// （工具未登记时校验跳过 —— 见 schema_test.go 里那条专项断言。）
		out = map[string]any{
			"count": 1, "open_count": 1,
			"ports": []any{80}, "hosts": []any{"127.0.0.1"},
			"results": []any{map[string]any{"host": "127.0.0.1", "port": 80, "state": "open"}},
		}
	}
	return ToolOutcome{TaskID: "t-" + req.NodeID, Status: "succeeded",
		Summary: "扫描完成", Output: out}, nil
}

// fullPortscanOutput 造一份**满足「内置 portscan」字段表**的信封
// （count 可调）。为什么要有它：Schema 校验对照的是真登记表，
// 假产出缺字段会被拦下 —— 那是 Schema 在工作，不是调度坏了。
func fullPortscanOutput(count int) map[string]any {
	return map[string]any{
		"count": count, "open_count": count,
		"ports": []any{80}, "hosts": []any{"127.0.0.1"},
		"results": []any{map[string]any{"host": "127.0.0.1", "port": 80, "state": "open"}},
	}
}

func (f *fakeRunner) calledNodes() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := []string{}
	for _, c := range f.calls {
		out = append(out, c.NodeID)
	}
	return out
}

func runChain(t *testing.T, raw string, inputs map[string]any, runner ToolRunner) (RunResult, *RunState) {
	t.Helper()
	def := mustParse(t, raw)
	st := NewRunState("run-1", "proj-1", inputs)
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
	})
	return eng.Run(context.Background(), def, st, Hooks{}), st
}

func statusOf(res RunResult, id string) string {
	for _, n := range res.Nodes {
		if n.NodeID == id {
			return n.Status
		}
	}
	return "(没有这个节点)"
}

func TestEngineRunsChainInOrder(t *testing.T) {
	runner := newFakeRunner()
	res, st := runChain(t, goodChain, map[string]any{"target": "127.0.0.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("链路应当跑成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if got := runner.calledNodes(); len(got) != 1 || got[0] != "n2" {
		t.Fatalf("只应调用工具节点一次，实际 %v", got)
	}
	if len(res.Nodes) != 3 {
		t.Fatalf("应当有 3 个节点痕迹，实际 %d", len(res.Nodes))
	}
	for _, n := range res.Nodes {
		if !NodeIsTerminal(n.Status) {
			t.Fatalf("节点 %s 没有落定：%s", n.NodeID, n.Status)
		}
	}
	if res.Metrics.Succeeded != 3 || res.Metrics.TotalNodes != 3 {
		t.Fatalf("指标不对：%+v", res.Metrics)
	}
	// 目标沿"节点没写 target → 运行入参"的路径解析成功
	if got := runner.calls[0].Target; got != "127.0.0.1" {
		t.Fatalf("目标应当取自运行入参，得到 %q", got)
	}
	// 节点输出真的进了上下文池（下游 {{n2.output.count}} 靠它）
	if out, ok := st.NodeOutput("n2"); !ok || out["task_id"] != "t-n2" {
		t.Fatalf("工具节点输出没有进上下文池：%v", out)
	}
}

func TestEngineConditionFalseSkipsDownstreamNotFail(t *testing.T) {
	runner := newFakeRunner()
	runner.outputs["n2"] = fullPortscanOutput(0)
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"],["n4","n5"]]}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("条件不成立不是失败，运行应当成功；得到 %q（%s）", res.Status, res.ErrText)
	}
	if s := statusOf(res, "n3"); s != NodeSucceeded {
		t.Fatalf("条件节点该是「跑完了、判出来了」，应为 succeeded，实际 %q", s)
	}
	if s := statusOf(res, "n4"); s != NodeSkipped {
		t.Fatalf("条件不成立时下游应 skipped，实际 %q", s)
	}
	if s := statusOf(res, "n5"); s != NodeSkipped {
		t.Fatalf("下游整支都该跳过，n5 实际 %q", s)
	}
	if got := runner.calledNodes(); len(got) != 1 {
		t.Fatalf("条件不成立时第二个工具节点不该被调用，实际调用了 %v", got)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && !strings.Contains(n.Reason, "条件") {
			t.Fatalf("跳过原因要说清是条件不成立，实际 %q", n.Reason)
		}
	}
}

func TestEngineConditionTrueRunsDownstream(t *testing.T) {
	runner := newFakeRunner()
	runner.outputs["n2"] = fullPortscanOutput(3)
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"],["n4","n5"]]}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)
	if res.Status != RunSucceeded {
		t.Fatalf("应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if s := statusOf(res, "n4"); s != NodeSucceeded {
		t.Fatalf("条件成立时下游应真的跑，n4 实际 %q", s)
	}
	if got := runner.calledNodes(); len(got) != 2 {
		t.Fatalf("两个工具节点都该被调用，实际 %v", got)
	}
}

func TestEngineFailureSkipPolicyContinuesOtherBranch(t *testing.T) {
	runner := newFakeRunner()
	runner.fail["n2"] = "工具不可用"
	// 菱形：n2 失败 → 它下游的 n4 跳过；n3 在另一支上，照跑
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"transform","config":{"expression":"ok","key":"flag"}},
	  {"id":"n4","type":"tool","config":{"tool":"测试用假工具"}}],
	 "edges":[["n1","n2"],["n1","n3"],["n2","n4"]]}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunFailed {
		t.Fatalf("有节点失败时运行应判失败（否则界面会显示「已完成」而节点是红的），得到 %q", res.Status)
	}
	if s := statusOf(res, "n2"); s != NodeFailed {
		t.Fatalf("n2 应 failed，实际 %q", s)
	}
	if s := statusOf(res, "n4"); s != NodeSkipped {
		t.Fatalf("失败节点的下游应 skipped，实际 %q", s)
	}
	if s := statusOf(res, "n3"); s != NodeSucceeded {
		t.Fatalf("另一支不该被误伤，n3 实际 %q", s)
	}
	if !strings.Contains(res.ErrText, "节点") {
		t.Fatalf("运行错误要说清是哪个节点失败：%q", res.ErrText)
	}
}

func TestEngineFailureStopPolicyStopsDispatch(t *testing.T) {
	runner := newFakeRunner()
	runner.fail["n2"] = "工具不可用"
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具","on_failure":"stop"}},
	  {"id":"n3","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunFailed {
		t.Fatalf("stop 策略下运行应失败，得到 %q", res.Status)
	}
	if got := runner.calledNodes(); len(got) != 1 {
		t.Fatalf("stop 之后不该再派发新节点，实际调用了 %v", got)
	}
	if s := statusOf(res, "n3"); s != NodeSkipped {
		t.Fatalf("停止后未跑的节点应如实标 skipped，n3 实际 %q", s)
	}
}

func TestEngineGlobalTimeoutSettlesEveryNode(t *testing.T) {
	runner := newFakeRunner()
	runner.block = make(chan struct{}) // 永远不放开
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]],
	 "variables":{"timeout_seconds":1}}`

	start := time.Now()
	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Fatalf("超时应当在 1 秒左右生效，实际耗时 %s", elapsed)
	}
	if res.Status != RunFailed {
		t.Fatalf("超时应当判失败，得到 %q", res.Status)
	}
	if !strings.Contains(res.ErrText, "超时") {
		t.Fatalf("超时的原因要说清：%q", res.ErrText)
	}
	for _, n := range res.Nodes {
		if !NodeIsTerminal(n.Status) {
			t.Fatalf("超时后节点 %s 仍停在 %q —— 不许留下没有终态的节点", n.NodeID, n.Status)
		}
	}
}

func TestEngineCancelSettlesAsCancelled(t *testing.T) {
	runner := newFakeRunner()
	runner.block = make(chan struct{})
	def := mustParse(t, goodChain)
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "1.1.1.1"})
	eng := NewEngine(Deps{Tools: fakeChecker(nil), Runner: runner})

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan RunResult, 1)
	go func() { done <- eng.Run(ctx, def, st, Hooks{}) }()
	time.Sleep(150 * time.Millisecond) // 等它跑起来
	cancel()

	select {
	case res := <-done:
		if res.Status != RunCancelled {
			t.Fatalf("取消后运行状态应为 cancelled，得到 %q（%s）", res.Status, res.ErrText)
		}
		for _, n := range res.Nodes {
			if !NodeIsTerminal(n.Status) {
				t.Fatalf("取消后节点 %s 仍停在 %q", n.NodeID, n.Status)
			}
		}
	case <-time.After(5 * time.Second):
		t.Fatal("取消后 5 秒内没有收尾 —— 运行会永远挂在「运行中」")
	}
}

func TestEngineUnreachableNodeIsSkippedNotHang(t *testing.T) {
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"end"},
	  {"id":"n9","type":"transform","config":{"expression":"x","key":"k"}}],
	 "edges":[["n1","n2"]]}`

	done := make(chan RunResult, 1)
	go func() {
		res, _ := runChain(t, raw, nil, runner)
		done <- res
	}()
	select {
	case res := <-done:
		if s := statusOf(res, "n9"); s != NodeSkipped {
			t.Fatalf("走不到的节点应 skipped，实际 %q", s)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("有走不到的节点时主循环没能收尾（会一直等一个永远不会入队的节点）")
	}
}

func TestEngineParallelBranchWakesOnCompletion(t *testing.T) {
	runner := newFakeRunner()
	runner.delay = 120 * time.Millisecond
	// n2 / n3 互不依赖，应当并发（MaxParallel 默认 4）：总耗时接近一次 delay 而不是两次
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n1","n3"],["n2","n4"],["n3","n4"]]}`

	start := time.Now()
	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)
	elapsed := time.Since(start)

	if res.Status != RunSucceeded {
		t.Fatalf("应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if elapsed > 400*time.Millisecond {
		t.Fatalf("两个互不依赖的节点应当并发跑（各 %s），实际总耗时 %s —— 说明退回了逐层屏障", runner.delay, elapsed)
	}
	if got := runner.calledNodes(); len(got) != 2 {
		t.Fatalf("两个工具节点都该跑，实际 %v", got)
	}
}

func TestEngineTransformFeedsCondition(t *testing.T) {
	runner := newFakeRunner()
	runner.outputs["n2"] = fullPortscanOutput(2)
	// 数据转换把上游字段取出来改名，条件再引用它 —— 变量在节点间真的流动起来
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"transform","config":{"expression":"{{n2.output.count}}","key":"alive_count"}},
	  {"id":"n4","type":"condition","config":{"expression":"{{n3.output.alive_count}} > 0"}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"],["n4","n5"]]}`

	res, st := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)
	if res.Status != RunSucceeded {
		t.Fatalf("应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	out, ok := st.NodeOutput("n3")
	if !ok {
		t.Fatal("数据转换节点没有输出")
	}
	// ⚠️ 这里钉住的是"数字被当数字传下去"（而不是变成字符串）——
	// 否则下游 `> 0` 会类型不符，设计 §5.6.4 ① 说的就是这件事。
	if _, isNum := toFloat(out["alive_count"]); !isNum {
		t.Fatalf("取值应当保留数字类型，实际 %#v", out["alive_count"])
	}
}

func TestEngineMissingTargetFailsWithClearMessage(t *testing.T) {
	runner := newFakeRunner()
	res, _ := runChain(t, goodChain, nil, runner) // 没有运行入参、节点也没写目标
	if res.Status != RunFailed {
		t.Fatalf("没有目标应当失败，得到 %q", res.Status)
	}
	if s := statusOf(res, "n2"); s != NodeFailed {
		t.Fatalf("工具节点应 failed，实际 %q", s)
	}
	if !strings.Contains(res.ErrText, "目标") {
		t.Fatalf("要说清是缺目标：%q", res.ErrText)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n2" && n.ErrorCode != CodeNodeMissingParam {
			t.Fatalf("错误码应当是 %s，实际 %q", CodeNodeMissingParam, n.ErrorCode)
		}
	}
}

func TestEnginePortsFromRunInputTemplate(t *testing.T) {
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具","ports":"{{input.ports}}"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1", "ports": []any{80, 443}}, runner)
	if res.Status != RunSucceeded {
		t.Fatalf("应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if fmt.Sprint(runner.calls[0].Ports) != "[80 443]" {
		t.Fatalf("端口应当从运行入参模板解析出来，实际 %v", runner.calls[0].Ports)
	}
}

// ============================================================================
// 试运行（dry-run）：只验数据流，零副作用
//
// 判据落在行为上：
//
//	· 替身 Runner **一次都不被调** —— 这就是"不建任务、不扫目标"的引擎层证明
//	  （服务层给试运行的引擎刻意不接通道，真被调到会当场报错，不存在悄悄建任务）；
//	· 工具节点痕迹带 Simulated 标记、信封自带 _dry_run 声明；
//	· 占位信封按登记字段表给零值 —— 下游引用与条件判断照常能算；
//	· 非工具节点（开始 / 条件 / 转换）真算且不带占位标记。
// ============================================================================

func runDryChain(t *testing.T, raw string, inputs map[string]any, runner ToolRunner) (RunResult, *RunState) {
	t.Helper()
	def := mustParse(t, raw)
	st := NewRunState("dry-run", "proj-1", inputs)
	eng := NewEngine(Deps{
		Tools:   fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner:  runner,
		Options: Options{DryRun: true},
	})
	return eng.Run(context.Background(), def, st, Hooks{}), st
}

func TestEngineDryRunNeverCallsRunner(t *testing.T) {
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`

	res, _ := runDryChain(t, raw, map[string]any{"target": "127.0.0.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("试运行应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if got := runner.calledNodes(); len(got) != 0 {
		t.Fatalf("试运行不许调用工具通道（那就是真跑了），实际调用了 %v", got)
	}
	var tool *NodeState
	for i := range res.Nodes {
		if res.Nodes[i].NodeID == "n2" {
			tool = &res.Nodes[i]
		}
	}
	if tool == nil {
		t.Fatal("没有找到工具节点的痕迹")
	}
	if tool.Status != NodeSucceeded || !tool.Simulated {
		t.Fatalf("工具节点应 succeeded + 占位标记，实际 %q / %v", tool.Status, tool.Simulated)
	}
	if tool.Output["_dry_run"] != true {
		t.Fatalf("占位信封必须自带 _dry_run 声明：%v", tool.Output)
	}
	if tool.TaskID != "" {
		t.Fatalf("占位节点不该有任务编号：%q", tool.TaskID)
	}
	// 非工具节点真算、不带占位标记
	for _, n := range res.Nodes {
		if n.Type != NodeTool && n.Simulated {
			t.Fatalf("节点 %s（%s）不是工具节点，不该带占位标记", n.NodeID, n.Type)
		}
	}
}

func TestEngineDryRunPlaceholderFeedsConditionAndTransform(t *testing.T) {
	runner := newFakeRunner()
	// 占位产出 count=0 → 条件不成立 → 下游跳过；转换节点真算（取到占位 0）。
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"transform","config":{"expression":"{{n2.output.count}}","key":"alive_count"}},
	  {"id":"n4","type":"condition","config":{"expression":"{{n3.output.alive_count}} > 0"}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"],["n4","n5"]]}`

	res, st := runDryChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("试运行应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if got := runner.calledNodes(); len(got) != 0 {
		t.Fatalf("试运行不许调用工具通道，实际调用了 %v", got)
	}
	out, ok := st.NodeOutput("n3")
	if !ok {
		t.Fatal("数据转换节点没有输出 —— 占位信封应当能被下游引用")
	}
	if n, isNum := toFloat(out["alive_count"]); !isNum || n != 0 {
		t.Fatalf("转换应从占位信封取到数字 0，实际 %#v", out["alive_count"])
	}
	if s := statusOf(res, "n4"); s != NodeSucceeded {
		t.Fatalf("条件节点应真算（判出来了），实际 %q", s)
	}
	if s := statusOf(res, "n5"); s != NodeSkipped {
		t.Fatalf("占位 count=0 下条件不成立，end 应 skipped，实际 %q", s)
	}
}

func TestEngineDryRunStillRendersTargetErrors(t *testing.T) {
	// 试运行的价值一半在"数据流错误提前暴露"：没有目标这类错误必须照报。
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`

	res, _ := runDryChain(t, raw, nil, runner)
	if res.Status != RunFailed {
		t.Fatalf("没有目标的试运行应当失败（与真跑同判），实际 %q", res.Status)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n2" && !strings.Contains(n.Error, "没有目标") {
			t.Fatalf("失败原因要说到点上，实际 %q", n.Error)
		}
	}
}

// ============================================================================
// 真分支（P0-③ 批①，2026-10-08）
//
// 条件节点带「是 / 否」标注的出边 = 岔路：成立走「是」，不成立走「否」。
// 判据刻意选了**两条岔路汇进同一个结束节点**的图 —— 这是真分支最普通的
// 用法；"没走到的那条分支"不许把汇聚点一起拖死（剪边 + 活路重算的语义，
// 见 scheduler.go 的 cut / markDead）。
// ============================================================================

const branchGraph = `{"nodes":[
  {"id":"n1","type":"start"},
  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
  {"id":"n4","type":"tool","config":{"tool":"测试用假工具"}},
  {"id":"n5","type":"tool","config":{"tool":"测试用假工具"}},
  {"id":"n6","type":"end"}],
 "edges":[["n1","n2"],["n2","n3"],["n3","n4","是"],["n4","n6"],["n3","n5","否"],["n5","n6"]], "variables":{}}`

func TestEngineBranchTrueRunsYesPathOnly(t *testing.T) {
	runner := newFakeRunner()
	runner.outputs["n2"] = fullPortscanOutput(3)

	res, _ := runChain(t, branchGraph, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("真分支跑成功的一半也算成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if s := statusOf(res, "n4"); s != NodeSucceeded {
		t.Fatalf("条件成立应走「是」边的 n4，实际 %q", s)
	}
	if s := statusOf(res, "n5"); s != NodeSkipped {
		t.Fatalf("「否」边的 n5 不该跑，实际 %q", s)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n5" && !strings.Contains(n.Reason, "否") {
			t.Fatalf("跳过原因要写明是「否」分支没走到，实际 %q", n.Reason)
		}
	}
	if s := statusOf(res, "n6"); s != NodeSucceeded {
		t.Fatalf("两条岔路共用的结束节点不许被没走到的那条拖死，n6 实际 %q", s)
	}
	if got := runner.calledNodes(); len(got) != 2 {
		t.Fatalf("只有扫描和「是」边的工具该被调用，实际 %v", got)
	}
}

func TestEngineBranchFalseRunsNoPathOnly(t *testing.T) {
	runner := newFakeRunner()
	runner.outputs["n2"] = fullPortscanOutput(0)

	res, _ := runChain(t, branchGraph, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("得到 %q（%s）", res.Status, res.ErrText)
	}
	if s := statusOf(res, "n5"); s != NodeSucceeded {
		t.Fatalf("条件不成立应走「否」边的 n5，实际 %q", s)
	}
	if s := statusOf(res, "n4"); s != NodeSkipped {
		t.Fatalf("「是」边的 n4 不该跑，实际 %q", s)
	}
	for _, n := range res.Nodes {
		if n.NodeID == "n4" && !strings.Contains(n.Reason, "是") {
			t.Fatalf("跳过原因要写明是「是」分支没走到，实际 %q", n.Reason)
		}
	}
	if s := statusOf(res, "n6"); s != NodeSucceeded {
		t.Fatalf("汇聚的结束节点应照常跑，n6 实际 %q", s)
	}
	if got := runner.calledNodes(); len(got) != 2 {
		t.Fatalf("只有扫描和「否」边的工具该被调用，实际 %v", got)
	}
}

// 试运行与真跑必须是**同一条分岔逻辑**：条件拿占位产出照常判，
// 只有走到的那条岔路给占位信封，另一条如实 skipped。
func TestEngineDryRunBranchWalksTakenSideOnly(t *testing.T) {
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n5","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n6","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4","是"],["n4","n6"],["n3","n5","否"],["n5","n6"]], "variables":{}}`

	// 占位产出里 count 恒为 0 → 条件不成立 → 该走「否」边的 n5
	res, _ := runDryChain(t, raw, map[string]any{"target": "127.0.0.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("试运行应当成功，得到 %q（%s）", res.Status, res.ErrText)
	}
	if got := runner.calledNodes(); len(got) != 0 {
		t.Fatalf("试运行不许真调工具通道，实际调用了 %v", got)
	}
	if s := statusOf(res, "n4"); s != NodeSkipped {
		t.Fatalf("「是」边在试运行里也不该走，n4 实际 %q", s)
	}
	var noTool *NodeState
	for i := range res.Nodes {
		if res.Nodes[i].NodeID == "n5" {
			noTool = &res.Nodes[i]
		}
	}
	if noTool == nil || noTool.Status != NodeSucceeded || !noTool.Simulated {
		t.Fatalf("「否」边的工具节点应 succeeded + 占位标记，实际 %+v", noTool)
	}
	if s := statusOf(res, "n6"); s != NodeSucceeded {
		t.Fatalf("试运行的走向也要能汇到结束节点，n6 实际 %q", s)
	}
}

// 多上游汇聚的钉死语义：还活着的多上游节点等所有活路上游落定后跑一次。
// 这里 n2、n3 都没有条件挡路（都是活的），n4 两条都等齐才跑。
func TestEngineConvergenceWaitsForLiveUpstreams(t *testing.T) {
	runner := newFakeRunner()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n3","type":"tool","config":{"tool":"测试用假工具"}},
	  {"id":"n4","type":"transform","config":{"expression":"{{n2.output.task_id}}","key":"who"}},
	  {"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n1","n3"],["n2","n4"],["n3","n4"],["n4","n5"]], "variables":{}}`

	res, _ := runChain(t, raw, map[string]any{"target": "1.1.1.1"}, runner)

	if res.Status != RunSucceeded {
		t.Fatalf("得到 %q（%s）", res.Status, res.ErrText)
	}
	if s := statusOf(res, "n4"); s != NodeSucceeded {
		t.Fatalf("汇聚节点应等齐两条活路后跑一次，n4 实际 %q", s)
	}
	if got := runner.calledNodes(); len(got) != 2 {
		t.Fatalf("两条活路的工具都该被调用，实际 %v", got)
	}
}
