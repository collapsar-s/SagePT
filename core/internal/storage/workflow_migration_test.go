package storage

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

func TestWorkflowStepMigrationKeepsExistingRuns(t *testing.T) {
	dir := t.TempDir()
	entries, err := os.ReadDir(testMigrationsDir)
	if err != nil {
		t.Fatal(err)
	}
	names := []string{}
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".sql") {
			names = append(names, entry.Name())
		}
	}
	sort.Strings(names)
	copyMigration := func(name string) {
		raw, rerr := os.ReadFile(filepath.Join(testMigrationsDir, name))
		if rerr != nil {
			t.Fatal(rerr)
		}
		if werr := os.WriteFile(filepath.Join(dir, name), raw, 0o600); werr != nil {
			t.Fatal(werr)
		}
	}
	for _, name := range names {
		if name < "0037_" {
			copyMigration(name)
		}
	}
	s, err := Open(filepath.Join(t.TempDir(), "sagept.db"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	ctx := context.Background()
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatal(err)
	}
	project := mustProject(t, s, "升级前项目")
	w, serr := NewWorkflow("升级前流程", "", WorkflowTriggerManual, "{}")
	if serr != nil {
		t.Fatal(serr.Message)
	}
	run, serr := NewWorkflowRun(w.ID, w.Definition, project.ID,
		WorkflowTriggerManual, `{"target":"example.com"}`)
	if serr != nil {
		t.Fatal(serr.Message)
	}
	run.NodeStates = `[{"node_id":"n1","type":"start","title":"开始","status":"succeeded"}]`
	err = s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO workflows
			  (id, project_id, name, description, trigger_type, definition, version,
			   status, created_at, updated_at)
			VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)`,
			w.ID, w.Name, w.Description, w.TriggerType, w.Definition, w.Version,
			w.Status, w.CreatedAt, w.UpdatedAt); err != nil {
			return err
		}
		_, err := tx.ExecContext(ctx, `
			INSERT INTO workflow_runs
			  (id, workflow_id, workflow_def, project_id, trigger_type, status,
			   input, output, node_states, error, created_at, finished_at)
			VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL, ?, NULL)`,
			run.ID, run.WorkflowID, run.WorkflowDef, run.ProjectID, run.TriggerType,
			run.Status, run.Input, run.NodeStates, run.CreatedAt)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	for _, name := range names {
		if name >= "0037_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0037 升级失败: %v", err)
	}
	got, gerr := s.GetWorkflowRun(ctx, run.ID)
	if gerr != nil {
		t.Fatal(gerr.Message)
	}
	if got.NodeStates != run.NodeStates || got.ProjectID != project.ID {
		t.Fatalf("旧运行在升级后应原样保留: %+v", got)
	}
	// 项目隔离迁移之后，纯计算运行也不能无项目；这条旧路径必须关闭。
	pure, serr := NewWorkflowRun(w.ID, w.Definition, "",
		WorkflowTriggerManual, `{}`)
	if serr != nil {
		t.Fatal(serr.Message)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateWorkflowRunTx(ctx, tx, pure)
	}); err == nil {
		t.Fatal("隔离改造后无项目工作流运行必须被拒绝")
	}
}
