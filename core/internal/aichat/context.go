package aichat

import "strings"

// HistoryMessage 是"发给模型的历史"里的一条（从账本读出后的投影）。
type HistoryMessage struct {
	Role    string
	Content string
}

// DefaultHistoryMaxChars 是历史窗口的默认字符预算（约 4K token 量级 ——
// 中文 1 字 ≈ 1 token，英文 4 字符 ≈ 1 token，这里取保守的字符数）。
//
// 为什么不按 §5.10.3 的四级预算表完整实现：四级预算里"系统提示 / 工具 Schema /
// 摘要 / RAG"各有固定档位，那要等技能与 RAG 落地才有真实内容可装 ——
// 现在唯一会膨胀的就是对话历史（低优先级，"超限从最早丢弃"）。
// 这一步就是那条策略的最简形态，先立住"历史必须截断"这件事。
const DefaultHistoryMaxChars = 8000

// Window 按**从最新往回**的方向取历史，总字符数不超过 maxChars。
//
// 为什么从最新往回取：对话的上下文依赖是"近强远弱"，预算不够时丢最早的那几轮
// （§5.10.3：历史是低优先级）。单条超预算的巨文整条丢弃（不截半条 ——
// 半条消息给模型的是断章，比没有更糟）。
func Window(history []HistoryMessage, maxChars int) []HistoryMessage {
	if maxChars <= 0 {
		maxChars = DefaultHistoryMaxChars
	}
	used := 0
	cut := len(history)
	for i := len(history) - 1; i >= 0; i-- {
		n := len([]rune(history[i].Content))
		if used+n > maxChars {
			cut = i + 1
			break
		}
		used += n
		if i == 0 {
			cut = 0
		}
	}
	out := make([]HistoryMessage, 0, len(history)-cut)
	out = append(out, history[cut:]...)
	return out
}

// EstimateTokens 粗估一段文本的 token 量。
//
// 为什么粗估就够：精确计费以服务商回传的 usage 为准（那才是落账本的数字）；
// 这里的估算只用于"截断预算"这种自己跟自己比较的场合。中文按 1 字 1 token、
// 其它按 4 字符 1 token 粗分 —— 误差在预算场景下可以接受，也不值得为此引依赖。
func EstimateTokens(text string) int {
	runes := []rune(strings.TrimSpace(text))
	cjk := 0
	other := 0
	for _, r := range runes {
		if r >= 0x2E80 { // CJK 及兼容区起点，粗放覆盖中日韩
			cjk++
		} else {
			other++
		}
	}
	return cjk + (other+3)/4
}
