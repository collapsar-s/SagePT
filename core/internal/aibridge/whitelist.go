package aibridge

import (
	"encoding/json"
	"fmt"
	"strconv"
)

// peerAllowedMethods 是 Python 侧允许调用的方法白名单（fail-closed）。
//
// 规则（设计 §8.2 铁律 3 + merge 方案 §3.2.4）：Python 层不得调用任何写入类方法，
// 白名单在**代码层**强制 —— 不在表里的方法一律拒绝（fail-closed），
// 拒绝发生在**分发之前**：业务实现根本拿不到"闸门外的调用"。
//
// ⚠️ 只列**核心侧已经实现**的方法 —— 实现在 server 包（`AIDispatcher`），
// 这张表与实现同步增减；只加表不加实现的话，AIDispatcher 的 default 分支会
// 返回"尚未接线"的显式错误，不会静默。
//
//   - `tool.invoke`（2026-09-26，P0-3）：智能体运行调工具的唯一入口 —— 核心
//     校验调用确实来自 running 的 agent_runs、项目与技能绑定都匹配后，把它
//     翻译成一次建任务（走 `createTaskCore` 公共段，工具登记校验 / 幂等 /
//     限速 / 审计三段式全在里面），**绝不自己执行工具**。AI 对话不直接持有
//     该能力，以 AI 会话编号发起会被拒。
//   - `capability.invoke`（2026-12-11，AI 能力注册表批）：AI 调平台能力的统一入口。
//     知识库、项目数据、报告、工作流草稿、智能体调用全部经这一条路由；能力编号、
//     会话项目、调用方与被调用智能体由核心统一解析，Python/模型不自行判权。
//     ⚠️ `tool.invoke` 仍只给正在运行的智能体使用，AI 对话不再直接持有技能工具。
//   - `execution.check`：执行授权校验（每轮模型/工具派发前确认授权仍有效）。
//
// P5 收口：旧的无作用域知识检索/切片/向量上报方法已整体退出正常构建，
// 模型侧只保留经执行授权的 `capability.invoke` / `tool.invoke`；知识检索由
// 核心按当前项目允许集合执行并最终校验来源，向量维护走独立平台内部通道。
// P3 keeps the bridge surface deliberately narrow: callbacks must carry an
// opaque core-issued execution authorization. Legacy unscoped knowledge and
// vector methods stay closed and are not model-reachable.
var peerAllowedMethods = map[string]bool{
	"execution.check":   true,
	"capability.invoke": true,
	"tool.invoke":       true,
}

// PeerMethodAllowed 询问某方法是否在白名单里（闸门检查用）。
func PeerMethodAllowed(method string) bool { return peerAllowedMethods[method] }

// RejectPeerMethod 生成"不在白名单"的标准拒绝（说人话，不静默）。
func RejectPeerMethod(method string) *RPCError {
	return &RPCError{
		Code: CodeMethodNotFound,
		Message: fmt.Sprintf(
			"核心侧不允许 Python 调用「%s」：方法不在白名单（fail-closed，写入类方法永远不放行）",
			method),
	}
}

// DispatchPeerRequest 是纯闸门兜底：只做白名单检查、不路由实现。
//
// 生产路径由 main 注入 `server.AIDispatcher`（过闸门 → 路由到实现）；
// 监督者没拿到注入时用它防呆 —— 白名单之外照拒，白名单之内的方法
// 答"尚未接线"，**绝不**在没有实现的情况下放行。
func DispatchPeerRequest(method string, _ json.RawMessage) (any, *RPCError) {
	if !PeerMethodAllowed(method) {
		return nil, RejectPeerMethod(method)
	}
	return nil, &RPCError{Code: CodeMethodNotFound,
		Message: "「" + method + "」在白名单里但尚未接线（这不该发生，请报告）"}
}

// ToolBudgetMessage 是"会话工具调用上限触顶"的人话（两侧共用一份措辞，
// Python 侧拿到错误原文直接透出）。
func ToolBudgetMessage(sessionID string, used, max int) string {
	return "这场对话已经调了 " + itoa(used) +
		" 次工具，达到了单会话上限 " + itoa(max) +
		" 次 —— 这是防止 AI 说个不停、乱调工具的刹车（设计 §5.4），本轮对话到此收尾"
}

func itoa(n int) string { return strconv.Itoa(n) }
