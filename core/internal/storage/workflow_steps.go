package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/workflow"
)

// WorkflowRunStep 是一次运行中的持久步骤事实。
type WorkflowRunStep struct {
	ID             string
	RunID          string
	NodeID         string
	InstanceKey    string
	ParentStepID   string
	IterationIndex *int
	Title          string
	Type           string
	Status         string
	Reason         string
	ErrorCode      string
	Error          string
	InputSources   string
	ResultSummary  string
	OutputJSON     string
	DecisionJSON   string
	PreviousNodeID string
	ResultOrigin   string
	OriginRunID    string
	OriginStepID   string
	OriginTime     string
	StartedAt      string
	FinishedAt     string
	DurationMS     int64
	CreatedAt      string
	UpdatedAt      string
}

type WorkflowStepTask struct {
	StepID            string
	TaskID            string
	Relation          string
	CancelRequestedAt string
	CancelResult      string
	CreatedAt         string
	UpdatedAt         string
}

const (
	StepResultCurrent = "current"
	StepResultReused  = "reused"
	StepTaskExecuted  = "executed"
	StepTaskReused    = "reused"
)

func NewWorkflowStep(runID, nodeID, instanceKey, title, typ string) WorkflowRunStep {
	now := time.Now().UTC().Format(time.RFC3339)
	return WorkflowRunStep{
		ID: uuid.NewString(), RunID: runID, NodeID: nodeID,
		InstanceKey: instanceKey, Title: title, Type: typ,
		Status: workflow.NodePending, ResultOrigin: StepResultCurrent,
		CreatedAt: now, UpdatedAt: now,
	}
}

func normalizeStepTimes(step *WorkflowRunStep) {
	now := time.Now().UTC().Format(time.RFC3339)
	if step.ID == "" {
		step.ID = uuid.NewString()
	}
	if step.InstanceKey == "" {
		step.InstanceKey = step.NodeID
	}
	if step.ResultOrigin == "" {
		step.ResultOrigin = StepResultCurrent
	}
	if step.CreatedAt == "" {
		step.CreatedAt = now
	}
	step.UpdatedAt = now
}

func (s *Store) InsertWorkflowRunStepTx(ctx context.Context, tx *sql.Tx, step WorkflowRunStep) error {
	if err := ensureWorkflowRunInScopeTx(ctx, tx, step.RunID); err != nil {
		return err
	}
	normalizeStepTimes(&step)
	_, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_run_steps
		  (id, run_id, node_id, instance_key, parent_step_id, iteration_index,
		   title, type, status, reason, error_code, error, input_sources,
		   result_summary, output_json, decision_json, previous_node_id,
		   result_origin, origin_run_id, origin_step_id, origin_time,
		   started_at, finished_at, duration_ms, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		step.ID, step.RunID, step.NodeID, step.InstanceKey, nullable(step.ParentStepID),
		nullableStepIndex(step.IterationIndex), step.Title, step.Type, step.Status,
		nullable(step.Reason), nullable(step.ErrorCode), nullable(step.Error),
		nullable(step.InputSources), nullable(step.ResultSummary), nullable(step.OutputJSON),
		nullable(step.DecisionJSON), nullable(step.PreviousNodeID), step.ResultOrigin,
		nullable(step.OriginRunID), nullable(step.OriginStepID), nullable(step.OriginTime),
		nullable(step.StartedAt), nullable(step.FinishedAt), step.DurationMS,
		step.CreatedAt, step.UpdatedAt)
	if err != nil {
		return fmt.Errorf("写入工作流步骤失败: %w", err)
	}
	return nil
}

func (s *Store) UpsertWorkflowRunStepTx(ctx context.Context, tx *sql.Tx, step WorkflowRunStep) error {
	if err := ensureWorkflowRunInScopeTx(ctx, tx, step.RunID); err != nil {
		return err
	}
	normalizeStepTimes(&step)
	_, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_run_steps
		  (id, run_id, node_id, instance_key, parent_step_id, iteration_index,
		   title, type, status, reason, error_code, error, input_sources,
		   result_summary, output_json, decision_json, previous_node_id,
		   result_origin, origin_run_id, origin_step_id, origin_time,
		   started_at, finished_at, duration_ms, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(run_id, instance_key) DO UPDATE SET
		  parent_step_id=excluded.parent_step_id,
		  iteration_index=excluded.iteration_index,
		  title=excluded.title, type=excluded.type, status=excluded.status,
		  reason=excluded.reason, error_code=excluded.error_code, error=excluded.error,
		  input_sources=excluded.input_sources, result_summary=excluded.result_summary,
		  output_json=excluded.output_json, decision_json=excluded.decision_json,
		  previous_node_id=excluded.previous_node_id,
		  started_at=excluded.started_at, finished_at=excluded.finished_at,
		  duration_ms=excluded.duration_ms, updated_at=excluded.updated_at`,
		step.ID, step.RunID, step.NodeID, step.InstanceKey, nullable(step.ParentStepID),
		nullableStepIndex(step.IterationIndex), step.Title, step.Type, step.Status,
		nullable(step.Reason), nullable(step.ErrorCode), nullable(step.Error),
		nullable(step.InputSources), nullable(step.ResultSummary), nullable(step.OutputJSON),
		nullable(step.DecisionJSON), nullable(step.PreviousNodeID), step.ResultOrigin,
		nullable(step.OriginRunID), nullable(step.OriginStepID), nullable(step.OriginTime),
		nullable(step.StartedAt), nullable(step.FinishedAt), step.DurationMS,
		step.CreatedAt, step.UpdatedAt)
	if err != nil {
		return fmt.Errorf("更新工作流步骤失败: %w", err)
	}
	return nil
}

func (s *Store) GetWorkflowRunStepByKey(
	ctx context.Context, tx *sql.Tx, runID, instanceKey string,
) (WorkflowRunStep, bool, error) {
	condition, scopeArgs, serr := projectColumnScope(ctx, "r.project_id")
	if serr != nil {
		return WorkflowRunStep{}, false, serr
	}
	args := append([]any{runID, instanceKey}, scopeArgs...)
	row := s.reader.QueryRowContext(ctx,
		workflowStepSelect+` WHERE s.run_id = ? AND s.instance_key = ?`+condition, args...)
	if tx != nil {
		row = tx.QueryRowContext(ctx,
			workflowStepSelect+` WHERE s.run_id = ? AND s.instance_key = ?`+condition, args...)
	}
	step, err := scanWorkflowStep(row)
	if errors.Is(err, sql.ErrNoRows) {
		return WorkflowRunStep{}, false, nil
	}
	if err != nil {
		return WorkflowRunStep{}, false, err
	}
	return step, true, nil
}

const workflowStepSelect = `SELECT s.id, s.run_id, s.node_id, s.instance_key,
	COALESCE(s.parent_step_id,''), s.iteration_index, s.title, s.type, s.status,
	COALESCE(s.reason,''), COALESCE(s.error_code,''), COALESCE(s.error,''),
	COALESCE(s.input_sources,''), COALESCE(s.result_summary,''), COALESCE(s.output_json,''),
	COALESCE(s.decision_json,''), COALESCE(s.previous_node_id,''), s.result_origin,
	COALESCE(s.origin_run_id,''), COALESCE(s.origin_step_id,''), COALESCE(s.origin_time,''),
	COALESCE(s.started_at,''), COALESCE(s.finished_at,''), s.duration_ms,
	s.created_at, s.updated_at FROM workflow_run_steps s
	JOIN workflow_runs r ON r.id = s.run_id`

func scanWorkflowStep(r rowScanner) (WorkflowRunStep, error) {
	var step WorkflowRunStep
	var iteration sql.NullInt64
	err := r.Scan(&step.ID, &step.RunID, &step.NodeID, &step.InstanceKey,
		&step.ParentStepID, &iteration, &step.Title, &step.Type, &step.Status,
		&step.Reason, &step.ErrorCode, &step.Error, &step.InputSources,
		&step.ResultSummary, &step.OutputJSON, &step.DecisionJSON, &step.PreviousNodeID,
		&step.ResultOrigin, &step.OriginRunID, &step.OriginStepID, &step.OriginTime,
		&step.StartedAt, &step.FinishedAt, &step.DurationMS, &step.CreatedAt, &step.UpdatedAt)
	if err != nil {
		return WorkflowRunStep{}, err
	}
	if iteration.Valid {
		value := int(iteration.Int64)
		step.IterationIndex = &value
	}
	return step, nil
}

func (s *Store) ListWorkflowRunSteps(ctx context.Context, runID string) ([]WorkflowRunStep, *status.Error) {
	condition, scopeArgs, serr := projectColumnScope(ctx, "r.project_id")
	if serr != nil {
		return nil, serr
	}
	rows, err := s.reader.QueryContext(ctx,
		workflowStepSelect+` WHERE s.run_id = ?`+condition+
			` ORDER BY s.created_at, s.instance_key`,
		append([]any{runID}, scopeArgs...)...)
	if err != nil {
		return nil, status.Internal("读取工作流步骤失败: %v", err)
	}
	defer rows.Close()
	var out []WorkflowRunStep
	for rows.Next() {
		step, err := scanWorkflowStep(rows)
		if err != nil {
			return nil, status.Internal("解析工作流步骤失败: %v", err)
		}
		out = append(out, step)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历工作流步骤失败: %v", err)
	}
	return out, nil
}

func (s *Store) ListWorkflowRunStepTasks(ctx context.Context, runID string) ([]WorkflowStepTask, *status.Error) {
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "r.project_id")
	if serr != nil {
		return nil, serr
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT l.step_id, l.task_id, l.relation,
		       COALESCE(l.cancel_requested_at,''), COALESCE(l.cancel_result,''),
		       l.created_at, l.updated_at
		  FROM workflow_run_step_tasks l
		  JOIN workflow_run_steps s ON s.id = l.step_id
		  JOIN workflow_runs r ON r.id = s.run_id
		 WHERE s.run_id = ?`+scopeCond+`
		 ORDER BY l.created_at, l.task_id`, append([]any{runID}, scopeArgs...)...)
	if err != nil {
		return nil, status.Internal("读取步骤任务关联失败: %v", err)
	}
	defer rows.Close()
	var out []WorkflowStepTask
	for rows.Next() {
		var link WorkflowStepTask
		if err := rows.Scan(&link.StepID, &link.TaskID, &link.Relation,
			&link.CancelRequestedAt, &link.CancelResult, &link.CreatedAt, &link.UpdatedAt); err != nil {
			return nil, status.Internal("解析步骤任务关联失败: %v", err)
		}
		out = append(out, link)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历步骤任务关联失败: %v", err)
	}
	return out, nil
}

func (s *Store) LinkWorkflowStepTaskTx(ctx context.Context, tx *sql.Tx, stepID, taskID, relation string) error {
	if serr := ensureWorkflowStepInScopeTx(ctx, tx, stepID); serr != nil {
		return serr
	}
	now := time.Now().UTC().Format(time.RFC3339)
	_, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_run_step_tasks
		  (step_id, task_id, relation, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?)
		ON CONFLICT(step_id, task_id, relation) DO UPDATE SET updated_at=excluded.updated_at`,
		stepID, taskID, relation, now, now)
	if err != nil {
		return fmt.Errorf("关联工作流步骤与任务失败: %w", err)
	}
	return nil
}

// ClaimWorkflowStepTaskCancel 原子地认领一次任务取消请求；返回 false 表示已请求过。
func (s *Store) ClaimWorkflowStepTaskCancel(
	ctx context.Context, tx *sql.Tx, stepID, taskID string,
) (bool, error) {
	if serr := ensureWorkflowStepInScopeTx(ctx, tx, stepID); serr != nil {
		return false, serr
	}
	now := time.Now().UTC().Format(time.RFC3339)
	res, err := tx.ExecContext(ctx, `
		UPDATE workflow_run_step_tasks
		   SET cancel_requested_at = ?, cancel_result = 'requesting', updated_at = ?
		 WHERE step_id = ? AND task_id = ? AND relation = 'executed'
		   AND cancel_requested_at IS NULL`,
		now, now, stepID, taskID)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *Store) SetWorkflowStepTaskCancelResult(
	ctx context.Context, tx *sql.Tx, stepID, taskID, result string,
) error {
	if serr := ensureWorkflowStepInScopeTx(ctx, tx, stepID); serr != nil {
		return serr
	}
	now := time.Now().UTC().Format(time.RFC3339)
	_, err := tx.ExecContext(ctx, `
		UPDATE workflow_run_step_tasks
		   SET cancel_result = ?, updated_at = ?
		 WHERE step_id = ? AND task_id = ? AND relation = 'executed'`,
		result, now, stepID, taskID)
	return err
}

func (s *Store) TransitionWorkflowRunStatus(
	ctx context.Context, id, from, to, errorJSON string,
) (bool, *status.Error) {
	now := time.Now().UTC().Format(time.RFC3339)
	condition, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	var changed bool
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx, `
			UPDATE workflow_runs
			   SET status = ?, error = COALESCE(?, error),
			       finished_at = CASE WHEN ? IN ('cancelled','stopped') THEN COALESCE(finished_at, ?) ELSE finished_at END
			 WHERE id = ? AND status = ?`+condition,
			append([]any{to, nullable(errorJSON), to, now, id, from}, scopeArgs...)...)
		if err != nil {
			return err
		}
		n, _ := res.RowsAffected()
		changed = n > 0
		return nil
	})
	if err != nil {
		return false, status.As(err)
	}
	return changed, nil
}

// FinishWorkflowRunWithStepsTx 为持久步骤运行写终态；node_states 只留给旧运行。
func (s *Store) FinishWorkflowRunWithStepsTx(
	ctx context.Context, tx *sql.Tx, id, to, output, errText string,
) (bool, error) {
	if !workflow.RunIsTerminal(to) {
		return false, fmt.Errorf("运行收尾必须是终态，收到 %s", to)
	}
	now := time.Now().UTC().Format(time.RFC3339)
	condition, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	res, err := tx.ExecContext(ctx, `
		UPDATE workflow_runs
		   SET status = ?, output = COALESCE(?, output), error = COALESCE(?, error),
		       finished_at = COALESCE(finished_at, ?)
		 WHERE id = ? AND status IN ('pending','running','cancelling')`+condition,
		append([]any{to, nullable(output), nullable(errText), now, id}, scopeArgs...)...)
	if err != nil {
		return false, err
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func nullableStepIndex(v *int) any {
	if v == nil {
		return nil
	}
	return *v
}

func ensureWorkflowRunInScopeTx(ctx context.Context, tx *sql.Tx, runID string) error {
	projectID, serr := scopeProjectID(ctx, "")
	if serr != nil {
		return serr
	}
	if projectID == "" {
		return nil
	}
	var exists int
	err := tx.QueryRowContext(ctx,
		`SELECT 1 FROM workflow_runs WHERE id = ? AND project_id = ?`,
		runID, projectID).Scan(&exists)
	if errors.Is(err, sql.ErrNoRows) {
		return status.ProjectObjectNotFound("当前项目内不存在")
	}
	if err != nil {
		return fmt.Errorf("确认工作流运行归属失败: %w", err)
	}
	return nil
}

func ensureWorkflowStepInScopeTx(
	ctx context.Context, tx *sql.Tx, stepID string,
) *status.Error {
	projectID, serr := scopeProjectID(ctx, "")
	if serr != nil {
		return serr
	}
	if projectID == "" {
		return nil
	}
	var exists int
	err := tx.QueryRowContext(ctx, `
		SELECT 1
		  FROM workflow_run_steps s
		  JOIN workflow_runs r ON r.id = s.run_id
		 WHERE s.id = ? AND r.project_id = ?`, stepID, projectID).Scan(&exists)
	if errors.Is(err, sql.ErrNoRows) {
		return status.ProjectObjectNotFound("当前项目内不存在")
	}
	if err != nil {
		return status.Internal("确认工作流步骤归属失败: %v", err)
	}
	return nil
}
