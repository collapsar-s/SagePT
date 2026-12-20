package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

const (
	RetryJobScheduled = "scheduled"
	RetryJobClaimed   = "claimed"
	RetryJobDone      = "done"
	RetryJobSkipped   = "skipped"
	RetryJobFailed    = "failed"
)

// RetryTimeLayout 使用固定宽度的 UTC 纳秒表示，保证 SQLite 文本比较与时间顺序一致。
const RetryTimeLayout = "2006-01-02T15:04:05.000000000Z"

func FormatRetryTime(t time.Time) string {
	return t.UTC().Format(RetryTimeLayout)
}

type TaskRetryJobRow struct {
	ID             string
	ProjectID      string
	OriginTaskID   string
	AttemptGroupID string
	RetryRound     int
	DueAt          string
	Status         string
	ClaimUntil     string
	IdemKey        string
	DerivedTaskID  string
	LastError      string
	CreatedAt      string
	UpdatedAt      string
}

func (s *Store) ScheduleTaskRetryTx(
	ctx context.Context, tx *sql.Tx, job TaskRetryJobRow,
) (bool, error) {
	if job.ID == "" {
		job.ID = uuid.NewString()
	}
	now := FormatRetryTime(time.Now())
	if job.Status == "" {
		job.Status = RetryJobScheduled
	}
	if job.CreatedAt == "" {
		job.CreatedAt = now
	}
	if job.UpdatedAt == "" {
		job.UpdatedAt = now
	}
	if job.RetryRound <= 0 || job.OriginTaskID == "" || job.AttemptGroupID == "" {
		return false, fmt.Errorf("自动重试任务缺少来源或轮次")
	}
	var taskProject string
	err := tx.QueryRowContext(ctx,
		`SELECT project_id FROM tasks WHERE id = ?`, job.OriginTaskID).Scan(&taskProject)
	if errors.Is(err, sql.ErrNoRows) {
		return false, status.ProjectObjectNotFound("当前项目内不存在")
	}
	if err != nil {
		return false, fmt.Errorf("读取自动重试来源任务归属失败: %w", err)
	}
	projectID, serr := scopeProjectID(ctx, job.ProjectID)
	if serr != nil {
		return false, serr
	}
	if projectID != "" && projectID != taskProject {
		return false, status.ProjectObjectNotFound("当前项目内不存在")
	}
	job.ProjectID = taskProject
	res, err := tx.ExecContext(ctx, `
		INSERT INTO task_retry_jobs
		  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at, status,
		   claim_until, idem_key, derived_task_id, last_error, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, ?, ?)
		ON CONFLICT DO NOTHING`,
		job.ID, job.ProjectID, job.OriginTaskID, job.AttemptGroupID, job.RetryRound, job.DueAt,
		job.Status, job.IdemKey, job.LastError, job.CreatedAt, job.UpdatedAt,
	)
	if err != nil {
		return false, fmt.Errorf("写入自动重试任务失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认自动重试任务写入失败: %w", err)
	}
	return n > 0, nil
}

func scanTaskRetryJob(r rowScanner) (TaskRetryJobRow, error) {
	var job TaskRetryJobRow
	err := r.Scan(
		&job.ID, &job.ProjectID, &job.OriginTaskID, &job.AttemptGroupID, &job.RetryRound,
		&job.DueAt, &job.Status, &job.ClaimUntil, &job.IdemKey,
		&job.DerivedTaskID, &job.LastError, &job.CreatedAt, &job.UpdatedAt,
	)
	return job, err
}

const taskRetryJobSelect = `SELECT id, project_id, origin_task_id, attempt_group_id, retry_round,
	due_at, status, COALESCE(claim_until,''), idem_key,
	COALESCE(derived_task_id,''), last_error, created_at, updated_at
	FROM task_retry_jobs`

func (s *Store) GetTaskRetryJob(ctx context.Context, id string) (TaskRetryJobRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return TaskRetryJobRow{}, serr
	}
	query := taskRetryJobSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	job, err := scanTaskRetryJob(s.reader.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return TaskRetryJobRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return TaskRetryJobRow{}, status.NotFound("自动重试任务不存在：%s", id)
	}
	if err != nil {
		return TaskRetryJobRow{}, status.Internal("读取自动重试任务失败: %v", err)
	}
	return job, nil
}

// ListTaskRetryJobs 按来源任务列出自动重试任务（供验证与诊断）。
func (s *Store) ListTaskRetryJobs(
	ctx context.Context, originTaskID string,
) ([]TaskRetryJobRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := taskRetryJobSelect + ` WHERE origin_task_id = ?`
	args := []any{originTaskID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY retry_round ASC`
	rows, err := s.reader.QueryContext(ctx,
		query, args...)
	if err != nil {
		return nil, status.Internal("读取自动重试任务失败: %v", err)
	}
	defer rows.Close()
	out := []TaskRetryJobRow{}
	for rows.Next() {
		job, serr := scanTaskRetryJob(rows)
		if serr != nil {
			return nil, status.Internal("解析自动重试任务失败: %v", serr)
		}
		out = append(out, job)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历自动重试任务失败: %v", err)
	}
	return out, nil
}

// ClaimDueTaskRetryJobs 原子领取到期或租约过期的自动重试任务。
func (s *Store) ClaimDueTaskRetryJobs(
	ctx context.Context, now time.Time, lease time.Duration, limit int,
) ([]TaskRetryJobRow, error) {
	if limit <= 0 {
		limit = 20
	}
	nowText := FormatRetryTime(now)
	claimUntil := FormatRetryTime(now.Add(lease))
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	var claimed []TaskRetryJobRow
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		query := `
			SELECT id, project_id, origin_task_id, attempt_group_id, retry_round, due_at, status,
			       COALESCE(claim_until,''), idem_key, COALESCE(derived_task_id,''),
			       last_error, created_at, updated_at
			  FROM task_retry_jobs
			 WHERE (status = 'scheduled' AND due_at <= ?)
			    OR (status = 'claimed' AND claim_until IS NOT NULL AND claim_until <= ?)`
		args := []any{nowText, nowText}
		if projectID != "" {
			query += ` AND project_id = ?`
			args = append(args, projectID)
		}
		query += ` ORDER BY due_at ASC, id ASC LIMIT ?`
		args = append(args, limit)
		rows, err := tx.QueryContext(ctx, query, args...)
		if err != nil {
			return err
		}
		var candidates []TaskRetryJobRow
		for rows.Next() {
			job, serr := scanTaskRetryJob(rows)
			if serr != nil {
				rows.Close()
				return serr
			}
			candidates = append(candidates, job)
		}
		rows.Close()
		if err := rows.Err(); err != nil {
			return err
		}
		for _, job := range candidates {
			update := `
				UPDATE task_retry_jobs
				   SET status = 'claimed', claim_until = ?, updated_at = ?
				 WHERE id = ?
				   AND ((status = 'scheduled' AND due_at <= ?)
				        OR (status = 'claimed' AND claim_until IS NOT NULL
				            AND claim_until <= ?))`
			args := []any{claimUntil, nowText, job.ID, nowText, nowText}
			if projectID != "" {
				update += ` AND project_id = ?`
				args = append(args, projectID)
			}
			res, err := tx.ExecContext(ctx, update, args...)
			if err != nil {
				return err
			}
			n, _ := res.RowsAffected()
			if n == 0 {
				continue
			}
			job.Status = RetryJobClaimed
			job.ClaimUntil = claimUntil
			job.UpdatedAt = nowText
			claimed = append(claimed, job)
		}
		return nil
	})
	if err != nil {
		return nil, fmt.Errorf("领取自动重试任务失败: %w", err)
	}
	return claimed, nil
}

// ResetClaimedTaskRetryJobs 在启动时释放上一进程留下的租约；实际是否派生仍由
// 处理逻辑复核，重复领取不会重复建尝试。
func (s *Store) ResetClaimedTaskRetryJobs(ctx context.Context, now time.Time) error {
	nowText := FormatRetryTime(now)
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := tx.ExecContext(ctx, `
			UPDATE task_retry_jobs
			   SET status = 'scheduled', claim_until = NULL, updated_at = ?
			 WHERE status = 'claimed'`, nowText)
		return err
	})
}

func (s *Store) CompleteTaskRetryJobTx(
	ctx context.Context, tx *sql.Tx, id, derivedTaskID string,
) error {
	now := FormatRetryTime(time.Now())
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	res, err := tx.ExecContext(ctx, `
		UPDATE task_retry_jobs
		   SET status = 'done', derived_task_id = ?, claim_until = NULL,
		       last_error = '', updated_at = ?
		 WHERE id = ?`+scopeCond,
		append([]any{derivedTaskID, now, id}, scopeArgs...)...)
	if err != nil {
		return fmt.Errorf("完成自动重试任务失败: %w", err)
	}
	n, _ := res.RowsAffected()
	if n == 0 {
		return fmt.Errorf("自动重试任务不存在：%s", id)
	}
	return nil
}

func (s *Store) SkipTaskRetryJob(ctx context.Context, id, reason string) error {
	now := FormatRetryTime(time.Now())
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := tx.ExecContext(ctx, `
			UPDATE task_retry_jobs
			   SET status = 'skipped', claim_until = NULL, last_error = ?, updated_at = ?
			 WHERE id = ?`+scopeCond,
			append([]any{reason, now, id}, scopeArgs...)...)
		return err
	})
}

func (s *Store) FailTaskRetryJob(ctx context.Context, id, reason string) error {
	now := FormatRetryTime(time.Now())
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := tx.ExecContext(ctx, `
			UPDATE task_retry_jobs
			   SET status = 'failed', claim_until = NULL, last_error = ?, updated_at = ?
			 WHERE id = ?`+scopeCond,
			append([]any{reason, now, id}, scopeArgs...)...)
		return err
	})
}

// SkipScheduledRetryJobsForOriginTx 在人工重试/重新执行落库时同步取消旧自动重试。
func (s *Store) SkipScheduledRetryJobsForOriginTx(
	ctx context.Context, tx *sql.Tx, originTaskID, reason string,
) error {
	now := FormatRetryTime(time.Now())
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	_, err := tx.ExecContext(ctx, `
		UPDATE task_retry_jobs
		   SET status = 'skipped', claim_until = NULL, last_error = ?, updated_at = ?
		 WHERE origin_task_id = ? AND status = 'scheduled'`+scopeCond,
		append([]any{reason, now, originTaskID}, scopeArgs...)...)
	if err != nil {
		return fmt.Errorf("取消旧自动重试任务失败: %w", err)
	}
	return nil
}

// ProjectStatusTx 在写事务里复核项目状态，避免自动重试与归档并发时越过归档边界。
func (s *Store) ProjectStatusTx(
	ctx context.Context, tx *sql.Tx, projectID string,
) (string, error) {
	var statusValue string
	err := tx.QueryRowContext(ctx,
		`SELECT status FROM projects WHERE id = ?`, projectID).Scan(&statusValue)
	if errors.Is(err, sql.ErrNoRows) {
		return "", fmt.Errorf("项目不存在：%s", projectID)
	}
	return statusValue, err
}

// SettingValueTx 在写事务里读取工具登记等策略配置。
func (s *Store) SettingValueTx(
	ctx context.Context, tx *sql.Tx, key string,
) (string, bool, error) {
	var value string
	err := tx.QueryRowContext(ctx,
		`SELECT value FROM settings WHERE key = ?`, key).Scan(&value)
	if errors.Is(err, sql.ErrNoRows) {
		return "", false, nil
	}
	if err != nil {
		return "", false, err
	}
	return value, true, nil
}
