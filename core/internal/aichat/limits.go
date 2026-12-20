// Package aichat 是 AI 对话的**纯逻辑包**（merge 方案 §3.2.2 / §3.4）。
//
// ⚠️ 边界硬约定：本包**不碰 DB、不碰 gRPC、不碰审计、不发事件** ——
// 里面出现 sql.Tx / storage.Store / pb. 任何一个，就是边界破了。
// 全部输入由调用方（server/ai_chat.go）注入，产出是纯数据。
//
// 本包回答两件事：一轮对话的"刹车"定多少（Limits），以及发给模型的历史
// 窗口怎么裁（Window）。
package aichat

// 三级硬上限的默认值（设计方案 §5.4 的表：迭代 10 / 重试 3 / 会话工具调用 20）。
//
// 对方（参考实现）只有"迭代上限"一级（代码默认 30，配 4 类续跑包裹 ——
// 一次对话理论上能跑极久）。这里是**三级互相独立**：任何一级触顶都中止，
// "跑飞"的爆炸半径是可预期的。取值照设计原文，不自己发明。
const (
	DefaultMaxIterations       = 10 // 单轮对话内模型-工具往返次数
	DefaultMaxRetries          = 3  // 单次模型调用的重试上限
	DefaultMaxToolCallsSession = 20 // 单会话累计工具调用上限
)

// Limits 是一轮对话的刹车配置（跨线传给 Python 侧执行；会话累计那一级在核心侧执行）。
type Limits struct {
	MaxIterations       int `json:"max_iterations"`
	MaxRetries          int `json:"max_retries"`
	MaxToolCallsSession int `json:"max_tool_calls_per_session"`
}

// DefaultLimits 返回设计默认值。
func DefaultLimits() Limits {
	return Limits{
		MaxIterations:       DefaultMaxIterations,
		MaxRetries:          DefaultMaxRetries,
		MaxToolCallsSession: DefaultMaxToolCallsSession,
	}
}

// Sanitize 把非法值（<=0 或超大）换成默认 —— 上限是刹车，
// 刹车被配置坏了就该回到安全默认，而不是放开。
func (l Limits) Sanitize() Limits {
	out := l
	if out.MaxIterations <= 0 || out.MaxIterations > 100 {
		out.MaxIterations = DefaultMaxIterations
	}
	if out.MaxRetries <= 0 || out.MaxRetries > 10 {
		out.MaxRetries = DefaultMaxRetries
	}
	if out.MaxToolCallsSession <= 0 || out.MaxToolCallsSession > 1000 {
		out.MaxToolCallsSession = DefaultMaxToolCallsSession
	}
	return out
}
