package workflow

import (
	"strings"
	"testing"
)

// fakeChecker 是最小的工具判据替身 —— 本包不认识工具注册表（唯一入口在
// `internal/tools`），所以测试也**不该**把真注册表拉进来。
func fakeChecker(m map[string]ToolVerdict) ToolChecker {
	return func(ident string) ToolVerdict {
		if v, ok := m[ident]; ok {
			return v
		}
		return ToolVerdict{Usable: false, Reason: "未登记（或已禁用 / 类型不支持）"}
	}
}

func okTool(risk string) ToolVerdict { return ToolVerdict{Usable: true, RiskLevel: risk} }

func mustParse(t *testing.T, raw string) *Definition {
	t.Helper()
	def, issues := ParseDefinition(raw)
	if len(issues) != 0 {
		t.Fatalf("定义应当能解析，却报了 %v", issues)
	}
	return def
}

func hasCode(rep Report, code string) bool {
	for _, it := range rep.Issues {
		if it.Code == code && it.Level == LevelError {
			return true
		}
	}
	return false
}

const goodChain = `{"nodes":[
  {"id":"n1","type":"start","title":"开始"},
  {"id":"n2","type":"tool","title":"端口扫描","config":{"tool":"内置 portscan"}},
  {"id":"n3","type":"end","title":"结束"}],
 "edges":[["n1","n2"],["n2","n3"]]}`

func TestValidateAcceptGoodChain(t *testing.T) {
	rep := Validate(mustParse(t, goodChain), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": okTool("low"),
	}), nil)
	if !rep.OK() {
		t.Fatalf("合法链路不该报错：%v", rep.Issues)
	}
	if rep.NodeCount != 3 || rep.EdgeCount != 2 {
		t.Fatalf("节点/边计数不对：%d / %d", rep.NodeCount, rep.EdgeCount)
	}
	if rep.RiskLevel != "low" {
		t.Fatalf("风险等级应为 low，得到 %q", rep.RiskLevel)
	}
	if len(rep.DestructiveTools) != 0 {
		t.Fatalf("低危工具不该进 destructive 清单：%v", rep.DestructiveTools)
	}
}

// 反向对照：把工具名改成一个没登记的名字，必须**变红且报的是工具那条**。
func TestValidateRejectsUnregisteredTool(t *testing.T) {
	raw := strings.Replace(goodChain, "内置 portscan", "内置 nosuchtool", 1)
	rep := Validate(mustParse(t, raw), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": okTool("low"),
	}), nil)
	if rep.OK() {
		t.Fatal("引用了没登记的工具，不该通过")
	}
	if !hasCode(rep, CodeUnknownTool) {
		t.Fatalf("应报 %s，实际 %v", CodeUnknownTool, rep.Issues)
	}
	first := rep.FirstError()
	if !strings.Contains(first.Message, "内置 nosuchtool") {
		t.Fatalf("错误文案要点名是哪个工具，实际：%s", first.Message)
	}
}

// 已登记但被禁用：同样是拦住，但原因要能分开说（"去启用它" 与 "先去登记它"）。
func TestValidateRejectsDisabledTool(t *testing.T) {
	rep := Validate(mustParse(t, goodChain), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": {Usable: false, Reason: "已禁用：先在「工具与集成 → 外部工具」里启用它"},
	}), nil)
	if !hasCode(rep, CodeUnknownTool) {
		t.Fatalf("应报 %s，实际 %v", CodeUnknownTool, rep.Issues)
	}
	if !strings.Contains(rep.FirstError().Message, "已禁用") {
		t.Fatalf("禁用原因应原样带出来，实际：%s", rep.FirstError().Message)
	}
}

func TestValidateDetectsCycle(t *testing.T) {
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"transform"},
	  {"id":"n3","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n2"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if rep.OK() || !hasCode(rep, CodeCycle) {
		t.Fatalf("有环必须拦住并报 %s，实际 %v", CodeCycle, rep.Issues)
	}
	// 环路径要说清楚是哪几个节点（只说"有环"等于让人自己去找）
	if !strings.Contains(rep.Issues[0].Message, "n2") || !strings.Contains(rep.Issues[0].Message, "n3") {
		t.Fatalf("环的文案要点出路径，实际：%s", rep.Issues[0].Message)
	}
}

func TestValidateDetectsSelfLoop(t *testing.T) {
	raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"tool","config":{"tool":"x"}}],
	 "edges":[["n1","n2"],["n2","n2"]]}`
	rep := Validate(mustParse(t, raw), fakeChecker(map[string]ToolVerdict{"x": okTool("low")}), nil)
	if rep.OK() || !hasCode(rep, CodeCycle) {
		t.Fatalf("自环必须拦住，实际 %v", rep.Issues)
	}
}

// 本批只支持 8 类：设计里有、但没实现的类型必须**在保存时**就被拒绝
// （不是"存下来等以后支持"，也不是"跑起来才报错"）。
// skill / http / loop 2026-10-11 起已落地（技能批 / HTTP 批 / 循环批），
// 从这份拒绝清单里摘掉了。
func TestValidateRejectsNotImplementedNodeType(t *testing.T) {
	for _, typ := range []string{NodeNotify, NodeAgent} {
		raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"` + typ + `"}],
		 "edges":[["n1","n2"]]}`
		rep := Validate(mustParse(t, raw), nil, nil)
		if !hasCode(rep, CodeNotImplemented) {
			t.Fatalf("类型 %s 应被拒绝（%s），实际 %v", typ, CodeNotImplemented, rep.Issues)
		}
	}
}

func TestValidateRejectsUnknownNodeType(t *testing.T) {
	raw := `{"nodes":[{"id":"n1","type":"foobar"}]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !hasCode(rep, CodeInvalid) {
		t.Fatalf("未定义的类型应报 %s，实际 %v", CodeInvalid, rep.Issues)
	}
}

func TestValidateConditionNeedsExpression(t *testing.T) {
	raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"condition"}],
	 "edges":[["n1","n2"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !hasCode(rep, CodeMissingParam) {
		t.Fatalf("条件节点没写表达式应报 %s，实际 %v", CodeMissingParam, rep.Issues)
	}
	// 填上表达式后就该通过（证明前一条拦的是"缺表达式"，不是别的原因）
	// ⚠️ 引用要**真的可判**：{{n1.output.count}}（n1 是开始节点，产出只有
	//    started）现在保存时就会报 WORKFLOW_REF_UNKNOWN —— 那是 Schema 在工作。
	//    这里用 {{input.target}}（运行入参，类型已知：字符串）验证"填了就通过"。
	raw2 := `{"nodes":[{"id":"n1","type":"start"},
	  {"id":"n2","type":"condition","config":{"expression":"{{input.target}} != ''"}}],
	 "edges":[["n1","n2"]]}`
	if rep2 := Validate(mustParse(t, raw2), nil, nil); !rep2.OK() {
		t.Fatalf("填了表达式不该报错，实际 %v", rep2.Issues)
	}
}

func TestValidateRejectsDuplicateIDAndDanglingEdge(t *testing.T) {
	dup := `{"nodes":[{"id":"n1","type":"start"},{"id":"n1","type":"end"}]}`
	if rep := Validate(mustParse(t, dup), nil, nil); !hasCode(rep, CodeInvalid) {
		t.Fatalf("重复 id 应报 %s，实际 %v", CodeInvalid, rep.Issues)
	}
	dangling := `{"nodes":[{"id":"n1","type":"start"}],"edges":[["n1","ghost"]]}`
	if rep := Validate(mustParse(t, dangling), nil, nil); !hasCode(rep, CodeInvalid) {
		t.Fatalf("悬空边应报 %s，实际 %v", CodeInvalid, rep.Issues)
	}
}

func TestValidateAtMostOneStartAndEnd(t *testing.T) {
	raw := `{"nodes":[{"id":"n1","type":"start"},{"id":"n2","type":"start"}]}`
	if rep := Validate(mustParse(t, raw), nil, nil); !hasCode(rep, CodeInvalid) {
		t.Fatalf("两个开始节点应报 %s，实际 %v", CodeInvalid, rep.Issues)
	}
	raw2 := `{"nodes":[{"id":"n1","type":"end"},{"id":"n2","type":"end"}]}`
	if rep := Validate(mustParse(t, raw2), nil, nil); !hasCode(rep, CodeInvalid) {
		t.Fatalf("两个结束节点应报 %s，实际 %v", CodeInvalid, rep.Issues)
	}
}

func TestValidateRiskSummary(t *testing.T) {
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"safe"}},
	  {"id":"n3","type":"tool","config":{"tool":"boom"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
	rep := Validate(mustParse(t, raw), fakeChecker(map[string]ToolVerdict{
		"safe": okTool("low"),
		"boom": okTool("destructive"),
	}), nil)
	if !rep.OK() {
		t.Fatalf("不该报错：%v", rep.Issues)
	}
	if rep.RiskLevel != "destructive" {
		t.Fatalf("风险等级应取最高档 destructive，得到 %q", rep.RiskLevel)
	}
	if len(rep.DestructiveTools) != 1 || rep.DestructiveTools[0] != "boom" {
		t.Fatalf("高危工具清单不对：%v", rep.DestructiveTools)
	}
}

// 孤立节点只提醒、不拦保存：画布上先加节点后连线是常态。
func TestValidateUnconnectedNodeIsWarningOnly(t *testing.T) {
	// ⚠️ n3 的 config 必须填全：数据转换节点**确实**需要"要取的值"
	// （第二批加的那条必填校验），不填就会多出一条**真实的**错误 ——
	// 那样这条用例就不再是"只测孤立提醒"了，会变成两种问题混在一起。
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"end"},
	  {"id":"n3","type":"transform","config":{"expression":"{{input.target}}","key":"t"}}],
	 "edges":[["n1","n2"]]}`
	rep := Validate(mustParse(t, raw), nil, nil)
	if !rep.OK() {
		t.Fatalf("孤立节点不该拦住保存：%v", rep.Issues)
	}
	found := false
	for _, it := range rep.Issues {
		if it.Level == LevelWarning && it.NodeID == "n3" {
			found = true
		}
	}
	if !found {
		t.Fatalf("应当提醒 n3 没有连线，实际 %v", rep.Issues)
	}
}

func TestValidateEmptyCanvas(t *testing.T) {
	for _, raw := range []string{"", "{}", `{"nodes":[],"edges":[]}`} {
		rep := Validate(mustParse(t, raw), nil, nil)
		if !rep.OK() {
			t.Fatalf("空画布应允许保存（%q），实际 %v", raw, rep.Issues)
		}
		if rep.NodeCount != 0 {
			t.Fatalf("空画布节点数应为 0，得到 %d", rep.NodeCount)
		}
	}
}

func TestParseDefinitionBadJSON(t *testing.T) {
	def, issues := ParseDefinition("{ 这不是 JSON")
	if def != nil || len(issues) != 1 || issues[0].Code != CodeInvalid {
		t.Fatalf("坏 JSON 应报 %s，实际 %v / %v", CodeInvalid, def, issues)
	}
}

// 节点类型白名单与设计 §5.6.2 的 10 类必须逐条对齐 ——
// 少一个（界面能选、核心不认）或多一个（核心认、界面没有）都是契约漂移。
func TestNodeTypeTables(t *testing.T) {
	if len(KnownNodeTypes) != 10 {
		t.Fatalf("设计里是 10 类节点，这里是 %d 类", len(KnownNodeTypes))
	}
	want := []string{NodeStart, NodeEnd, NodeTool, NodeCondition, NodeTransform, NodeSkill, NodeHTTP, NodeLoop}
	if len(ImplementedNodeTypes) != len(want) {
		t.Fatalf("本批应实现 %d 类，这里是 %d 类", len(want), len(ImplementedNodeTypes))
	}
	for i, w := range want {
		if ImplementedNodeTypes[i] != w {
			t.Fatalf("第 %d 个已实现类型应为 %s，得到 %s", i, w, ImplementedNodeTypes[i])
		}
	}
	for _, typ := range ImplementedNodeTypes {
		if !IsKnownNodeType(typ) {
			t.Fatalf("已实现的类型 %s 不在已知类型表里", typ)
		}
	}
}

// ============================================================================
// 真分支的校验规则（P0-③ 批①，2026-10-08）
// ============================================================================

// 分支图长这样就能存：条件节点两条出边，分别标「是」「否」。
// 英文变体（true/false）在 NormalizeBranchLabel 一处收编 —— 手写的定义
// 文件不该因为大小写/中英文被拒第二遍。
func TestValidateAcceptsBranchEdges(t *testing.T) {
	raw := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n3","type":"condition","config":{"expression":"{{n2.output.count}} > 0"}},
	  {"id":"n4","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n5","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n6","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4","是"],["n3","n5","否"],["n4","n6"],["n5","n6"]]}`
	rep := Validate(mustParse(t, raw), fakeChecker(map[string]ToolVerdict{
		"内置 portscan": okTool("low"),
	}), nil)
	if !rep.OK() {
		t.Fatalf("带「是/否」标注的分支图不该报错：%v", rep.Issues)
	}
	if rep.EdgeCount != 6 {
		t.Fatalf("边计数应含带标注的边（6），实际 %d", rep.EdgeCount)
	}

	// 英文变体照常收
	rawEn := strings.Replace(raw, `"是"`, `"true"`, 1)
	rawEn = strings.Replace(rawEn, `"否"`, `"false"`, 1)
	if rep := Validate(mustParse(t, rawEn), nil, nil); !rep.OK() {
		t.Fatalf("true/false 变体应折算成「是/否」后放行：%v", rep.Issues)
	}

	// 一条出边的旧"门"（无标注）与反向门（只标「否」）都合法
	gate := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"condition","config":{"expression":"1 > 0"}},
	  {"id":"n3","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`
	if rep := Validate(mustParse(t, gate), nil, nil); !rep.OK() {
		t.Fatalf("旧门语义（无标注出边）不该报错：%v", rep.Issues)
	}
	reverseGate := `{"nodes":[
	  {"id":"n1","type":"start"},
	  {"id":"n2","type":"condition","config":{"expression":"1 > 0"}},
	  {"id":"n3","type":"tool","config":{"tool":"内置 portscan"}},
	  {"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3","否"],["n3","n4"]]}`
	if rep := Validate(mustParse(t, reverseGate), nil, nil); !rep.OK() {
		t.Fatalf("只标「否」的单出边（反向门）不该报错：%v", rep.Issues)
	}
}

func TestValidateRejectsBadBranchEdges(t *testing.T) {
	check := func(raw, why string) Report {
		t.Helper()
		rep := Validate(mustParse(t, raw), nil, nil)
		if rep.OK() {
			t.Fatalf("%s：应当被拒（报错里要有条件节点或连线那一条）：%v", why, rep.Issues)
		}
		return rep
	}
	// 标注认不得
	check(`{"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"condition","config":{"expression":"1 > 0"}},
	  {"id":"n3","type":"tool"},{"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3","也许"],["n3","n4"]]}`, "认不得的标注")
	// 标注跑到了非条件节点的出边上
	check(`{"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"tool"},
	  {"id":"n3","type":"tool"},{"id":"n4","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3","是"],["n3","n4"]]}`, "非条件节点带标注")
	// 两条出边都不标 —— "这次走哪条"说不清
	check(`{"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"condition","config":{"expression":"1 > 0"}},
	  {"id":"n3","type":"tool"},{"id":"n4","type":"tool"},{"id":"n5","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3"],["n2","n4"],["n3","n5"],["n4","n5"]]}`, "两条出边都无标注")
	// 三条出边 —— 条件只有成立/不成立两个结局
	check(`{"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"condition","config":{"expression":"1 > 0"}},
	  {"id":"n3","type":"tool"},{"id":"n4","type":"tool"},{"id":"n5","type":"tool"},{"id":"n6","type":"end"}],
	 "edges":[["n1","n2"],["n2","n3","是"],["n2","n4","否"],["n2","n5","是"],["n3","n6"],["n4","n6"],["n5","n6"]]}`,
		"三条出边")
	// 四元组不是边
	check(`{"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"tool"},{"id":"n3","type":"end"}],
	 "edges":[["n1","n2","是","多余"],["n2","n3"]]}`, "四元组")
}
