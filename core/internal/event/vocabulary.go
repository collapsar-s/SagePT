// Package event 的**事件类型词表**（唯一出处）。
//
// ## 这个文件解决什么问题
//
// 事件类型以前是**散落各处的字符串字面量**（`Type: "task_failed"` 出现在
// executor / server 好几个文件里）。后果不是"不好看"，而是**没人能回答
// "平台一共发了哪些事件"** —— 而界面上每个类型都要有一句中文词与一个图标，
// 漏配的症状是**显示英文代号 / 默认灰点**（不报错、不崩，所以一直没人发现）。
//
// 本项目已经有两次这类记录：
//
//	· 任务状态那批：漏配 EVENT_NAME，界面上显示 `task_status_changed`；
//	· 删除 POC 那批：`poc_deleted` 一直没有词 —— **2026-09-22 才被新加的守卫扫出来**。
//
// 所以这里收成一份清单，并由一条**跨语言守卫**盯着（`scripts/dev/check_backend_ui.py`）：
//
//	① 词表里的每个类型都必须在 `mapping.EVENT_NAME` 里有中文词；
//	② 每个类型都必须在 `api_provider._EVENT_STYLE` 里有图标与色调；
//	③ 代码里**直接写字符串**发出去的事件（`Type: "x"`）也必须在词表里
//	   —— 防"新事件绕过词表"。
//
// ## 新加一个事件类型要做什么（三步，一步都不能少）
//
//	① 在本文件加常量（并归到下面某一组）；
//	② 在 `mapping.EVENT_NAME` 加中文词、`_EVENT_STYLE` 加图标与色调；
//	③ 若要"立即推送、不吃合并窗口"，还要加进 `bus.go` 的 `criticalTypes`。
//
// ⚠️ 为什么保留各处的字面量、没有一次性全改成常量：改一遍是纯机械的，
// 但它会把这批的改动面扩散到 6 个业务文件（而它们各有自己的测试与本批无关）。
// 本文件是**词表**，不是"必须全部改用常量"的命令 —— 两边的**一致性由守卫保证**。
package event

// 任务相关。
const (
	// TaskStatusChanged 任务状态变化（进度类，走合并窗口）
	TaskStatusChanged = "task_status_changed"
	// TaskFailed 任务失败（**关键事件**：设计 §5.12.2 明列，立即推送）
	TaskFailed = "task_failed"
	// TaskLogAppended 执行日志**增量落库**（★ 2026-10-26「实时输出」批）。
	//
	// 它是**进度类事件**（不进 criticalTypes）：1.5 秒合并窗对"日志在滚"这件事
	// 完全够用，而且事件只报"有新的了"——正文由界面按 `after_seq` 增量取，
	// 不让总线搬运上千行文本。
	TaskLogAppended = "task_log_appended"
)

// 项目相关。
const (
	ProjectCreated  = "project_created"
	ProjectUpdated  = "project_updated"
	ProjectArchived = "project_archived"
)

// 漏洞与发现。
const (
	VulnCreated       = "vuln_created"
	VulnUpdated       = "vuln_updated"
	VulnStatusChanged = "vuln_status_changed"
	FindingReviewed   = "finding_reviewed"
)

// POC 库。
const (
	PocInstalled = "poc_installed"
	// PocDeleted 删除 POC。⚠️ 它的中文词**晚了很久才补**（见包注释），
	// 这条常量就是那次教训留下的。
	PocDeleted = "poc_deleted"
)

// 平台自身状态。
const (
	// AuditDegraded 审计链降级（**关键事件**，立即推送）
	AuditDegraded = "audit_degraded"
	// AIUnavailable AI 子进程退出（此前是 ready 的，退出后监督者自动重启）。
	// ★ 2026-10-26 通知接真：监督者状态沿（aibridge.OnStateChange）→ 这里发布。
	// ⚠️ **不进 criticalTypes**：那份名单是设计 §5.12.2 明列的三条，加一条就是
	// 改设计（WorkflowFailed 同一纪律）；走 1.5 秒合并窗口对"进程退出"足够快。
	AIUnavailable = "ai_unavailable"
	// AIRestored AI 子进程重启后握手成功、重新 ready。
	// ⚠️ 只在"退出过"之后才发 —— 首次启动就握手成功**不算恢复**
	// （与客户端 StreamEdge「启动首连不算恢复」同一口径；判据在 main.go 的接线处）。
	AIRestored = "ai_restored"
)

// 工作流运行（第二批：引擎落地）。
//
// ⚠️ 这四个是**用常量发出去的**（`publishRunEvent` 的调用点传常量），
// 所以"扫代码里的 `Type: \"…\"` 字面量"那种守卫**看不见它们** ——
// 第一版守卫因此一路假绿，是反向对照当场抓出来的。
const (
	// WorkflowStarted 运行开始
	WorkflowStarted = "workflow_started"
	// WorkflowNodeSettled 某个节点落定（进度类）
	WorkflowNodeSettled = "workflow_node_settled"
	// WorkflowFinished 运行成功结束
	WorkflowFinished = "workflow_finished"
	// WorkflowFailed 运行失败。
	// ⚠️ 它**没有**进 `bus.go` 的 `criticalTypes`：那份名单是设计方案 §5.12.2
	// 明文列举的三条（task_failed / audit_degraded / mcp_call_rejected），
	// 加一条就是改设计。已登记待所有者裁定（`待办与未接入.md` §二.27）。
	WorkflowFailed = "workflow_failed"
	// WorkflowChanged 工作流的元数据或定义发生变化。
	// AI 生成并保存草稿后发它，让当前打开的工作流列表立即重取；
	// 运行进度仍由上面四条专门事件驱动，两者不混用。
	WorkflowChanged = "workflow_changed"
)

// 对外 MCP。
const (
	// MCPCallRejected 一次对外 MCP 调用被拒（方案 §18：被拒的调用**只发事件、
	// 不写审计** —— 没有建任务就没有业务动作，审计链记的是业务动作）。
	// **关键事件**：设计 §5.12.2 明列三条之一，已在 `bus.go` 的 `criticalTypes`。
	// 触发情形：参数不合法 / 工具未授权 / 项目不存在或归档 / 客户端已断开。
	MCPCallRejected = "mcp_call_rejected"
)

// Vocabulary 返回平台当前**全部**事件类型（守卫按它逐条对词表与样式）。
//
// 顺序：任务 → 项目 → 漏洞/发现 → POC → 平台 → 工作流 → 对外 MCP（与上面各组的顺序一致）。
func Vocabulary() []string {
	return []string{
		TaskStatusChanged, TaskFailed,
		ProjectCreated, ProjectUpdated, ProjectArchived,
		VulnCreated, VulnUpdated, VulnStatusChanged, FindingReviewed,
		PocInstalled, PocDeleted,
		AuditDegraded, AIUnavailable, AIRestored,
		WorkflowStarted, WorkflowNodeSettled, WorkflowFinished, WorkflowFailed,
		WorkflowChanged,
		MCPCallRejected,
	}
}

// criticalTypes 的**镜像**（只读）：让守卫能核对"立即推送的名单"
// 是不是设计 §5.12.2 的那三条。⚠️ 真值在 `bus.go`，这里只是给它一个可被外部读到的入口
// （`criticalTypes` 是包内变量，测试/工具要看它得有个出口）。
func CriticalTypes() []string {
	out := make([]string, 0, len(criticalTypes))
	for t := range criticalTypes {
		out = append(out, t)
	}
	return out
}
