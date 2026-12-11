package aibridge

import (
	"encoding/json"
	"fmt"
)

// RPCError 是 JSON-RPC 2.0 的 error object。
//
// 码值用**标准 JSON-RPC 错误码**（-32700 ~ -32603），除下面一个例外不自造私码 ——
// 专线两端是两个语言运行时，私码等于要求两边永远同步一张表；
// 标准码表达"协议层发生了什么"足够了，业务语义在 message 里用人话写。
type RPCError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

func (e *RPCError) Error() string { return fmt.Sprintf("[%d] %s", e.Code, e.Message) }

// 标准 JSON-RPC 错误码（只列出会用到的）。
const (
	CodeParseError     = -32700
	CodeInvalidRequest = -32600
	CodeMethodNotFound = -32601
	CodeInvalidParams  = -32602
	CodeInternalError  = -32603

	// CodeToolBudget 是本协议在服务器定义区间（-32000 ~ -32099）里唯一自造的码：
	// **会话工具调用上限触顶**。必须区别于一般参数错误 —— Python 侧收到这个码
	// 要停止循环如实收尾（刹车是终态，不是"再试一次"的理由）。
	CodeToolBudget = -32000
)

// Message 是线上的**一条**JSON-RPC 消息（请求 / 响应 / 通知共用一个形状，
// 靠字段组合区分 —— JSON-RPC 2.0 的原生设计，不另发明子协议）。
//
// 区分规则：
//
//	Method != "" && ID == nil   → 通知（如 llm.chunk 流式增量）
//	Method != "" && ID != nil   → 对端发来的请求（必须应答）
//	Method == "" && ID != nil   → 对我方请求的响应
//	其余                        → 协议故障（断线）
type Message struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      *int64          `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   *RPCError       `json:"error,omitempty"`
}

// PingResult 是 health.ping 的响应载荷（Python 侧 `ai/__main__.py` 生成）。
//
// config_ok 与 ok 分开：进程活着（ok）≠ 配置能用（config_ok）——
// "AI 进程在跑但配置文件写坏了"和"AI 进程没起来"是两种故障，混在一起没法排障。
type PingResult struct {
	OK             bool   `json:"ok"`
	ConfigOK       bool   `json:"config_ok"`
	Reason         string `json:"reason,omitempty"`
	Channels       int    `json:"channels"`
	DefaultChannel string `json:"default_channel,omitempty"`
	Model          string `json:"model,omitempty"`
	Thinking       bool   `json:"thinking"`
}
