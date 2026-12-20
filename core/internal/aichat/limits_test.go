package aichat

import "testing"

// 历史窗口：从最新往回取，超预算丢最早的（§5.10.3：历史是低优先级）。
func TestWindowKeepsNewest(t *testing.T) {
	history := []HistoryMessage{
		{Role: "user", Content: "最早的一轮提问"},
		{Role: "assistant", Content: "最早的回答"},
		{Role: "user", Content: "中间的追问"},
		{Role: "assistant", Content: "中间的回答"},
		{Role: "user", Content: "最新的提问"},
	}
	window := Window(history, 18) // 18 rune 预算：只装得下最近三轮
	if len(window) == 0 || window[len(window)-1].Content != "最新的提问" {
		t.Fatalf("最新的消息必须保留: %+v", window)
	}
	for _, m := range window {
		if m.Content == "最早的一轮提问" {
			t.Fatalf("超预算的最早消息应被丢弃: %+v", window)
		}
	}
}

// 单条巨文整条丢弃（不截半条 —— 半条消息是断章，比没有更糟）。
func TestWindowDropsOversizedWholeMessage(t *testing.T) {
	huge := string(make([]rune, 500))
	history := []HistoryMessage{
		{Role: "user", Content: huge},
		{Role: "assistant", Content: "短回复"},
	}
	window := Window(history, 100)
	if len(window) != 1 || window[0].Content != "短回复" {
		t.Fatalf("超预算巨文应整条丢弃，只留短消息: %+v", window)
	}
}

// 刹车值被配置坏了要回到安全默认 —— 刹车失效比没有刹车更危险。
func TestLimitsSanitize(t *testing.T) {
	bad := Limits{MaxIterations: -1, MaxRetries: 9999, MaxToolCallsSession: 0}.Sanitize()
	if bad != DefaultLimits() {
		t.Fatalf("非法值应回到设计默认: %+v", bad)
	}
	if DefaultLimits().MaxIterations != 10 || DefaultLimits().MaxRetries != 3 ||
		DefaultLimits().MaxToolCallsSession != 20 {
		t.Fatalf("默认值应照设计 §5.4：10 / 3 / 20，实际 %+v", DefaultLimits())
	}
}

func TestEstimateTokens(t *testing.T) {
	if n := EstimateTokens("四个中文字符"); n < 4 {
		t.Fatalf("中文按 1 字 1 token 粗估，实际 %d", n)
	}
	if n := EstimateTokens("abcdefgh"); n != 2 {
		t.Fatalf("英文按 4 字符 1 token 粗估，实际 %d", n)
	}
}
