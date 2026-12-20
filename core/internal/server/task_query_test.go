package server

import (
	"context"
	"encoding/json"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func TestListTaskResultsIsPagedAndReportsTotal(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	pid := newProject(t, conn, "分页结果项目")
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Source: "ui", Ports: []int32{80, 443, 8080},
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("建任务失败: %v %v", err, created.GetStatus())
	}
	tid := created.GetTask().GetId()
	if _, err := h.store.Writer().ExecContext(ctx, `
		INSERT INTO scan_results (id, task_id, project_id, host, port, state, scanned_at)
		VALUES
		  ('r1', ?, ?, '127.0.0.1', 80, 'open', '2026-12-16T00:00:00Z'),
		  ('r2', ?, ?, '127.0.0.1', 443, 'closed', '2026-12-16T00:00:00Z'),
		  ('r3', ?, ?, '127.0.0.1', 8080, 'filtered', '2026-12-16T00:00:00Z')`,
		tid, pid, tid, pid, tid, pid,
	); err != nil {
		t.Fatal(err)
	}
	svc := pb.NewTaskServiceClient(conn)
	first, err := svc.ListTaskResults(ctx, &pb.ListTaskResultsRequest{
		Id: tid, Page: &pb.PageRequest{PageSize: 2},
	})
	if err != nil || first.GetStatus().GetCode() != "" {
		t.Fatalf("第一页失败: %v %v", err, first.GetStatus())
	}
	if len(first.Results) != 2 || first.Page.Total != 3 || first.Page.NextCursor == "" {
		t.Fatalf("第一页应返回 2/3 条并给下一页游标，实际 %+v", first)
	}
	second, err := svc.ListTaskResults(ctx, &pb.ListTaskResultsRequest{
		Id: tid, Page: &pb.PageRequest{PageSize: 2, Cursor: first.Page.NextCursor},
	})
	if err != nil || second.GetStatus().GetCode() != "" {
		t.Fatalf("第二页失败: %v %v", err, second.GetStatus())
	}
	if len(second.Results) != 1 || second.Page.Total != 3 || second.Page.NextCursor != "" {
		t.Fatalf("第二页应返回 1 条且无下一页，实际 %+v", second)
	}
}

func TestListTasksCursorSurvivesNewTaskInsert(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	newProject(t, conn, "稳定游标项目")
	svc := pb.NewTaskServiceClient(conn)
	create := func(target string) string {
		resp, err := svc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: "内置 portscan",
			Target: target, Source: "ui",
		})
		if err != nil || resp.GetStatus().GetCode() != "" {
			t.Fatalf("建任务失败: %v %v", err, resp.GetStatus())
		}
		return resp.GetTask().GetId()
	}
	old := create("old")
	middle := create("middle")
	newest := create("new")
	// 固定排序时间，避免三个请求落在同一秒而只有 id 次序可供推断。
	for i, id := range []string{old, middle, newest} {
		at := []string{
			"2026-12-16T00:00:01Z",
			"2026-12-16T00:00:02Z",
			"2026-12-16T00:00:03Z",
		}[i]
		if _, err := h.store.Writer().ExecContext(ctx,
			`UPDATE tasks SET created_at = ? WHERE id = ?`, at, id,
		); err != nil {
			t.Fatal(err)
		}
	}
	first, err := svc.ListTasks(ctx, &pb.ListTasksRequest{
		Page: &pb.PageRequest{PageSize: 2},
	})
	if err != nil || first.GetStatus().GetCode() != "" {
		t.Fatalf("第一页失败: %v %v", err, first.GetStatus())
	}
	if len(first.Tasks) != 2 || first.Page.NextCursor == "" {
		t.Fatalf("第一页应有两个任务和下一页游标: %+v", first)
	}
	inserted := create("inserted-before-page-2")
	if _, err := h.store.Writer().ExecContext(ctx,
		`UPDATE tasks SET created_at = '2026-12-16T00:00:04Z' WHERE id = ?`, inserted,
	); err != nil {
		t.Fatal(err)
	}
	second, err := svc.ListTasks(ctx, &pb.ListTasksRequest{
		Page:      &pb.PageRequest{PageSize: 2, Cursor: first.Page.NextCursor},
	})
	if err != nil || second.GetStatus().GetCode() != "" {
		t.Fatalf("第二页失败: %v %v", err, second.GetStatus())
	}
	if len(second.Tasks) != 1 || second.Tasks[0].Id != old {
		t.Fatalf("第二页应是插入前最旧的未读任务 %s，实际 %+v", old, second.Tasks)
	}
}

func TestListTaskTransitionsExposesLifecycle(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	newProject(t, conn, "时间线项目")
	svc := pb.NewTaskServiceClient(conn)
	created, err := svc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: "内置 portscan",
		Target: "127.0.0.1", Source: "ui",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("建任务失败: %v %v", err, created.GetStatus())
	}
	tid := created.GetTask().GetId()
	if _, err := svc.CancelTask(ctx, &pb.TaskControlRequest{Id: tid}); err != nil {
		t.Fatal(err)
	}
	resp, err := svc.ListTaskTransitions(ctx, &pb.ListTaskTransitionsRequest{Id: tid})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("读时间线失败: %v %v", err, resp.GetStatus())
	}
	if len(resp.Transitions) != 2 ||
		resp.Transitions[0].Event != "created" ||
		resp.Transitions[1].ToStatus != "cancelled" {
		t.Fatalf("应有 创建 → 取消 两条，实际 %+v", resp.Transitions)
	}
}

func TestRetryTaskPreservesExecutionConfigAtTopLevel(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	newProject(t, conn, "重试配置项目")
	svc := pb.NewTaskServiceClient(conn)
	original := `{"method":"POST","headers":{"X-Token":"abc"},"body":"hello"}`
	created, err := svc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: "内置 httpreq",
		Target: "http://127.0.0.1/x", Source: "ui", Config: original,
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("建任务失败: %v %v", err, created.GetStatus())
	}
	tid := created.GetTask().GetId()
	// 取消任务后才允许重试；这避免真实执行这个只用于参数复制的用例。
	if _, err := svc.CancelTask(ctx, &pb.TaskControlRequest{Id: tid}); err != nil {
		t.Fatal(err)
	}
	retried, err := svc.RetryTask(ctx, &pb.RetryTaskRequest{Id: tid, IdemKey: "retry-click-1"})
	if err != nil || retried.GetStatus().GetCode() != "" {
		t.Fatalf("重试失败: %v %v", err, retried.GetStatus())
	}
	var cfg map[string]any
	if err := json.Unmarshal([]byte(retried.Task.Config), &cfg); err != nil {
		t.Fatalf("派生配置应为 JSON: %v", err)
	}
	if cfg["method"] != "POST" || cfg["body"] != "hello" {
		t.Fatalf("方法/请求体必须保留在顶层，实际 %#v", cfg)
	}
	headers, ok := cfg["headers"].(map[string]any)
	if !ok || headers["X-Token"] != "abc" {
		t.Fatalf("请求头必须保留，实际 %#v", cfg["headers"])
	}
	again, err := svc.RetryTask(ctx, &pb.RetryTaskRequest{Id: tid, IdemKey: "retry-click-1"})
	if err != nil || again.GetStatus().GetCode() != "" {
		t.Fatalf("同键重发失败: %v %v", err, again.GetStatus())
	}
	if again.GetTask().GetId() != retried.GetTask().GetId() {
		t.Fatalf("同一幂等键不应派生第二条任务：%s != %s",
			again.GetTask().GetId(), retried.GetTask().GetId())
	}
}
