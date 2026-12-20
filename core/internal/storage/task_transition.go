package storage

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// TaskTransitionRow 是任务业务状态的一次变化。它不包含进度刷新，避免把
// 几次百分比变化淹没真正的创建、开始、取消、重试和收尾事件。
type TaskTransitionRow struct {
	ID         string
	TaskID     string
	Seq        int
	FromStatus string
	ToStatus   string
	Event      string
	OccurredAt string
}

// AppendTaskTransitionTx 在当前写事务里追加一条状态流水。
func AppendTaskTransitionTx(
	ctx context.Context, tx *sql.Tx, taskID, fromStatus, toStatus, event string,
) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		var exists bool
		if err := tx.QueryRowContext(ctx, `
			SELECT EXISTS(SELECT 1 FROM tasks WHERE id = ? AND project_id = ?)`,
			taskID, projectID,
		).Scan(&exists); err != nil {
			return fmt.Errorf("确认项目内任务失败: %w", err)
		}
		if !exists {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	var seq int
	if err := tx.QueryRowContext(ctx,
		`SELECT COALESCE(MAX(seq), 0) + 1 FROM task_transitions WHERE task_id = ?`,
		taskID,
	).Scan(&seq); err != nil {
		return fmt.Errorf("分配任务状态流水序号失败: %w", err)
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO task_transitions
		  (id, task_id, seq, from_status, to_status, event, occurred_at)
		VALUES (?, ?, ?, ?, ?, ?, ?)`,
		uuid.NewString(), taskID, seq, fromStatus, toStatus, event,
		time.Now().UTC().Format(time.RFC3339),
	)
	if err != nil {
		return fmt.Errorf("写入任务状态流水失败: %w", err)
	}
	return nil
}

// ListTaskTransitions 按序号读取状态流水；afterSeq 为严格下界。
func (s *Store) ListTaskTransitions(
	ctx context.Context, taskID string, afterSeq, limit int,
) ([]TaskTransitionRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	if limit <= 0 || limit > 500 {
		limit = 200
	}
	query := `SELECT tr.id, tr.task_id, tr.seq, tr.from_status, tr.to_status,
		tr.event, tr.occurred_at
		FROM task_transitions tr JOIN tasks t ON t.id = tr.task_id
		WHERE tr.task_id = ? AND tr.seq > ?`
	args := []any{taskID, afterSeq}
	if projectID != "" {
		query += ` AND t.project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY tr.seq LIMIT ?`
	args = append(args, limit)
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.As(fmt.Errorf("读取任务时间线失败: %w", err))
	}
	defer rows.Close()

	var out []TaskTransitionRow
	for rows.Next() {
		var row TaskTransitionRow
		if err := rows.Scan(
			&row.ID, &row.TaskID, &row.Seq, &row.FromStatus,
			&row.ToStatus, &row.Event, &row.OccurredAt,
		); err != nil {
			return nil, status.As(fmt.Errorf("解析任务时间线失败: %w", err))
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.As(fmt.Errorf("遍历任务时间线失败: %w", err))
	}
	return out, nil
}
