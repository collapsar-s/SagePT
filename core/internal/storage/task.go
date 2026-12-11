package storage

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// TaskRow 对应 tasks 表（设计方案 §7.3.4，逐字段对应）。
type TaskRow struct {
	ID            string
	ProjectID     string
	ParentTaskID  string
	RetryOf       string
	Type          string
	Tool          string
	Target        string
	Ports         []int // 计划扫描的端口；空 = 仅常用端口
	Source        string
	IdemKey       string
	Status        string
	Progress      int
	Config        string
	ResultSummary string
	// ResultJSON 是**通用 JSON 产出**（0031，HTTP/API 节点批）：响应这种没有
	// 专属落点表的结构化产出走它。空 = 这次执行没有通用产出。字段契约不在这里
	// —— 下游引用按工具登记的字段表（tools.Spec.Output）对照，多键会当场点名。
	ResultJSON       string
	CommittedBatches int
	// TotalBatches 为 -1 表示"运行时才能确定"（库里是 NULL）。
	TotalBatches   int
	ResultComplete bool
	Error          string
	CreatedAt      string
	StartedAt      string
	FinishedAt     string
}

// ValidTaskSources 与设计方案 §7.3.4 的 tasks.source 注释一致。
// 注意：这是**落库口径**，与界面上的 7 类任务来源（R-4 定案）是两套：
// 界面按"谁发起的"分 7 类，库里按"从哪条通道进来"分 5 类。
var ValidTaskSources = []string{"ui", "ai", "mcp", "workflow", "scheduler"}

// NewTask 构造一条待入队任务。
//
// ⚠️ 新建任务的初始状态是 `pending`（等待中），**不会自动变成"运行中"** ——
// 执行器属 Phase 1，本期没做。界面如实显示"等待中"。
func NewTask(projectID, typ, tool, target, source string, ports []int) (TaskRow, *status.Error) {
	if strings.TrimSpace(projectID) == "" {
		return TaskRow{}, status.InvalidArgument("项目 id 不能为空")
	}
	if strings.TrimSpace(typ) == "" {
		return TaskRow{}, status.InvalidArgument("任务类型不能为空")
	}
	if strings.TrimSpace(tool) == "" {
		return TaskRow{}, status.InvalidArgument("工具不能为空")
	}
	if strings.TrimSpace(target) == "" {
		return TaskRow{}, status.InvalidArgument("目标不能为空")
	}
	if !contains(ValidTaskSources, source) {
		return TaskRow{}, status.InvalidArgument("任务来源不合法：%s（可选 %s）",
			source, strings.Join(ValidTaskSources, " / "))
	}
	return TaskRow{
		ID:           uuid.NewString(),
		ProjectID:    projectID,
		Type:         typ,
		Tool:         tool,
		Target:       target,
		Ports:        ports,
		Source:       source,
		Status:       "pending",
		TotalBatches: -1,
		CreatedAt:    time.Now().UTC().Format(time.RFC3339),
	}, nil
}

// CreateTaskTx 在事务里写入任务。
//
// 幂等键冲突时返回已有任务而不是报错 —— 这是"幂等"的用法：
// 调用方重发同一次提交，应该拿回同一个任务，而不是得到一个新任务或一个错误。
func (s *Store) CreateTaskTx(ctx context.Context, tx *sql.Tx, t TaskRow) error {
	portsJSON, err := marshalPorts(t.Ports)
	if err != nil {
		return err
	}
	totalBatches := any(nil)
	if t.TotalBatches >= 0 {
		totalBatches = t.TotalBatches
	}
	_, err = tx.ExecContext(ctx, `
		INSERT INTO tasks
		  (id, project_id, parent_task_id, retry_of, type, tool, target, ports, source,
		   idem_key, status, progress, config, result_summary,
		   committed_batches, total_batches, result_complete, error,
		   created_at, started_at, finished_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		t.ID, t.ProjectID, nullable(t.ParentTaskID), nullable(t.RetryOf), t.Type, t.Tool,
		t.Target, portsJSON, t.Source, nullable(t.IdemKey),
		t.Status, t.Progress, nullable(t.Config), nullable(t.ResultSummary),
		t.CommittedBatches, totalBatches, boolToInt(t.ResultComplete), nullable(t.Error),
		t.CreatedAt, nullable(t.StartedAt), nullable(t.FinishedAt))
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("同一项目下幂等键重复：%s", t.IdemKey)
		}
		return fmt.Errorf("写入任务失败: %w", err)
	}
	return nil
}

// CreateTask 自己开事务（仅供内部/测试使用）。
func (s *Store) CreateTask(ctx context.Context, t TaskRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateTaskTx(ctx, tx, t) })
}

const taskSelect = `SELECT id, project_id, COALESCE(parent_task_id,''), COALESCE(retry_of,''),
	type, tool, target, COALESCE(ports,''), source, COALESCE(idem_key,''),
	status, progress, COALESCE(config,''),
	COALESCE(result_summary,''), committed_batches, total_batches, result_complete,
	COALESCE(error,''), created_at, COALESCE(started_at,''), COALESCE(finished_at,''),
	COALESCE(result_json,'')
	FROM tasks`

// GetTask 按 id 读取。
func (s *Store) GetTask(ctx context.Context, id string) (TaskRow, *status.Error) {
	t, err := scanTask(s.reader.QueryRowContext(ctx, taskSelect+` WHERE id = ?`, id))
	if errors.Is(err, sql.ErrNoRows) {
		return TaskRow{}, status.NotFound("任务不存在：%s", id)
	}
	if err != nil {
		return TaskRow{}, status.Internal("读取任务失败: %v", err)
	}
	return t, nil
}

// GetTaskByIdemKey 按幂等键读取（存在则返回，不存在返回 NOT_FOUND）。
func (s *Store) GetTaskByIdemKey(ctx context.Context, projectID, idemKey string) (TaskRow, *status.Error) {
	t, err := scanTask(s.reader.QueryRowContext(ctx,
		taskSelect+` WHERE project_id = ? AND idem_key = ?`, projectID, idemKey))
	if errors.Is(err, sql.ErrNoRows) {
		return TaskRow{}, status.NotFound("没有命中幂等键的任务")
	}
	if err != nil {
		return TaskRow{}, status.Internal("按幂等键读取任务失败: %v", err)
	}
	return t, nil
}

// TaskFilter 是任务列表的查询条件。
type TaskFilter struct {
	ProjectID string
	Status    string
	Source    string
	Type      string
	Keyword   string
	Limit     int
	Offset    int
}

// ListTasks 返回符合条件的任务与总数。
func (s *Store) ListTasks(ctx context.Context, f TaskFilter) ([]TaskRow, int64, *status.Error) {
	where := []string{"1=1"}
	args := []any{}
	if f.ProjectID != "" {
		where = append(where, "project_id = ?")
		args = append(args, f.ProjectID)
	}
	if f.Status != "" {
		where = append(where, "status = ?")
		args = append(args, f.Status)
	}
	if f.Source != "" {
		where = append(where, "source = ?")
		args = append(args, f.Source)
	}
	if f.Type != "" {
		where = append(where, "type = ?")
		args = append(args, f.Type)
	}
	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(type LIKE ? OR tool LIKE ? OR target LIKE ? OR id LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like, like, like)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM tasks WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计任务数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		taskSelect+" WHERE "+cond+" ORDER BY created_at DESC LIMIT ? OFFSET ?",
		append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询任务列表失败: %v", err)
	}
	defer rows.Close()

	var out []TaskRow
	for rows.Next() {
		t, err := scanTask(rows)
		if err != nil {
			return nil, 0, status.Internal("解析任务行失败: %v", err)
		}
		out = append(out, t)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历任务列表失败: %v", err)
	}
	return out, total, nil
}

// UpdateTaskStatusTx 用比较并交换（CAS）改任务状态。
//
// `WHERE id = ? AND status = ?` 里的 from 是必需的，不是保险：
// 两个操作同时到达时（比如"取消"和"暂停"几乎同时点），
// 没有它就会出现"后到的把先到的覆盖掉"，任务最终停在一个没人要求过的状态上。
// 返回 affected=false 表示"状态已经不是我看到的那个了"，调用方应据此报冲突。
func (s *Store) UpdateTaskStatusTx(ctx context.Context, tx *sql.Tx, id, from, to string) (bool, error) {
	now := time.Now().UTC().Format(time.RFC3339)
	sets := "status = ?"
	args := []any{to}
	switch to {
	case "running":
		sets += ", started_at = COALESCE(started_at, ?)"
		args = append(args, now)
	case "succeeded", "failed", "cancelled", "interrupted", "scope_revoked":
		sets += ", finished_at = COALESCE(finished_at, ?)"
		args = append(args, now)
	}
	args = append(args, id, from)

	res, err := tx.ExecContext(ctx,
		"UPDATE tasks SET "+sets+" WHERE id = ? AND status = ?", args...)
	if err != nil {
		return false, fmt.Errorf("更新任务状态失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认任务状态更新失败: %w", err)
	}
	return n > 0, nil
}

// InterruptStaleTasks 把**上一次进程留下的**未完任务收成 interrupted（启动时调一次）。
//
// 为什么必须有：任务执行是内存 goroutine，进程一退出就没人接着跑了 ——
// 不收尾的话那些任务永远停在 running，界面上看着像"还在跑"，点取消也没人应。
// 与 `FailStaleRuns`（工作流运行）/ `FailStaleAgentRuns`（智能体运行）是**同一条
// 规矩的三份落实**（★ 2026-10-25「任务调度与控制批」补上任务这份）。
//
// ⚠️ **paused 也要收**：旧版「暂停」是幽灵动作（状态翻过去、没人执行、
// 恢复也只是翻状态），历史 paused 行同样永远到不了终态 —— 一并收成 interrupted。
// pending 不动：它本来就等使用者手动开始，重启不改变这个语义。
//
// 返回（收掉的条数, 任务 id 清单）—— id 供启动审计与日志如实报数（上限内全列）。
func (s *Store) InterruptStaleTasks(ctx context.Context) (int64, []string, error) {
	now := time.Now().UTC().Format(time.RFC3339)
	var (
		n   int64
		ids []string
	)
	werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx,
			`SELECT id FROM tasks WHERE status IN ('running','paused') ORDER BY id`)
		if err != nil {
			return fmt.Errorf("查询未完任务失败: %w", err)
		}
		for rows.Next() {
			var id string
			if err := rows.Scan(&id); err != nil {
				rows.Close()
				return fmt.Errorf("读取未完任务失败: %w", err)
			}
			ids = append(ids, id)
		}
		rows.Close()
		if err := rows.Err(); err != nil {
			return fmt.Errorf("遍历未完任务失败: %w", err)
		}
		if len(ids) == 0 {
			return nil
		}
		res, err := tx.ExecContext(ctx, `
			UPDATE tasks
			   SET status = 'interrupted',
			       result_summary = COALESCE(NULLIF(result_summary, ?), ?),
			       finished_at = COALESCE(finished_at, ?)
			 WHERE status IN ('running','paused')`,
			"", "核心在任务运行期间重启过，任务已中断收尾（痕迹保留）", now)
		if err != nil {
			return fmt.Errorf("收尾中断的任务失败: %w", err)
		}
		n, _ = res.RowsAffected()
		return nil
	})
	if werr != nil {
		return 0, nil, werr
	}
	return n, ids, nil
}

// CountTasksByStatus 返回全平台的任务状态计数（一次查询，避免 N+1）。
func (s *Store) CountTasksByStatus(ctx context.Context, projectID string) (map[string]int64, *status.Error) {
	q := `SELECT status, COUNT(*) FROM tasks`
	args := []any{}
	if projectID != "" {
		q += ` WHERE project_id = ?`
		args = append(args, projectID)
	}
	q += ` GROUP BY status`

	rows, err := s.reader.QueryContext(ctx, q, args...)
	if err != nil {
		return nil, status.Internal("统计任务状态失败: %v", err)
	}
	defer rows.Close()
	out := map[string]int64{}
	for rows.Next() {
		var st string
		var n int64
		if err := rows.Scan(&st, &n); err != nil {
			return nil, status.Internal("解析任务统计失败: %v", err)
		}
		out[st] = n
	}
	return out, nil
}

// ------------------------------------------------------------------ 内部

func scanTask(r rowScanner) (TaskRow, error) {
	var (
		t            TaskRow
		ports        string
		totalBatches sql.NullInt64
		complete     int
	)
	err := r.Scan(&t.ID, &t.ProjectID, &t.ParentTaskID, &t.RetryOf, &t.Type, &t.Tool,
		&t.Target, &ports, &t.Source, &t.IdemKey, &t.Status, &t.Progress,
		&t.Config, &t.ResultSummary, &t.CommittedBatches, &totalBatches, &complete,
		&t.Error, &t.CreatedAt, &t.StartedAt, &t.FinishedAt, &t.ResultJSON)
	if err != nil {
		return TaskRow{}, err
	}
	if t.Ports, err = unmarshalPorts(ports); err != nil {
		return TaskRow{}, err
	}
	if totalBatches.Valid {
		t.TotalBatches = int(totalBatches.Int64)
	} else {
		t.TotalBatches = -1
	}
	t.ResultComplete = complete == 1
	return t, nil
}

// ---------------------------------------------------------------- 小工具

func marshalPorts(ports []int) (any, error) {
	if len(ports) == 0 {
		return nil, nil // NULL = 仅常用端口（不是"不限端口"）
	}
	b, err := json.Marshal(ports)
	if err != nil {
		return nil, status.Internal("端口列表序列化失败: %v", err)
	}
	return string(b), nil
}

func unmarshalPorts(s string) ([]int, error) {
	if strings.TrimSpace(s) == "" {
		return nil, nil
	}
	var ports []int
	if err := json.Unmarshal([]byte(s), &ports); err != nil {
		return nil, fmt.Errorf("端口字段不是合法 JSON 数组: %w", err)
	}
	return ports, nil
}

func boolToInt(b bool) int {
	if b {
		return 1
	}
	return 0
}

// TaskConfigJSON 是写进 tasks.config 的任务参数（JSON）。
// 用它能看清"这条任务当时是按什么参数提交的"，也是参数哈希的比对对象。
func TaskConfigJSON(extra map[string]any) string {
	if len(extra) == 0 {
		return ""
	}
	b, err := json.Marshal(extra)
	if err != nil {
		return ""
	}
	return string(b)
}
