package agent

import "testing"

// 状态与合法迁移的唯一出处：storage 的取值清单、服务端校验、界面映射全部向这里对齐。
// 这组用例把迁移表逐行钉住 —— 多一档、少一档、改一条边，这里先红。
func TestRunTransitions(t *testing.T) {
	legal := map[string][]string{
		RunRunning:             {RunSucceeded, RunFailed, RunAborted, RunWaitingConfirmation},
		RunWaitingConfirmation: {RunRunning, RunAborted},
	}
	for from, tos := range legal {
		for _, to := range tos {
			if !RunCanTransition(from, to) {
				t.Errorf("%s → %s 应合法", from, to)
			}
		}
	}
	illegal := [][2]string{
		{RunWaitingConfirmation, RunFailed},    // 确认只能"继续跑"或"结束"，不能直接变结论
		{RunSucceeded, RunFailed},              // 终态是结论，不是进度
		{RunSucceeded, RunAborted},             // 终态 → 任何一律拒绝
		{RunFailed, RunRunning},                // 失败了不能"续"
		{RunAborted, RunRunning},               // 中止了不能"续"
		{RunWaitingConfirmation, RunSucceeded}, // 确认不能直接变结论
		{RunRunning, RunRunning},               // 同名迁移 = 把"重复写"当"状态变化"，拒绝
	}
	for _, tc := range illegal {
		if RunCanTransition(tc[0], tc[1]) {
			t.Errorf("%s → %s 应拒绝", tc[0], tc[1])
		}
	}
}

func TestRunStatusInventory(t *testing.T) {
	want := []string{RunRunning, RunWaitingConfirmation, RunSucceeded, RunFailed, RunAborted}
	got := AllRunStatuses()
	if len(got) != len(want) {
		t.Fatalf("状态全集应 %v，实际 %v", want, got)
	}
	// 返回的是副本：调用方写坏不影响本包。
	got[0] = "写坏的"
	if AllRunStatuses()[0] != RunRunning {
		t.Fatalf("AllRunStatuses 应返回副本")
	}
	terminal := map[string]bool{RunSucceeded: true, RunFailed: true, RunAborted: true}
	for _, s := range AllRunStatuses() {
		if RunIsTerminal(s) != terminal[s] {
			t.Errorf("%s 的终态判定应为 %v", s, terminal[s])
		}
		if !ValidRunStatus(s) {
			t.Errorf("%s 应是合法状态", s)
		}
	}
	if ValidRunStatus("") || ValidRunStatus("pending") {
		t.Errorf("空串与 pending 都不是合法状态（§6.3.4 没有 pending 这一档）")
	}
}
