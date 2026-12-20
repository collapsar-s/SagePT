package workflow

import "time"

// ============================================================================
// 运行痕迹与指标
//
// 这个文件的形状**就是契约**：`NodeState` 的 JSON 会落进
// `workflow_runs.node_states`（设计 §5.6.6 要求运行痕迹可回看），
// 服务端据此算"进度（几个跑完了 / 一共几个）"，界面据此显示逐节点明细。
// 所以改字段名 = 改契约（旧运行记录会读不出来）。
// ============================================================================

// NodeState 是一个节点的执行痕迹。
//
// ⚠️ 字段全部带 `omitempty` 且**只增不改**：历史运行记录会带着旧的形状被读回来，
// 删字段会让"去年那次运行"变得解释不清。
type NodeState struct {
	NodeID string `json:"node_id"`
	Type   string `json:"type"`
	Title  string `json:"title"`
	// Status 取值见 statemachine.go（pending/running/succeeded/failed/skipped）
	Status     string `json:"status"`
	StartedAt  string `json:"started_at,omitempty"`
	FinishedAt string `json:"finished_at,omitempty"`
	DurationMS int64  `json:"duration_ms,omitempty"`
	// ErrorCode 失败的错误码（界面按码分类、验收按码断言）
	ErrorCode string `json:"error_code,omitempty"`
	// Error 失败的人话原因
	Error string `json:"error,omitempty"`
	// Reason 被跳过的原因（上游失败 / 条件不成立 / 运行被取消…）。
	// ⚠️ 与 Error **分开**：跳过不是失败，混在一个字段里以后就分不清了。
	Reason string `json:"reason,omitempty"`
	// Output 节点的输出信封（供回溯；下游引用也靠它）
	Output map[string]any `json:"output,omitempty"`
	// TaskID 工具节点在"任务中心"留下的那条任务 ——
	// 「这次运行产生了哪些任务」由它回答（这也是"工具节点必须走建任务通道"的收益）。
	TaskID string `json:"task_id,omitempty"`
	// Simulated 试运行占位标记：**只在试运行（dry-run）里出现**，真实运行永远是 false。
	// 含义是"这个节点没有真跑"——工具节点的产出是按登记字段表生成的占位值，
	// 界面据此把徽标显示为「占位」而不是「成功」，条件结论也要注明"基于占位产出"。
	// ⚠️ 只增不改规矩下的新增字段：旧记录没有它 = false = 真实运行，语义不变。
	Simulated bool `json:"simulated,omitempty"`
	// ResultOrigin 在续跑运行里区分本次计算与沿用历史结果。
	ResultOrigin string `json:"result_origin,omitempty"`
	OriginRunID  string `json:"origin_run_id,omitempty"`
	OriginStepID string `json:"origin_step_id,omitempty"`
	OriginTime   string `json:"origin_time,omitempty"`
}

// RunMetrics 是一次运行的指标。
//
// 为什么由核心算好再给界面：界面自己从 node_states 数，就等于把
// "什么算落定"这份判据复制一份到界面（两处判据迟早不一样）。
type RunMetrics struct {
	TotalNodes int    `json:"total_nodes"`
	Succeeded  int    `json:"succeeded"`
	Failed     int    `json:"failed"`
	Skipped    int    `json:"skipped"`
	DurationMS int64  `json:"duration_ms"`
	StartedAt  string `json:"started_at,omitempty"`
	FinishedAt string `json:"finished_at,omitempty"`
}

// buildMetrics 从逐节点痕迹算运行级指标。
func buildMetrics(states []NodeState, started, finished time.Time) RunMetrics {
	m := RunMetrics{
		TotalNodes: len(states),
		StartedAt:  started.UTC().Format(time.RFC3339),
		FinishedAt: finished.UTC().Format(time.RFC3339),
		DurationMS: finished.Sub(started).Milliseconds(),
	}
	for _, s := range states {
		switch s.Status {
		case NodeSucceeded:
			m.Succeeded++
		case NodeFailed:
			m.Failed++
		case NodeSkipped:
			m.Skipped++
		}
	}
	return m
}

// SettledNodes 数"已经有终态的节点"（进度用）。
//
// 约定：`total == 0` 表示"这份痕迹读不出来"（不是"一张空图"）——
// 界面在 0/0 时显示「—」，不显示 0%（全站"查不到显示—"同一口径）。
func SettledNodes(states []NodeState) (settled, total int) {
	total = len(states)
	for _, s := range states {
		if NodeIsTerminal(s.Status) {
			settled++
		}
	}
	return settled, total
}
