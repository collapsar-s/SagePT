// 对外 MCP 的「导出文档」：给外部 AI 客户端的使用者一份照着填就能用的说明书。
//
// 方案 §32 的口径（逐条落实在这里）：
//   - **不含令牌全文**（断言 A-12）：文件会流传（贴 wiki / 发群里），令牌全文
//     只允许"复制配置 / 复制令牌"这两个一次性剪贴板动作给。
//   - **端点 / 工具清单全部来自 Status**，这里不自己查注册表 —— 否则就是
//     "同一份清单两个来源"，改端口后文档里的地址就是旧的。
//   - 纯函数：不碰文件系统、不碰网络，输入什么输出什么 —— 界面负责落盘
//     （复用通用导出件），核心负责内容，分工与报告导出同一套。
package mcp

import (
	"fmt"
	"strings"
)

// SuggestedDocName 是导出时的建议文件名（界面只管拼目录）。
const SuggestedDocName = "SagePT-MCP-接入说明.md"

// Doc 生成说明书全文（Markdown）。
//
// ⚠️ 令牌在文档里**只出现"去哪里复制"**，永不出现全文。
func Doc(st Status) string {
	var b strings.Builder
	b.WriteString("# SagePT · 对外 MCP 接入说明\n\n")
	b.WriteString("> 本文档由 SagePT 生成（内容随当前配置变化），供外部 AI 客户端接入使用。\n")
	b.WriteString("> **令牌不出现在本文档里**——请到 SagePT 界面「工具与集成 → MCP」复制。\n\n")

	// ── 连接信息 ──────────────────────────────────────────────────────────
	b.WriteString("## 1. 连接信息\n\n")
	b.WriteString("| 项 | 值 |\n|---|---|\n")
	b.WriteString(fmt.Sprintf("| 端点 | `%s` |\n", st.Endpoint))
	b.WriteString(fmt.Sprintf("| 传输 | Streamable HTTP（普通 POST，一问一答） |\n"))
	b.WriteString(fmt.Sprintf("| 协议版本 | %s |\n", ProtocolVersion))
	b.WriteString("| 认证 | `Authorization: Bearer <令牌>`（令牌在 SagePT 界面复制） |\n\n")
	b.WriteString(fmt.Sprintf(
		"> 当前状态：%s。服务未启用时端点打不通是正常的——先在 SagePT 界面开启。\n\n", stateText(st.State)))

	// ── 客户端配置片段 ────────────────────────────────────────────────────
	b.WriteString("## 2. 客户端配置片段\n\n")
	b.WriteString("```json\n")
	b.WriteString("{\n")
	b.WriteString("  \"mcpServers\": {\n")
	b.WriteString("    \"sagept\": {\n")
	b.WriteString(fmt.Sprintf("      \"url\": \"%s\",\n", st.Endpoint))
	b.WriteString("      \"headers\": { \"Authorization\": \"Bearer <在 SagePT 界面复制的令牌>\" }\n")
	b.WriteString("    }\n")
	b.WriteString("  }\n")
	b.WriteString("}\n")
	b.WriteString("```\n\n")

	// ── 工具清单 ─────────────────────────────────────────────────────────
	b.WriteString("## 3. 对外工具清单\n\n")
	// 说明书只列**当前真能调用**的工具：B 档未开启时它不在端点里（方案 §17），
	// 写进文档会让使用者照着调一个 `unknown tool`。
	// 未开启的事实单独说一句 —— 不是静默省略（"看起来只有 7 个"与"还有 2 个没开"
	// 是两件事，文档必须说清后者）。
	visible := make([]ToolInfo, 0, len(st.Tools))
	var lockedNames []string
	for _, t := range st.Tools {
		if t.Tier == TierHigh && !st.HighRiskAllowed {
			lockedNames = append(lockedNames, fmt.Sprintf("**%s**（`%s`）", t.DisplayName, t.AIAlias))
			continue
		}
		visible = append(visible, t)
	}
	if len(visible) == 0 {
		b.WriteString("（当前没有对外开放任何工具——若刚打开高危档，请重新获取状态。）\n\n")
	}
	low := make([]ToolInfo, 0, len(visible))
	high := make([]ToolInfo, 0, len(visible))
	for _, t := range visible {
		if t.Tier == TierHigh {
			high = append(high, t)
		} else {
			low = append(low, t)
		}
	}
	if len(low) > 0 {
		b.WriteString("### 默认开放（A 档）\n\n")
		for _, t := range low {
			b.WriteString(fmt.Sprintf("- **%s**（`%s`）—— %s\n", t.DisplayName, t.AIAlias, oneLine(t.Description)))
		}
		b.WriteString("\n")
	}
	if len(high) > 0 {
		b.WriteString("### 高危（B 档，需在 SagePT 界面勾选「允许高危工具」）\n\n")
		for _, t := range high {
			b.WriteString(fmt.Sprintf("- **%s**（`%s`）—— %s\n", t.DisplayName, t.AIAlias, oneLine(t.Description)))
		}
		b.WriteString("\n")
	}

	if len(lockedNames) > 0 {
		b.WriteString(fmt.Sprintf(
			"> 另有 %d 个高危工具**当前未开启**：%s。\n"+
				"> 需在 SagePT 界面「工具与集成 → MCP」勾选「允许高危工具」后才会出现在此清单。\n\n",
			len(lockedNames), strings.Join(lockedNames, "、")))
	}

	// ── 调用示例 ─────────────────────────────────────────────────────────
	b.WriteString("## 4. 调用示例\n\n")
	b.WriteString("所有工具的入参形状一致：`target`（目标）必填，`ports` / `idem_key` 选填。\n")
	b.WriteString("调用前必须由本地使用者在已打开项目中显式绑定 MCP 服务；`project` 不是调用参数，调用方不能自行选择项目。\n\n")
	b.WriteString("```json\n")
	b.WriteString("{\n")
	b.WriteString("  \"target\": \"example.com\",\n")
	b.WriteString("  \"ports\": [80, 443],\n")
	b.WriteString("  \"idem_key\": \"retry-2026-10-17\"\n")
	b.WriteString("}\n")
	b.WriteString("```\n\n")
	b.WriteString("返回是 JSON 文本：`task_id` / `status` / `summary` / `total` / `items`（明细，最多 200 条，\n")
	b.WriteString("超出会写明 `remaining` 与去哪看）。**空结果是正常结果**（扫了、没发现），不是错误。\n\n")

	// ── 安全说明 ─────────────────────────────────────────────────────────
	b.WriteString("## 5. 安全边界（使用前请读）\n\n")
	b.WriteString("- 服务只监听本机回环（`127.0.0.1`），局域网内其他机器连不上。\n")
	b.WriteString("- 持有令牌的程序**可以驱动 SagePT 对授权目标执行扫描**——把令牌当密码保管。\n")
	b.WriteString("- 高危工具（全端口扫描 / 漏洞扫描）默认关闭；勾选「允许高危工具」后用完建议取消勾选。\n")
	b.WriteString("- 每次调用都会留痕：建任务记 `mcp-client`，界面上分得出来。\n")
	b.WriteString("- 绑定只作用于一个当前打开项目；关闭/切换该项目窗口、解绑、停用服务或核心重启后立即失效。\n")
	return b.String()
}

func oneLine(s string) string {
	s = strings.ReplaceAll(s, "\n", " ")
	// ⚠️ 必须按**字符**截断，不能按字节切（`s[:117]`）。
	//
	// 中文一个字占 3 字节，按字节切会切在一个字的中间 → 产出**非法 UTF-8**。
	// 后果不是"少半个字"，而是整条 RPC 失败：
	// `GetMcpDoc` 报 `grpc: error while marshaling: string field contains
	// invalid UTF-8`，而界面上的 provider 会把它兜成"核心未连接"——
	// 一个编码 bug 被显示成环境问题，使用者会一直去重启核心。
	// （2026-10-17 验收脚本 ㊿ 实测抓到；当时说明书一个字节都导不出来。）
	const maxRunes = 120
	runes := []rune(s)
	if len(runes) > maxRunes {
		s = string(runes[:maxRunes-1]) + "…"
	}
	return s
}

func stateText(st State) string {
	switch st {
	case StateRunning:
		return "运行中"
	case StateStarting:
		return "启动中"
	case StateStopping:
		return "正在停止"
	case StateFailed:
		return "启动失败（见 SagePT 界面的错误说明）"
	}
	return "未启用"
}
