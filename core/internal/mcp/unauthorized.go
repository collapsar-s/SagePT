// 授权层拒绝的**返回形状**（方案 §14：`isError: true` + 人话）。
//
// # 为什么需要这个文件
//
// B2 为了让"高危未开启时那个工具**根本不存在**"落地，选择了"不注册"而不是
// "注册但列表过滤"。这个选择在**安全**上是对的（不存在的工具没有绕过路径），
// 但副作用是：SDK 在分发阶段就回了协议错误 `unknown tool "vuln_scan"`，
// 外部模型看到的只有"没这个工具"——它**不知道该去界面开高危开关**，
// 只会换个工具重试，或者干脆放弃。
//
// 方案 §14 对授权层写的是「`isError: true` + 人话」，理由是模型能看懂并纠正；
// 协议错误在客户端看来更像"连接/工具集坏了"。两者对使用者的效果完全不同。
//
// # 怎么修（不加注册、不放开闸门）
//
// 用 SDK 的**接收中间件**接住 `tools/call` 的错误，再判断这个名字是不是
// "注册表里有、但当前不对外"：
//   - 在注册表、不在对外清单 → "没有对外开放"
//   - 在注册表、属高危、当前没开 → "属高危，请到界面勾选「允许高危工具」"
//   - 注册表里都没有（模型自己编的名字）→ **保留协议错误**，不替它编理由
//
// 后一条很要紧：把"瞎编的工具名"也包装成 `isError` 人话，等于告诉模型
// "这个名字是对的，只是没授权"，它就会一直试。
//
// ⚠️ 这里**只**翻译错误形状，不改变"能不能调"——闸门仍然是"不注册"。
package mcp

import (
	"context"
	"fmt"
	"strings"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/sagept/sagept/core/internal/tools"
)

// methodToolsCall 是 MCP 的方法名（SDK 未导出的常量，这里只用一个字面量）。
const methodToolsCall = "tools/call"

// toolRejectionMiddleware 把"未授权工具"的协议错误翻成 `isError` + 人话。
//
// 挂载点：`rebuild()` 里给每个 SDK Server 实例加一次。中间件读的是
// **当前**高危档（`HighRiskAllowed()`），所以切换档位不需要重挂。
func (s *Service) toolRejectionMiddleware(next sdkmcp.MethodHandler) sdkmcp.MethodHandler {
	return func(ctx context.Context, method string, req sdkmcp.Request) (sdkmcp.Result, error) {
		res, err := next(ctx, method, req)
		if err == nil || method != methodToolsCall {
			return res, err
		}
		params, ok := req.GetParams().(*sdkmcp.CallToolParamsRaw)
		if !ok || params == nil {
			return res, err
		}
		msg, denied := s.denyMessage(params.Name)
		if !denied {
			return res, err
		}
		// 与参数层拒绝同一口径：只发事件、不写审计（方案 §18）。
		s.notifyRejected(strings.TrimSpace(params.Name), msg)
		return &sdkmcp.CallToolResult{
			Content: []sdkmcp.Content{&sdkmcp.TextContent{Text: msg}},
			IsError: true,
		}, nil
	}
}

// denyMessage 判断"这个名字为什么调不动"，并给出可照做的一句话。
// 第二个返回值 false = 不认识这个名字 / 不是授权问题 → 调用方保留原错误。
func (s *Service) denyMessage(name string) (string, bool) {
	name = strings.TrimSpace(name)
	if name == "" {
		return "", false
	}
	spec, known := tools.GetByAIAlias(name)
	if !known {
		// 模型自己编的工具名：不替它编理由（否则它会以为"名字对了、只是没授权"）。
		return "", false
	}
	if !exposed[name] {
		return fmt.Sprintf(
			"工具「%s」（%s）没有对外开放：SagePT 当前不允许外部调用它，这次没有执行任何操作。",
			spec.DisplayName, name), true
	}
	if TierOf(spec) == TierHigh && !s.HighRiskAllowed() {
		return fmt.Sprintf(
			"工具「%s」（%s）属高危工具，当前未开启，这次没有执行任何操作。"+
				"请让使用者在 SagePT 界面「工具与集成 → MCP」勾选「允许高危工具」后重试。",
			spec.DisplayName, name), true
	}
	return "", false
}
