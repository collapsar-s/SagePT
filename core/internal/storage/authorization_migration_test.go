package storage

import (
	"context"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

func TestAuthorizationMigrationFrom0039PreservesAttemptsOriginsAndRetryJobs(t *testing.T) {
	dir := t.TempDir()
	entries, err := os.ReadDir(testMigrationsDir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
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
		if name < "0039_" {
			copyMigration(name)
		}
	}

	dbPath := filepath.Join(t.TempDir(), "sagept.db")
	s, err := Open(dbPath, Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	ctx := context.Background()
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO projects
		  (id, name, description, status, roe_level, owner_id, created_at, updated_at)
		VALUES ('p1', '0039 项目', '', 'active', 'standard', '', '2026-01-01T00:00:00Z',
		        '2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO tasks
		  (id, project_id, parent_task_id, retry_of, type, tool, target, ports,
		   source, idem_key, status, progress, config, result_summary,
		   committed_batches, total_batches, result_complete, error,
		   created_at, started_at, finished_at, result_json)
		VALUES ('A', 'p1', NULL, NULL, 'port_scan', '内置 portscan', '10.0.0.1', NULL,
		        'ui', NULL, 'pending', 0, '{}', NULL, 0, 0, 0, NULL,
		        '2026-01-01T00:00:01Z', NULL, NULL, NULL),
		       ('B', 'p1', NULL, 'A', 'port_scan', '内置 portscan', '10.0.0.1', NULL,
		        'ui', NULL, 'failed', 0, '{}', NULL, 0, 0, 0, NULL,
		        '2026-01-01T00:00:02Z', NULL, NULL, NULL)`); err != nil {
		t.Fatal(err)
	}
	for _, name := range names {
		if name >= "0039_" && name < "0040_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0039 升级失败: %v", err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO task_origins
		  (task_id, channel, root_ref, parent_ref, item_ref, label, created_at)
		VALUES ('B', 'workflow', 'run-1', 'node-1', 'step-1', '工作流节点', '2026-01-01T00:00:02Z')`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO task_retry_jobs
		  (id, origin_task_id, attempt_group_id, retry_round, due_at, status,
		   claim_until, idem_key, derived_task_id, last_error, created_at, updated_at)
		VALUES ('job-1', 'B', 'A', 1, '2026-01-01T00:01:00.000000000Z', 'scheduled',
		        NULL, 'auto-retry:B:1', NULL, '', '2026-01-01T00:00:02.000000000Z',
		        '2026-01-01T00:00:02.000000000Z')`); err != nil {
		t.Fatal(err)
	}

	for _, name := range names {
		if name >= "0040_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0039 升级到 0040 失败: %v", err)
	}

	a, gerr := s.GetTask(ctx, "A")
	if gerr != nil {
		t.Fatal(gerr)
	}
	b, gerr := s.GetTask(ctx, "B")
	if gerr != nil {
		t.Fatal(gerr)
	}
	if a.AttemptGroupID != "A" || a.AttemptNo != 1 || a.PreviousTaskID != "" ||
		a.TriggerKind != "initial" || a.SpecHash != "" {
		t.Fatalf("0040 不应重写历史尝试字段 A: %+v", a)
	}
	if b.AttemptGroupID != "A" || b.AttemptNo != 2 || b.PreviousTaskID != "A" ||
		b.TriggerKind != "manual_retry" || b.SpecHash != "" {
		t.Fatalf("0040 不应重写历史尝试字段 B: %+v", b)
	}
	if !b.HasOrigin || b.Origin.Channel != "workflow" || b.Origin.RootRef != "run-1" {
		t.Fatalf("task_origins 应保留: %+v", b.Origin)
	}
	jobs, jerr := s.ListTaskRetryJobs(ctx, "B")
	if jerr != nil || len(jobs) != 1 || jobs[0].ID != "job-1" ||
		jobs[0].Status != RetryJobScheduled {
		t.Fatalf("task_retry_jobs 应保留: %v %+v", jerr, jobs)
	}
	if a.AuthorizationDecisionID != "" || a.ApprovalRequestID != "" ||
		a.AuthorizationState != "unrecorded" || a.StopState != "" {
		t.Fatalf("历史任务应保持未记录授权依据: %+v", a)
	}
	for _, table := range []string{
		"authorization_baselines", "authorization_decisions", "approval_requests",
	} {
		var count int
		if err := s.Reader().QueryRowContext(ctx, "SELECT COUNT(*) FROM "+table).Scan(&count); err != nil {
			t.Fatal(err)
		}
		if count != 0 {
			t.Fatalf("迁移不得伪造 %s 记录，实际 %d 条", table, count)
		}
	}
}
