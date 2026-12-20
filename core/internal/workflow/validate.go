package workflow

import (
	"fmt"
	"sort"
	"strings"

	"github.com/sagept/sagept/core/internal/tools"
)

// 校验结论的错误码。**界面按码做分类提示**（也按码写断言），
// 所以这些字符串是契约的一部分，改动要当成破坏性变更对待。
const (
	// CodeInvalid 定义本身不合法（JSON 坏、节点 id 重复、边指向不存在的节点…）。
	CodeInvalid = "WORKFLOW_INVALID"
	// CodeCycle 图里有环（设计 §5.6.5 ① 的 ErrWorkflowCycle）。
	CodeCycle = "WORKFLOW_CYCLE"
	// CodeUnknownTool 节点引用的工具没登记 / 已禁用 / 类型不在白名单。
	CodeUnknownTool = "WORKFLOW_UNKNOWN_TOOL"
	// CodeUnknownSkill 技能节点引用的技能不可用：没登记 / 已停用 /
	// 绑定的工具不可用（技能批，2026-10-11）。
	CodeUnknownSkill = "WORKFLOW_UNKNOWN_SKILL"
	// CodeNotImplemented 节点类型是设计里**定义过**、但引擎不会执行的。
	// ⚠️ 2026-10-12 起只剩 `agent` / `notify` 两类（skill / loop / http 已陆续落地；
	// 这两类按所有者裁定**不做**，界面节点库也不再列出）。判据仍是 `ImplementedNodeTypes`，
	// 别在这里另写一份清单。
	CodeNotImplemented = "WORKFLOW_NOT_IMPLEMENTED"
	// CodeMissingParam 节点缺必填配置（工具节点没写工具、条件节点没写表达式）。
	CodeMissingParam = "WORKFLOW_MISSING_PARAM"
)

// 结论级别。**warning 不拦保存**：画布中途多一个没连线的节点是常态，
// 拦下来只会逼使用者去凑一张"看起来完整"的图 —— 那是把校验变成形式主义。
const (
	LevelError   = "error"
	LevelWarning = "warning"
)

// Issue 是一条校验结论。
//
// ⚠️ 文案里**只出现代号，不出现中文显示名** —— 中文名在界面的规格常量里
// （`specs/workflows.py` 的 `NODE_TYPES`），在这里再写一份就是"同一件事两处实现"，
// 迟早漂移。所以本包给的是"哪个节点、什么代号、为什么不行"。
type Issue struct {
	Code    string `json:"code"`
	Level   string `json:"level"`
	NodeID  string `json:"node_id,omitempty"`
	Message string `json:"message"`
}

// ToolVerdict 是"这个工具能不能用"的结论 —— **由调用方注入，不由本包判定**。
//
// 全平台只有一个工具解析入口（`internal/tools.Resolve`），所以本包把判定
// 抽象成这个函数型依赖：调用方拿 `tools.Resolve` 的结果填进来即可。
// ⚠️ 本包**不许**自己写"先查内置注册表、再查外部登记"的第二份逻辑。
type ToolVerdict struct {
	// Usable 能不能用。false 时 Reason 必须是人话（原样带到界面上）。
	Usable bool
	// Reason 不可用的原因（已登记但被禁用 / 根本没登记 / 类型不在白名单）。
	Reason string
	// RiskLevel 该工具的风险等级（low / high / destructive），供风险汇总。
	RiskLevel string
}

// ToolChecker 把工具名解析成结论。**唯一入口的薄适配器**，由调用方提供。
type ToolChecker func(ident string) ToolVerdict

// Report 是一次校验的完整结论。
type Report struct {
	NodeCount int     `json:"node_count"`
	EdgeCount int     `json:"edge_count"`
	Issues    []Issue `json:"issues"`
	// RiskLevel 是这张图里**最高**的风险等级（设计 §5.6.5 ④）。
	RiskLevel string `json:"risk_level"`
	// DestructiveTools 用到的高危工具清单（设计 §5.6.5 ⑥「导入时展示并要求确认」）。
	// 本批**还没有导入**，这份清单先如实算出来备着 —— 不算"提前设计"，
	// 因为风险汇总本来就在六项校验之内。
	DestructiveTools []string `json:"destructive_tools"`
}

// OK 报告是否通过（**只要有一条 error 就是不通过**）。
func (r Report) OK() bool {
	for _, it := range r.Issues {
		if it.Level == LevelError {
			return false
		}
	}
	return true
}

// FirstError 取第一条错误（给"一句话说清为什么存不下"用），没有则返回零值。
func (r Report) FirstError() Issue {
	for _, it := range r.Issues {
		if it.Level == LevelError {
			return it
		}
	}
	return Issue{}
}

const riskRankNone = ""

// Validate 跑完设计 §5.6.5 要求的六项校验。
//
// 逐条对照（**做到的与没做到的都写明**）：
//
//	① 拓扑排序 + 环检测              → ✅ 三色 DFS
//	② 节点的 Tool / Skill 必须存在于注册表 → ✅ Tool 经注入的 ToolChecker
//	                                  （唯一入口）；Skill 经注入的 SkillChecker
//	                                  （查库 + 唯一入口，判据在调用方）
//	③ 条件表达式的语法与类型校验      → ✅ 语法 + 引用 + 类型（按产出字段表，
//	                                  Output Schema 批落地）；未登记字段表的工具
//	                                  跳过静态检查（裁定 ③A），运行期仍严格判。
//	④ 节点的风险等级汇总              → ✅ 取最高级 + 高危工具清单
//	                                  （技能节点按**绑定的工具**计，与派生表同口径）
//	⑤ 参数是否符合 Input Schema      → ✅ 各节点类型的必填项
//	⑥ 导入时展示 destructive 清单     → ⚠️ 清单算出来了，但**本批没有导入入口**，
//	                                  所以还没有"弹确认"那一步
//
// ⚠️ **运行阶段必须再校验一次**（设计 §5.6.5 明文）——不依赖保存时的结果，
// 因为工具可用性与注册表内容都可能已经变了。这条在第二批做调度时落地。
func Validate(def *Definition, checker ToolChecker, skills SkillChecker) Report {
	rep := Report{Issues: []Issue{}, DestructiveTools: []string{}}
	if def == nil {
		return rep
	}
	rep.Issues = append(rep.Issues, ValidateInputDefinitions(def)...)
	g := def.Index()
	// 技能解析一次、记在图上：错误清单（②）、风险汇总（④）、产出字段表
	// 三处都从 g.SkillTools 读（见 skill.go 的"解析只做一遍"）。
	g.AnnotateSkills(skills)
	rep.NodeCount = len(def.Nodes)
	rep.EdgeCount = len(def.Edges)

	// ── ① 节点自身的合法性（id / 类型）───────────────────────────────────
	seen := map[string]bool{}
	for _, n := range def.Nodes {
		id := strings.TrimSpace(n.ID)
		if id == "" {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: "有一个节点没有 id（节点必须有唯一编号，否则连线指不明白）"})
			continue
		}
		if seen[id] {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
				Message: fmt.Sprintf("节点 id 重复：%s", id)})
			continue
		}
		seen[id] = true

		switch {
		case !IsKnownNodeType(n.Type):
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
				Message: fmt.Sprintf("节点「%s」的类型「%s」不是设计里定义的节点类型（合法类型：%s）",
					id, n.Type, strings.Join(KnownNodeTypes, " / "))})
		case !IsImplementedNodeType(n.Type):
			rep.Issues = append(rep.Issues, Issue{Code: CodeNotImplemented, Level: LevelError, NodeID: id,
				Message: fmt.Sprintf("节点「%s」的类型「%s」尚未实现（本批只支持：%s）",
					id, n.Type, strings.Join(ImplementedNodeTypes, " / "))})
		}
	}

	// ── ② 边的合法性 + ④⑤ 逐节点必填项 + 风险汇总 ──────────────────────
	for i, e := range def.Edges {
		// 真分支（P0-③ 批①）起，边可以是带分支标注的三元组：
		// ["c1","a","是"] / ["c1","b","否"]。旧图（纯二元组）原样合法。
		if len(e) != 2 && len(e) != 3 {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: fmt.Sprintf("第 %d 条连线不是「从 → 到」两个节点（收到 %d 个值；带分支标注是三个：从 → 到 → 是/否）", i+1, len(e))})
			continue
		}
		from, to := e[0], e[1]
		if !g.nodesKnown(from) || !g.nodesKnown(to) {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: fmt.Sprintf("连线指向不存在的节点：%s → %s", from, to)})
			continue
		}
		if from == to {
			rep.Issues = append(rep.Issues, Issue{Code: CodeCycle, Level: LevelError, NodeID: from,
				Message: fmt.Sprintf("节点「%s」连到了自己（自环）", from)})
		}
		if len(e) == 3 {
			label, ok := NormalizeBranchLabel(e[2])
			if !ok {
				rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: from,
					Message: fmt.Sprintf("第 %d 条连线的标注「%s」认不得（分支标注只认：是 / 否）", i+1, e[2])})
				continue
			}
			// 分支标注只在条件节点的出边上有意义：别的节点没有"成立/不成立"
			// 可言，带着标签只会让人以为它也分岔。
			if g.Nodes[from].Type != NodeCondition {
				rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: from,
					Message: fmt.Sprintf("节点「%s」不是条件判断节点，它的出边不能标注「%s」（只有条件节点分岔）",
						from, label)})
			}
		}
	}

	for _, id := range g.SortedNodeIDs() {
		n := g.Nodes[id]
		switch n.Type {
		case NodeTool:
			rep.checkToolNode(n, checker)
		case NodeSkill:
			rep.checkSkillNode(n, skills)
		case NodeHTTP:
			rep.checkHTTPNode(n)
		case NodeLoop:
			rep.checkLoopNode(n, checker)
		case NodeCondition:
			// ③ 条件表达式的语法与类型（本包 expression.go 的 CheckConditionExpr）。
			// 它能判的是"确定错了"的那几类：语法错、引用不存在（根或字段）、
			// 类型错（字面量之间，以及**按产出字段表**判的引用类型 ——
			// `{{n2.output.ports}} > 0` 列表比数字，保存时就报）。
			// 工具没登记字段表时跳过静态检查（裁定 ③A，见 schema.go）。
			for _, it := range CheckConditionExpr(n.Expression(), g) {
				it.NodeID = id
				rep.Issues = append(rep.Issues, it)
			}
			// 真分支的出边规则。分岔取法与调度同源（ConditionBranches）：
			//	· 出边 ≤ 2（条件只有成立/不成立两个结局，三条出边没有语义）；
			//	· 恰好两条时必须**分别标注**「是」「否」—— 两条都不带标签的话，
			//	  "这次走哪条"就说不清了（旧"门"只有一条出边，不受此限）；
			//	· 一条时带不带都行：无标签 = 旧门语义（成立才走），
			//	  标「否」= 反向门（不成立才走）。
			yesTo, noTo := g.ConditionBranches(id)
			if len(g.Out[id]) > 2 {
				rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
					Message: fmt.Sprintf("条件节点「%s」有 %d 条出边（最多两条：一条「是」一条「否」）",
						id, len(g.Out[id]))})
			} else if len(g.Out[id]) == 2 && (len(yesTo) != 1 || len(noTo) != 1) {
				rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
					Message: fmt.Sprintf("条件节点「%s」有两条出边，必须分别标注「是」「否」（现在：%s）",
						id, branchMix(g, id))})
			}
		case NodeTransform:
			// 数据转换节点的表达式是**取值/模板**（不是判断），所以只要求"写了"，
			// 语法与引用在运行期渲染时判（模板允许混文字，静态判不出全部情况）。
			if strings.TrimSpace(n.Expression()) == "" {
				rep.Issues = append(rep.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: id,
					Message: fmt.Sprintf("数据转换节点「%s」没有填要取的值", id)})
			}
		}
		// 汇聚策略（P1-⑤）是**所有类型**的节点都能配的（多入边的工具 / 条件 /
		// 转换节点都可能是汇聚点），所以放在类型 switch 外面统一查值合法性。
		if jerr := ValidateJoinStrategy(n); jerr != nil {
			rep.Issues = append(rep.Issues, Issue{Code: jerr.Code, Level: LevelError,
				NodeID: id, Message: jerr.Message})
		}
	}
	rep.RiskLevel, rep.DestructiveTools = riskSummary(g, checker)

	// ── 起点 / 终点：不拦，但要提醒 ──────────────────────────────────────
	starts, ends := 0, 0
	for _, n := range def.Nodes {
		switch n.Type {
		case NodeStart:
			starts++
		case NodeEnd:
			ends++
		}
	}
	if starts > 1 {
		rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError,
			Message: fmt.Sprintf("有 %d 个开始节点（只能有一个：多个起点就说不清流程从哪开始）", starts)})
	}
	if ends > 1 {
		rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelError,
			Message: fmt.Sprintf("有 %d 个结束节点（只能有一个）", ends)})
	}
	if len(def.Nodes) == 0 {
		rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelWarning,
			Message: "这是一张空画布（还没有节点）—— 可以保存，但它跑不起来"})
	} else {
		if starts == 0 {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelWarning,
				Message: "没有开始节点（执行时会从没有上游的节点开始）"})
		}
		if ends == 0 {
			rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelWarning,
				Message: "没有结束节点（流程走完后没有明确的出口）"})
		}
		// 孤立节点：从起点到不了 —— 多半是画的时候忘了连线，"保存"时提醒一句。
		// ⚠️ 多个开始节点时**不报**：那是另一条错误（"只能有一个开始节点"）在管，
		// 再报一串"走不到"只会把真正要改的那一条淹掉。
		if starts <= 1 {
			for _, id := range g.Unreachable() {
				rep.Issues = append(rep.Issues, Issue{Code: CodeInvalid, Level: LevelWarning, NodeID: id,
					Message: fmt.Sprintf("节点「%s」没有任何连线，执行时不会跑到它", id)})
			}
		}
	}

	// ── ③ 环检测（放在最后：环是最严重的，让它出现在清单头部）──────────
	if cycle := findCycle(g); len(cycle) > 0 {
		rep.Issues = append([]Issue{{Code: CodeCycle, Level: LevelError,
			Message: fmt.Sprintf("流程里有环：%s —— 工作流必须是一条能走到底的流程",
				strings.Join(cycle, " → "))}}, rep.Issues...)
	}

	// 稳定排序：同一张图每次报出的顺序一致（否则界面上的第一条错误会跳来跳去）
	sort.SliceStable(rep.Issues, func(i, j int) bool {
		if rep.Issues[i].Level != rep.Issues[j].Level {
			return rep.Issues[i].Level == LevelError
		}
		return rep.Issues[i].NodeID < rep.Issues[j].NodeID
	})
	return rep
}

// branchMix 把条件节点出边的标注现状列成人话（"→n4（无标注）、→n5（否）"），
// 给"两条出边必须分别标注「是」「否」"的报错用 —— 只列现状，不替人猜改哪条。
func branchMix(g *Graph, id string) string {
	parts := make([]string, 0, len(g.Out[id]))
	for _, to := range g.Out[id] {
		label := g.Labels[EdgeKey{id, to}]
		if label == "" {
			label = "无标注"
		}
		parts = append(parts, "→"+to+"（"+label+"）")
	}
	return strings.Join(parts, "、")
}

// nodesKnown 判断 id 是否是本图里出现过的节点（含无 id 的坏节点不算）。
func (g *Graph) nodesKnown(id string) bool {
	if id == "" {
		return false
	}
	_, ok := g.Nodes[id]
	return ok
}

// checkToolNode 校验工具节点的必填项与工具可用性。
func (r *Report) checkToolNode(n Node, checker ToolChecker) {
	name := strings.TrimSpace(n.ConfigString("tool"))
	if name == "" {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("工具节点「%s」没有选工具", n.ID)})
		return
	}
	if checker == nil {
		return
	}
	v := checker(name)
	if !v.Usable {
		reason := v.Reason
		if reason == "" {
			reason = "不可用"
		}
		r.Issues = append(r.Issues, Issue{Code: CodeUnknownTool, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("工具节点「%s」用的工具「%s」%s", n.ID, name, reason)})
	}
}

// checkLoopNode 校验循环节点的必填项（循环批，2026-10-11）。
// §5.6.4②"必须显式"：max_iterations 与 truncate_policy 都必填，不许有默认值 ——
// 给默认值等于"默默截断"换了个写法。循环体工具的可用性与工具节点同一判据
// （checker，唯一入口）。
func (r *Report) checkLoopNode(n Node, checker ToolChecker) {
	id := n.ID
	if strings.TrimSpace(n.ConfigString("over")) == "" {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」没有填遍历清单（over）", id)})
	}
	if _, ok := n.Config["max_iterations"]; !ok {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」没有填最大次数（max_iterations）—— 截断必须显式声明", id)})
	} else if num, ok := toFloat(n.Config["max_iterations"]); !ok || num < 1 || num != float64(int(num)) {
		r.Issues = append(r.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」的最大次数必须是正整数，实际是 %v", id, n.Config["max_iterations"])})
	}
	policy := strings.TrimSpace(n.ConfigString("truncate_policy"))
	switch {
	case policy == "":
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」没有填截断策略（truncate_policy）—— 不能默默截断", id)})
	case !ValidLoopTruncatePolicy(policy):
		r.Issues = append(r.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」的截断策略「%s」不认识（只认 first / sample）", id, policy)})
	}
	if tool := strings.TrimSpace(n.ConfigString("tool")); tool == "" {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: id,
			Message: fmt.Sprintf("循环节点「%s」没有选工具（循环体）", id)})
	} else if checker != nil {
		if v := checker(tool); !v.Usable {
			reason := v.Reason
			if reason == "" {
				reason = "不可用"
			}
			r.Issues = append(r.Issues, Issue{Code: CodeUnknownTool, Level: LevelError, NodeID: id,
				Message: fmt.Sprintf("循环节点「%s」的循环体工具「%s」%s", id, tool, reason)})
		}
	}
}

// checkHTTPNode 校验 HTTP 节点的必填项与方法白名单（HTTP 批，2026-10-11）。
// URL 是否"真能请求"（解析 / 协议 / 主机）运行期才判得出 —— 模板渲染的东西
// 保存时还不知道，那里只拦"确定错了"的：没填、方法不在白名单。
func (r *Report) checkHTTPNode(n Node) {
	if strings.TrimSpace(n.ConfigString("url")) == "" {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("HTTP 节点「%s」没有填请求地址（url）", n.ID)})
	}
	method := strings.ToUpper(strings.TrimSpace(n.ConfigString("method")))
	if method != "" && !httpMethods[method] {
		r.Issues = append(r.Issues, Issue{Code: CodeInvalid, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("HTTP 节点「%s」的请求方法「%s」不在允许清单里（GET / POST / PUT / DELETE / PATCH / HEAD）",
				n.ID, method)})
	}
}

// checkSkillNode 校验技能节点的必填项与技能可用性（技能批，2026-10-11）。
func (r *Report) checkSkillNode(n Node, skills SkillChecker) {
	ident := strings.TrimSpace(n.ConfigString("skill"))
	if ident == "" {
		r.Issues = append(r.Issues, Issue{Code: CodeMissingParam, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("技能节点「%s」没有选技能", n.ID)})
		return
	}
	if skills == nil {
		return
	}
	v := skills(ident)
	if !v.Usable {
		reason := v.Reason
		if reason == "" {
			reason = "不可用"
		}
		r.Issues = append(r.Issues, Issue{Code: CodeUnknownSkill, Level: LevelError, NodeID: n.ID,
			Message: fmt.Sprintf("技能节点「%s」用的技能「%s」%s", n.ID, skillDisplayName(ident, v), reason)})
	}
}

// riskSummary 汇总整张图的风险：取最高一档 + 列出高危工具。
// 判据取自工具的登记信息（`tools.Spec.RiskLevel`），**不在本包里另立一套等级**。
// 技能节点按**绑定的工具**计（§7.3.8 派生表：技能的风险级别就是绑定工具的）——
// 绑定关系从 g.SkillTools 读（校验入口已解析过，这里不再解析一遍）。
func riskSummary(g *Graph, checker ToolChecker) (string, []string) {
	if checker == nil {
		return "", []string{}
	}
	highest := riskRankNone
	destructive := map[string]bool{}
	for _, n := range g.Def.Nodes {
		var name string
		switch n.Type {
		case NodeTool:
			name = strings.TrimSpace(n.ConfigString("tool"))
		case NodeSkill:
			name = g.SkillTools[n.ID]
		case NodeHTTP:
			// HTTP 节点的风险 = 它编译成的那把内置工具（高危，如实计入）。
			name = tools.BuiltinHTTPRequest
		case NodeLoop:
			// 循环节点的风险 = 循环体工具的风险（它会真的跑那个工具 N 次）。
			name = strings.TrimSpace(n.ConfigString("tool"))
		default:
			continue
		}
		if name == "" {
			continue
		}
		v := checker(name)
		if !v.Usable {
			continue
		}
		if riskRank(v.RiskLevel) > riskRank(highest) {
			highest = v.RiskLevel
		}
		if v.RiskLevel == "destructive" {
			destructive[name] = true
		}
	}
	out := make([]string, 0, len(destructive))
	for t := range destructive {
		out = append(out, t)
	}
	sort.Strings(out)
	return highest, out
}

func riskRank(level string) int {
	switch level {
	case "destructive":
		return 3
	case "high":
		return 2
	case "low":
		return 1
	}
	return 0
}

// findCycle 用三色 DFS 找一条环（返回环上的节点序列；无环返回 nil）。
//
// 为什么返回**具体路径**而不是一个布尔：使用者要能一眼看出"哪几个节点绕回去了"。
// 只说"有环"等于让他自己去找。
func findCycle(g *Graph) []string {
	const (
		white = 0 // 没访问过
		gray  = 1 // 在当前递归栈上
		black = 2 // 已确定无环
	)
	color := map[string]int{}
	var stack []string
	var found []string
	var dfs func(id string) bool
	dfs = func(id string) bool {
		color[id] = gray
		stack = append(stack, id)
		for _, next := range g.Out[id] {
			if !g.nodesKnown(next) {
				continue
			}
			switch color[next] {
			case gray:
				// 找到环：从栈里 next 第一次出现的位置截到栈顶
				for i, s := range stack {
					if s == next {
						found = append(append([]string(nil), stack[i:]...), next)
						return true
					}
				}
				found = []string{next, next}
				return true
			case white:
				if dfs(next) {
					return true
				}
			}
		}
		stack = stack[:len(stack)-1]
		color[id] = black
		return false
	}
	for _, id := range g.Order {
		if color[id] == white && dfs(id) {
			return found
		}
	}
	return nil
}

// 说明：原先这里有一个 `unreachable(g, starts)` 函数（判"从起点走不到的节点"）。
// 它已经**搬进 definition.go 的 `(*Graph).Unreachable()`** —— 因为调度器也要知道
// "哪些节点不会被跑到"（它必须把这些节点直接置 skipped，否则主循环会等一辈子）。
// 两处各写一份的话，就会出现"校验说没问题、跑起来少跑了几个节点"或不收尾。
