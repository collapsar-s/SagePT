package server

import (
	"context"
	"database/sql"
	"sync"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

var testHarnesses sync.Map // addr -> *harness

func registerTestHarness(h *harness) {
	testHarnesses.Store(h.addr, h)
}

func unregisterTestHarness(h *harness) {
	testHarnesses.Delete(h.addr)
}

func seedTestAuthorizationBaseline(
	t *testing.T, h *harness, projectID string, mutate func(*storage.AuthorizationBaselineRow),
) storage.AuthorizationBaselineRow {
	t.Helper()
	row := storage.AuthorizationBaselineRow{
		ProjectID:             projectID,
		Status:                storage.BaselineStatusActive,
		AllowedActions:        append([]string{}, storage.ValidAuthorizationActions...),
		AllowedTargets:        []string{"*"},
		AllowedPorts:          "",
		ApprovalRequiredRisks: []string{},
		BudgetJSON:            "{}",
		CreatedBy:             audit.ActorUser,
		CreatedAt:             time.Now().UTC().Format(time.RFC3339),
	}
	if mutate != nil {
		mutate(&row)
	}
	var created storage.AuthorizationBaselineRow
	err := h.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		var cerr error
		created, cerr = h.store.CreateAuthorizationBaselineTx(
			context.Background(), tx, row,
		)
		return cerr
	})
	if err != nil {
		t.Fatalf("写入测试授权基线失败: %v", err)
	}
	return created
}
