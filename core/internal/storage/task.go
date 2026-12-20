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
	// AttemptGroupID 是逻辑任务的稳定分组编号；一次实际执行是一行 Attempt。
	AttemptGroupID string
	AttemptNo      int
	PreviousTaskID string
	TriggerKind    string
	SpecHash       string
	// 授权与停止控制状态。授权状态与执行状态分开表达，停止只记录控制事实。
	AuthorizationDecisionID string
	ApprovalRequestID       string
	AuthorizationState      string
	AuthorizationReason     string
	StopRequestedAt         string
	StopConfirmedAt         string
	StopUnconfirmedAt       string
	StopReason              string
	StopState               string
	// 执行计划版本与步骤绑定；历史任务保持空串。
	PlanVersionID string
	PlanStepID    string
	// Origin 是结构化来源关系；历史任务升级前没有记录时 HasOrigin=false。
	Origin    TaskOriginRow
	HasOrigin bool

	// 授权展示派生用内部快照（不直接暴露，避免调用方误以为可回写）。
	authDecisionValue       string
	authReasonMessage       string
	authDecisionExpiresAt   string
	authDecisionSpecHash    string
	authDecisionTaskID      string
	authDecisionGroupID     string
	authDecisionAttemptNo   int
	baselineStatus          string
	baselineNotBefore       string
	baselineExpiresAt       string
	approvalStatus          string
	approvalExpiresAt       string
	approvalTaskID          string
	approvalSpecHash        string
	approvalAttemptNo       int
	authDecisionBaselineID  string
	authDecisionBaselineVer int
	PlanKey                 string
	PlanTitle               string
	PlanVersionNo           int
	PlanStatus              string
	PlanExpiresAt           string
	PlanBaselineID          string
	PlanBaselineVersion     int
	PlanContentHash         string
	PlanStepExists          string
	PlanStepKey             string
	PlanStepNo              int
	PlanStepTitle           string
	PlanStepAction          string
	PlanStepTool            string
	PlanStepTarget          string
	PlanStepSpecHash        string
	PlanStepContentHash     string
	CurrentBaselineID       string
	CurrentBaselineVersion  int
}

// TaskOriginRow 对应 task_origins 表；只存引用与短标签，不复制日志、正文或参数。
type TaskOriginRow struct {
	TaskID    string
	Channel   string
	RootRef   string
	ParentRef string
	ItemRef   string
	Label     string
	CreatedAt string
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
	id := uuid.NewString()
	return TaskRow{
		ID:             id,
		ProjectID:      projectID,
		Type:           typ,
		Tool:           tool,
		Target:         target,
		Ports:          ports,
		Source:         source,
		Status:         "pending",
		TotalBatches:   -1,
		CreatedAt:      time.Now().UTC().Format(time.RFC3339),
		AttemptGroupID: id,
		AttemptNo:      1,
		TriggerKind:    "initial",
	}, nil
}

// CreateTaskTx 在事务里写入任务。
//
// 幂等键冲突时返回已有任务而不是报错 —— 这是"幂等"的用法：
// 调用方重发同一次提交，应该拿回同一个任务，而不是得到一个新任务或一个错误。
func (s *Store) CreateTaskTx(ctx context.Context, tx *sql.Tx, t TaskRow) error {
	projectID, serr := scopeProjectID(ctx, t.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		t.ProjectID = projectID
	}
	if strings.TrimSpace(t.ProjectID) == "" {
		return status.InvalidArgument("任务必须绑定项目")
	}
	for field, reference := range map[string]string{
		"parent_task_id":   t.ParentTaskID,
		"retry_of":         t.RetryOf,
		"previous_task_id": t.PreviousTaskID,
	} {
		if reference == "" {
			continue
		}
		var referenceProject string
		err := tx.QueryRowContext(ctx,
			`SELECT project_id FROM tasks WHERE id = ?`, reference).Scan(&referenceProject)
		if errors.Is(err, sql.ErrNoRows) || (err == nil && referenceProject != t.ProjectID) {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		if err != nil {
			return fmt.Errorf("校验任务关联 %s 失败: %w", field, err)
		}
	}
	if t.PlanVersionID != "" {
		var planProject string
		err := tx.QueryRowContext(ctx,
			`SELECT project_id FROM execution_plans WHERE id = ?`,
			t.PlanVersionID).Scan(&planProject)
		if errors.Is(err, sql.ErrNoRows) || (err == nil && planProject != t.ProjectID) {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		if err != nil {
			return fmt.Errorf("校验任务执行计划归属失败: %w", err)
		}
		if t.PlanStepID != "" {
			var count int
			if err := tx.QueryRowContext(ctx, `
				SELECT COUNT(*) FROM execution_plan_steps
				 WHERE id = ? AND plan_id = ?`,
				t.PlanStepID, t.PlanVersionID).Scan(&count); err != nil {
				return fmt.Errorf("校验任务执行计划步骤失败: %w", err)
			}
			if count != 1 {
				return status.ProjectObjectNotFound("当前项目内不存在")
			}
		}
	} else if t.PlanStepID != "" {
		return status.InvalidArgument("任务指定计划步骤时必须同时指定计划版本")
	}
	portsJSON, err := marshalPorts(t.Ports)
	if err != nil {
		return err
	}
	if t.AttemptGroupID == "" {
		t.AttemptGroupID = t.ID
	}
	if t.AttemptNo <= 0 {
		t.AttemptNo = 1
	}
	if t.TriggerKind == "" {
		t.TriggerKind = "initial"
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
		   created_at, started_at, finished_at,
		   attempt_group_id, attempt_no, previous_task_id, trigger_kind, spec_hash,
		   authorization_decision_id, approval_request_id,
		   plan_version_id, plan_step_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
		        ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		t.ID, t.ProjectID, nullable(t.ParentTaskID), nullable(t.RetryOf), t.Type, t.Tool,
		t.Target, portsJSON, t.Source, nullable(t.IdemKey),
		t.Status, t.Progress, nullable(t.Config), nullable(t.ResultSummary),
		t.CommittedBatches, totalBatches, boolToInt(t.ResultComplete), nullable(t.Error),
		t.CreatedAt, nullable(t.StartedAt), nullable(t.FinishedAt),
		t.AttemptGroupID, t.AttemptNo, nullable(t.PreviousTaskID), t.TriggerKind, t.SpecHash,
		t.AuthorizationDecisionID, t.ApprovalRequestID,
		t.PlanVersionID, t.PlanStepID)
	if err != nil {
		if isUniqueViolation(err) {
			if strings.Contains(err.Error(), "idx_task_attempt_no") ||
				strings.Contains(err.Error(), "attempt_group_id") {
				return status.Conflict("同一任务组已存在相同尝试序号，请刷新后重试")
			}
			return status.AlreadyExists("同一项目下幂等键重复：%s", t.IdemKey)
		}
		return fmt.Errorf("写入任务失败: %w", err)
	}
	if t.HasOrigin {
		origin := t.Origin
		origin.TaskID = t.ID
		if origin.CreatedAt == "" {
			origin.CreatedAt = t.CreatedAt
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO task_origins
			  (task_id, channel, root_ref, parent_ref, item_ref, label, created_at)
			VALUES (?, ?, ?, ?, ?, ?, ?)`,
			t.ID, origin.Channel, origin.RootRef, origin.ParentRef,
			origin.ItemRef, origin.Label, origin.CreatedAt,
		); err != nil {
			return fmt.Errorf("写入任务来源失败: %w", err)
		}
	}
	if err := AppendTaskTransitionTx(ctx, tx, t.ID, "", t.Status, "created"); err != nil {
		return err
	}
	return nil
}

// CreateTask 自己开事务（仅供内部/测试使用）。
func (s *Store) CreateTask(ctx context.Context, t TaskRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateTaskTx(ctx, tx, t) })
}

const taskSelect = `SELECT t.id, t.project_id, COALESCE(t.parent_task_id,''), COALESCE(t.retry_of,''),
	t.type, t.tool, t.target, COALESCE(t.ports,''), t.source, COALESCE(t.idem_key,''),
	t.status, t.progress, COALESCE(t.config,''),
	COALESCE(t.result_summary,''), t.committed_batches, t.total_batches, t.result_complete,
	COALESCE(t.error,''), t.created_at, COALESCE(t.started_at,''), COALESCE(t.finished_at,''),
	COALESCE(t.result_json,''), t.attempt_group_id, t.attempt_no,
	COALESCE(t.previous_task_id,''), t.trigger_kind, t.spec_hash,
	COALESCE(o.channel,''), COALESCE(o.root_ref,''), COALESCE(o.parent_ref,''),
	COALESCE(o.item_ref,''), COALESCE(o.label,''), COALESCE(o.created_at,''),
	COALESCE(t.authorization_decision_id,''), COALESCE(t.approval_request_id,''),
	COALESCE(t.stop_requested_at,''), COALESCE(t.stop_confirmed_at,''),
	COALESCE(t.stop_unconfirmed_at,''), COALESCE(t.stop_reason,''),
	COALESCE(t.plan_version_id,''), COALESCE(t.plan_step_id,''),
	COALESCE(d.decision,''), COALESCE(d.reason_message,''),
	COALESCE(d.expires_at,''), COALESCE(d.spec_hash,''), COALESCE(d.task_id,''),
	COALESCE(d.attempt_group_id,''), COALESCE(d.attempt_no,0),
	COALESCE(d.baseline_id,''), COALESCE(d.baseline_version,0),
	COALESCE(b.status,''), COALESCE(b.not_before,''), COALESCE(b.expires_at,''),
	COALESCE(a.status,''), COALESCE(a.expires_at,''), COALESCE(a.task_id,''),
	COALESCE(a.spec_hash,''), COALESCE(a.attempt_no,0),
	COALESCE(p.plan_key,''), COALESCE(p.title,''), COALESCE(p.version,0), COALESCE(p.status,''),
	COALESCE(p.expires_at,''), COALESCE(p.baseline_id,''),
	COALESCE(p.baseline_version,0), COALESCE(p.content_hash,''),
	COALESCE(s.id,''), COALESCE(s.step_key,''), COALESCE(s.step_no,0),
	COALESCE(s.title,''), COALESCE(s.action,''), COALESCE(s.tool_id,''),
	COALESCE(s.target,''), COALESCE(s.spec_hash,''), COALESCE(s.content_hash,''),
	COALESCE(cur.id,''), COALESCE(cur.version,0)
	FROM tasks t
	LEFT JOIN task_origins o ON o.task_id = t.id
	LEFT JOIN authorization_decisions d
	  ON d.id = t.authorization_decision_id AND d.project_id = t.project_id
	LEFT JOIN authorization_baselines b
	  ON b.id = d.baseline_id AND b.project_id = t.project_id
	LEFT JOIN approval_requests a
	  ON a.id = t.approval_request_id AND a.project_id = t.project_id
	LEFT JOIN execution_plans p
	  ON p.id = t.plan_version_id AND p.project_id = t.project_id
	LEFT JOIN execution_plan_steps s
	  ON s.id = t.plan_step_id AND s.plan_id = p.id
	LEFT JOIN authorization_baselines cur
	  ON cur.project_id = t.project_id AND cur.status = 'active'`

// GetTask 按 id 读取。
func (s *Store) GetTask(ctx context.Context, id string) (TaskRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return TaskRow{}, serr
	}
	query := taskSelect + ` WHERE t.id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	t, err := scanTask(s.reader.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return TaskRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return TaskRow{}, status.NotFound("任务不存在：%s", id)
	}
	if err != nil {
		return TaskRow{}, status.Internal("读取任务失败: %v", err)
	}
	return t, nil
}

// GetTaskTx 在调用方事务里读取任务（含来源），供派生与防并发分支判断。
func (s *Store) GetTaskTx(ctx context.Context, tx *sql.Tx, id string) (TaskRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return TaskRow{}, serr
	}
	query := taskSelect + ` WHERE t.id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	t, err := scanTask(tx.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return TaskRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return TaskRow{}, status.NotFound("任务不存在：%s", id)
	}
	if err != nil {
		return TaskRow{}, status.Internal("读取任务失败: %v", err)
	}
	return t, nil
}

// GetTaskByIdemKey 按幂等键读取（存在则返回，不存在返回 NOT_FOUND）。
func (s *Store) GetTaskByIdemKey(ctx context.Context, projectID, idemKey string) (TaskRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return TaskRow{}, serr
	}
	t, err := scanTask(s.reader.QueryRowContext(ctx,
		taskSelect+` WHERE t.project_id = ? AND t.idem_key = ?`, projectID, idemKey))
	if errors.Is(err, sql.ErrNoRows) {
		return TaskRow{}, status.NotFound("没有命中幂等键的任务")
	}
	if err != nil {
		return TaskRow{}, status.Internal("按幂等键读取任务失败: %v", err)
	}
	return t, nil
}

// GetTaskByIdemKeyTx 在写事务里做幂等回查，避免并发请求把“同一操作”误判成冲突。
func (s *Store) GetTaskByIdemKeyTx(
	ctx context.Context, tx *sql.Tx, projectID, idemKey string,
) (TaskRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return TaskRow{}, serr
	}
	t, err := scanTask(tx.QueryRowContext(ctx,
		taskSelect+` WHERE t.project_id = ? AND t.idem_key = ?`, projectID, idemKey))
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
	ProjectID       string
	Status          string
	Statuses        []string
	Source          string
	Type            string
	Keyword         string
	Limit           int
	Offset          int
	CursorCreatedAt string
	CursorID        string
}

// ListTasks 返回符合条件的任务与总数。
func (s *Store) ListTasks(ctx context.Context, f TaskFilter) ([]TaskRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, f.ProjectID)
	if serr != nil {
		return nil, 0, serr
	}
	f.ProjectID = projectID
	where := []string{"1=1"}
	args := []any{}
	if f.ProjectID != "" {
		where = append(where, "t.project_id = ?")
		args = append(args, f.ProjectID)
	}
	if len(f.Statuses) > 0 {
		placeholders := make([]string, 0, len(f.Statuses))
		for _, st := range f.Statuses {
			placeholders = append(placeholders, "?")
			args = append(args, st)
		}
		where = append(where, "t.status IN ("+strings.Join(placeholders, ",")+")")
	} else if f.Status != "" {
		where = append(where, "t.status = ?")
		args = append(args, f.Status)
	}
	if f.Source != "" {
		where = append(where, "t.source = ?")
		args = append(args, f.Source)
	}
	if f.Type != "" {
		where = append(where, "t.type = ?")
		args = append(args, f.Type)
	}
	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(t.type LIKE ? OR t.tool LIKE ? OR t.target LIKE ? OR t.id LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like, like, like)
	}
	baseCond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM tasks t WHERE "+baseCond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计任务数失败: %v", err)
	}

	keyset := f.CursorCreatedAt != "" && f.CursorID != ""
	cond := baseCond
	queryArgs := append([]any{}, args...)
	if keyset {
		cond += " AND (t.created_at < ? OR (t.created_at = ? AND t.id < ?))"
		queryArgs = append(queryArgs,
			f.CursorCreatedAt, f.CursorCreatedAt, f.CursorID)
	}
	limit := f.Limit
	if limit <= 0 || limit > 201 {
		limit = 50
	}
	query := taskSelect + " WHERE " + cond +
		" ORDER BY t.created_at DESC, t.id DESC LIMIT ?"
	queryArgs = append(queryArgs, limit)
	if !keyset {
		query += " OFFSET ?"
		queryArgs = append(queryArgs, f.Offset)
	}
	rows, err := s.reader.QueryContext(ctx, query, queryArgs...)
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
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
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
	where := "WHERE id = ? AND status = ?"
	if projectID != "" {
		where += " AND project_id = ?"
		args = append(args, projectID)
	}

	res, err := tx.ExecContext(ctx,
		"UPDATE tasks SET "+sets+" "+where, args...)
	if err != nil {
		return false, fmt.Errorf("更新任务状态失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认任务状态更新失败: %w", err)
	}
	if n > 0 {
		if err := AppendTaskTransitionTx(ctx, tx, id, from, to, "status_changed"); err != nil {
			return false, fmt.Errorf("记录任务状态变化失败: %w", err)
		}
		return true, nil
	}
	if projectID != "" {
		var exists bool
		if err := tx.QueryRowContext(ctx,
			`SELECT EXISTS(SELECT 1 FROM tasks WHERE id = ? AND project_id = ?)`,
			id, projectID,
		).Scan(&exists); err != nil {
			return false, fmt.Errorf("确认项目内任务是否存在失败: %w", err)
		}
		if !exists {
			return false, status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	return false, nil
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
		cur = map[string]string{}
	)
	werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx,
			`SELECT id, status FROM tasks WHERE status IN ('running','finalizing','paused') ORDER BY id`)
		if err != nil {
			return fmt.Errorf("查询未完任务失败: %w", err)
		}
		for rows.Next() {
			var id string
			var st string
			if err := rows.Scan(&id, &st); err != nil {
				rows.Close()
				return fmt.Errorf("读取未完任务失败: %w", err)
			}
			ids = append(ids, id)
			cur[id] = st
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
			       error = COALESCE(error, ?),
			       finished_at = COALESCE(finished_at, ?),
			       stop_unconfirmed_at = CASE
			         WHEN stop_requested_at <> '' AND stop_confirmed_at = ''
			              AND stop_unconfirmed_at = '' THEN ?
			         ELSE stop_unconfirmed_at END
			 WHERE status IN ('running','finalizing','paused')`,
			"", "核心在任务运行期间重启过，任务已中断收尾（痕迹保留）",
			`{"code":"interrupted","message":"核心在任务运行期间重启过，任务已中断收尾（痕迹保留）","details":""}`,
			now, now)
		if err != nil {
			return fmt.Errorf("收尾中断的任务失败: %w", err)
		}
		n, _ = res.RowsAffected()
		for _, id := range ids {
			if err := AppendTaskTransitionTx(
				ctx, tx, id, cur[id], "interrupted", "startup_interrupted",
			); err != nil {
				return fmt.Errorf("记录中断任务状态失败: %w", err)
			}
		}
		return nil
	})
	if werr != nil {
		return 0, nil, werr
	}
	return n, ids, nil
}

// CountTasksByStatus 返回全平台的任务状态计数（一次查询，避免 N+1）。
func (s *Store) CountTasksByStatus(ctx context.Context, projectID string) (map[string]int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	if projectID == "" {
		return nil, status.ProjectScopeRequired("任务状态统计必须绑定项目")
	}
	q := `SELECT status, COUNT(*) FROM tasks WHERE project_id = ? GROUP BY status`

	rows, err := s.reader.QueryContext(ctx, q, projectID)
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
		&t.Error, &t.CreatedAt, &t.StartedAt, &t.FinishedAt, &t.ResultJSON,
		&t.AttemptGroupID, &t.AttemptNo, &t.PreviousTaskID, &t.TriggerKind, &t.SpecHash,
		&t.Origin.Channel, &t.Origin.RootRef, &t.Origin.ParentRef,
		&t.Origin.ItemRef, &t.Origin.Label, &t.Origin.CreatedAt,
		&t.AuthorizationDecisionID, &t.ApprovalRequestID,
		&t.StopRequestedAt, &t.StopConfirmedAt, &t.StopUnconfirmedAt, &t.StopReason,
		&t.PlanVersionID, &t.PlanStepID,
		&t.authDecisionValue, &t.authReasonMessage, &t.authDecisionExpiresAt,
		&t.authDecisionSpecHash, &t.authDecisionTaskID, &t.authDecisionGroupID,
		&t.authDecisionAttemptNo, &t.authDecisionBaselineID, &t.authDecisionBaselineVer,
		&t.baselineStatus, &t.baselineNotBefore,
		&t.baselineExpiresAt, &t.approvalStatus, &t.approvalExpiresAt,
		&t.approvalTaskID, &t.approvalSpecHash, &t.approvalAttemptNo,
		&t.PlanKey, &t.PlanTitle, &t.PlanVersionNo, &t.PlanStatus, &t.PlanExpiresAt,
		&t.PlanBaselineID, &t.PlanBaselineVersion, &t.PlanContentHash,
		&t.PlanStepExists, &t.PlanStepKey, &t.PlanStepNo, &t.PlanStepTitle,
		&t.PlanStepAction, &t.PlanStepTool, &t.PlanStepTarget,
		&t.PlanStepSpecHash, &t.PlanStepContentHash,
		&t.CurrentBaselineID, &t.CurrentBaselineVersion)
	if err != nil {
		return TaskRow{}, err
	}
	if t.Origin.Channel != "" {
		t.Origin.TaskID = t.ID
		t.HasOrigin = true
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
	deriveTaskAuthorizationState(&t, time.Now().UTC())
	t.StopState = deriveTaskStopState(t)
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
