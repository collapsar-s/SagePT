package workflow

import "errors"

// 停止运行时的 context 原因。它们只决定运行最终如何描述，不负责写库。
var (
	ErrStopFlow    = errors.New("workflow stopped")
	ErrCancelTasks = errors.New("workflow stop and cancel tasks")
)

// 运行状态与节点状态的**唯一出处**（设计方案 V6.2 §5.6.7 的节点状态机）。
//
// 为什么单独一个文件：参考实现把状态写成散落的字符串字面量（"running" /
// "awaiting_hitl" 出现在七八个地方），界面与服务端各判一次 —— 迟早出现
// 「按钮是亮的、点了说不行」。按 `internal/task/statemachine.go` 的成熟做法，
// **状态与合法迁移只有一份**：storage 的取值清单、服务端的过滤校验、
// 客户端的映射表全部向这里对齐。
//
// ⚠️ 落库用的是**英文代号**（pending/running/…），界面上的中文名在
//    `app/infrastructure/rpc/mapping.py` 的 `WORKFLOW_*_STATUS` 表里。
//    本包不认识中文，也不该认识（措辞属于界面层）。

// 运行状态。取值与设计方案 §7.3.5 的 `workflow_runs.status` 注释逐字一致。
const (
	// RunPending 已创建、还没开始跑。
	RunPending = "pending"
	// RunRunning 正在跑（调度器已接管）。
	RunRunning = "running"
	// RunSucceeded 所有节点都有了终态，且没有"停止型"失败。
	RunSucceeded = "succeeded"
	// RunFailed 有节点以"停止型"失败，或全局超时。
	RunFailed = "failed"
	// RunCancelled 人点了取消。
	RunCancelled = "cancelled"
	// RunCancelling 已请求停止并取消任务，仍待任务中心确认结束。
	RunCancelling = "cancelling"
	// RunStopped 人只停止了后续调度；已经启动的任务可能仍在运行。
	RunStopped = "stopped"
)

// 节点状态（§5.6.7 的状态机：pending → running → succeeded / failed / skipped）。
const (
	NodePending   = "pending"
	NodeRunning   = "running"
	NodeSucceeded = "succeeded"
	NodeFailed    = "failed"
	// NodeSkipped 被跳过的原因有两种，**都如实记在原因里**：
	// 上游失败 / 条件不成立 → 下游整支跳过；运行被取消或超时 → 还没跑的跳过。
	NodeSkipped = "skipped"
)

// runStatuses 是**全部**运行状态（顺序 = 生命周期的先后）。
var runStatuses = []string{RunPending, RunRunning, RunSucceeded, RunFailed, RunCancelled, RunCancelling, RunStopped}

// runTerminal 是终态（到了就不会再变）。
var runTerminal = []string{RunSucceeded, RunFailed, RunCancelled, RunStopped}

// nodeStatuses 是全部节点状态。
var nodeStatuses = []string{NodePending, NodeRunning, NodeSucceeded, NodeFailed, NodeSkipped}

// AllRunStatuses 返回全部运行状态（**返回副本**：调用方拿着写坏不影响本包，
// 而 storage 的取值清单直接由它派生 —— 两处清单就是这么消掉的）。
func AllRunStatuses() []string { return append([]string(nil), runStatuses...) }

// AllNodeStatuses 返回全部节点状态（返回副本，理由同上）。
func AllNodeStatuses() []string { return append([]string(nil), nodeStatuses...) }

// TerminalRunStatuses 返回终态运行状态（返回副本，理由同上）。
//
// 谁在用它：存储层"清理已结束的运行记录"要按这份清单拼 SQL ——
// **不写成 `status NOT IN ('pending','running')`**：那种写法等于
// "凡是我没想起来的都当已结束"，将来加一个中间态（人工确认的"等待确认"）
// 就会被这条清理静默删掉。清单只有一个出处，加状态时这里自动跟上。
func TerminalRunStatuses() []string { return append([]string(nil), runTerminal...) }

// RunIsTerminal 判断运行是否已到终态。
func RunIsTerminal(status string) bool {
	for _, s := range runTerminal {
		if s == status {
			return true
		}
	}
	return false
}

// NodeIsTerminal 判断节点是否已到终态（pending / running 都还没有）。
func NodeIsTerminal(status string) bool {
	switch status {
	case NodeSucceeded, NodeFailed, NodeSkipped:
		return true
	}
	return false
}

// RunCanTransition 判断运行状态的一次迁移是否合法。
//
//	pending → running / cancelled（还没跑就被取消）
//	running → succeeded / failed / cancelled
//	终态   → 任何（**一律拒绝**：终态是"结论"，不是"进度"）
//
// ⚠️ 同名迁移（from == to）返回 false —— 它多半意味着调用方把"重复写"当成
// "状态变化"了，那种静默通过会让界面漏掉一次刷新。
func RunCanTransition(from, to string) bool {
	if from == to {
		return false
	}
	switch from {
	case RunPending:
		return to == RunRunning || to == RunCancelled || to == RunStopped
	case RunRunning:
		return to == RunSucceeded || to == RunFailed || to == RunCancelled || to == RunCancelling || to == RunStopped
	case RunCancelling:
		return to == RunCancelled || to == RunStopped
	}
	return false
}
