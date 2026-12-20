package server

// `TaskService.GetTaskLogs` 的钉子（★ 2026-10-26「实时输出」批）。
//
// 界面跟随日志靠的就是它：只要"seq 大于上次见过的最大号"的那几行。
// 这里钉三条最容易写错的地方：
//
//	① `after_seq` 是**严格大于**（写 >= 的话最后一行会被反复取回来，界面出现重行）；
//	② `after_seq=0` = 从头（首次跟随 / 没带参数的老客户端）；
//	③ `limit` 能截断，且截断后下一次拿 `after_seq=最后一条` 能接着往下 ——
//	   跟随路径靠这个翻页，翻不动就会卡在中途。

import (
	"context"
	"database/sql"
	"fmt"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func seedTaskLogs(t *testing.T, h *harness, taskID string, n int) {
	t.Helper()
	ctx := context.Background()
	if _, err := h.store.Writer().ExecContext(ctx,
		`INSERT INTO projects (id, name, created_at, updated_at)
		 VALUES ('p1', '日志接口测试', '2026-10-26T00:00:00Z', '2026-10-26T00:00:00Z')`); err != nil {
		t.Fatalf("建项目失败: %v", err)
	}
	if _, err := h.store.Writer().ExecContext(ctx,
		`INSERT INTO tasks (id, project_id, type, tool, target, source, status, created_at)
		 VALUES (?, 'p1', 'recon', 'port_scan', '127.0.0.1', 'ui', 'running',
		         '2026-10-26T00:00:00Z')`, taskID); err != nil {
		t.Fatalf("建任务失败: %v", err)
	}
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.AppendTaskLogsTx(ctx, tx, taskID, 1, lineSlice(n))
	}); err != nil {
		t.Fatalf("写日志失败: %v", err)
	}
}

func lineSlice(n int) []string {
	out := make([]string, 0, n)
	for i := 1; i <= n; i++ {
		out = append(out, fmt.Sprintf("第 %d 行", i))
	}
	return out
}

func TestGetTaskLogsAfterSeqIsStrictlyGreater(t *testing.T) {
	h := newHarness(t)
	seedTaskLogs(t, h, "t-logs-1", 5)
	s := &taskServer{deps: h.deps}
	ctx := context.Background()

	// after_seq=0 → 全部 5 行
	resp, err := s.GetTaskLogs(ctx, &pb.GetTaskLogsRequest{Id: "t-logs-1"})
	if err != nil {
		t.Fatalf("GetTaskLogs 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("应成功，得到 %v", resp.GetStatus())
	}
	if len(resp.Logs) != 5 {
		t.Fatalf("after_seq=0 应返回全部 5 行，得到 %d 行", len(resp.Logs))
	}
	if resp.Logs[0].Seq != 1 {
		t.Fatalf("首行 seq 应为 1，得到 %d", resp.Logs[0].Seq)
	}

	// after_seq=3 → 只要 4、5（**不含** 3：含就会让界面重复显示第 3 行）
	resp, _ = s.GetTaskLogs(ctx, &pb.GetTaskLogsRequest{Id: "t-logs-1", AfterSeq: 3})
	if len(resp.Logs) != 2 {
		t.Fatalf("after_seq=3 应返回 2 行（4、5），得到 %d 行", len(resp.Logs))
	}
	if resp.Logs[0].Seq != 4 || resp.Logs[1].Seq != 5 {
		t.Fatalf("应返回 seq 4、5，得到 %d、%d", resp.Logs[0].Seq, resp.Logs[1].Seq)
	}

	// 已经追平 → 空列表（不是报错）
	resp, _ = s.GetTaskLogs(ctx, &pb.GetTaskLogsRequest{Id: "t-logs-1", AfterSeq: 5})
	if len(resp.Logs) != 0 {
		t.Fatalf("追平后应返回空，得到 %d 行", len(resp.Logs))
	}
}

func TestGetTaskLogsLimitResumes(t *testing.T) {
	h := newHarness(t)
	seedTaskLogs(t, h, "t-logs-2", 6)
	s := &taskServer{deps: h.deps}
	ctx := context.Background()

	resp, _ := s.GetTaskLogs(ctx, &pb.GetTaskLogsRequest{Id: "t-logs-2", Limit: 2})
	if len(resp.Logs) != 2 {
		t.Fatalf("limit=2 应返回 2 行，得到 %d", len(resp.Logs))
	}
	cursor := resp.Logs[len(resp.Logs)-1].Seq
	resp, _ = s.GetTaskLogs(ctx, &pb.GetTaskLogsRequest{Id: "t-logs-2", AfterSeq: cursor, Limit: 10})
	if len(resp.Logs) != 4 {
		t.Fatalf("从 %d 接着取应得 4 行，得到 %d", cursor, len(resp.Logs))
	}
	if resp.Logs[0].Seq != cursor+1 {
		t.Fatalf("续取的第一条应是 %d，得到 %d", cursor+1, resp.Logs[0].Seq)
	}
}

func TestGetTaskLogsRejectsEmptyID(t *testing.T) {
	h := newHarness(t)
	s := &taskServer{deps: h.deps}
	resp, err := s.GetTaskLogs(context.Background(), &pb.GetTaskLogsRequest{})
	if err != nil {
		t.Fatalf("不应返回 error（错误走 status）: %v", err)
	}
	if resp.GetStatus().GetCode() == "" {
		t.Fatal("空任务 id 必须被拒")
	}
}
