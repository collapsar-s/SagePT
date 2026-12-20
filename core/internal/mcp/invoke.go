package mcp

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"unicode/utf8"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/tools"
)

// 明细上限（方案 §13 / D-5）：**200 条 / 16000 字符**，超了必须如实说明。
//
// ⚠️ 两条都卡，不能只卡条数：一条很长的 URL（带 query）可以几百字符，
// 200 条照样能撑出 100KB 的返回体 —— 那会把外部模型的上下文直接打爆。
const (
	MaxItems = 200
	MaxChars = 16000
)

// Invoker 是本包**唯一**的业务出口。
//
// 为什么是回调而不是直接拿 `Deps`（方案 §5）：只要能拿到 Store，第一个"顺手"
// 就是"我自己查一下"——那就是第二条写入路径的起点。这个接口只有一件事：
// 把一次"要跑什么"交出去，把"跑成了什么"拿回来。
type Invoker interface {
	Invoke(ctx context.Context, req InvokeRequest) (InvokeResult, *status.Error)
}

// InvokeRequest 是翻译好的一次调用。字段与 MCP 参数一一对应，**不含**任何
// 执行参数（`Config` 这类执行器内部通道不对外开放，方案 §20）。
type InvokeRequest struct {
	Tool    string // AIAlias（MCP 工具名）
	Target  string
	Ports   []int
	IdemKey string
	// SessionID / CallRef 是 MCP 协议会话与本次外部调用的编号，
	// 仅用于任务来源关系，不进入执行参数。
	SessionID string
	CallRef   string
}

// InvokeResult 是回给外部 AI 的全部事实。
//
// ⚠️ 区分三件事，混在一起就会说错话：
//   - `Err` 非空 = 任务真的失败了（isError=true）；
//   - `Timeout` = **还在跑**（isError=**false**）—— 报成失败会诱导外部模型重试，
//     造出重复任务（方案 §14 明确写死这条）；
//   - `Total=0, Items 空` = 扫了、没发现（isError=false），不是错误。
type InvokeResult struct {
	TaskID  string
	Status  string
	Summary string
	// Total 是**这次任务的全部发现条数**（不是 Items 的长度）。
	Total int
	Items []string
	// Truncated / Remaining 由本包按上限算，不由 server 层给 ——
	// 上限是"怎么给外部看"的事，属传输层。
	Truncated bool
	Remaining int
	Timeout   bool
	Err       string
}

// trimDetail 按 200 条 / 16000 字符双上限裁剪，并算出还剩多少条。
//
// ⚠️ **绝不静默截断**（断言 A-10）：只要少给了，Truncated 必须为真、
// Remaining 必须是真数 —— "看起来完整"比"明确说没给全"危险得多。
func trimDetail(items []string, total int) (kept []string, truncated bool, remaining int) {
	kept = make([]string, 0, len(items))
	chars := 0
	for i, it := range items {
		if i >= MaxItems {
			return kept, true, total - len(kept)
		}
		n := utf8.RuneCountInString(it)
		if chars+n > MaxChars {
			return kept, true, total - len(kept)
		}
		chars += n
		kept = append(kept, it)
	}
	if len(kept) < total {
		return kept, true, total - len(kept)
	}
	return kept, false, 0
}

// renderResult 把结果拼成给模型看的正文（方案 §13 的 JSON 形状）。
//
// 为什么回 JSON 文本而不是结构化字段：模型读的是文本，JSON 文本既人能读、
// 模型也能稳定解析；`structuredContent` 留给将来需要程序化消费的客户端。
func renderResult(r InvokeResult) string {
	payload := map[string]any{
		"task_id":   r.TaskID,
		"status":    r.Status,
		"summary":   r.Summary,
		"total":     r.Total,
		"items":     r.Items,
		"truncated": r.Truncated,
	}
	if r.Timeout {
		// 超时是"还在跑"，不是失败 —— 正文必须说清，否则模型会重试。
		payload["timeout"] = true
		payload["note"] = fmt.Sprintf(
			"任务仍在执行（已等满上限），可稍后到 SagePT 任务中心查看 %s 的结果", r.TaskID)
	}
	if r.Remaining > 0 {
		payload["remaining"] = r.Remaining
		payload["note"] = fmt.Sprintf(
			"共 %d 条，这里只给了前 %d 条；其余 %d 条请到 SagePT 任务中心查看（任务 %s）",
			r.Total, len(r.Items), r.Remaining, r.TaskID)
	}
	if r.Err != "" {
		payload["error"] = r.Err
	}
	b, err := json.MarshalIndent(payload, "", "  ")
	if err != nil {
		// 拼装失败不该发生（都是基本类型）；真发生了也不能假装成功。
		return `{"error":"结果序列化失败"}`
	}
	return string(b)
}

// describeTool 生成工具描述：**Spec.Description + Spec.Impact 拼成**，
// 不许在 MCP 层另写一份（方案 §12）—— 两份描述迟早分叉，而模型看的是这一份。
func describeTool(spec tools.Spec) string {
	d := strings.TrimSpace(spec.Description)
	if imp := strings.TrimSpace(spec.Impact); imp != "" {
		d += "\n\n影响：" + imp
	}
	return d
}
