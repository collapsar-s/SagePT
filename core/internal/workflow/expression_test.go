package workflow

import (
	"strings"
	"testing"
)

// ============================================================================
// 表达式的静态检查（保存时）与运行期求值
//
// 判据集中在设计 §5.6.4 ① 点名的那个例子：`"0" > 0` 必须**报错**，
// 而不是被弱类型比较成 false（"静默误判"正是要挡的东西）。
// ============================================================================

func codesOf(issues []Issue) []string {
	out := []string{}
	for _, it := range issues {
		out = append(out, it.Code)
	}
	return out
}

func TestCheckConditionExprRejectsSyntaxProblems(t *testing.T) {
	cases := []struct{ name, expr, code string }{
		{"括号没闭合", "({{input.a}} > 0", CodeExprInvalid},
		{"单个 = 号", "{{input.a}} = 1", CodeExprInvalid},
		{"单个 & 号", "{{input.a}} > 0 & true", CodeExprInvalid},
		{"函数调用", "len({{input.a}}) > 0", CodeExprInvalid},
		{"裸变量名", "count > 0", CodeExprInvalid},
		{"两个值之间没有运算符", "{{input.a}} {{input.b}}", CodeExprInvalid},
		{"花括号没闭合", "{{input.a > 0", CodeExprInvalid},
		{"空表达式", "   ", CodeMissingParam},
		{"不认识的字符", "{{input.a}} > 0 #", CodeExprInvalid},
	}
	for _, c := range cases {
		got := codesOf(CheckConditionExpr(c.expr, nil))
		if len(got) != 1 || got[0] != c.code {
			t.Fatalf("%s（%q）：期望 %s，实际 %v", c.name, c.expr, c.code, got)
		}
	}
}

// 设计 §5.6.4 ① 的原话用例：字面量之间的类型不符，**保存时**就要挡住。
func TestCheckConditionExprCatchesLiteralTypeMismatch(t *testing.T) {
	cases := []string{
		`"0" > 0`,
		`1 > "0"`,
		`"a" == 1`,
		`true > false`,
		`{{input.a}} > 0 && "x"`, // 右侧不是判断
		`5`,                      // 整个表达式的结果不是判断
	}
	for _, expr := range cases {
		got := codesOf(CheckConditionExpr(expr, nil))
		if len(got) != 1 || got[0] != CodeTypeMismatch {
			t.Fatalf("%q：期望 %s，实际 %v", expr, CodeTypeMismatch, got)
		}
	}
}

func TestCheckConditionExprAcceptsValidForms(t *testing.T) {
	raw := `{"nodes":[{"id":"n2","type":"tool","config":{"tool":"x"}}],"edges":[]}`
	g := mustParse(t, raw).Index()
	ok := []string{
		`{{n2.output.count}} > 0`,
		`{{n2.output.count}} == 0 && {{input.strict}} == true`,
		`!({{n2.output.alive}} < 1)`,
		`{{vars.threshold}} >= 3 || {{previous.count}} != 0`,
		`true`,
		`{{n2.output.count}} > 0 && {{n2.output.name}} == "abc"`,
	}
	for _, expr := range ok {
		if issues := CheckConditionExpr(expr, g); len(issues) != 0 {
			t.Fatalf("%q 应当通过，实际 %v", expr, issues)
		}
	}
}

// 引用图里没有的节点：静态就能判，**保存时**要挡住。
func TestCheckConditionExprRejectsUnknownRef(t *testing.T) {
	raw := `{"nodes":[{"id":"n2","type":"tool","config":{"tool":"x"}}],"edges":[]}`
	g := mustParse(t, raw).Index()
	issues := CheckConditionExpr(`{{n9.output.count}} > 0`, g)
	if len(issues) != 1 || issues[0].Code != CodeRefUnknown {
		t.Fatalf("期望 %s，实际 %v", CodeRefUnknown, issues)
	}
	if !strings.Contains(issues[0].Message, "n9") {
		t.Fatalf("报错要点名是哪个引用：%q", issues[0].Message)
	}
}

// 运行期：字符串和数字比大小 → **节点失败**，不是静默取 false。
func TestEvalConditionStrictTypesAtRuntime(t *testing.T) {
	st := NewRunState("r", "p", map[string]any{"a": "0"})
	if _, err := EvalCondition(`{{input.a}} > 0`, nil, st, nil, nil); err == nil {
		t.Fatal(`运行期 "0" > 0 必须报类型错，不许静默判成假`)
	} else if err.Code != CodeTypeMismatch {
		t.Fatalf("错误码应为 %s，实际 %s", CodeTypeMismatch, err.Code)
	}
}

// 运行期：引用取不到值必须**如实报错**（不许当成 null 参与比较）。
func TestEvalConditionMissingRefReportsClearly(t *testing.T) {
	def := mustParse(t, `{"nodes":[{"id":"n2","type":"tool","config":{"tool":"x"}}],"edges":[]}`)
	g := def.Index()
	st := NewRunState("r", "p", nil) // n2 还没跑过
	_, err := EvalCondition(`{{n2.output.count}} > 0`, g, st, nil, nil)
	if err == nil {
		t.Fatal("引用一个还没跑完的节点应当报错")
	}
	if err.Code != CodeRefMissing {
		t.Fatalf("错误码应为 %s，实际 %s（%s）", CodeRefMissing, err.Code, err.Message)
	}
	if !strings.Contains(err.Message, "n2") {
		t.Fatalf("报错要说清是哪个节点：%q", err.Message)
	}
}

// 模板渲染：整串一个引用**保留原类型**（数字拿去比较的前提）。
func TestRenderTemplateKeepsTypeForSingleRef(t *testing.T) {
	st := NewRunState("r", "p", map[string]any{"target": "127.0.0.1", "ports": []any{80, 443}})
	v, err := RenderTemplate("{{input.ports}}", nil, st, nil, nil)
	if err != nil {
		t.Fatalf("渲染失败：%s", err.Message)
	}
	if _, ok := v.([]any); !ok {
		t.Fatalf("整串一个引用应当保留原类型（列表），实际 %#v", v)
	}

	mixed, err := RenderTemplate("扫描 {{input.target}} 的结果", nil, st, nil, nil)
	if err != nil {
		t.Fatalf("渲染失败：%s", err.Message)
	}
	if mixed != "扫描 127.0.0.1 的结果" {
		t.Fatalf("混合文本应当拼成字符串，实际 %#v", mixed)
	}
}

// 短路：左边已知为假时，右边取不到值也不该报错。
func TestEvalConditionShortCircuits(t *testing.T) {
	st := NewRunState("r", "p", map[string]any{"strict": false})
	got, err := EvalCondition(`{{input.strict}} && {{previous.count}} > 0`, nil, st, nil, nil)
	if err != nil {
		t.Fatalf("短路时不该因为右侧取不到值而报错：%s", err.Message)
	}
	if got {
		t.Fatal("false && … 应当是 false")
	}
}
