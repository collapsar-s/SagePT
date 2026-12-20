package storage

import (
	"context"
	"database/sql"
	"testing"
)

func TestTaskTransitionsRecordLifecycle(t *testing.T) {
	store := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, store, "时间线项目")
	tk := mustTask(t, store, proj.ID, "127.0.0.1")

	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := store.UpdateTaskStatusTx(ctx, tx, tk.ID, "pending", "running")
		if err != nil {
			return err
		}
		if !ok {
			t.Fatalf("pending → running 应成功")
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := store.UpdateTaskStatusTx(ctx, tx, tk.ID, "running", "finalizing")
		if err != nil {
			return err
		}
		if !ok {
			t.Fatalf("running → finalizing 应成功")
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := store.FinalizeTaskTx(ctx, tx, tk.ID, "succeeded", 100, "完成")
		if err != nil {
			return err
		}
		if !ok {
			t.Fatalf("finalizing → succeeded 应成功")
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}

	rows, serr := store.ListTaskTransitions(ctx, tk.ID, 0, 20)
	if serr != nil {
		t.Fatal(serr)
	}
	want := []struct{ from, to, event string }{
		{"", "pending", "created"},
		{"pending", "running", "status_changed"},
		{"running", "finalizing", "status_changed"},
		{"finalizing", "succeeded", "finalized"},
	}
	if len(rows) != len(want) {
		t.Fatalf("应有 %d 条状态流水，实际 %+v", len(want), rows)
	}
	for i, w := range want {
		if rows[i].Seq != i+1 || rows[i].FromStatus != w.from ||
			rows[i].ToStatus != w.to || rows[i].Event != w.event {
			t.Fatalf("第 %d 条不符：%+v，期望 %+v", i+1, rows[i], w)
		}
	}
}

func TestInterruptStaleTasksIncludesFinalizing(t *testing.T) {
	store := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, store, "中断项目")
	tk, nerr := NewTask(proj.ID, "port_scan", "内置 portscan", "127.0.0.1", "ui", nil)
	if nerr != nil {
		t.Fatal(nerr)
	}
	tk.Status = "finalizing"
	if err := store.CreateTask(ctx, tk); err != nil {
		t.Fatal(err)
	}
	n, ids, err := store.InterruptStaleTasks(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if n != 1 || len(ids) != 1 || ids[0] != tk.ID {
		t.Fatalf("应清理 1 条 finalizing 任务，实际 %d %v", n, ids)
	}
	got, gerr := store.GetTask(ctx, tk.ID)
	if gerr != nil {
		t.Fatal(gerr)
	}
	if got.Status != "interrupted" || got.Error == "" {
		t.Fatalf("应中断并记录结构化错误，实际 status=%q error=%q", got.Status, got.Error)
	}
}

func TestListTasksKeysetDoesNotDuplicateAfterNewInsert(t *testing.T) {
	store := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, store, "游标项目")
	makeAt := func(id, at string) {
		tk := mustTask(t, store, proj.ID, id)
		if _, err := store.Writer().ExecContext(ctx,
			`UPDATE tasks SET created_at = ? WHERE id = ?`, at, tk.ID,
		); err != nil {
			t.Fatal(err)
		}
	}
	makeAt("old", "2026-12-16T00:00:01Z")
	makeAt("middle", "2026-12-16T00:00:02Z")
	makeAt("new", "2026-12-16T00:00:03Z")

	first, total, serr := store.ListTasks(ctx, TaskFilter{Limit: 2})
	if serr != nil {
		t.Fatal(serr)
	}
	if total != 3 || len(first) != 2 || first[0].Target != "new" || first[1].Target != "middle" {
		t.Fatalf("第一页不符: total=%d rows=%+v", total, first)
	}
	// 翻到下一页之前插入一条更新的任务。偏移分页会重复 middle；keyset 不会。
	makeAt("newest", "2026-12-16T00:00:04Z")
	second, total, serr := store.ListTasks(ctx, TaskFilter{
		Limit:           2,
		CursorCreatedAt: first[1].CreatedAt,
		CursorID:        first[1].ID,
	})
	if serr != nil {
		t.Fatal(serr)
	}
	if total != 4 || len(second) != 1 || second[0].Target != "old" {
		t.Fatalf("第二页不应受新插入影响，实际 total=%d rows=%+v", total, second)
	}
}
