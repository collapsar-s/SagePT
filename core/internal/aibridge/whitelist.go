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
//   - `tool.invoke`（2026-09-26，P0-3）：AI 调工具的唯一入口 —— 核心把它翻译成
//     一次建任务（走 `createTaskCore` 公共段，工具登记校验 / 幂等 / 限速 /
//     审计三段式全在里面），**绝不自己执行工具**。
//   - `knowledge.search`（2026-10-02，知识库二批前置）：AI 查本机知识库的**只读**
//     入口 —— 直接转发给 `storage.SearchKnowledge`（与界面「知识检索」页签同一个
//     实现，不新造第二条取数路径）。它是只读方法，因此不进审计三段式。
//   - `knowledge.chunks`（2026-10-03，向量批批次③）：AI 取一份文档的切片原文
//     （**只读**）—— 建索引的取数路。切片器在核心（`storage.ChunkContent`），
//     AI 层不切，两个进程只共享一种切片口径。
//   - `knowledge.vector_report`（2026-10-03，向量批批次③）：建索引状态机的
//     **状态上报**。⚠️ 唯一的一条"写"类放行，必须说清它写的是什么：它写的是
//     **向量状态表**（`vector_status` / `vector_collections`），不是知识库**内容**
//     —— 向量写入进不了 SQLite 事务，设计既定降级就是「状态表 + 对账」
//     （V6.2 §6.3.2），这条方法就是状态表那半边的写入口（实现在
//     `server/ai_vector.go`）。AI 对知识库**内容**（文档 / 切片正文）仍然只读，
//     内容的写入口永远不进这张表。
var peerAllowedMethods = map[string]bool{
	"tool.invoke":             true,
	"knowledge.search":        true,
	"knowledge.chunks":        true,
	"knowledge.vector_report": true,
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
