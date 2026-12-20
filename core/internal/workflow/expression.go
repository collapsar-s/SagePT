package workflow

import (
	"encoding/json"
	"fmt"
	"strconv"
	"strings"

	"github.com/sagept/sagept/core/internal/tools"
)

// ============================================================================
// 模板渲染与条件表达式求值（设计方案 V6.2 §5.6.4 ①）
//
// ## 设计要求的原话与本文的差距（**如实声明，不假装做到了**）
//
// 设计 §5.6.4 ①：条件表达式必须安全且有类型 ——「每个节点必须有 Output Schema，
// 表达式引擎按 Schema 做类型检查。类型不符必须在**保存时**报错，而不是运行期
// 静默误判（例如 `"0" > 0` 被弱类型比较成 false）」。
//
// 本批做到：
//
//	✅ 只支持比较 / 布尔运算 / 变量引用（**没有函数调用、没有字符串拼接**，
//	   这些都是词法层直接拒绝的 —— 不是"约定不要用"）；
//	✅ 变量只能来自白名单（`ResolveRef` 一处实现，见 state.go）；
//	✅ **保存时**报语法错、引用错，以及**类型错** —— 包括"引用上游字段的
//	   类型对不对"（Output Schema 批落地）：引用按产出字段表（`schema.go`）
//	   拿到类型（typedUnknown），`{{n.output.ports}} > 0`（列表比数字）
//	   在保存时就报出来，不用等运行。
//	✅ 运行期严格判类型：字符串和数字比大小**直接让节点失败**，绝不静默取 false。
//
// 仍然**没做到**的（如实声明）：
//
//	❌ 更深路径的类型（`{{n.results.0.host}}`）静态判不了 —— 放过，运行期判；
//	❌ 没登记字段表的工具（裁定 ③A）跳过静态检查 —— 实际类型运行期仍严格判。
//
// ## 为什么自己写求值器而不是引库
//
// 所有者 2026-09-22 明确约束：**不引入 Eino、不引入任何外部 AI 框架**。
// 而且这里的语法是刻意做小的（比较 + 布尔），一个递归下降求值器 200 行内可控，
// 比引一个通用表达式库（还要配白名单、禁函数、禁副作用）更符合"可复现、可审计"。
// ============================================================================

// unknownVal 是**静态检查模式**下"类型未知"的占位（引用上游字段时就是这个）。
// 它让同一份求值器既能静态查、又能运行期算 —— 静态时遇到它就"判不了，放过"，
// 而不是"判不了，报错"（后者会把所有正常引用都误报成类型错）。
type unknownVal struct{}

// typedUnknown 是静态模式下"类型已知、值未知"的占位 —— 引用的字段在
// 产出字段表里登记过类型（Output Schema）时就是它。它**参与**类型检查：
// `{{n.output.ports}} > 0`（列表比数字）在保存时就能报出来，不用等运行。
// typ 是 tools 的类型词（string/number/bool/list）；空串 = 类型未知，等同 unknownVal。
type typedUnknown struct{ typ string }

// exprEval 是一次求值的上下文。
type exprEval struct {
	// g 图（判引用根名用）；可为 nil（那就只认 input/vars/previous）
	g *Graph
	// st 运行上下文；**nil = 静态检查模式**（只判语法与字面量类型，不求值）
	st *RunState
	// vars 图级变量（definition.variables）
	vars map[string]any
	// prev 汇聚策略为**当前这个节点**覆写的 `previous` 取值（P1-⑤）；
	// nil = 按共享 RunState 的"最近落定节点"解析。它只属于这一次求值，
	// 不进共享状态 —— 并发下共享状态只能协调协程写。
	prev map[string]any
}

func (c exprEval) static() bool { return c.st == nil }

// ── 词法 ────────────────────────────────────────────────────────────────────

type tokKind int

const (
	tokEOF tokKind = iota
	tokRef         // {{...}}
	tokNumber
	tokString
	tokBool
	tokOp
	tokLParen
	tokRParen
)

type token struct {
	kind tokKind
	text string
	num  float64
	b    bool
}

// lex 把一段表达式切成 token。
//
// 为什么不先做"把 {{}} 替换成值、再当普通表达式解析"（更省事）：
// 那样**类型信息会在替换时丢掉**（数字变成文本就得再猜回来），
// 而"按类型判、不静默比较"正是设计明文要求的。
func lex(src string) ([]token, *Error) {
	var out []token
	runes := []rune(src)
	i := 0
	for i < len(runes) {
		ch := runes[i]
		switch {
		case ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r':
			i++
		case ch == '{':
			if i+1 >= len(runes) || runes[i+1] != '{' {
				return nil, Errorf(CodeExprInvalid, "表达式里的单个「{」不合法：变量引用要写成 {{变量}} 两个花括号")
			}
			end := -1
			for j := i + 2; j+1 < len(runes); j++ {
				if runes[j] == '}' && runes[j+1] == '}' {
					end = j
					break
				}
			}
			if end < 0 {
				return nil, Errorf(CodeExprInvalid, "表达式里的 {{ 没有闭合（少了 }}）")
			}
			path := strings.TrimSpace(string(runes[i+2 : end]))
			if path == "" {
				return nil, Errorf(CodeExprInvalid, "表达式里有一个空的 {{}}")
			}
			out = append(out, token{kind: tokRef, text: path})
			i = end + 2
		case ch == '(':
			out = append(out, token{kind: tokLParen, text: "("})
			i++
		case ch == ')':
			out = append(out, token{kind: tokRParen, text: ")"})
			i++
		case ch == '&' || ch == '|':
			if i+1 >= len(runes) || runes[i+1] != ch {
				return nil, Errorf(CodeExprInvalid,
					"表达式里的单个「%c」不合法：并且 / 或者要写成 && 和 ||", ch)
			}
			op := "&&"
			if ch == '|' {
				op = "||"
			}
			out = append(out, token{kind: tokOp, text: op})
			i += 2
		case ch == '=' || ch == '!' || ch == '>' || ch == '<':
			op := string(ch)
			i++
			if i < len(runes) && runes[i] == '=' {
				op += "="
				i++
			} else if ch == '=' {
				return nil, Errorf(CodeExprInvalid,
					"表达式里的单个「=」不合法：相等要写成 ==（这里没有赋值）")
			}
			out = append(out, token{kind: tokOp, text: op})
		case ch == '\'' || ch == '"':
			quote := ch
			i++
			start := i
			for i < len(runes) && runes[i] != quote {
				i++
			}
			if i >= len(runes) {
				return nil, Errorf(CodeExprInvalid, "表达式里的引号没有闭合")
			}
			out = append(out, token{kind: tokString, text: string(runes[start:i])})
			i++
		case ch >= '0' && ch <= '9', ch == '-':
			start := i
			if ch == '-' {
				i++
				if i >= len(runes) || runes[i] < '0' || runes[i] > '9' {
					return nil, Errorf(CodeExprInvalid,
						"表达式里的「-」只能写在数字前面（这里没有减法）")
				}
			}
			for i < len(runes) && ((runes[i] >= '0' && runes[i] <= '9') || runes[i] == '.') {
				i++
			}
			text := string(runes[start:i])
			num, err := strconv.ParseFloat(text, 64)
			if err != nil {
				return nil, Errorf(CodeExprInvalid, "表达式里的数字「%s」读不出来", text)
			}
			out = append(out, token{kind: tokNumber, text: text, num: num})
		case (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || ch == '_':
			start := i
			for i < len(runes) && (runes[i] == '_' ||
				(runes[i] >= 'a' && runes[i] <= 'z') ||
				(runes[i] >= 'A' && runes[i] <= 'Z') ||
				(runes[i] >= '0' && runes[i] <= '9')) {
				i++
			}
			word := string(runes[start:i])
			switch word {
			case "true":
				out = append(out, token{kind: tokBool, text: word, b: true})
			case "false":
				out = append(out, token{kind: tokBool, text: word, b: false})
			default:
				// ⚠️ 这一条**是特性不是缺陷**：设计明确"不支持函数调用"，
				// 所以这里直接把裸标识符拒掉，而不是当成变量名放过。
				return nil, Errorf(CodeExprInvalid,
					"表达式里的「%s」不合法：只支持比较、布尔运算与 {{变量}} 引用，不支持函数调用或裸变量名", word)
			}
		default:
			return nil, Errorf(CodeExprInvalid, "表达式里有不认识的字符「%c」", ch)
		}
	}
	return append(out, token{kind: tokEOF}), nil
}

// ── 语法树 ──────────────────────────────────────────────────────────────────

type exprNode interface {
	eval(*exprEval) (any, *Error)
}

type litNode struct{ v any }

func (n litNode) eval(*exprEval) (any, *Error) { return n.v, nil }

type refNode struct{ path string }

func (n refNode) eval(c *exprEval) (any, *Error) {
	if c.static() {
		// 静态模式：根名合法 + **按产出字段表（Output Schema）判引用与类型**。
		// 判不了的一律返回"未知"（运行期再判），判得了的返回 typedUnknown ——
		// 让比较运算在保存时就能拿到两边的类型。
		return staticResolveRef(n.path, c.g)
	}
	v, err := ResolveRef(n.path, c.g, c.st, c.vars, c.prev)
	if err != nil {
		return nil, err
	}
	return v, nil
}

// staticResolveRef 静态解析一个引用：能判出类型的返回 typedUnknown，
// 判不了的返回 unknownVal，确定错的（根不存在 / 字段不在产出表里）报错。
//
// ⚠️ 根名判定与 ResolveRef 的白名单**同源**（input / vars / previous / 节点 id）
// —— 两处各写一份就会出现"校验放过了、运行期取不到"。
func staticResolveRef(path string, g *Graph) (any, *Error) {
	parts := strings.Split(strings.TrimSpace(path), ".")
	root := strings.TrimSpace(parts[0])
	rest := parts[1:]
	if len(rest) > 0 && rest[0] == "output" {
		rest = rest[1:] // `output` 段可省：与 ResolveRef 同一条语法
	}

	switch root {
	case "input":
		if g != nil && g.Def != nil && g.Def.InputsDeclared() {
			for _, in := range *g.Def.Inputs {
				if len(rest) == 1 && rest[0] == in.Name {
					switch in.Type {
					case InputTypeString, InputTypeStringList:
						if in.Type == InputTypeString {
							return typedUnknown{typ: tools.OutString}, nil
						}
						return typedUnknown{typ: tools.OutList}, nil
					case InputTypeNumber:
						return typedUnknown{typ: tools.OutNumber}, nil
					case InputTypeBoolean:
						return typedUnknown{typ: tools.OutBool}, nil
					}
				}
			}
			return nil, &Error{Code: CodeRefUnknown,
				Message: fmt.Sprintf("引用 {{%s}} 使用了未声明的输入", path)}
		}
		// 兼容旧流程：target 字符串、ports 列表。
		if len(rest) == 1 {
			switch rest[0] {
			case "target":
				return typedUnknown{typ: tools.OutString}, nil
			case "ports":
				return typedUnknown{typ: tools.OutList}, nil
			}
		}
		return unknownVal{}, nil
	case "vars", "previous":
		// vars 由图的 variables 定（现阶段没有登记表）；previous 看运行时位置。
		return unknownVal{}, nil
	}

	if g == nil {
		return unknownVal{}, nil
	}
	if _, ok := g.Nodes[root]; !ok {
		return nil, &Error{Code: CodeRefUnknown,
			Message: fmt.Sprintf("引用 {{%s}} 里的「%s」不是能引用的来源（只能用 input / vars / previous，或图里已有的节点 id）",
				path, root)}
	}
	// 字段级检查：只对"一层字段"的引用判（`{{n2.output.count}}`）；
	// 更深的路径（`{{n2.results.0.host}}`）静态判不了，放过（运行期 walkRef 会判）。
	if len(rest) != 1 {
		return unknownVal{}, nil
	}
	fields, known := NodeOutputFields(g, root)
	if !known {
		// 工具没登记字段表（裁定 ③A）—— 放过，不拦保存。
		return unknownVal{}, nil
	}
	f, ok := fieldInSchema(fields, rest[0])
	if !ok {
		return nil, &Error{Code: CodeRefUnknown,
			Message: fmt.Sprintf("引用 {{%s}} 里的字段「%s」不在它的产出里（它产出：%s）",
				path, rest[0], describeFields(fields))}
	}
	if f.Type == "" {
		return unknownVal{}, nil // 类型未知的字段（transform 的 key）：判不了，放过
	}
	return typedUnknown{typ: f.Type}, nil
}

type unaryNode struct {
	op string
	x  exprNode
}

func (n unaryNode) eval(c *exprEval) (any, *Error) {
	v, err := n.x.eval(c)
	if err != nil {
		return nil, err
	}
	if _, unknown := v.(unknownVal); unknown {
		return unknownVal{}, nil
	}
	if t, typed := v.(typedUnknown); typed {
		// 静态模式：类型已知就判（非布尔 → 错），值未知就放过。
		if t.typ != "" && t.typ != "bool" {
			return nil, Errorf(CodeTypeMismatch, "「!」只能用在判断上，这里拿到的是%s", schemaTypeName(t.typ))
		}
		return unknownVal{}, nil
	}
	b, ok := v.(bool)
	if !ok {
		return nil, Errorf(CodeTypeMismatch, "「!」只能用在判断上，这里拿到的是%s", kindName(v))
	}
	return !b, nil
}

type binNode struct {
	op   string
	l, r exprNode
}

func (n binNode) eval(c *exprEval) (any, *Error) {
	lv, err := n.l.eval(c)
	if err != nil {
		return nil, err
	}
	// 短路：`a && b` 里 a 已知为 false 时不必再判 b（b 可能取不到值）
	if n.op == "&&" {
		if b, ok := lv.(bool); ok && !b {
			return false, nil
		}
	}
	if n.op == "||" {
		if b, ok := lv.(bool); ok && b {
			return true, nil
		}
	}
	rv, err := n.r.eval(c)
	if err != nil {
		return nil, err
	}
	// 静态模式走专门的比较：它能利用 typedUnknown 携带的类型信息
	// （Output Schema 登记的），在保存时判出"列表比数字"这类错。
	if c.static() {
		return n.evalStatic(lv, rv)
	}
	_, lu := lv.(unknownVal)
	_, ru := rv.(unknownVal)

	switch n.op {
	case "&&", "||":
		lb, lIsBool := lv.(bool)
		rb, rIsBool := rv.(bool)
		// 先判"确定错了的"：某一边是**已知的非布尔**（字符串字面量、数字…），
		// 另一边无论是什么，这个式子都错了 —— 不许因为"另一边类型未知"就放过。
		if !lIsBool {
			if _, unknown := lv.(unknownVal); !unknown {
				return nil, Errorf(CodeTypeMismatch,
					"「%s」两边都必须是判断（真/假），这里左边是 %s", n.op, kindName(lv))
			}
		}
		if !rIsBool {
			if _, unknown := rv.(unknownVal); !unknown {
				return nil, Errorf(CodeTypeMismatch,
					"「%s」两边都必须是判断（真/假），这里右边是 %s", n.op, kindName(rv))
			}
		}
		if !lIsBool || !rIsBool {
			return unknownVal{}, nil // 有一边类型未知 → 判不了，放过（运行期再判）
		}
		if n.op == "&&" {
			return lb && rb, nil
		}
		return lb || rb, nil
	case "==", "!=":
		if lu || ru {
			return unknownVal{}, nil
		}
		if kindOf(lv) != kindOf(rv) {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」两边类型不一样：%s 和 %s —— 不同类型之间比较一律报错，不静默判成假",
				n.op, kindName(lv), kindName(rv))
		}
		eq := fmt.Sprint(lv) == fmt.Sprint(rv)
		if n.op == "==" {
			return eq, nil
		}
		return !eq, nil
	default: // > >= < <=
		if lu || ru {
			return unknownVal{}, nil
		}
		ln, lok := toFloat(lv)
		rn, rok := toFloat(rv)
		if !lok || !rok {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」只能比数字大小，这里拿到的是 %s 和 %s（例如 \"0\" > 0 这种写法会挡住，不静默判成假）",
				n.op, kindName(lv), kindName(rv))
		}
		switch n.op {
		case ">":
			return ln > rn, nil
		case ">=":
			return ln >= rn, nil
		case "<":
			return ln < rn, nil
		default:
			return ln <= rn, nil
		}
	}
}

// ── 静态求值（保存时）───────────────────────────────────────────────────────
//
// 与运行期 eval 的差别只有一点：引用上游字段拿到的可能是 typedUnknown
// （类型已知、值未知）。所以判定规则是"类型可知时就判类型，值可知时才算值"，
// 两边都判不了才放过（返回 unknownVal → 调用方不拦）。

// staticSideType 概括一边的静态类型：返回类型词与"是否可知"。
func staticSideType(v any) (string, bool) {
	switch t := v.(type) {
	case unknownVal:
		return "", false
	case typedUnknown:
		return t.typ, t.typ != ""
	case bool:
		return "bool", true
	case string:
		return "string", true
	case int, int32, int64, float32, float64:
		return "number", true
	case nil:
		return "null", true
	default:
		return "list", true // map / slice：表达式里出现只可能来自引用
	}
}

func (n binNode) evalStatic(lv, rv any) (any, *Error) {
	lt, lKnown := staticSideType(lv)
	rt, rKnown := staticSideType(rv)

	switch n.op {
	case "&&", "||":
		// 已知且非布尔 → 确定错了；已知布尔参与短路/计算；有一边未知 → 放过。
		if lKnown && lt != "bool" {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」两边都必须是判断（真/假），这里左边是%s", n.op, schemaTypeName(lt))
		}
		if rKnown && rt != "bool" {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」两边都必须是判断（真/假），这里右边是%s", n.op, schemaTypeName(rt))
		}
		lb, lBool := lv.(bool)
		rb, rBool := rv.(bool)
		if lBool && rBool {
			if n.op == "&&" {
				return lb && rb, nil
			}
			return lb || rb, nil
		}
		return unknownVal{}, nil

	case "==", "!=":
		// 同类比较才合法（与运行期同一条规矩：不同类型一律报错，不静默判假）。
		if lKnown && rKnown && lt != rt {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」两边类型不一样：%s 和 %s —— 不同类型之间比较一律报错，不静默判成假",
				n.op, schemaTypeName(lt), schemaTypeName(rt))
		}
		// 只有**两边都是具体字面量**才算得出值 —— typedUnknown 只是类型已知，
		// 值还不知道，把它折成文本比较会算出假的相等/不等（这里差点写出这个 bug）。
		_, lRef := lv.(typedUnknown)
		_, rRef := rv.(typedUnknown)
		if lt != "" && lt == rt && !lRef && !rRef {
			eq := fmt.Sprint(lv) == fmt.Sprint(rv)
			if n.op == "==" {
				return eq, nil
			}
			return !eq, nil
		}
		return unknownVal{}, nil

	default: // > >= < <=
		if lKnown && rt == "" || rKnown && lt == "" {
			return unknownVal{}, nil // 有一边完全未知 → 判不了
		}
		if (lKnown && lt != "number") || (rKnown && rt != "number") {
			return nil, Errorf(CodeTypeMismatch,
				"「%s」只能比数字大小，这里拿到的是%s 和%s（例如 \"0\" > 0 这种写法会挡住，不静默判成假）",
				n.op, schemaTypeName(lt), schemaTypeName(rt))
		}
		ln, lok := toFloat(lv)
		rn, rok := toFloat(rv)
		if lok && rok { // 两边都是具体数字才算值；有 typedUnknown 就放过
			switch n.op {
			case ">":
				return ln > rn, nil
			case ">=":
				return ln >= rn, nil
			case "<":
				return ln < rn, nil
			default:
				return ln <= rn, nil
			}
		}
		return unknownVal{}, nil
	}
}

// ── 解析（递归下降）────────────────────────────────────────────────────────
//
//	or  := and ( "||" and )*
//	and := cmp ( "&&" cmp )*
//	cmp := unary ( ("=="|"!="|">"|">="|"<"|"<=") unary )?
//	unary := "!" unary | primary
//	primary := "(" or ")" | 数字 | 字符串 | true | false | {{引用}}

type exprParser struct {
	toks []token
	pos  int
}

func (p *exprParser) peek() token { return p.toks[p.pos] }

func (p *exprParser) next() token {
	t := p.toks[p.pos]
	if t.kind != tokEOF {
		p.pos++
	}
	return t
}

// ParseExpr 把一段条件表达式解析成语法树（**只判语法**）。
func ParseExpr(src string) (exprNode, *Error) {
	if strings.TrimSpace(src) == "" {
		return nil, Errorf(CodeExprInvalid, "表达式是空的")
	}
	toks, err := lex(src)
	if err != nil {
		return nil, err
	}
	p := &exprParser{toks: toks}
	node, perr := p.parseOr()
	if perr != nil {
		return nil, perr
	}
	if p.peek().kind != tokEOF {
		t := p.peek()
		return nil, Errorf(CodeExprInvalid, "表达式在「%s」之后就没有运算关系了（两个值之间缺运算符）", t.text)
	}
	return node, nil
}

func (p *exprParser) parseOr() (exprNode, *Error) {
	left, err := p.parseAnd()
	if err != nil {
		return nil, err
	}
	for p.peek().kind == tokOp && p.peek().text == "||" {
		p.next()
		right, rerr := p.parseAnd()
		if rerr != nil {
			return nil, rerr
		}
		left = binNode{op: "||", l: left, r: right}
	}
	return left, nil
}

func (p *exprParser) parseAnd() (exprNode, *Error) {
	left, err := p.parseCmp()
	if err != nil {
		return nil, err
	}
	for p.peek().kind == tokOp && p.peek().text == "&&" {
		p.next()
		right, rerr := p.parseCmp()
		if rerr != nil {
			return nil, rerr
		}
		left = binNode{op: "&&", l: left, r: right}
	}
	return left, nil
}

func (p *exprParser) parseCmp() (exprNode, *Error) {
	left, err := p.parseUnary()
	if err != nil {
		return nil, err
	}
	t := p.peek()
	if t.kind != tokOp {
		return left, nil
	}
	switch t.text {
	case "==", "!=", ">", ">=", "<", "<=":
		p.next()
		right, rerr := p.parseUnary()
		if rerr != nil {
			return nil, rerr
		}
		return binNode{op: t.text, l: left, r: right}, nil
	case "&&", "||":
		// ⚠️ 这两个**留给上层**处理（parseAnd / parseOr）：在这里把它们当成
		// "比较运算"会直接把合法表达式判成语法错（本包第一版就是这么错的，
		// 被 `TestEvalConditionShortCircuits` 当场抓住）。
		return left, nil
	}
	return nil, Errorf(CodeExprInvalid, "「%s」在这里不合法（条件里只能用 == != > >= < <=）", t.text)
}

func (p *exprParser) parseUnary() (exprNode, *Error) {
	if t := p.peek(); t.kind == tokOp && t.text == "!" {
		p.next()
		x, err := p.parseUnary()
		if err != nil {
			return nil, err
		}
		return unaryNode{op: "!", x: x}, nil
	}
	return p.parsePrimary()
}

func (p *exprParser) parsePrimary() (exprNode, *Error) {
	t := p.next()
	switch t.kind {
	case tokNumber:
		return litNode{v: t.num}, nil
	case tokString:
		return litNode{v: t.text}, nil
	case tokBool:
		return litNode{v: t.b}, nil
	case tokRef:
		return refNode{path: t.text}, nil
	case tokLParen:
		inner, err := p.parseOr()
		if err != nil {
			return nil, err
		}
		closing := p.next()
		if closing.kind != tokRParen {
			return nil, Errorf(CodeExprInvalid, "括号没有闭合（少了一个「)」）")
		}
		return inner, nil
	case tokEOF:
		return nil, Errorf(CodeExprInvalid, "表达式不完整（结尾少了一个值）")
	default:
		return nil, Errorf(CodeExprInvalid, "表达式里的「%s」出现在这里不合法", t.text)
	}
}

// ── 对外入口 ────────────────────────────────────────────────────────────────

// CheckConditionExpr 静态检查一段条件表达式（**保存时**用）。
//
// 只报"确定错了"的三类：
//   - 语法错（含用了函数调用 / 裸变量名 / 单个 = 这类不支持的写法）；
//   - 引用根名不合法（图里没有这个节点、也不是 input/vars/previous）；
//   - **字面量之间**的类型错，以及"整个表达式的结果不是判断"（如 `1 + 1` 那种
//     本就不支持的会被词法挡下，而 `5` 这种直接当条件的就是这里报）。
//
// 引用上游字段的类型对不对，静态判不了 —— 那需要 Output Schema（见文件头）。
func CheckConditionExpr(src string, g *Graph) []Issue {
	trimmed := strings.TrimSpace(src)
	if trimmed == "" {
		return []Issue{{Code: CodeMissingParam, Level: LevelError, Message: "条件节点没有填判断表达式"}}
	}
	node, err := ParseExpr(src)
	if err != nil {
		return []Issue{{Code: err.Code, Level: LevelError, Message: err.Message}}
	}
	res, eerr := node.eval(&exprEval{g: g})
	if eerr != nil {
		return []Issue{{Code: eerr.Code, Level: LevelError, Message: eerr.Message}}
	}
	if _, unknown := res.(unknownVal); unknown {
		return nil // 判不了，不拦
	}
	if typed, ok := res.(typedUnknown); ok && typed.typ == tools.OutBool {
		return nil
	}
	if _, ok := res.(bool); !ok {
		return []Issue{{Code: CodeTypeMismatch, Level: LevelError,
			Message: fmt.Sprintf("条件表达式的结果是%s，不是判断（真/假）—— 条件节点要一个能成立/不成立的式子",
				kindName(res))}}
	}
	return nil
}

// EvalCondition 运行期求值一个条件表达式（必须得到布尔）。
// prev：汇聚策略为当前节点覆写的 `previous`（nil = 共享 LastOutput，见 exprEval）。
func EvalCondition(src string, g *Graph, st *RunState, vars map[string]any,
	prev map[string]any) (bool, *Error) {
	node, err := ParseExpr(src)
	if err != nil {
		return false, err
	}
	res, eerr := node.eval(&exprEval{g: g, st: st, vars: vars, prev: prev})
	if eerr != nil {
		return false, eerr
	}
	b, ok := res.(bool)
	if !ok {
		return false, Errorf(CodeTypeMismatch,
			"条件表达式的结果是%s，不是判断（真/假）", kindName(res))
	}
	return b, nil
}

// RenderTemplate 渲染一个可能含 `{{引用}}` 的配置值。
//
// 两条规则：
//
//  1. **整串就是一个引用**（`"{{n2.output.count}}"`）→ 返回**原类型**的值。
//     这是数字能被拿去比较的前提（返回字符串的话，`count > 0` 永远类型不符）。
//     运行入参 `"{{input.ports}}"` 这类列表也靠它，否则下游只能拿到文本。
//  2. **混了别的文字**（`"扫描 {{input.target}} 的结果"`）→ 返回拼接后的字符串
//     （非字符串值用 JSON 表示，不猜格式）。
//
// 没有任何引用时原样返回（**不报错**），这样调用方不必先判断"这个字段是不是模板"。
func RenderTemplate(text string, g *Graph, st *RunState, vars map[string]any,
	prev map[string]any) (any, *Error) {
	trimmed := strings.TrimSpace(text)
	if !strings.Contains(trimmed, "{{") {
		return text, nil
	}
	// 整串一个引用 → 保持原类型
	if strings.HasPrefix(trimmed, "{{") && strings.HasSuffix(trimmed, "}}") {
		inner := trimmed[2 : len(trimmed)-2]
		if !strings.Contains(inner, "{{") && !strings.Contains(inner, "}}") {
			return ResolveRef(inner, g, st, vars, prev)
		}
	}
	out, err := replaceRefs(trimmed, func(path string) (string, *Error) {
		v, rerr := ResolveRef(path, g, st, vars, prev)
		if rerr != nil {
			return "", rerr
		}
		return stringify(v), nil
	})
	if err != nil {
		return nil, err
	}
	return out, nil
}

// RenderValue 递归渲染一个配置值里的所有字符串（map / list 都会走下去）。
//
// 用在哪：工具节点的参数（`{"target":"{{input.target}}"}` 这种）——
// 这样"参数能引用上游输出"这件事对**所有**配置项都成立，
// 不必为每个字段单独写一遍模板逻辑（那就成了 N 处实现）。
func RenderValue(v any, g *Graph, st *RunState, vars map[string]any,
	prev map[string]any) (any, *Error) {
	switch t := v.(type) {
	case string:
		return RenderTemplate(t, g, st, vars, prev)
	case map[string]any:
		out := make(map[string]any, len(t))
		for k, item := range t {
			rv, err := RenderValue(item, g, st, vars, prev)
			if err != nil {
				return nil, err
			}
			out[k] = rv
		}
		return out, nil
	case []any:
		out := make([]any, len(t))
		for i, item := range t {
			rv, err := RenderValue(item, g, st, vars, prev)
			if err != nil {
				return nil, err
			}
			out[i] = rv
		}
		return out, nil
	default:
		return v, nil
	}
}

// replaceRefs 把文本里每一处 `{{...}}` 交给 repl 换成字符串。
func replaceRefs(text string, repl func(path string) (string, *Error)) (string, *Error) {
	var b strings.Builder
	runes := []rune(text)
	i := 0
	for i < len(runes) {
		if runes[i] == '{' && i+1 < len(runes) && runes[i+1] == '{' {
			end := -1
			for j := i + 2; j+1 < len(runes); j++ {
				if runes[j] == '}' && runes[j+1] == '}' {
					end = j
					break
				}
			}
			if end < 0 {
				return "", Errorf(CodeExprInvalid, "配置里的 {{ 没有闭合（少了 }}）：%s", text)
			}
			path := strings.TrimSpace(string(runes[i+2 : end]))
			rep, err := repl(path)
			if err != nil {
				return "", err
			}
			b.WriteString(rep)
			i = end + 2
			continue
		}
		b.WriteRune(runes[i])
		i++
	}
	return b.String(), nil
}

// ── 类型小工具 ──────────────────────────────────────────────────────────────

// kindOf 把一个值折成"类型类别"，用于**同类比较**的判定。
func kindOf(v any) string {
	switch v.(type) {
	case nil:
		return "null"
	case bool:
		return "bool"
	case string:
		return "string"
	case int, int32, int64, float32, float64:
		return "number"
	case unknownVal:
		return "unknown"
	default:
		return "other"
	}
}

// kindName 是给人看的类型名（报错文案里出现的就是它）。
func kindName(v any) string {
	switch kindOf(v) {
	case "bool":
		return "判断（真/假）"
	case "string":
		return "字符串"
	case "number":
		return "数字"
	case "null":
		return "空"
	case "unknown":
		return "未知类型"
	default:
		return fmt.Sprintf("不支持的值（%T）", v)
	}
}

// toFloat 把值折成数字（只认数字类型，**不认"看起来像数字的字符串"** ——
// 那正是设计要挡的弱类型行为）。
func toFloat(v any) (float64, bool) {
	switch n := v.(type) {
	case float64:
		return n, true
	case float32:
		return float64(n), true
	case int:
		return float64(n), true
	case int32:
		return float64(n), true
	case int64:
		return float64(n), true
	default:
		return 0, false
	}
}

// stringify 把值转成放进文本里的样子（非字符串用 JSON，不猜格式）。
func stringify(v any) string {
	switch t := v.(type) {
	case nil:
		return ""
	case string:
		return t
	case bool:
		return strconv.FormatBool(t)
	case float64:
		return strconv.FormatFloat(t, 'f', -1, 64)
	case int:
		return strconv.Itoa(t)
	case int64:
		return strconv.FormatInt(t, 10)
	}
	b, err := json.Marshal(v)
	if err != nil {
		return fmt.Sprint(v)
	}
	return string(b)
}
