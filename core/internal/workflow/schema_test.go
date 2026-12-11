package workflow

import (
	"context"
	"strings"
	"testing"
	"time"
)

// ============================================================================
// 节点产出 Schema（Output Schema）的行为测试 —— 两半：
//
//	① 静态（保存时）：引用不存在的字段 / 类型对不上，Validate 当场拦下；
//	② 运行期：实际产出与登记表不符，节点判失败（WORKFLOW_SCHEMA_MISMATCH）。
//
// 以及裁定 ③A 的兼容语义：工具没登记字段表 → 两边都跳过，旧行为不变。
// ============================================================================

// 一张"开始 → 工具(端口扫描) → 条件 → 结束"的图：条件引用工具节点的产出。
func schemaChain(expr string) string {
	return `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"condition","config":{"expression":` + jsonString(expr) + `}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
}

func jsonString(s string) string {
	b := strings.ReplaceAll(s, `\`, `\\`)
	b = strings.ReplaceAll(b, `"`, `\"`)
	return `"` + b + `"`
}

// ── ① 静态：保存时 ─────────────────────────────────────────────────────────

func TestValidateRejectsUnknownOutputField(t *testing.T) {
	// count 拼错了 —— 字段表里有 count，没有 conut。
	rep := Validate(mustParse(t, schemaChain("{{n2.output.conut}} > 0")), nil, nil)
	if !hasCode(rep, CodeRefUnknown) {
		t.Fatalf("引用不存在的产出字段应报 %s，实际 %v", CodeRefUnknown, rep.Issues)
	}
	first := rep.FirstError()
	// 报错要**说清它有什么**：让使用者不用翻文档就知道能引什么。
	if !strings.Contains(first.Message, "count") || !strings.Contains(first.Message, "hosts") {
		t.Fatalf("报错要列出可引用的字段，实际：%s", first.Message)
	}
}

func TestValidateRejectsTypeMismatchAgainstSchema(t *testing.T) {
	// ports 是列表：拿列表和数字比大小 —— 设计点名的场景，保存时就该挡住。
	rep := Validate(mustParse(t, schemaChain("{{n2.output.ports}} > 0")), nil, nil)
	if !hasCode(rep, CodeTypeMismatch) {
		t.Fatalf("列表比数字应报 %s，实际 %v", CodeTypeMismatch, rep.Issues)
	}
}

func TestValidateAcceptsSchemaConformingExpr(t *testing.T) {
	// count 登记为 number，与字面量 0 比较 —— 合法。
	rep := Validate(mustParse(t, schemaChain("{{n2.output.count}} > 0")), nil, nil)
	if !rep.OK() {
		t.Fatalf("符合字段表的表达式不该报错：%v", rep.Issues)
	}
}

func TestValidateSkipsStaticCheckForUnregisteredTool(t *testing.T) {
	// 工具没登记字段表（裁定 ③A）→ 静态检查跳过，**不拦保存**。
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"某个没登记的工具"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.随便什么}} > 0"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !rep.OK() {
		t.Fatalf("未登记字段表的工具应跳过静态检查（③A），实际：%v", rep.Issues)
	}
}

func TestValidateTransformKeyIsKnownButUntyped(t *testing.T) {
	// 转换节点把结果存进 key（默认 value）：字段名可判、类型不可判 ——
	// 引用它的字段不该报"不存在"，也不该对类型下结论。
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"transform","config":{"expression":"{{input.target}}","key":"t"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.t}} != ''"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
	if rep := Validate(mustParse(t, raw), nil, nil); !rep.OK() {
		t.Fatalf("引用转换节点的 key 不该报错：%v", rep.Issues)
	}
}

func TestValidateInputTargetIsTyped(t *testing.T) {
	// input.target 登记为字符串：拿它比数字 → 保存时报类型错。
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"condition","config":{"expression":"{{input.target}} > 0"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !hasCode(rep, CodeTypeMismatch) {
		t.Fatalf("字符串比数字应报 %s，实际 %v", CodeTypeMismatch, rep.Issues)
	}
}

// ── ② 运行期：跑完的工具节点对照登记表 ──────────────────────────────────────

func schemaRunDef(t *testing.T, tool string) (*Definition, *fakeRunner) {
	t.Helper()
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"` + tool + `"}},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"]]}`
	return mustParse(t, raw), newFakeRunner()
}

func runOnce(t *testing.T, def *Definition, runner *fakeRunner, tool string) RunResult {
	t.Helper()
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "127.0.0.1"})
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{tool: okTool("low")}),
		Runner: runner,
	})
	return eng.Run(context.Background(), def, st, Hooks{})
}

// nodeStateOf 取某个节点的痕迹（找不到就失败用例）。
func nodeStateOf(t *testing.T, res RunResult, id string) NodeState {
	t.Helper()
	for _, n := range res.Nodes {
		if n.NodeID == id {
			return n
		}
	}
	t.Fatalf("运行痕迹里没有节点 %s", id)
	return NodeState{}
}

func TestRuntimeSchemaMismatchFailsNode(t *testing.T) {
	def, runner := schemaRunDef(t, "内置 portscan")
	// 产出缺了登记的必填字段（hosts / ports / results / open_count）
	runner.outputs["n2"] = map[string]any{"count": 1}
	res := runOnce(t, def, runner, "内置 portscan")
	if res.Status != RunFailed {
		t.Fatalf("产出不符字段表应判运行失败（否则界面显示已完成而数据是缺的），得到 %q", res.Status)
	}
	ns := nodeStateOf(t, res, "n2")
	if ns.ErrorCode != CodeSchemaMismatch {
		t.Fatalf("应报 %s，实际 %q（%s）", CodeSchemaMismatch, ns.ErrorCode, ns.Error)
	}
}

func TestRuntimeConformingOutputPasses(t *testing.T) {
	def, runner := schemaRunDef(t, "内置 portscan")
	runner.outputs["n2"] = fullPortscanOutput(3)
	res := runOnce(t, def, runner, "内置 portscan")
	if res.Status != RunSucceeded {
		t.Fatalf("符合字段表的产出应通过：%s（%s）", res.Status, res.ErrText)
	}
}

func TestRuntimeSchemaSkippedForUnregisteredTool(t *testing.T) {
	// 未登记字段表的工具：运行期校验跳过（③A），产出原样往下传。
	def, runner := schemaRunDef(t, "测试用假工具")
	runner.outputs["n2"] = map[string]any{"custom": 1}
	res := runOnce(t, def, runner, "测试用假工具")
	if res.Status != RunSucceeded {
		t.Fatalf("未登记工具应跳过 Schema 校验：%s（%s）", res.Status, res.ErrText)
	}
}

func TestRuntimeExtraFieldFails(t *testing.T) {
	def, runner := schemaRunDef(t, "内置 portscan")
	// 多出来的字段 = 折装逻辑与登记表漂移了 —— 这正是要暴露的
	out := fullPortscanOutput(1)
	out["surprise"] = "不该出现"
	runner.outputs["n2"] = out
	res := runOnce(t, def, runner, "内置 portscan")
	if res.Status != RunFailed {
		t.Fatalf("多出未登记字段应判失败，得到 %q", res.Status)
	}
	if ns := nodeStateOf(t, res, "n2"); ns.ErrorCode != CodeSchemaMismatch {
		t.Fatalf("应报 %s，实际 %q", CodeSchemaMismatch, ns.ErrorCode)
	}
}

// 工具节点超时路径不跑 Schema 校验（失败信封只有 error 字段）——回归保护。
func TestRuntimeSchemaNotCheckedOnTimeout(t *testing.T) {
	def, runner := schemaRunDef(t, "测试用假工具")
	runner.delay = 50 * time.Millisecond
	runner.outputs["n2"] = map[string]any{}
	st := NewRunState("run-1", "proj-1", map[string]any{"target": "127.0.0.1"})
	eng := NewEngine(Deps{
		Tools:  fakeChecker(map[string]ToolVerdict{"测试用假工具": okTool("low")}),
		Runner: runner,
		Options: Options{Timeout: 10 * time.Millisecond,
			NodeTimeout: 10 * time.Millisecond},
	})
	res := eng.Run(context.Background(), def, st, Hooks{})
	if res.Status != RunFailed || !strings.Contains(res.ErrText, "超时") {
		t.Fatalf("应报超时失败，得到 %q / %s", res.Status, res.ErrText)
	}
}
