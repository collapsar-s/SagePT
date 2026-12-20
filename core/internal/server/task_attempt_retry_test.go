package server

import (
	"context"
	"database/sql"
	"path/filepath"
	"sync"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/outbound"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

func makeFailingRetryTask(t *testing.T, h *harness, projectID string) (string, string) {
	t.Helper()
	ctx := context.Background()
	conn := dialWithToken(t, h.addr)
	resetTestDialProject(conn, projectID)
	cmd := fakeTool(t, "fail-scan", "echo boom >&2\nexit 7\n")
	toolID := registerExternal(t, h, "subfinder", "subfinder", cmd)
	tc := pb.NewTaskServiceClient(conn)
	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type:      "recon",
		Tool:      toolID,
		Target:    "example.com",
		Source:    "ui",
		Origin: &pb.TaskOrigin{
			Channel: "ui", Label: "人工创建任务",
		},
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建失败任务失败: %v %v", err, created.GetStatus())
	}
	taskID := created.GetTask().GetId()
	if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskID}); err != nil {
		t.Fatalf("开始失败任务失败: %v", err)
	}
	waitTaskStatusWithin(t, h, taskID, task.StatusFailed, 8*time.Second)
	return taskID, toolID
}

func TestAutoRetryPersistsAndSurvivesStoreExecutorRebuild(t *testing.T) {
	h := newHarnessAutoRetry(t, 3)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	projectID := newProject(t, conn, "自动重试持久项目")
	taskID, _ := makeFailingRetryTask(t, h, projectID)

	origin, gerr := h.store.GetTask(ctx, taskID)
	if gerr != nil {
		t.Fatal(gerr)
	}
	jobs, lerr := h.store.ListTaskRetryJobs(ctx, taskID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobScheduled ||
		jobs[0].RetryRound != 1 {
		t.Fatalf("失败终态应原子写入 1 条待执行自动重试任务: %+v", jobs)
	}
	attempts, aerr := h.store.ListTaskAttempts(ctx, origin.AttemptGroupID)
	if aerr != nil || len(attempts) != 1 {
		t.Fatalf("等待期间不应提前派生新尝试: %v %+v", aerr, attempts)
	}

	// 模拟等待期间核心重启：关闭旧 Store，重建 Store + Executor + 依赖。
	dbPath := h.store.Path()
	if err := h.store.Close(); err != nil {
		t.Fatalf("关闭旧 Store 失败: %v", err)
	}
	reopened, err := storage.Open(filepath.Clean(dbPath), storage.Options{})
	if err != nil {
		t.Fatalf("重建 Store 失败: %v", err)
	}
	t.Cleanup(func() { _ = reopened.Close() })
	planner := NewTaskRetryPlanner(reopened, 3)
	rebuiltExec := executor.New(executor.Deps{
		Store: reopened, Audit: h.auditLg, Bus: h.bus,
		Proxy: outbound.New(), RetryPlanner: planner,
		AuthorizationGuard: NewAuthorizationGuard(reopened, h.auditLg, h.bus),
	})
	rebuiltDeps := Deps{
		Store: reopened, Audit: h.auditLg, Bus: h.bus,
		Executor: rebuiltExec, AutoRetryLimit: 3,
	}
	// 重启本身撤销旧作用域；测试在此显式重开项目，才允许后续自动派发。
	rebuiltDeps.Scopes = projectscope.NewManager(time.Minute)
	if _, serr := rebuiltDeps.Scopes.Open(projectID, "retry-restart-window"); serr != nil {
		t.Fatal(serr)
	}
	// 启动时应释放遗留 claimed 租约，然后由 worker 从 SQLite 领取到期任务。
	if err := reopened.ResetClaimedTaskRetryJobs(ctx, time.Now()); err != nil {
		t.Fatal(err)
	}
	if err := runDueTaskRetries(ctx, rebuiltDeps,
		time.Now().Add(time.Minute), time.Minute); err != nil {
		t.Fatalf("重建后执行自动重试失败: %v", err)
	}

	attempts, aerr = reopened.ListTaskAttempts(ctx, origin.AttemptGroupID)
	if aerr != nil {
		t.Fatal(aerr)
	}
	if len(attempts) != 2 {
		t.Fatalf("重建后应派生第 2 次尝试，实际 %d 条", len(attempts))
	}
	second := attempts[1]
	if second.AttemptNo != 2 || second.TriggerKind != task.TriggerAutoRetry ||
		second.PreviousTaskID != origin.ID || second.RetryOf != origin.ID {
		t.Fatalf("自动重试尝试元数据错误: %+v", second)
	}
	if second.Config != origin.Config || second.SpecHash != origin.SpecHash {
		t.Fatalf("自动重试应复制相同语义配置与摘要: %+v vs %+v", second, origin)
	}
	jobs, lerr = reopened.ListTaskRetryJobs(ctx, taskID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobDone ||
		jobs[0].DerivedTaskID != second.ID {
		t.Fatalf("任务应标记 done 并指向派生尝试: %+v", jobs)
	}
	// 新尝试会自动起跑；等它失败收尾，避免 goroutine 在测试清理后还动库。
	waitTaskStatusWithin(t, &harness{store: reopened}, second.ID,
		task.StatusFailed, 8*time.Second)
}

func TestManualRetrySupersedesScheduledAutoRetry(t *testing.T) {
	h := newHarnessAutoRetry(t, 3)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	projectID := newProject(t, conn, "人工取代自动重试项目")
	taskID, _ := makeFailingRetryTask(t, h, projectID)
	origin, _ := h.store.GetTask(ctx, taskID)
	tc := pb.NewTaskServiceClient(conn)

	manual, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
		Id: taskID, IdemKey: "manual-before-auto",
		TriggerKind: task.TriggerManualRetry,
	})
	if err != nil || manual.GetStatus().GetCode() != "" {
		t.Fatalf("人工重试失败: %v %v", err, manual.GetStatus())
	}
	derived := manual.GetTask()
	if derived.GetTriggerKind() != task.TriggerManualRetry ||
		derived.GetAttemptNo() != 2 ||
		derived.GetPreviousTaskId() != taskID ||
		derived.GetStatus() != task.StatusPending {
		t.Fatalf("人工重试应派生等待中的第 2 次尝试: %+v", derived)
	}
	if derived.GetAttemptGroupId() != origin.AttemptGroupID {
		t.Fatalf("派生尝试应沿用同一任务组: %s != %s",
			derived.GetAttemptGroupId(), origin.AttemptGroupID)
	}

	jobs, lerr := h.store.ListTaskRetryJobs(ctx, taskID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobSkipped {
		t.Fatalf("人工重试应把同一前驱的待执行自动重试标为 skipped: %+v", jobs)
	}
	if err := runRetryTickForTest(t, h, ctx,
		time.Now().Add(time.Hour), time.Minute); err != nil {
		t.Fatal(err)
	}
	attempts, aerr := h.store.ListTaskAttempts(ctx, origin.AttemptGroupID)
	if aerr != nil || len(attempts) != 2 {
		t.Fatalf("已人工重试后不应再自动派生: %v %+v", aerr, attempts)
	}
	// 同一前驱不能再分叉出第二条尝试。
	again, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
		Id: taskID, IdemKey: "manual-second-branch",
	})
	if err != nil || again.GetStatus().GetCode() != "CONFLICT" {
		t.Fatalf("同一前驱再次重试应报冲突，实际 %v %v", err, again.GetStatus())
	}
}

func TestConcurrentSameRetryRequestCreatesOneAttempt(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	newProject(t, conn, "并发重试项目")
	tc := pb.NewTaskServiceClient(conn)
	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: tools.BuiltinPortScan,
		Target: "127.0.0.1", Source: "ui",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("建任务失败: %v %v", err, created.GetStatus())
	}
	originID := created.GetTask().GetId()
	if _, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: originID}); err != nil {
		t.Fatal(err)
	}

	var wg sync.WaitGroup
	results := make([]*pb.RetryTaskResponse, 2)
	errs := make([]error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			results[i], errs[i] = tc.RetryTask(ctx, &pb.RetryTaskRequest{
				Id: originID, IdemKey: "same-request-id",
			})
		}(i)
	}
	wg.Wait()
	for i := range results {
		if errs[i] != nil || results[i].GetStatus().GetCode() != "" {
			t.Fatalf("并发同请求重试 %d 失败: %v %v", i, errs[i], results[i].GetStatus())
		}
	}
	if results[0].GetTask().GetId() != results[1].GetTask().GetId() {
		t.Fatalf("同一 request_id 并发应返回同一条尝试: %s != %s",
			results[0].GetTask().GetId(), results[1].GetTask().GetId())
	}
	origin, _ := h.store.GetTask(ctx, originID)
	attempts, lerr := h.store.ListTaskAttempts(ctx, origin.AttemptGroupID)
	if lerr != nil || len(attempts) != 2 {
		t.Fatalf("并发同请求只应生成 1 条派生尝试: %v %+v", lerr, attempts)
	}
}

func TestAutoRetryRechecksEligibilityAtDueTime(t *testing.T) {
	ctx := context.Background()

	t.Run("项目归档", func(t *testing.T) {
		h := newHarnessAutoRetry(t, 2)
		conn := dialWithToken(t, h.addr)
		pid := newProject(t, conn, "归档项目")
		tc := pb.NewTaskServiceClient(conn)
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: tools.BuiltinPortScan,
			Target: "127.0.0.1", Source: "ui",
		})
		taskID := created.GetTask().GetId()
		seedRetryJobForTest(t, h, taskID, task.StatusFailed)
		if _, err := h.store.Writer().ExecContext(ctx,
			`UPDATE projects SET status = 'archived' WHERE id = ?`, pid); err != nil {
			t.Fatal(err)
		}
		runRetryTickForTest(t, h, ctx, time.Now(), time.Minute)
		assertRetryJobSkipped(t, h, taskID)
	})

	t.Run("工具禁用", func(t *testing.T) {
		h := newHarnessAutoRetry(t, 2)
		conn := dialWithToken(t, h.addr)
		newProject(t, conn, "禁用工具项目")
		cmd := fakeTool(t, "echo-scan", "echo ok\n")
		toolID := registerExternal(t, h, "subfinder", "subfinder", cmd)
		tc := pb.NewTaskServiceClient(conn)
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID,
			Target: "example.com", Source: "ui",
		})
		taskID := created.GetTask().GetId()
		seedRetryJobForTest(t, h, taskID, task.StatusFailed)
		if _, err := pb.NewToolServiceClient(conn).SetExternalToolState(ctx,
			&pb.SetExternalToolStateRequest{Id: toolID, Enabled: false}); err != nil {
			t.Fatal(err)
		}
		runRetryTickForTest(t, h, ctx, time.Now(), time.Minute)
		assertRetryJobSkipped(t, h, taskID)
	})

	for _, finalStatus := range []string{task.StatusCancelled, task.StatusSucceeded} {
		t.Run("原任务变为"+finalStatus, func(t *testing.T) {
			h := newHarnessAutoRetry(t, 2)
			conn := dialWithToken(t, h.addr)
			newProject(t, conn, "状态已变项目-"+finalStatus)
			tc := pb.NewTaskServiceClient(conn)
			created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
				Type: "recon", Tool: tools.BuiltinPortScan,
				Target: "127.0.0.1", Source: "ui",
			})
			taskID := created.GetTask().GetId()
			seedRetryJobForTest(t, h, taskID, finalStatus)
			runRetryTickForTest(t, h, ctx, time.Now(), time.Minute)
			assertRetryJobSkipped(t, h, taskID)
		})
	}
}

func seedRetryJobForTest(t *testing.T, h *harness, taskID, status string) {
	t.Helper()
	ctx := context.Background()
	row, gerr := h.store.GetTask(ctx, taskID)
	if gerr != nil {
		t.Fatal(gerr)
	}
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx,
			`UPDATE tasks SET status = ? WHERE id = ?`, status, taskID); err != nil {
			return err
		}
		_, err := h.store.ScheduleTaskRetryTx(ctx, tx, storage.TaskRetryJobRow{
			OriginTaskID: taskID, AttemptGroupID: row.AttemptGroupID,
			RetryRound: 1, DueAt: storage.FormatRetryTime(time.Now().Add(-time.Second)),
			Status: storage.RetryJobScheduled, IdemKey: "test-auto:" + taskID + ":1",
		})
		return err
	}); err != nil {
		t.Fatal(err)
	}
}

func runRetryTickForTest(
	t *testing.T, h *harness, ctx context.Context, now time.Time, lease time.Duration,
) error {
	t.Helper()
	if err := runDueTaskRetries(ctx, h.deps, now, lease); err != nil {
		t.Fatalf("执行自动重试 worker 单轮失败: %v", err)
	}
	return nil
}

func assertRetryJobSkipped(t *testing.T, h *harness, taskID string) {
	t.Helper()
	ctx := context.Background()
	jobs, lerr := h.store.ListTaskRetryJobs(ctx, taskID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobSkipped ||
		jobs[0].LastError == "" {
		t.Fatalf("到期复核不满足时应跳过并留下原因: %+v", jobs)
	}
	row, _ := h.store.GetTask(ctx, taskID)
	attempts, aerr := h.store.ListTaskAttempts(ctx, row.AttemptGroupID)
	if aerr != nil || len(attempts) != 1 {
		t.Fatalf("跳过时不应派生新尝试: %v %+v", aerr, attempts)
	}
}

func TestAutoRetryStopsAtConfiguredLimit(t *testing.T) {
	h := newHarnessAutoRetry(t, 1)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pid := newProject(t, conn, "自动重试上限项目")
	firstID, _ := makeFailingRetryTask(t, h, pid)
	origin, _ := h.store.GetTask(ctx, firstID)
	// 让第一轮到期，自动派生并启动第 2 次尝试。
	runRetryTickForTest(t, h, ctx, time.Now().Add(time.Minute), time.Minute)
	attempts, aerr := h.store.ListTaskAttempts(ctx, origin.AttemptGroupID)
	if aerr != nil || len(attempts) != 2 {
		t.Fatalf("应派生第二轮失败尝试: %v %+v", aerr, attempts)
	}
	secondID := attempts[1].ID
	waitTaskStatusWithin(t, h, secondID, task.StatusFailed, 8*time.Second)
	second, _ := h.store.GetTask(ctx, secondID)
	if second.TriggerKind != task.TriggerAutoRetry {
		t.Fatalf("第二轮尝试触发方式应为 auto_retry: %s", second.TriggerKind)
	}
	jobs, lerr := h.store.ListTaskRetryJobs(ctx, secondID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 0 {
		t.Fatalf("达到上限后不应继续入队自动重试: %+v", jobs)
	}
}
