package workflow

import (
	"context"
	"strings"
	"testing"
)

// ============================================================================
// 技能节点（2026-10-11 技能批）
//
// 判据复述（与实现一一对应，改动两处要一起改）：
//   - 保存时：没选技能 / 技能不可用（没登记、已停用、绑定工具不可用）都要拦；
//   - 产出字段表 = **绑定工具**的字段表（静态类型检查与试运行占位都从它来）；
//   - 执行 = 解析出绑定工具后走**与工具节点同一条**通道（fakeRunner 收到的
//     Tool 应是绑定工具的落库代号，且带着 SkillID 供任务侧记来源）；
//   - 风险汇总按绑定工具的等级计。
// ============================================================================

// fakeSkills 造一个技能解析替身。ident → (usable, tool, name)。
func fakeSkills(m map[string]SkillVerdict) SkillChecker {
	return func(ident string) SkillVerdict { return m[ident] }
}

const skillChainRaw = `{"nodes":[
  {"id":"n1","type":"start"},
  {"id":"n2","type":"skill","config":{"skill":"sk-1","target":"{{input.target}}"}},
  {"id":"n3","type":"end"}],
 "edges":[["n1","n2"],["n2","n3"]]}`

func TestValidateSkillNodeMissingParam(t *testing.T) {
	raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"skill"},{"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !hasCode(rep, CodeMissingParam) {
		t.Fatalf("没选技能应报 %s，实际 %v", CodeMissingParam, rep.Issues)
	}
}

func TestValidateSkillNodeUnavailable(t *testing.T) {
	for name, verdict := range map[string]SkillVerdict{
		"没登记":     {Usable: false, Reason: "没有登记（可能已被删除）"},
		"已停用":     {Usable: false, Name: "端口探测", Reason: "已在技能中心停用"},
		"绑定工具不可用": {Usable: false, Name: "端口探测", Reason: "绑定的工具「内置 portscan」已禁用"},
	} {
		rep := Validate(mustParse(t, skillChainRaw), nil, fakeSkills(map[string]SkillVerdict{"sk-1": verdict}))
		if !hasCode(rep, CodeUnknownSkill) {
			t.Fatalf("技能%s应报 %s，实际 %v", name, CodeUnknownSkill, rep.Issues)
		}
	}
}

func TestValidateSkillNodeOK(t *testing.T) {
	rep := Validate(mustParse(t, skillChainRaw), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": okTool("low"),
	}), fakeSkills(map[string]SkillVerdict{"sk-1": {Usable: true, Name: "端口探测", Tool: "内置 portscan"}}))
	if !rep.OK() {
		t.Fatalf("可用技能不该报错：%v", rep.Issues)
	}
	// 报错文案在**不可用**的分支才有人话；可用路径只断言不拦。
	// ⚠️ 风险汇总要 checker 非 nil 才算得出（nil = 判不了，不是"没有风险"）。
	if rep.RiskLevel != "low" {
		t.Fatalf("风险应取绑定工具的 low，实际 %q", rep.RiskLevel)
	}
}

// 技能的风险 = 绑定工具的风险（§7.3.8 派生表）：绑高危工具的技能，
// 整张图的风险就该是 high —— 否则风险汇总会被技能节点"洗白"。
func TestValidateSkillRiskFollowsBoundTool(t *testing.T) {
	rep := Validate(mustParse(t, skillChainRaw), fakeChecker(map[string]ToolVerdict{
		"内置 vulnscan": okTool("high"),
	}), fakeSkills(map[string]SkillVerdict{"sk-1": {Usable: true, Name: "漏洞检测", Tool: "内置 vulnscan"}}))
	if rep.RiskLevel != "high" {
		t.Fatalf("绑定高危工具的技能应把风险抬到 high，实际 %q", rep.RiskLevel)
	}
}

// 产出字段表 = 绑定工具的字段表：下游条件节点引用 {{技能.output.count}}
// 要能通过静态类型检查（内置 portscan 登记过 count: number）；
// 引用没登记的字段要被拦 —— 说明字段表真的来自绑定工具而不是"跳过检查"。
func TestValidateSkillOutputFieldsFollowBoundTool(t *testing.T) {
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"skill","config":{"skill":"sk-1"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
	skills := fakeSkills(map[string]SkillVerdict{
		"sk-1": {Usable: true, Name: "端口探测", Tool: "内置 portscan"},
	})
	if rep := Validate(mustParse(t, raw), nil, skills); !rep.OK() {
		t.Fatalf("引用绑定工具登记过的字段不该报错：%v", rep.Issues)
	}
	bad := strings.Replace(raw, "n2.output.count", "n2.output.nosuch", 1)
	if rep := Validate(mustParse(t, bad), nil, skills); !hasCode(rep, CodeRefUnknown) {
		t.Fatalf("引用绑定工具没登记的字段应报 %s，实际 %v", CodeRefUnknown, rep.Issues)
	}
}

// 执行：解析出的绑定工具交给通道，且带 SkillID（任务侧记来源靠它）；
// 产出信封与工具节点同构（fakeRunner 的产出原样并入）。
func TestRunSkillNodeExecutesBoundTool(t *testing.T) {
	def := mustParse(t, skillChainRaw)
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"内置 portscan": okTool("low")}),
		Skills: fakeSkills(map[string]SkillVerdict{"sk-1": {Usable: true, Name: "端口探测", Tool: "内置 portscan"}}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "127.0.0.1"})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("技能链应跑成功：%s %s", res.Status, res.ErrText)
	}
	runner.mu.Lock()
	calls := append([]ToolRequest(nil), runner.calls...)
	runner.mu.Unlock()
	if len(calls) != 1 {
		t.Fatalf("应恰好调用通道 1 次，实际 %d", len(calls))
	}
	if calls[0].Tool != "内置 portscan" {
		t.Fatalf("通道收到的应是绑定工具的落库代号，实际 %q", calls[0].Tool)
	}
	if calls[0].SkillID != "sk-1" {
		t.Fatalf("通道应收到 SkillID=sk-1（任务侧记来源），实际 %q", calls[0].SkillID)
	}
	if calls[0].Target != "127.0.0.1" {
		t.Fatalf("目标应来自运行入参，实际 %q", calls[0].Target)
	}
}

// 技能不可用不是静默跳过：节点当场失败并把原因说清。
func TestRunSkillNodeFailsHonest(t *testing.T) {
	def := mustParse(t, skillChainRaw)
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Skills: fakeSkills(map[string]SkillVerdict{"sk-1": {Usable: false, Name: "端口探测", Reason: "已在技能中心停用"}}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "127.0.0.1"})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunFailed {
		t.Fatalf("技能不可用应让运行失败，实际 %s", res.Status)
	}
	if !strings.Contains(res.ErrText, "端口探测") || !strings.Contains(res.ErrText, "停用") {
		t.Fatalf("失败原因要点名技能并说清为什么：%q", res.ErrText)
	}
	if got := len(runner.calledNodes()); got != 0 {
		t.Fatalf("技能解析失败不该碰执行通道，实际调了 %d 次", got)
	}
}

// 试运行：占位信封按**绑定工具**的字段表生成（ports 等字段在），
// 且通道照常不被调用（零副作用）。
func TestRunSkillNodeDryRunPlaceholder(t *testing.T) {
	def := mustParse(t, skillChainRaw)
	runner := newFakeRunner()
	eng := NewEngine(Deps{
		Skills:  fakeSkills(map[string]SkillVerdict{"sk-1": {Usable: true, Name: "端口探测", Tool: "内置 portscan"}}),
		Runner:  runner,
		Options: Options{DryRun: true},
	})
	st := NewRunState("dry-run", "", map[string]any{"target": "127.0.0.1"})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("试运行应成功：%s %s", res.Status, res.ErrText)
	}
	var skillOut map[string]any
	for _, ns := range res.Nodes {
		if ns.NodeID == "n2" {
			skillOut = ns.Output
		}
	}
	if skillOut == nil {
		t.Fatal("没有拿到技能节点的占位产出")
	}
	if skillOut["ports"] == nil || skillOut["_dry_run"] != true {
		t.Fatalf("占位信封应按绑定工具的字段表给 ports 并带 _dry_run 标记：%v", skillOut)
	}
	if got := len(runner.calledNodes()); got != 0 {
		t.Fatalf("试运行不许碰执行通道，实际调了 %d 次", got)
	}
}

// ── HTTP 节点（HTTP 批，2026-10-11）────────────────────────────────────────

const httpNodeRaw = `{"nodes":[
  {"id":"n1","type":"start"},
  {"id":"n2","type":"http","config":{"url":"http://127.0.0.1:8080/api","method":"post","body":"{\"a\":1}"}},
  {"id":"n3","type":"end"}],
 "edges":[["n1","n2"],["n2","n3"]]}`

// 校验：没填 url 拒；方法不在白名单拒；合法的放行。
func TestValidateHTTPNode(t *testing.T) {
	noURL := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"http"},{"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`
	if rep := Validate(mustParse(t, noURL), nil, nil); !hasCode(rep, CodeMissingParam) {
		t.Fatalf("没填 url 应报 %s，实际 %v", CodeMissingParam, rep.Issues)
	}
	badMethod := strings.Replace(httpNodeRaw, `"method":"post"`, `"method":"TRACE"`, 1)
	if rep := Validate(mustParse(t, badMethod), nil, nil); !hasCode(rep, CodeInvalid) {
		t.Fatalf("TRACE 应被拒，实际 %v", rep.Issues)
	}
	if rep := Validate(mustParse(t, httpNodeRaw), nil, nil); !rep.OK() {
		t.Fatalf("合法的 HTTP 节点不该报错：%v", rep.Issues)
	}
}

// 执行：编译成内置 httpreq 工具调用 —— 通道收到的 Tool 是落库代号、
// Target 是渲染后的 URL、ToolArg 带方法与请求体；产出信封字段表对照通过。
func TestRunHTTPNodeCompilesToBuiltinTool(t *testing.T) {
	def := mustParse(t, httpNodeRaw)
	runner := newFakeRunner()
	// ⚠️ 产出信封是**统一形状**：公共字段（count/ports/hosts/results）恒在
	//（真实链路里 toolOutput 会给全），假产出缺了它们会被 Schema 校验当场拦下
	// —— 那正是登记表在干活。
	runner.outputs["n2"] = map[string]any{
		"count": float64(0), "ports": []any{}, "hosts": []any{}, "results": []any{},
		"status_code": float64(404), "body": "nope",
		"elapsed_ms": float64(12), "method": "POST",
	}
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"内置 httpreq": okTool("high")}),
		Runner: runner,
	})
	st := NewRunState("run-1", "proj-1", nil)
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunSucceeded {
		t.Fatalf("HTTP 链应跑成功（404 也是拿到响应）：%s %s", res.Status, res.ErrText)
	}
	runner.mu.Lock()
	calls := append([]ToolRequest(nil), runner.calls...)
	runner.mu.Unlock()
	if len(calls) != 1 {
		t.Fatalf("应恰好调用通道 1 次，实际 %d", len(calls))
	}
	c := calls[0]
	if c.Tool != "内置 httpreq" {
		t.Fatalf("应编译成内置 httpreq，实际 %q", c.Tool)
	}
	if c.Target != "http://127.0.0.1:8080/api" {
		t.Fatalf("目标应是渲染后的 URL，实际 %q", c.Target)
	}
	if c.ToolArg["method"] != "POST" {
		t.Fatalf("方法应翻成大写落参数，实际 %v", c.ToolArg["method"])
	}
	if c.ToolArg["body"] != `{"a":1}` {
		t.Fatalf("请求体应带在参数里，实际 %v", c.ToolArg["body"])
	}
	// 风险汇总：HTTP 节点把高危计入整图（不能被"编译成工具"洗白）。
	if rep := Validate(def, fakeChecker(map[string]ToolVerdict{
		"内置 httpreq": okTool("high"),
	}), nil); rep.RiskLevel != "high" {
		t.Fatalf("含 HTTP 节点的图风险应为 high，实际 %q", rep.RiskLevel)
	}
}
