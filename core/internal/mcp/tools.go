package mcp

import (
	"context"
	"encoding/json"
	"fmt"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"
	"github.com/sagept/sagept/core/internal/tools"
)

// 授权档位（方案 §17）。**判据唯一出处 = `Spec.RiskLevel`**，
// 本包只做"档位 → 布尔"的翻译，**不许按工具名硬编码**（断言 A-15 的老话，
// 换到 MCP 这条链上同样成立：按名字写死的那一刻，新增工具就漏在保护之外）。
const (
	TierLow  = "A" // 低风险：默认开放
	TierHigh = "B" // 高危：需要在界面显式打开
)

// exposed 是**授权清单**，不是第二份工具定义（方案 §21）。
//
// 键 = `Spec.AIAlias`（也就是 MCP 客户端看到的工具名）。工具"有哪些、怎么描述、
// 参数是什么"全部来自 `core/internal/tools` 注册表 —— 这里只回答"允不允许对外"。
//
// ⚠️ **`http_request` 不在名单里**：它能发任意方法 / 请求头 / 请求体的 HTTP 请求，
// 属高危，且参数结构与 `project + target` 完全不同。方案 §0.5 已登记为
// **待所有者裁定**，裁定为"放"时在这里加一行 + 在 `schemaFor` 里补它那份参数表。
var exposed = map[string]bool{
	"port_scan":         true,
	"port_scan_full":    true,
	"subdomain_enum":    true,
	"dns_records":       true,
	"http_probe":        true,
	"ip_sweep":          true,
	"fingerprint":       true,
	"content_discovery": true,
	"vuln_scan":         true,
}

// ExposedTools 返回当前档位下**允许对外**的工具规格（从注册表派生，按注册表顺序）。
//
// 顺序很要紧：`tools.List()` 已按 `listOrder` 稳定排序，界面与 `tools/list`
// 拿到的行序才不会自己跳（与工具登记表同一个理由）。
func ExposedTools(highRisk bool) []tools.Spec {
	all := tools.List()
	out := make([]tools.Spec, 0, len(all))
	for _, spec := range all {
		if !exposed[spec.AIAlias] {
			continue
		}
		if !highRisk && TierOf(spec) == TierHigh {
			continue
		}
		out = append(out, spec)
	}
	return out
}

// TierOf 由风险级别推导档位：低风险 → A，其余（high / destructive）→ B。
func TierOf(spec tools.Spec) string {
	if spec.RiskLevel == tools.RiskLow {
		return TierLow
	}
	return TierHigh
}

// portsAllowed 判断这个工具接不接受 `ports` 参数。
//
// ⚠️ 不能按"有没有 ports 字段"判断：全端口扫描的 Kind 也是端口扫描，
// 但它**固定扫 1–65535**，给它一个 `ports` 只会让模型以为能收窄范围。
func portsAllowed(spec tools.Spec) bool {
	if spec.FullPorts {
		return false
	}
	switch spec.Kind {
	case tools.KindPortScan, tools.KindHttpProbe, tools.KindFingerprint, tools.KindContentDiscover:
		return true
	}
	return false
}

// toolDef 把注册表里的一个 Spec 翻成 MCP 的工具定义（方案 §12）。
func toolDef(spec tools.Spec) *sdkmcp.Tool {
	return &sdkmcp.Tool{
		Name:        spec.AIAlias,
		Description: describeTool(spec),
		InputSchema: schemaFor(spec),
	}
}

// schemaFor 生成入参 JSON Schema。
//
// ⚠️ `ports` **不是必填**（V3.2 修正）：不填时执行器有真实默认（常用端口 / 80,443），
// 写进 description 让模型知道"不填也行"，比逼它猜一个端口集更好。
func schemaFor(spec tools.Spec) json.RawMessage {
	props := map[string]any{
		"target": map[string]any{
			"type":        "string",
			"description": "目标主机 / 域名 / CIDR（例如 example.com、10.0.0.5、10.0.0.0/24）",
		},
		"idem_key": map[string]any{
			"type":        "string",
			"description": "选填：幂等键。重试时带同一个值可避免重复建任务。",
		},
	}
	if portsAllowed(spec) {
		hint := "80、443"
		if spec.Kind == tools.KindPortScan {
			hint = "常用端口（22、80、443、8080、8443）"
		}
		props["ports"] = map[string]any{
			"type":        "array",
			"items":       map[string]any{"type": "integer"},
			"description": "选填：端口列表，每个 1–65535。不填 = " + hint,
		}
	}
	b, err := json.Marshal(map[string]any{
		"type":                 "object",
		"properties":           props,
		"required":             []string{"target"},
		"additionalProperties": false,
	})
	if err != nil {
		// 全是字面量，不可能失败；真失败了也不能给 SDK 一个 nil（它会 panic）。
		return json.RawMessage(`{"type":"object","properties":{},"required":[]}`)
	}
	return b
}

// callHandler 是 `tools/call` 的处理体：**只翻译，不干活**。
//
// 它做四件事，顺序不能换（方案 §24 第 5–8 步）：
//  1. 校验参数（缺什么立刻说，见 args.go）；
//  2. 把参数交给 `Invoker`（业务动作全在 server 包，本包没有写入能力）；
//  3. 按上限裁剪明细（不静默截断）；
//  4. 把四种终态翻成 `isError` + 人话。
func (s *Service) callHandler(spec tools.Spec) sdkmcp.ToolHandler {
	return func(ctx context.Context, req *sdkmcp.CallToolRequest) (*sdkmcp.CallToolResult, error) {
		args, bad := parseCallArgs(req.Params.Arguments)
		if bad != "" {
			// 参数层拒绝：不写审计（没有业务动作），只发事件（方案 §14.1 / §18）。
			s.notifyRejected(spec.AIAlias, bad)
			return textResult(bad, true), nil
		}
		if s.invoker == nil {
			// 结构上不该发生（没接执行通道时服务不该起来）；真发生了如实说，
			// 不能让外部以为"扫了、没发现"。
			msg := "对外 MCP 尚未接上执行通道（核心内部接线缺失），这次调用没有执行任何操作"
			s.notifyRejected(spec.AIAlias, msg)
			return textResult(msg, true), nil
		}
		// 不接端口的工具：把误传的 ports 丢掉，别让它悄悄进任务参数。
		if !portsAllowed(spec) {
			args.Ports = nil
		}
		sessionID := ""
		if req.Session != nil {
			sessionID = req.Session.ID()
		}
		callRef := ""
		if req.Params != nil {
			if meta := req.Params.GetMeta(); meta != nil {
				if token, ok := meta["progressToken"]; ok && token != nil {
					callRef = fmt.Sprint(token)
				}
			}
		}

		res, serr := s.invoker.Invoke(ctx, InvokeRequest{
			Tool:      spec.AIAlias,
			Target:    args.Target,
			Ports:     args.Ports,
			IdemKey:   args.IdemKey,
			SessionID: sessionID,
			CallRef:   callRef,
		})
		if serr != nil {
			// 参数 / 授权 / 业务层拒绝：**原话带回去**（模型才能自己纠正）。
			//
			// 同时在这里记一笔"最近一次被拒"。为什么记在这里而不是 server 包：
			//  ① 这里是**所有** Invoker 拒绝的唯一收口（工具不在名单、项目解析失败、
			//     项目已归档……都会走到这一行），记一处就够；
			//  ② 不依赖装配顺序 —— server 包的 Deps 是值拷贝，`deps.Mcp` 在构造
			//     Invoker 时还是 nil（main.go 是"先建 Invoker、再赋 deps.Mcp"），
			//     在那边记会**永远是空**，而单测照样全绿（2026-10-20 实测抓到）。
			s.NoteDenied(req.Params.Name, serr.Message)
			return textResult(serr.Message, true), nil
		}

		// 超时不是失败：`isError=false` + 说明"还在跑"（方案 §14，断言 A-7）。
		// 任务失败 / 取消 / 中断：`isError=true` + task_id（断言 A-15）。
		kept, truncated, remaining := trimDetail(res.Items, res.Total)
		res.Items, res.Truncated, res.Remaining = kept, truncated, remaining
		return textResult(renderResult(res), res.Err != ""), nil
	}
}

func textResult(text string, isError bool) *sdkmcp.CallToolResult {
	return &sdkmcp.CallToolResult{
		Content: []sdkmcp.Content{&sdkmcp.TextContent{Text: text}},
		IsError: isError,
	}
}

// notifyRejected 把一次参数层 / 授权层拒绝**记下来**，并递给装配方（可空回调）。
// 同步调用：Bus.Publish 本身不阻塞（关键事件直接进订阅者的带缓冲通道）。
//
// ⚠️ 记录必须放在 `onRejected == nil` 的判断**之前**：装配方没接回调（单测、
// 或未接总线的场景）时拒绝照样发生，界面照样该看得见。先判断再记录的话，
// 这类环境下"被拒"永远为空 —— 而它恰恰是最需要排查的那一类。
func (s *Service) notifyRejected(tool, reason string) {
	s.NoteDenied(tool, reason)
	if s.onRejected == nil {
		return
	}
	s.onRejected(Rejection{Tool: tool, Reason: reason})
}
