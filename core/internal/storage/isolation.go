package storage

import (
	"context"
	"database/sql"
	"errors"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// IsolationState is the project-isolation migration gate.
type IsolationState struct {
	State       string
	LegacyItems int64
	UpdatedAt   string
}

// GetIsolationState reads the migration gate. A missing gate row is treated as
// pending so an old database can never fall through to legacy global queries.
func (s *Store) GetIsolationState(ctx context.Context) (IsolationState, *status.Error) {
	var state IsolationState
	err := s.reader.QueryRowContext(ctx, `
		SELECT state, legacy_items, updated_at
		  FROM isolation_migration WHERE id = 1`).
		Scan(&state.State, &state.LegacyItems, &state.UpdatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return IsolationState{State: "pending"}, nil
	}
	if err != nil {
		return IsolationState{}, status.Internal("读取项目隔离迁移状态失败: %v", err)
	}
	return state, nil
}

// IsolationRequired reports whether project business calls must fail closed.
func (s *Store) IsolationRequired(ctx context.Context) (bool, *status.Error) {
	state, serr := s.GetIsolationState(ctx)
	if serr != nil {
		return true, serr
	}
	return state.State != "complete", nil
}

// ReconcileIsolationState re-derives the maintenance gate from the quarantine
// ledger. This runs after startup migration (including after a restored
// backup): a database that still contains quarantined rows can never report
// itself as complete merely because a stale state row said so.
func (s *Store) ReconcileIsolationState(ctx context.Context) (IsolationState, *status.Error) {
	var quarantined int64
	if err := s.reader.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM quarantine_items WHERE status = 'quarantined'`).
		Scan(&quarantined); err != nil {
		return IsolationState{}, status.Internal("统计待归类项失败: %v", err)
	}
	state, serr := s.GetIsolationState(ctx)
	if serr != nil {
		return IsolationState{}, serr
	}
	if quarantined == 0 {
		if state.State != "complete" || state.LegacyItems != 0 {
			updatedAt := time.Now().UTC().Format(time.RFC3339)
			if _, err := s.writer.ExecContext(ctx, `
				UPDATE isolation_migration
				   SET state = 'complete', legacy_items = 0, updated_at = ?
				 WHERE id = 1`, updatedAt); err != nil {
				return IsolationState{}, status.Internal("确认项目隔离状态失败: %v", err)
			}
			state.State = "complete"
			state.LegacyItems = 0
			state.UpdatedAt = updatedAt
		}
		return state, nil
	}
	if state.State == "complete" || state.LegacyItems != quarantined {
		updatedAt := time.Now().UTC().Format(time.RFC3339)
		if _, err := s.writer.ExecContext(ctx, `
			UPDATE isolation_migration
			   SET state = 'pending', legacy_items = ?, updated_at = ?
			 WHERE id = 1`, quarantined, updatedAt); err != nil {
			return IsolationState{}, status.Internal("确认项目隔离状态失败: %v", err)
		}
		state.State = "pending"
		state.LegacyItems = quarantined
		state.UpdatedAt = updatedAt
	}
	return state, nil
}
