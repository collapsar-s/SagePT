package workflow

import (
	"context"
	"fmt"
	"strings"
)

// ============================================================================
// 循环节点 · A 形「遍历循环」（2026-10-11，所有者拍板的三个可开发节点之一）
//
// ## 语义（本实现定的，写在最前面）
//
// 循环节点自己就是一个"带循环体的工具节点"：对 `over` 表达式渲染出的**列表**
// 逐项执行配置的那个工具，每项一次调用（每项一条任务，任务中心可见、可回溯）。
// 循环体内可用 **`{{loop.item}}`（当前项）与 `{{loop.index}}`（从 0 起的序号，
// 与程序惯例一致）**；失败报错里的"第 N 项"则从 1 起数（人话口径）。
// 输出是**聚合信封**：items（逐项产出）/ count（跑了多少项）/ covered /
// total / truncated（§5.6.4② 的覆盖统计，下游与报告都能引用）。
//
// ## 两条硬规则来自设计 §5.6.4②（"必须显式，不能默默截断"）
//
//   - `max_iterations` **必填**：循环集合超过它时按 `truncate_policy` 处理；
//   - `truncate_policy` **必填**：`first`（取前 N 个）/ `sample`（均匀抽样，
//     首尾必含、确定性 —— 同一输入永远同一批，不掷骰子）。
//     超限时**绝不静默**：truncated=true + total/covered 把"覆盖了多少、
//     漏了多少"写进产出（报告章节与「分批续跑」入口是设计明文要求的另外两半，
//     属报告/运行模块，本批如实登记未做 —— 见交付说明）。
//
// ## 失败语义：fail-fast
//
// 第 i 项失败 → 节点当场失败，报错点名第几项与原因（不"跳过继续"——
// 循环体逐项产生的任务往往是同质的，一项失败说明后面大概率也会失败；
// 诚实停下比带着半截结果继续更可解释）。已跑完的项**不受影响**：
// 它们是任务中心里真实的任务。
//
// ## 为什么循环体是一个工具而不是"一串节点"（A 形的裁定）
//
// 循环体内跑一条链需要调度器支持"动态节点实例"（一次运行产生 N 份子图），
// 牵动逐节点痕迹 / 取消 / 失败传播的每一处。A 形（循环体 = 一个工具）让
// 调度器**结构零改动**：循环节点对外仍是一个普通节点，迭代发生在节点内部。
// "循环体内跑一串节点"若将来要，是另一个批次的事。
// ============================================================================

// LoopTruncateFirst / LoopTruncateSample 是截断策略的落库代号（唯一出处）。
const (
	LoopTruncateFirst  = "first"
	LoopTruncateSample = "sample"
)

// ValidLoopTruncatePolicy 判截断策略代号合不合法。
func ValidLoopTruncatePolicy(code string) bool {
	return code == LoopTruncateFirst || code == LoopTruncateSample
}

// execLoopNode 执行循环节点。
func execLoopNode(
	ctx context.Context, e *Engine, g *Graph, st *RunState, n Node, vars map[string]any,
	prev map[string]any,
) nodeOutcome {
	// ⓪ 分批续跑覆盖（§5.6.4②，2026-10-26）：这次运行带了该节点的清单
	//     覆盖（通常是上一轮截断的剩余项，复盘弹窗「分批续跑剩余项」按钮在用）
	//     → **跳过 over 渲染，直接用覆盖清单** —— 续跑不必再带上原来的运行
	//     入参（over 引用的上游字段才渲染得出来）。覆盖不是绕过截断的后门：
	//     剩余项仍超过 max_iterations 会再次按策略截断、照记 skipped —— 可
	//     链式续跑直到跑完。
	var list []any
	continued := false
	if e != nil && len(e.opts.LoopOverrides) > 0 {
		if over, ok := e.opts.LoopOverrides[n.ID]; ok {
			list = over
			continued = true
		}
	}

	// ① over：渲染出一个列表。渲染失败 / 不是列表都**如实失败** ——
	//    "拿一个数去循环"多半是上游引用写错了，静默当成空列表会把整段循环变成空转。
	//    （被 ⓪ 覆盖的节点跳过这一步。）
	if !continued {
		overRaw := strings.TrimSpace(n.ConfigString("over"))
		if overRaw == "" {
			return failedNode(CodeMissingParam, "循环节点「"+n.ID+"」没有填遍历清单（over）")
		}
		rendered, rerr := RenderTemplate(overRaw, g, st, vars, prev)
		if rerr != nil {
			return failedNode(rerr.Code, "循环节点「"+n.ID+"」的遍历清单渲染失败："+rerr.Message)
		}
		renderedList, isList := rendered.([]any)
		if !isList {
			return failedNode(CodeInvalid, "循环节点「"+n.ID+"」的遍历清单不是列表（得到 "+
				kindName(rendered)+"）—— 检查 over 引用的上游字段")
		}
		list = renderedList
	}

	// ② max_iterations + truncate_policy：都必填（§5.6.4②"必须显式"）。
	maxRaw, ok := n.Config["max_iterations"]
	if !ok {
		return failedNode(CodeMissingParam,
			"循环节点「"+n.ID+"」没有填最大次数（max_iterations）—— 截断必须显式声明")
	}
	maxNum, ok := toFloat(maxRaw)
	if !ok || maxNum < 1 || maxNum != float64(int(maxNum)) {
		return failedNode(CodeInvalid,
			"循环节点「"+n.ID+"」的最大次数必须是正整数，实际是 "+stringify(maxRaw))
	}
	maxIterations := int(maxNum)
	policy := strings.TrimSpace(n.ConfigString("truncate_policy"))
	if policy == "" {
		return failedNode(CodeMissingParam,
			"循环节点「"+n.ID+"」没有填截断策略（truncate_policy）—— 不能默默截断")
	}
	if !ValidLoopTruncatePolicy(policy) {
		return failedNode(CodeInvalid, "循环节点「"+n.ID+"」的截断策略「"+policy+
			"」不认识（只认 first / sample）")
	}

	// ③ 循环体工具必填。
	tool := strings.TrimSpace(n.ConfigString("tool"))
	if tool == "" {
		return failedNode(CodeMissingParam, "循环节点「"+n.ID+"」没有选工具（循环体）")
	}

	items, skipped := truncateItems(list, maxIterations, policy)

	// ④ 试运行：只验数据流 —— 渲染第一项的目标 / 端口（模板错误在这里暴露），
	//    产出给"按计划项数"的占位统计 + 一个占位信封。Runner 照常不被调用。
	if e != nil && e.opts.DryRun {
		out := loopEnvelope(items, skipped, policy, continued)
		if len(items) > 0 {
			itemVars := varsWithLoop(vars, 0, items[0])
			if _, terr := toolTarget(g, st, n, itemVars, prev, "循环节点"); terr != nil {
				return failedNode(terr.Code, terr.Message)
			}
			if _, perr := toolPorts(g, st, n, itemVars, prev); perr != nil {
				return failedNode(perr.Code, perr.Message)
			}
		}
		placeholder := dryRunToolNode(g, n, tool, "")
		out["items"] = []any{placeholder.output}
		out["_dry_run"] = true
		outSim := okNode(out)
		outSim.simulated = true
		return outSim
	}

	// ⑤ 逐项执行。⚠️ vars **拷贝**后再塞 loop 变量 —— 共享的 vars 是只读的，
	//    并发下谁都不许改它（与 execNode 的纪律同一条）。
	if e == nil || e.runner == nil {
		return failedNode(CodeRuntime,
			"循环节点「"+n.ID+"」无法执行：工作流的工具执行通道没有接入")
	}
	ran := make([]any, 0, len(items))
	for i, item := range items {
		if ctx.Err() != nil {
			return failedNode(CodeRuntime,
				fmt.Sprintf("循环节点「%s」在第 %d 项前被取消（已跑完 %d 项）", n.ID, i+1, len(ran)))
		}
		itemVars := varsWithLoop(vars, i, item)
		target, terr := toolTarget(g, st, n, itemVars, prev, "循环节点")
		if terr != nil {
			return failedNode(terr.Code, terr.Message)
		}
		ports, perr := toolPorts(g, st, n, itemVars, prev)
		if perr != nil {
			return failedNode(perr.Code, perr.Message)
		}
		out, err := e.runner.RunTool(ctx, ToolRequest{
			RunID: st.RunID, NodeID: n.ID, Tool: tool, Target: target, Ports: ports,
			IterationIndex: i,
		})
		if err != nil {
			werr := AsError(err)
			return failedNode(werr.Code, fmt.Sprintf("循环节点「%s」第 %d 项失败：%s",
				n.ID, i+1, werr.Message))
		}
		envelope := map[string]any{
			"loop_index": float64(i),
			"loop_item":  item,
			"tool":       tool,
			"target":     target,
			"status":     out.Status,
		}
		for k, v := range out.Output {
			envelope[k] = v
		}
		if out.TaskID != "" {
			envelope["task_id"] = out.TaskID
		}
		if out.Summary != "" {
			envelope["summary"] = out.Summary
		}
		switch out.Status {
		case "succeeded":
			ran = append(ran, envelope)
		case "cancelled":
			return failedNode(CodeRuntime,
				fmt.Sprintf("循环节点「%s」第 %d 项的任务被取消（已跑完 %d 项）", n.ID, i+1, len(ran)))
		default:
			reason := out.Error
			if reason == "" {
				reason = "工具执行失败"
			}
			return failedNode(CodeRuntime, fmt.Sprintf("循环节点「%s」第 %d 项失败：%s",
				n.ID, i+1, reason))
		}
	}

	out := loopEnvelope(ran, skipped, policy, continued)
	return okNode(out)
}

// loopSkipCap 是信封里 skipped（未覆盖项）最多记多少条。截断的清单可能是
// 几百上千个端口 —— 全记会把 node_states 的 JSON 撑大；超帽的部分只记
// skipped_truncated=true 与条数，界面据此把「分批续跑」按钮如实禁用
// （缺原料的续跑按钮比没有按钮更糟）。
const loopSkipCap = 200

// loopEnvelope 拼循环的聚合产出信封。字段与 NodeOutputFields 的登记**同文件
// 同源**（schema.go）—— 改一处必看另一处。
//
// ★ 2026-10-26 补齐 §5.6.4② 的另外两半：policy（报告覆盖说明要写"按什么
// 策略截的"）与 skipped（被截掉的剩余项原文，封顶 loopSkipCap —— 它是
// 「分批续跑」的原料）+ skipped_truncated（剩余项本身被帽截，续跑按钮
// 该禁用）+ continued（这次运行本身就是一次续跑，报告里要说得出来）。
func loopEnvelope(items, skipped []any, policy string, continued bool) map[string]any {
	capped := skipped
	cappedTrunc := false
	if len(skipped) > loopSkipCap {
		capped = skipped[:loopSkipCap]
		cappedTrunc = true
	}
	return map[string]any{
		"items":             items,
		"count":             float64(len(items)),
		"covered":           float64(len(items)),
		"total":             float64(len(items) + len(skipped)),
		"truncated":         len(skipped) > 0,
		"policy":            policy,
		"skipped":           capped,
		"skipped_truncated": cappedTrunc,
		"continued":         continued,
	}
}

// varsWithLoop 拷贝一份 vars 并塞进本项的 loop 变量（`{{loop.item}}` /
// `{{loop.index}}`）。⚠️ 只写拷贝，不动共享的 vars。
func varsWithLoop(vars map[string]any, index int, item any) map[string]any {
	copied := make(map[string]any, len(vars)+1)
	for k, v := range vars {
		copied[k] = v
	}
	copied["loop"] = map[string]any{"item": item, "index": float64(index)}
	return copied
}

// truncateItems 截断策略（§5.6.4②）：
//
//	first  → 取前 N 个（顺序敏感的清单用它：字典序、端口升序…）；
//	sample → **确定性均匀抽样**：首尾必含、间隔取整（`i*(L-1)/(N-1)` 整数
//	         除法，严格递增不重复）。同一输入永远同一批 —— 安全工作的
//	         覆盖说明要可复现，掷骰子的抽样没法写进报告。
//
// 返回 (本轮跑的 kept, 被截掉的 skipped)。len ≤ N 时 skipped 为空。
// skipped 按**原清单顺序**返回（first 是尾巴原样；sample 是没被抽中的那些）。
func truncateItems(list []any, max int, policy string) (kept, skipped []any) {
	if len(list) <= max {
		return list, nil
	}
	if policy == LoopTruncateSample {
		picked := make(map[int]bool, max)
		out := make([]any, 0, max)
		denom := max - 1
		for i := 0; i < max; i++ {
			idx := 0
			if denom > 0 {
				idx = i * (len(list) - 1) / denom
			}
			picked[idx] = true
			out = append(out, list[idx])
		}
		rest := make([]any, 0, len(list)-max)
		for i, v := range list {
			if !picked[i] {
				rest = append(rest, v)
			}
		}
		return out, rest
	}
	return append([]any(nil), list[:max]...), append([]any(nil), list[max:]...)
}
