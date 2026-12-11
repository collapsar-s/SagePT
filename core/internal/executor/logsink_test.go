package executor

// 执行日志**流式落库**的钉子（★ 2026-10-26「实时输出」批）。
//
// 改造前全平台只有一处写 `task_logs`（收尾那一次），所以"跑 nmap 三分钟什么
// 都看不到"是结构性的。这批的机制靠四件事撑着，这里逐条钉住：
//
//	① 攒够行数 / 到时间就真落库（不是只在内存里）；
//	② seq **连续**（界面上"第几行"是真的第几行，不能重号跳号）；
//	③ 收尾时 `Take()` 交出去的那批能接着上次的 seq 排（不与流式冲突）；
//	④ 输出过多时**如实说明省略**（静默丢行比卡顿更糟）。

import (
	"context"
	"fmt"
	"path/filepath"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/storage"
)

// newLogTestStore 开一个迁移过的临时业务库（与 server 包 harness 同一做法）。
func newLogTestStore(t *testing.T) *storage.Store {
	t.Helper()
	root := t.TempDir()
	store, err := storage.Open(filepath.Join(root, "database", "sagept.db"), storage.Options{})
	if err != nil {
		t.Fatalf("打开业务库失败: %v", err)
	}
	t.Cleanup(func() { _ = store.Close() })
	if _, err := storage.Migrate(context.Background(), store,
		"../../../migrations/sqlite"); err != nil {
		t.Fatalf("业务库迁移失败: %v", err)
	}
	return store
}

// seedLogTask 建一条最小可用的任务（task_logs 对 tasks 有外键）。
func seedLogTask(t *testing.T, store *storage.Store, taskID string) storage.TaskRow {
	t.Helper()
	ctx := context.Background()
	if _, err := store.Writer().ExecContext(ctx,
		`INSERT INTO projects (id, name, created_at, updated_at)
		 VALUES ('p1', '日志测试项目', '2026-10-26T00:00:00Z', '2026-10-26T00:00:00Z')`); err != nil {
		t.Fatalf("建项目失败: %v", err)
	}
	if _, err := store.Writer().ExecContext(ctx,
		`INSERT INTO tasks (id, project_id, type, tool, target, source, status, created_at)
		 VALUES (?, 'p1', 'recon', 'port_scan', '127.0.0.1', 'ui', 'running', '2026-10-26T00:00:00Z')`,
		taskID); err != nil {
		t.Fatalf("建任务失败: %v", err)
	}
	return storage.TaskRow{ID: taskID, ProjectID: "p1", Target: "127.0.0.1"}
}

func readLogRows(t *testing.T, store *storage.Store, taskID string) []storage.TaskLogRow {
	t.Helper()
	rows, serr := store.ListTaskLogs(context.Background(), taskID)
	if serr != nil {
		t.Fatalf("读日志失败: %v", serr)
	}
	return rows
}

// ① + ②：攒够 batch 就落库，且 seq 从 1 连续排下去。
func TestLogSinkFlushesInBatchesWithContiguousSeq(t *testing.T) {
	store := newLogTestStore(t)
	task := seedLogTask(t, store, "t-log-1")
	bus := event.NewBus()
	bus.Start()
	t.Cleanup(bus.Stop)

	sink := newLogSink(store, bus, task.ID, task.ProjectID)
	total := logFlushLines + 30 // 触发一次按行数落库，余 30 行留在缓冲
	for i := 1; i <= total; i++ {
		sink.Add(fmt.Sprintf("第 %d 行", i))
	}

	rows := readLogRows(t, store, task.ID)
	if len(rows) < logFlushLines {
		t.Fatalf("攒够 %d 行就该落库，实际只落了 %d 行", logFlushLines, len(rows))
	}
	for i, r := range rows {
		if r.Seq != i+1 {
			t.Fatalf("seq 必须从 1 连续：第 %d 条记录的 seq=%d", i+1, r.Seq)
		}
		if !strings.Contains(r.Line, "第 ") {
			t.Fatalf("日志正文应原样落库，得到 %q", r.Line)
		}
	}

	// ③ 收尾交出去的那批必须接着上次的 seq（不能从 1 重排）
	start, rest := sink.Take()
	if start != len(rows)+1 {
		t.Fatalf("收尾应从第 %d 号继续，实际给了 %d（缓冲 %d 行）",
			len(rows)+1, start, len(rest))
	}
	if len(rest) == 0 {
		t.Fatal("还有没落库的行，Take 必须交出来")
	}
	if got := rest[0]; got != fmt.Sprintf("第 %d 行", len(rows)+1) {
		t.Fatalf("交出的第一行应是第 %d 行，得到 %q", len(rows)+1, got)
	}
}

// ④：到上限后**只补一行"已省略"**，不再无限写库（也不能静默）。
func TestLogSinkCapsAndSaysSo(t *testing.T) {
	store := newLogTestStore(t)
	task := seedLogTask(t, store, "t-log-2")
	bus := event.NewBus()
	bus.Start()
	t.Cleanup(bus.Stop)

	sink := newLogSink(store, bus, task.ID, task.ProjectID)
	sink.mu.Lock()
	sink.written = logSinkMaxLines // 直接推到上限，不必真写 5000 行
	sink.mu.Unlock()
	sink.Add("这条已经在上限之后，不该再落库")

	rows := readLogRows(t, store, task.ID)
	if len(rows) != 1 {
		t.Fatalf("上限之后只该补一条说明，实际落了 %d 行", len(rows))
	}
	if !strings.Contains(rows[0].Line, "上限") || !strings.Contains(rows[0].Line, "完整输出见") {
		t.Fatalf("说明行要讲清「到了上限、完整输出去哪看」，得到 %q", rows[0].Line)
	}
}

// 子进程输出按行喂：完整行立刻出、结尾半行在 Flush 时补上。
func TestLogTeeFeedsCompleteLinesAndFlushesTail(t *testing.T) {
	store := newLogTestStore(t)
	task := seedLogTask(t, store, "t-log-3")
	bus := event.NewBus()
	bus.Start()
	t.Cleanup(bus.Stop)

	sink := newLogSink(store, bus, task.ID, task.ProjectID)
	tee := newLogTee(sink)
	// 故意分两段写在同一行中间（模拟管道分片）
	if _, err := tee.Write([]byte("nmap 第一行\nnmap 第二")); err != nil {
		t.Fatalf("Write 失败: %v", err)
	}
	if _, err := tee.Write([]byte("行\nnmap 第三行（无换行结尾）")); err != nil {
		t.Fatalf("Write 失败: %v", err)
	}
	tee.Flush()

	_, rest := sink.Take()
	want := []string{
		"输出｜nmap 第一行",
		"输出｜nmap 第二行",
		"输出｜nmap 第三行（无换行结尾）",
	}
	if len(rest) != len(want) {
		t.Fatalf("应得 %d 行，实际 %d 行：%q", len(want), len(rest), rest)
	}
	for i := range want {
		if rest[i] != want[i] {
			t.Fatalf("第 %d 行应为 %q，得到 %q", i+1, want[i], rest[i])
		}
	}
}
