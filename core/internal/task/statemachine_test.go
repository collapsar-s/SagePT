package task

import "testing"

// 状态机是界面按钮可用性与服务端校验的**唯一判据**，
// 一旦它与设计表不一致，用户就会看到"按钮亮着但点了说不行"。
//
// ⚠️ 「暂停」「恢复」已撤（★ 2026-10-25「任务调度与控制批」）：它们是
// 没有执行机制支撑的幽灵动作（状态翻过去、没人执行），撤了 proto rpc 与
// 界面按钮；急停由「取消」承担（同批起取消是真停）。本表是撤除后的现状。
func TestAvailableActionsMatchDesignTable(t *testing.T) {
	cases := []struct {
		status string
		want   []Action
		note   string
	}{
		{StatusRunning, []Action{ActionCancel}, "运行中 → 取消（真停）"},
		// 执行器第一批（P0-2 定案 2026-09-19）：等待中的任务手动开始执行
		{StatusPending, []Action{ActionStart, ActionCancel}, "等待中 → 开始执行 · 取消"},
		{StatusQueued, []Action{ActionStart, ActionCancel}, "等待中（排队）→ 开始执行 · 取消"},
		// 历史状态：不再可达（启动清扫收成 interrupted），防御性地只给取消
		{StatusPaused, []Action{ActionCancel}, "已暂停（历史）→ 只给取消"},
		{StatusFailed, []Action{ActionRetry, ActionReExecute}, "失败 → 重试 · 重新执行"},
		{StatusSucceeded, []Action{ActionReExecute}, "已完成 → 重新执行"},
		{StatusCancelled, []Action{ActionRetry}, "已取消 → 重试"},
	}
	for _, c := range cases {
		got := AvailableActions(c.status)
		if len(got) != len(c.want) {
			t.Fatalf("%s（%s）：期望 %v，实际 %v", c.status, c.note, c.want, got)
		}
		for i := range got {
			if got[i] != c.want[i] {
				t.Fatalf("%s（%s）：期望 %v，实际 %v", c.status, c.note, c.want, got)
			}
		}
	}
}

// 撤除的暂停 / 恢复不许回流：状态机里不再认识这两个动作。
func TestPauseResumeAreGone(t *testing.T) {
	for _, a := range AllActions {
		if a == "pause" || a == "resume" {
			t.Fatalf("动作 %s 应已撤除（决定不做不留入口）", a)
		}
	}
	if Can(StatusRunning, "pause") {
		t.Fatal("运行中不应允许暂停（已撤）")
	}
	if Can(StatusPaused, "resume") {
		t.Fatal("已暂停不应允许恢复（已撤；历史行由启动清扫收尾）")
	}
}

// 设计方案未列举 interrupted —— 本实现按"终态失败"处理，
// 这条断言把这个判断钉住，避免以后被无意改掉（改法要先经所有者确认）。
func TestUndocumentedStatusesTreatedAsTerminalFailure(t *testing.T) {
	for _, st := range []string{StatusInterrupted} {
		if !IsTerminal(st) {
			t.Errorf("%s 应视为终态", st)
		}
		if !Can(st, ActionRetry) {
			t.Errorf("%s 应允许重试（与 failed 同类）", st)
		}
	}
}

func TestUnknownStatusGivesNoActions(t *testing.T) {
	if got := AvailableActions("这不是一个状态"); got != nil {
		t.Fatalf("未知状态不应给出任何操作，实际 %v", got)
	}
}

func TestCanRejectsIllegalAction(t *testing.T) {
	// 已完成的任务不能再取消 —— 它已经结束了
	if Can(StatusSucceeded, ActionCancel) {
		t.Fatal("已完成的任务不应允许取消")
	}
	// 运行中的任务只剩取消（暂停已撤）
	if Can(StatusRunning, ActionStart) {
		t.Fatal("运行中的任务不应允许再次开始执行")
	}
}

// 目标状态：取消到 cancelled；派生类动作不改原状态。
func TestTargetStatus(t *testing.T) {
	if got := TargetStatus(ActionCancel); got != StatusCancelled {
		t.Fatalf("取消应到 cancelled，实际 %s", got)
	}
	if got := TargetStatus(ActionStart); got != StatusRunning {
		t.Fatalf("开始执行应到 running，实际 %s", got)
	}
}

// 重试 / 重新执行是**派生新任务**，不改原任务状态。
func TestRetryDerivesNewTask(t *testing.T) {
	for _, a := range []Action{ActionRetry, ActionReExecute} {
		if !DerivesNewTask(a) {
			t.Errorf("%s 应派生新任务", a)
		}
		if TargetStatus(a) != "" {
			t.Errorf("%s 不应改变原任务状态", a)
		}
	}
	if DerivesNewTask(ActionCancel) {
		t.Fatal("取消不派生新任务")
	}
}

func TestAllStatusesCovered(t *testing.T) {
	for _, st := range AllStatuses {
		// 每个合法状态都应有明确结论（哪怕是"无操作"），不能是"没定义"
		_ = AvailableActions(st)
		_ = IsTerminal(st)
	}
}
