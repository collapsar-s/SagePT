// Package task 是任务状态机（设计方案 V6.2 §5.9「任务控制按状态驱动」）。
//
// 本包只做一件事：**给定当前状态，回答"哪些操作可用"以及"这个操作合不合法"**。
//
// 为什么把这件事单独成包而不是写在 gRPC 处理函数里：
// 界面要显示按钮的可用性、服务端要校验合法性 —— 两处若各写一份判断，
// 迟早会出现"界面上按钮是亮的、点了后台说不行"这种不一致。
// 状态机只有一份，两边都问它。
package task

// 任务状态（设计方案 §7.3.4 的 tasks.status 注释，取值一字不改）。
const (
	StatusPending = "pending"
	StatusQueued  = "queued"
	StatusRunning = "running"
	// StatusFinalizing：工具已经停止发起工作，但执行结果、证据或终态尚未完成
	// 可靠提交。它只用于避免把"执行已结束、落库待确认"显示成仍在运行。
	StatusFinalizing = "finalizing"
	// StatusPaused 是**历史状态**（★ 2026-10-25「任务调度与控制批」撤掉暂停入口）：
	// 旧版「暂停」是幽灵动作（状态翻过去、没有执行机制），已整体撤除。
	// 常量保留只为两件事：启动清扫把历史 paused 行收成 interrupted（InterruptStaleTasks）、
	// 历史数据原样显示。**没有任何路径再写入它。**
	StatusPaused      = "paused"
	StatusSucceeded   = "succeeded"
	StatusFailed      = "failed"
	StatusCancelled   = "cancelled"
	StatusInterrupted = "interrupted"
)

// AllStatuses 是全部合法状态，用于校验入参。
var AllStatuses = []string{
	StatusPending, StatusQueued, StatusRunning, StatusFinalizing, StatusPaused,
	StatusSucceeded, StatusFailed, StatusCancelled, StatusInterrupted,
}

// IsTerminal 判断是否为终态（终态任务不会再有自身状态变化）。
func IsTerminal(status string) bool {
	switch status {
	case StatusSucceeded, StatusFailed, StatusCancelled, StatusInterrupted:
		return true
	}
	return false
}

// Action 是任务控制动作。
//
// ⚠️ 暂停（pause）/ 恢复（resume）**已撤除**（★ 2026-10-25「任务调度与控制批」）：
// 它们是没有执行机制支撑的幽灵动作 —— 「暂停」只把状态翻成 paused，扫描线程
// 照跑不误，收尾还会让位，任务从此永远停在 paused；「恢复」只是把状态翻回
// running，没有任何东西去执行它。撤入口 = 决定不做不留入口。
// 急停需求由「取消」承担（★ 同批起取消是真停：执行器带任务级取消注册表）。
type Action string

const (
	ActionStart     Action = "start" // 开始执行（执行器第一批 P0-2 定案：手动触发）
	ActionCancel    Action = "cancel"
	ActionRetry     Action = "retry"      // 重试
	ActionReExecute Action = "re_execute" // 重新执行
)

// AllActions 是全部合法动作，用于校验入参。
var AllActions = []Action{ActionStart, ActionCancel, ActionRetry, ActionReExecute}

// AvailableActions 返回某状态下允许的操作。
//
// 严格照设计方案 §5.9 的「任务控制按状态驱动」表，外加执行器第一批的
// 「开始执行」（P0-2 定案 2026-09-19：等待中的任务由使用者手动触发，不自动跑）。
// **暂停 / 恢复已撤**（★ 2026-10-25，理由见 Action 的说明），现行表为：
//
//	等待中 → 开始执行 · 取消
//	运行中 → 取消（真停：执行器收到取消信号即不再发起新探测）
//	失败   → 重试 · 重新执行
//	已完成 → 重新执行
//	已取消 → 重试
//
// ⚠️ 设计方案未列举 `interrupted`（被中断）这种状态。
// 本实现把它按「终态失败」处理，即允许「重试」—— 理由是它语义上就是执行没跑完，
// 与 failed 同类。**所有者已确认沿用（2026-09-19）**，不再是待确认项。
func AvailableActions(status string) []Action {
	switch status {
	case StatusRunning:
		return []Action{ActionCancel}
	case StatusPending, StatusQueued:
		return []Action{ActionStart, ActionCancel}
	case StatusPaused:
		// 历史状态：不再可达（启动清扫收成 interrupted），防御性地只给取消，
		// 让万一漏网的历史行也有出路。
		return []Action{ActionCancel}
	case StatusFailed, StatusInterrupted:
		return []Action{ActionRetry, ActionReExecute}
	case StatusSucceeded:
		return []Action{ActionReExecute}
	case StatusCancelled:
		return []Action{ActionRetry}
	default:
		// 未知状态一律不给操作。取严的一侧：宁可少给按钮，
		// 也不要让用户点了之后才发现后台拒绝。
		return nil
	}
}

// Can 判断某状态下某个动作是否允许。
func Can(status string, action Action) bool {
	for _, a := range AvailableActions(status) {
		if a == action {
			return true
		}
	}
	return false
}

// TargetStatus 返回该动作执行后任务应处于的状态。
//
// 返回 status="" 表示该动作不改变任务自身状态（重试/重新执行是**派生新任务**）。
func TargetStatus(action Action) string {
	switch action {
	case ActionStart:
		return StatusRunning
	case ActionCancel:
		return StatusCancelled
	default:
		return "" // 重试 / 重新执行 → 派生新任务，原任务状态不变
	}
}

// DerivesNewTask 表示该动作是否会产生一个新任务（而不是改本任务的状态）。
func DerivesNewTask(action Action) bool {
	return action == ActionRetry || action == ActionReExecute
}
