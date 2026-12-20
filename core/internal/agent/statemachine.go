// Package agent —— 智能体运行状态与合法迁移的**唯一出处**（设计方案 §6.3.4 + §7.3.8.2）。
//
// 为什么单独一个包：状态写成散落的字符串字面量，界面与服务端各判一次，
// 迟早出现「按钮是亮的、点了说不行」。按 `internal/workflow/statemachine.go`
// 与 `internal/task/statemachine.go` 的成熟做法，**状态与合法迁移只有一份**：
// storage 的取值清单、服务端的校验、客户端的映射表全部向这里对齐。
//
// ⚠️ 落库用的是英文代号（running / waiting_confirmation / …），界面上的中文名
// 在 `app/infrastructure/rpc/mapping.py` 的 `AGENT_RUN_STATUS` 表里。
// 本包不认识中文，也不该认识（措辞属于界面层）。
package agent

// 运行状态。取值与设计方案 §7.3.8.2 的 `agent_runs.status` 注释逐字一致。
const (
	// RunRunning 正在跑（循环在 Python 侧，轨迹随工具结果增量落库）。
	RunRunning = "running"
	// RunWaitingConfirmation 迭代触顶，停下等使用者确认（P0-2 裁定新增的一档）。
	// 「继续跑」回到 running（上限再抬一轮）；「就此结束」= aborted。
	RunWaitingConfirmation = "waiting_confirmation"
	// RunSucceeded 模型给出了最终回答，循环正常收尾。
	RunSucceeded = "succeeded"
	// RunFailed 出错收尾（模型持续失败 / 通用刹车触顶 / 编排异常）。
	RunFailed = "failed"
	// RunAborted 人点了中止，或在等待确认时选了「就此结束」。
	RunAborted = "aborted"
)

// runStatuses 是全部运行状态（顺序 = 生命周期的先后）。
var runStatuses = []string{
	RunRunning, RunWaitingConfirmation, RunSucceeded, RunFailed, RunAborted,
}

// runTerminal 是终态（到了就不会再变）。
var runTerminal = []string{RunSucceeded, RunFailed, RunAborted}

// AllRunStatuses 返回全部运行状态（**返回副本**：调用方拿着写坏不影响本包，
// storage 的取值清单直接由它派生 —— 两处清单就是这么消掉的）。
func AllRunStatuses() []string { return append([]string(nil), runStatuses...) }

// TerminalRunStatuses 返回终态运行状态（返回副本，理由同上）。
//
// 谁在用它：存储层"落终态"的 WHERE 守卫按这份清单拼 SQL —— 不写成
// `status NOT IN (...)`：那种写法等于"凡是我没想起来的都当已结束"，
// 将来加一个中间态就会被静默覆盖。清单只有一个出处，加状态时这里自动跟上。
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

// ValidRunStatus 供服务层在入口处校验（单点强制，调用方传什么不算数）。
func ValidRunStatus(status string) bool {
	for _, s := range runStatuses {
		if s == status {
			return true
		}
	}
	return false
}

// RunCanTransition 判断运行状态的一次迁移是否合法。
//
//	running → succeeded / failed / aborted / waiting_confirmation
//	waiting_confirmation → running（继续跑）/ aborted（就此结束）
//	终态 → 任何（**一律拒绝**：终态是"结论"，不是"进度"）
//
// ⚠️ 同名迁移（from == to）返回 false —— 它多半意味着调用方把"重复写"当成
// "状态变化"了，那种静默通过会让界面漏掉一次刷新。
func RunCanTransition(from, to string) bool {
	if from == to {
		return false
	}
	switch from {
	case RunRunning:
		return to == RunSucceeded || to == RunFailed || to == RunAborted ||
			to == RunWaitingConfirmation
	case RunWaitingConfirmation:
		return to == RunRunning || to == RunAborted
	}
	return false
}
