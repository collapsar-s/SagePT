package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// 能力执行幂等状态。running 是占位态；其余均为可重放的终态。
const (
	CapabilityExecutionRunning   = "running"
	CapabilityExecutionSucceeded = "succeeded"
	CapabilityExecutionFailed    = "failed"
	CapabilityExecutionCancelled = "cancelled"
	CapabilityExecutionTimeout   = "timeout"
)

// CapabilityExecutionRow 是统一能力入口的幂等占位/结果账本。
// 只记录模型会话发起的写或执行能力；只读能力不写这张表。
type CapabilityExecutionRow struct {
	IdempotencyKey string
	CapabilityID   string
	Operation      string
	SessionID      string
	ProjectID      string
	UserMessageID  string
	ArgsHash       string
	Status         string
	ResultJSON     string
	BusinessRef    string
	ErrorMessage   string
	ErrorCode      int
	StartedAtMS    int64
	StartedAt      string
	FinishedAt     string
}

const capabilityExecutionSelect = `SELECT idempotency_key, capability_id, operation,
	session_id, COALESCE(project_id,''), user_message_id, args_hash, status,
	COALESCE(result_json,''), COALESCE(business_ref,''), COALESCE(error_message,''),
	COALESCE(error_code,0), started_at_ms, started_at, COALESCE(finished_at,'')
	FROM ai_capability_executions`

// ClaimCapabilityExecution 原子占用一次写/执行能力。
//
// 返回 claimed=true：调用方拿到新的（或已接管超时滞留的）running 占位，应执行。
// 返回 claimed=false：调用方拿到已有记录；终态应重放，running 应拒绝并发重复。
// staleBefore 之外的 running 视为进程中断遗留，可由本次请求接管。
func (s *Store) ClaimCapabilityExecution(
	ctx context.Context, row CapabilityExecutionRow, staleBefore time.Time,
) (CapabilityExecutionRow, bool, *status.Error) {
	projectID, serr := scopeProjectID(ctx, row.ProjectID)
	if serr != nil {
		return CapabilityExecutionRow{}, false, serr
	}
	if projectID != "" {
		row.ProjectID = projectID
	}
	if row.ProjectID == "" {
		return CapabilityExecutionRow{}, false, status.InvalidArgument("能力执行必须绑定项目")
	}
	now := time.Now().UTC()
	if row.StartedAtMS == 0 {
		row.StartedAtMS = now.UnixMilli()
	}
	if row.StartedAt == "" {
		row.StartedAt = now.Format(time.RFC3339Nano)
	}

	var existing CapabilityExecutionRow
	var claimed bool
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		found, err := scanCapabilityExecution(tx.QueryRowContext(ctx,
			capabilityExecutionSelect+` WHERE idempotency_key = ? AND project_id = ?`,
			row.IdempotencyKey, row.ProjectID))
		switch {
		case errors.Is(err, sql.ErrNoRows):
			_, ierr := tx.ExecContext(ctx, `
				INSERT INTO ai_capability_executions
				  (idempotency_key, capability_id, operation, session_id, project_id,
				   user_message_id, args_hash, status, started_at_ms, started_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
				row.IdempotencyKey, row.CapabilityID, row.Operation, row.SessionID,
				nullable(row.ProjectID), row.UserMessageID, row.ArgsHash,
				CapabilityExecutionRunning, row.StartedAtMS, row.StartedAt)
			if ierr != nil {
				return fmt.Errorf("写入能力幂等占位失败: %w", ierr)
			}
			existing = row
			claimed = true
			return nil
		case err != nil:
			return fmt.Errorf("读取能力幂等记录失败: %w", err)
		}

		if found.Status == CapabilityExecutionRunning &&
			found.StartedAtMS < staleBefore.UnixMilli() {
			res, uerr := tx.ExecContext(ctx, `
				UPDATE ai_capability_executions
				   SET capability_id = ?, operation = ?, session_id = ?, project_id = ?,
				       user_message_id = ?, args_hash = ?, started_at_ms = ?,
				       started_at = ?, finished_at = NULL, result_json = NULL,
				       business_ref = '', error_message = '', error_code = 0
				 WHERE idempotency_key = ? AND status = 'running'
				   AND project_id = ? AND started_at_ms = ?`,
				row.CapabilityID, row.Operation, row.SessionID, nullable(row.ProjectID),
				row.UserMessageID, row.ArgsHash, row.StartedAtMS, row.StartedAt,
				row.IdempotencyKey, row.ProjectID, found.StartedAtMS)
			if uerr != nil {
				return fmt.Errorf("接管滞留能力幂等占位失败: %w", uerr)
			}
			n, rerr := res.RowsAffected()
			if rerr != nil {
				return fmt.Errorf("读取能力幂等接管结果失败: %w", rerr)
			}
			if n == 1 {
				existing = row
				claimed = true
				return nil
			}
			// 另一个请求先接管了：回读它写下的 running 记录。
			existing, err = scanCapabilityExecution(tx.QueryRowContext(ctx,
				capabilityExecutionSelect+` WHERE idempotency_key = ? AND project_id = ?`,
				row.IdempotencyKey, row.ProjectID))
			if err != nil {
				return fmt.Errorf("回读并发能力幂等记录失败: %w", err)
			}
			return nil
		}
		existing = found
		return nil
	})
	if err != nil {
		return CapabilityExecutionRow{}, false, status.Internal("%v", err)
	}
	return existing, claimed, nil
}

// CompleteCapabilityExecution 收口幂等记录。只更新仍处于 running 的行；
// 返回 false 表示占位已被其他请求接管，调用方不能把旧结果覆盖上去。
func (s *Store) CompleteCapabilityExecution(
	ctx context.Context, key, executionStatus, resultJSON, businessRef,
	errorMessage string, errorCode int,
) (bool, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	now := time.Now().UTC()
	var affected int64
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		query := `UPDATE ai_capability_executions
			   SET status = ?, result_json = ?, business_ref = ?, error_message = ?,
			       error_code = ?, finished_at = ?
			 WHERE idempotency_key = ? AND status = 'running'`
		args := []any{executionStatus, nullableText(resultJSON), businessRef,
			errorMessage, errorCode, now.Format(time.RFC3339Nano), key}
		if projectID != "" {
			query += ` AND project_id = ?`
			args = append(args, projectID)
		}
		res, err := tx.ExecContext(ctx, query, args...)
		if err != nil {
			return err
		}
		affected, err = res.RowsAffected()
		return err
	})
	if err != nil {
		return false, status.Internal("收口能力幂等记录失败: %v", err)
	}
	return affected == 1, nil
}

// ReleaseCapabilityExecution 仅释放尚未执行的 running 占位。
// 用于预算、审计等执行前拒绝：让同一请求在条件修复后可以重新尝试。
func (s *Store) ReleaseCapabilityExecution(ctx context.Context, key string) *status.Error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	query := `DELETE FROM ai_capability_executions
		  WHERE idempotency_key = ? AND status = 'running'`
	args := []any{key}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	if _, err := s.writer.ExecContext(ctx, query, args...); err != nil {
		return status.Internal("释放能力幂等占位失败: %v", err)
	}
	return nil
}

func scanCapabilityExecution(row rowScanner) (CapabilityExecutionRow, error) {
	var out CapabilityExecutionRow
	err := row.Scan(
		&out.IdempotencyKey, &out.CapabilityID, &out.Operation, &out.SessionID,
		&out.ProjectID, &out.UserMessageID, &out.ArgsHash, &out.Status,
		&out.ResultJSON, &out.BusinessRef, &out.ErrorMessage, &out.ErrorCode,
		&out.StartedAtMS, &out.StartedAt, &out.FinishedAt)
	return out, err
}

func nullableText(value string) any {
	if value == "" {
		return nil
	}
	return value
}
