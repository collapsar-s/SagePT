package workflow

import (
	"context"
	"strings"
)

// ============================================================================
// 技能节点（2026-10-11）
//
// ## 技能是什么、为什么它几乎是"半个工具节点"
//
// 技能（skills 表，技能中心管）= **绑定工具 + 参数约定 + 启停状态**：
// 它自己没有执行路径，执行只能是"用绑定的那个工具 + 传参数"
// （迁移 0023 的定案）。所以工作流里的技能节点在引擎眼里就是：
// **先解析出绑定的工具，然后走与工具节点完全相同的执行通道** ——
// 建任务、审计、出站授权、产出折装、Schema 校验全部自动继承，一行都不重写。
//
// ## 解析为什么是注入的（与 ToolChecker 同一条纪律）
//
// "这个技能能不能用、它绑的是哪个工具"的判据在 server 层（查库 + 经唯一
// 工具解析入口 `tools.Resolve` 判绑定工具）。本包是纯逻辑包，不认识存储层，
// 所以只定义 `SkillChecker` 这个函数型依赖 —— 调用方注入实现。
// ⚠️ 本包**不许**自己写"查技能表"的第二份逻辑：包里连 sql.Tx 都不该出现。
//
// ## 解析结果为什么要"记在图上"（AnnotateSkills）
//
// 三个消费方各取所需，但**解析只做一遍**：
//   - 校验（validate.go）：技能存在吗、启用了没、绑定的工具能用吗（保存时拦）；
//   - 产出字段表（schema.go）：技能节点的产出 = 绑定工具的字段表，
//     下游表达式静态检查与试运行占位都靠它；
//   - 风险汇总（validate.go）：技能节点贡献的风险 = 绑定工具的风险等级。
//
// 三处都自己解析一遍，就是三份会漂移的判据；都从 `g.SkillTools` 读，
// 解析只发生在 AnnotateSkills 一处。
// ============================================================================

// SkillVerdict 是"这个技能能不能用"的结论（由调用方注入判定，本包不查库）。
type SkillVerdict struct {
	// Usable 能不能用。false 时 Reason 必须是人话（原样带到界面上）。
	Usable bool
	// Reason 不可用的原因（没有登记 / 已停用 / 绑定的工具不可用）。
	Reason string
	// Name 技能的显示名（给报错文案用；查不到时留空，文案退回用代号）。
	Name string
	// Tool 绑定工具的标识（可用时必填 —— 执行与字段表都靠它）。
	Tool string
}

// SkillChecker 把技能标识解析成结论。**由调用方注入**（与 ToolChecker 同款）。
type SkillChecker func(ident string) SkillVerdict

// skillNodeLabel 是技能节点在人话报错里的自称（与"工具节点"对齐）。
const skillNodeLabel = "技能节点"

// execSkillNode 执行技能节点：解析技能 → 复用工具节点的执行通道。
//
// ⚠️ 解析失败的每一条都**如实报错**：没选技能 / 通道没接 / 技能不可用 /
// 没绑定工具 —— 静默跳过会让"图里有 5 个节点、跑了 4 个"没人知道。
func execSkillNode(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any,
) nodeOutcome {
	ident := strings.TrimSpace(n.ConfigString("skill"))
	if ident == "" {
		return failedNode(CodeMissingParam, skillNodeLabel+"「"+n.ID+"」没有选技能")
	}
	// 解析通道与执行通道一样是"结构上必须有"的依赖：没接就如实说，
	// 不猜着绕过（与工具节点"通道未接入"同一口径）。
	if e == nil || e.skills == nil {
		return failedNode(CodeRuntime,
			skillNodeLabel+"「"+n.ID+"」无法执行：技能解析通道没有接入")
	}
	v := e.skills(ident)
	if !v.Usable {
		reason := v.Reason
		if reason == "" {
			reason = "不可用"
		}
		return failedNode(CodeUnknownSkill,
			skillNodeLabel+"「"+n.ID+"」用的技能「"+skillDisplayName(ident, v)+"」"+reason)
	}
	if strings.TrimSpace(v.Tool) == "" {
		return failedNode(CodeUnknownSkill,
			"技能「"+skillDisplayName(ident, v)+"」没有绑定工具，不能执行")
	}
	// 从这里起与工具节点完全同路：目标 / 端口渲染、试运行占位、建任务、
	// 等终态、读产出、Schema 对照 —— 一行都不重写（重写就会漂移）。
	return execToolChannel(ctx, e, g, st, n, vars, prev, compiledToolCall{
		tool: v.Tool, skillID: ident,
	})
}

// skillDisplayName 报错文案里的技能叫法：优先显示名，没有再退回代号
// （代号是 sk-xxxx，人看不懂；显示名查不到时如实用代号，不编名字）。
func skillDisplayName(ident string, v SkillVerdict) string {
	if v.Name != "" {
		return v.Name
	}
	return ident
}

// AnnotateSkills 把图里每个技能节点解析成它绑定的工具，记进 g.SkillTools。
// **导出**：服务层也有需要标注的场合（读画布节点时算"可引用产出字段"）——
// 校验、调度、服务层三处调的是同一个方法，解析只此一份。
//
// 解析失败的节点**不记**：字段表查不到 → 静态检查跳过（与"工具没登记
// 字段表"同一兼容口径）；该拦的由校验的错误清单拦，这里不替它做主。
func (g *Graph) AnnotateSkills(skills SkillChecker) {
	if skills == nil {
		return
	}
	for _, n := range g.Def.Nodes {
		if n.Type != NodeSkill {
			continue
		}
		v := skills(strings.TrimSpace(n.ConfigString("skill")))
		if v.Usable {
			g.SkillTools[n.ID] = v.Tool
		}
	}
}
