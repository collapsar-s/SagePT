package storage

import (
	"context"
	"database/sql"
	"fmt"

	"github.com/sagept/sagept/core/internal/status"
)

// ListTaskAttempts 返回同一逻辑任务组内的全部执行尝试（按尝试序号升序）。
func (s *Store) ListTaskAttempts(ctx context.Context, groupID string) ([]TaskRow, *status.Error) {
	if groupID == "" {
		return nil, status.InvalidArgument("任务组编号不能为空")
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := taskSelect + ` WHERE t.attempt_group_id = ?`
	args := []any{groupID}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY t.attempt_no ASC, t.created_at ASC`
	rows, err := s.reader.QueryContext(ctx,
		query, args...)
	if err != nil {
		return nil, status.Internal("查询同组任务尝试失败: %v", err)
	}
	defer rows.Close()

	out := []TaskRow{}
	for rows.Next() {
		row, serr := scanTask(rows)
		if serr != nil {
			return nil, status.Internal("解析任务尝试失败: %v", serr)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历任务尝试失败: %v", err)
	}
	if projectID != "" && len(out) == 0 {
		return nil, status.ProjectObjectNotFound("当前项目内不存在")
	}
	return out, nil
}

// NextAttemptNoTx 在写事务里分配组内下一个序号；数据库唯一索引仍是最终兜底。
func (s *Store) NextAttemptNoTx(ctx context.Context, tx *sql.Tx, groupID string) (int, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `SELECT COALESCE(MAX(attempt_no), 0) + 1
		FROM tasks WHERE attempt_group_id = ?`
	args := []any{groupID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var next int
	if err := tx.QueryRowContext(ctx, query, args...).Scan(&next); err != nil {
		return 0, fmt.Errorf("分配尝试序号失败: %w", err)
	}
	return next, nil
}

// HasChildAttemptTx 判断某次尝试是否已经派生过直接后继。
// 人工重试与自动重试都以它为原子闸门，保证同一前驱只产出一条新尝试。
func (s *Store) HasChildAttemptTx(ctx context.Context, tx *sql.Tx, previousTaskID string) (bool, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT EXISTS(SELECT 1 FROM tasks WHERE previous_task_id = ?`
	args := []any{previousTaskID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	query += ` LIMIT 1)`
	var exists bool
	if err := tx.QueryRowContext(ctx, query, args...).Scan(&exists); err != nil {
		return false, fmt.Errorf("检查任务后继尝试失败: %w", err)
	}
	return exists, nil
}

// HasNewerAttemptTx 判断组内是否已经有比给定序号更新的尝试。
func (s *Store) HasNewerAttemptTx(
	ctx context.Context, tx *sql.Tx, groupID string, attemptNo int,
) (bool, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT EXISTS(
		SELECT 1 FROM tasks
		 WHERE attempt_group_id = ? AND attempt_no > ?`
	args := []any{groupID, attemptNo}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	query += ` LIMIT 1)`
	var exists bool
	if err := tx.QueryRowContext(ctx, query, args...).Scan(&exists); err != nil {
		return false, fmt.Errorf("检查更新尝试失败: %w", err)
	}
	return exists, nil
}

// CountAutoRetryAttemptsTx 统计同组内已经派生过多少次自动重试尝试。
func (s *Store) CountAutoRetryAttemptsTx(
	ctx context.Context, tx *sql.Tx, groupID string,
) (int, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `SELECT COUNT(*) FROM tasks
		 WHERE attempt_group_id = ? AND trigger_kind = 'auto_retry'`
	args := []any{groupID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var count int
	if err := tx.QueryRowContext(ctx, query, args...).Scan(&count); err != nil {
		return 0, fmt.Errorf("统计自动重试次数失败: %w", err)
	}
	return count, nil
}

// CreateAttemptTx 在当前事务里写入一条派生尝试；attempt_no 为空/0 时原子分配。
func (s *Store) CreateAttemptTx(
	ctx context.Context, tx *sql.Tx, derived TaskRow,
) (TaskRow, error) {
	projectID, serr := scopeProjectID(ctx, derived.ProjectID)
	if serr != nil {
		return TaskRow{}, serr
	}
	if projectID != "" {
		derived.ProjectID = projectID
	}
	if derived.AttemptGroupID == "" {
		return TaskRow{}, fmt.Errorf("派生尝试缺少任务组编号")
	}
	if derived.AttemptNo <= 0 {
		next, err := s.NextAttemptNoTx(ctx, tx, derived.AttemptGroupID)
		if err != nil {
			return TaskRow{}, err
		}
		derived.AttemptNo = next
	}
	if err := s.CreateTaskTx(ctx, tx, derived); err != nil {
		return TaskRow{}, err
	}
	return derived, nil
}
