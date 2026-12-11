// Package mcp 是 SagePT 的**对外 MCP 传输适配层**（设计 §8.1 / 方案 V3.3 §4）。
//
// # 这个包是什么、不是什么
//
// 它是**传输适配器**：把外部 AI 客户端的 MCP 请求，翻译成"建一条任务"的调用，
// 再等任务终态、把结果原样带回去。它与 `internal/server` 平级，**不是** server 的一部分。
//
// ⚠️ **依赖严格单向**：本包**不许 import** `storage` / `executor` / `server`。
//
// 为什么必须单向：只要能拿到 `Deps`，第一个"顺手"就是"反正有 Store，我自己查一下"——
// 那就是**第二条写入路径**的起点，而"Core 是唯一门禁与唯一写者"是红线。
// 业务动作只能经注入的 `Invoker` 回调出去，由 server 包落到 `createTaskCore`。
//
// # 三层结构
//
//	token.go   令牌：生成 / 轮换 / 0600 / 常量时间比较 / 掩码
//	guard.go   四道门卫：只听本机 → 验 Host → 拒 Origin → 验令牌
//	server.go  状态机 + http.Server 生命周期 + 端口（含改端口回滚）
//
// # 三条必须守住的规矩
//
//  1. **默认拒绝**：核心启动时状态恒为 `stopped`，不监听任何端口；
//     令牌读不到、Host 对不上、Origin 出现、令牌不匹配 —— 一律拒。
//  2. **传输层不判业务**：这里只判协议与授权，不判"这个目标能不能扫"。
//     业务判断全在 `createTaskCore`，否则不走 MCP 的调用就没有同一份保护。
//  3. **端口只有一个来源**：监听地址 / Host 白名单 / 界面端点 / 复制配置 / 导出文档
//     全部从 `Status().Port` 派生。任何一处写死字面量，改端口后就会"服务看着在跑、请求全 403"。
package mcp

import "strconv"

// ListenHost 是唯一允许的监听地址。
//
// ⚠️ **写死，不可配**（方案 §8）：一次误配 `0.0.0.0` 就是"本机变成别人家的扫描器"。
// 端口可改、地址不可改 —— 这是刻意的取舍：端口冲突是日常，暴露到局域网是事故。
const ListenHost = "127.0.0.1"

const (
	// DefaultPort 是出厂默认端口（方案 §8）。
	DefaultPort = 9701
	// MinPort / MaxPort 是可配置范围。1024 以下要特权，65535 是上限。
	MinPort = 1024
	MaxPort = 65535
)

// SettingKeyPort 是端口在 `settings` 表里的键（**不建表**，与 external_tools 同一做法）。
//
// ⚠️ 本包**不读也不写**它 —— 读写都在 main.go / server 包（本包不认识 storage）。
// 这个常量在这里是为了让"键名"只有一个出处，界面侧与核心侧都从这里取。
const SettingKeyPort = "mcp.port"

// ProtocolVersion 是对外宣告的 MCP 协议版本。
//
// ⚠️ 取值必须与 go-sdk 的最新支持版本一致（SDK 的内部常量**未导出**，读不到，
// 只能这么写）。守卫：`TestProtocolVersionIsAcceptedBySDK` 用**一个不存在的版本**
// 去握手，服务端会回它自己支持的最新版 —— 那就是"读到 SDK 最新版"的唯一办法；
// 两边不一致就变红，提醒"换 SDK 版本时先查它支持到哪个协议版本，再同步这里"
// —— 方案 §11 明确"不硬编码"，但 SDK 不给读，就把"硬编码 + 守卫"做成最不坏的选择。
const ProtocolVersion = "2025-06-18"

// Endpoint 返回对外端点。**唯一出处**：界面展示、复制配置、导出文档都调它，
// 不许各自拼字符串 —— 漏一处就是"用户复制到客户端的地址是错的"。
func Endpoint(port int) string {
	return "http://" + ListenHost + ":" + strconv.Itoa(port) + "/mcp"
}
