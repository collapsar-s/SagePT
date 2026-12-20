package storage

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

func TestTaskAttemptMigrationBackfillsChainsWithoutFabricatingHistory(t *testing.T) {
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
		VALUES ('p1', '历史项目', '', 'active', 'standard', '', '2026-01-01T00:00:00Z',
		        '2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	rows := []struct {
		id, retryOf, created, config, status string
	}{
		{"A", "", "2026-01-01T00:00:03Z", `{}`, "failed"},
		{"B", "A", "2026-01-01T00:00:01Z", `{"re_execute":true}`, "failed"},
		{"C", "A", "2026-01-01T00:00:02Z", `{}`, "cancelled"},
		{"D", "B", "2026-01-01T00:00:04Z", `{"auto_retry_index":1}`, "failed"},
		{"E", "D", "2026-01-01T00:00:05Z", `{}`, "succeeded"},
	}
	for i, row := range rows {
		retryOf := any(nil)
		if row.retryOf != "" {
			retryOf = row.retryOf
		}
		if _, err := s.Writer().ExecContext(ctx, `
			INSERT INTO tasks
			  (id, project_id, parent_task_id, retry_of, type, tool, target, ports,
			   source, idem_key, status, progress, config, result_summary,
			   committed_batches, total_batches, result_complete, error,
			   created_at, started_at, finished_at, result_json)
			VALUES (?, 'p1', NULL, ?, 'port_scan', '内置 portscan', '10.0.0.1', NULL,
			        'ui', NULL, ?, 0, ?, NULL, 0, 0, 0, NULL, ?, NULL, NULL, NULL)`,
			row.id, retryOf, row.status, row.config, row.created,
		); err != nil {
			t.Fatalf("插入历史任务 %s 失败: %v (%d)", row.id, err, i)
		}
	}
	// 模拟旧版没有来源关系、spec_hash 与状态时间线。
	for _, name := range names {
		if name >= "0039_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0039 升级失败: %v", err)
	}

	wantAttemptNo := map[string]int{"B": 1, "C": 2, "A": 3, "D": 4, "E": 5}
	wantTrigger := map[string]string{
		"A": "initial", "B": "re_execute", "C": "manual_retry",
		"D": "auto_retry", "E": "manual_retry",
	}
	for _, row := range rows {
		got, gerr := s.GetTask(ctx, row.id)
		if gerr != nil {
			t.Fatalf("读取升级后任务 %s 失败: %v", row.id, gerr)
		}
		if got.AttemptGroupID != "A" || got.AttemptNo != wantAttemptNo[row.id] {
			t.Fatalf("任务 %s 分组/序号错误: group=%s no=%d",
				row.id, got.AttemptGroupID, got.AttemptNo)
		}
		if got.PreviousTaskID != row.retryOf || got.RetryOf != row.retryOf {
			t.Fatalf("任务 %s 前驱错误: previous=%q retry_of=%q",
				row.id, got.PreviousTaskID, got.RetryOf)
		}
		if got.TriggerKind != wantTrigger[row.id] {
			t.Fatalf("任务 %s 触发方式 = %q，期望 %q",
				row.id, got.TriggerKind, wantTrigger[row.id])
		}
		if got.HasOrigin {
			t.Fatalf("旧任务 %s 不应伪造结构化来源", row.id)
		}
		if got.SpecHash != "" {
			t.Fatalf("旧任务 %s 不应伪造 spec_hash，实际 %q", row.id, got.SpecHash)
		}
		transitions, terr := s.ListTaskTransitions(ctx, row.id, 0, 100)
		if terr != nil {
			t.Fatal(terr)
		}
		if len(transitions) != 0 {
			t.Fatalf("迁移不能伪造历史状态流水: %+v", transitions)
		}
	}

	// 升级后新任务获得自己的分组与来源关系；派生尝试自动续号。
	p := mustProject(t, s, "升级后项目")
	task, serr := NewTask(p.ID, "recon", "内置 portscan", "10.0.0.2", "ui", nil)
	if serr != nil {
		t.Fatal(serr)
	}
	task.Config = `{"method":"POST"}`
	task.SpecHash = "h1"
	task.Origin = TaskOriginRow{
		Channel: "ui", RootRef: "manual-entry", Label: "人工创建任务",
	}
	task.HasOrigin = true
	if err := s.CreateTask(ctx, task); err != nil {
		t.Fatal(err)
	}
	got, gerr := s.GetTask(ctx, task.ID)
	if gerr != nil {
		t.Fatal(gerr)
	}
	if got.AttemptGroupID != task.ID || got.AttemptNo != 1 ||
		!got.HasOrigin || got.Origin.Channel != "ui" ||
		got.Origin.RootRef != "manual-entry" || got.SpecHash != "h1" {
		t.Fatalf("新任务分组/来源回读错误: %+v", got)
	}

	derived, derr := NewTask(p.ID, task.Type, task.Tool, task.Target, task.Source, nil)
	if derr != nil {
		t.Fatal(derr)
	}
	derived.AttemptGroupID = task.AttemptGroupID
	derived.PreviousTaskID = task.ID
	derived.RetryOf = task.ID
	derived.TriggerKind = "manual_retry"
	derived.AttemptNo = 0
	var created TaskRow
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var err error
		created, err = s.CreateAttemptTx(ctx, tx, derived)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	if created.AttemptNo != 2 {
		t.Fatalf("派生尝试序号应为 2，实际 %d", created.AttemptNo)
	}
	attempts, lerr := s.ListTaskAttempts(ctx, task.AttemptGroupID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(attempts) != 2 || attempts[0].AttemptNo != 1 || attempts[1].AttemptNo != 2 {
		t.Fatalf("同组尝试应按序号返回: %+v", attempts)
	}
	dup := task
	dup.ID = fmt.Sprintf("dup-%s", task.ID)
	dup.IdemKey = ""
	if err := s.CreateTask(ctx, dup); err == nil {
		t.Fatal("同组重复尝试序号必须被唯一索引拒绝")
	}
}
