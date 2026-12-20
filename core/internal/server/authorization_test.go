package server

import (
	"context"
	"encoding/json"
	"strings"
	"sync"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

func rawProject(t *testing.T, h *harness, name string) string {
	t.Helper()
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	created, err := pb.NewProjectServiceClient(conn).CreateProject(ctx,
		&pb.CreateProjectRequest{Name: name})
	if err != nil {
		t.Fatalf("建项目失败: %v", err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建项目返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	projectID := created.GetProject().GetId()
	testDialStates.Range(func(_, value any) bool {
		state := value.(*testScopeState)
		if state.addr == h.addr {
			state.mu.Lock()
			state.project = projectID
			state.scopeID = ""
			state.mu.Unlock()
		}
		return true
	})
	return projectID
}

func createTestBaseline(
	t *testing.T, h *harness, projectID string,
	mutate func(*pb.CreateAuthorizationBaselineRequest),
) *pb.AuthorizationBaseline {
	t.Helper()
	conn := dialWithToken(t, h.addr)
	resetTestDialProject(conn, projectID)
	req := &pb.CreateAuthorizationBaselineRequest{
		AllowedActions: append([]string{}, storage.ValidAuthorizationActions...),
		AllowedTargets: []string{"*"},
		AllowedPorts:   "",
		BudgetJson:     "{}",
	}
	if mutate != nil {
		mutate(req)
	}
	resp, err := pb.NewTaskServiceClient(conn).CreateAuthorizationBaseline(
		context.Background(), req)
	if err != nil {
		t.Fatalf("创建授权基线失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("创建授权基线返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetBaseline()
}

func TestAuthorizationGuardDeniesWithoutBaselineAndScopeViolations(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pid := rawProject(t, h, "无授权基线项目")

	req := &pb.CreateTaskRequest{
		Type: "port_scan", Tool: tools.BuiltinPortScan,
		Target: "127.0.0.1", Ports: []int32{80}, Source: "ui",
	}
	resp, err := tc.CreateTask(ctx, req)
	if err != nil {
		t.Fatal(err)
	}
	if resp.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("无授权基线创建应被拒绝，实际 [%s] %s",
			resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	if !strings.Contains(resp.GetStatus().GetMessage(), "授权基线") {
		t.Fatalf("拒绝理由应说明缺少授权基线，实际：%s", resp.GetStatus().GetMessage())
	}
	_, total, lerr := h.store.ListTasks(ctx, storage.TaskFilter{ProjectID: pid})
	if lerr != nil || total != 0 {
		t.Fatalf("被拒的提交不应留下死任务: total=%d err=%v", total, lerr)
	}
	var deniedCount int
	if err := h.store.Reader().QueryRowContext(ctx, `
		SELECT COUNT(*) FROM authorization_decisions
		 WHERE project_id = ? AND decision = 'denied' AND reason_code = 'missing_baseline'`,
		pid).Scan(&deniedCount); err != nil {
		t.Fatal(err)
	}
	if deniedCount != 1 {
		t.Fatalf("拒绝裁决应留存 1 条 denied 决定，实际 %d", deniedCount)
	}

	baseline := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "80"
	})
	if baseline.Version != 1 || baseline.Status != storage.BaselineStatusActive {
		t.Fatalf("首个授权基线版本应为 active v1: %+v", baseline)
	}
	created, err := tc.CreateTask(ctx, req)
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("范围内创建应成功: %v %s", err, created.GetStatus().GetMessage())
	}
	taskRow := created.GetTask()
	if taskRow.AuthorizationState != "allowed" ||
		taskRow.AuthorizationDecisionId == "" || taskRow.GetOrigin() == nil {
		t.Fatalf("授权允许任务应带决定与来源: %+v", taskRow)
	}
	authResp, err := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: taskRow.Id})
	if err != nil || authResp.GetStatus().GetCode() != "" {
		t.Fatalf("查询任务授权失败: %v %s", err, authResp.GetStatus().GetMessage())
	}
	if authResp.GetDecision().GetDecision() != storage.DecisionAllowed ||
		authResp.GetBaseline().GetVersion() != 1 ||
		authResp.GetAuthorizationState() != "allowed" {
		t.Fatalf("任务授权查询结果错误: %+v", authResp)
	}

	outTarget, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: tools.BuiltinPortScan,
		Target: "127.0.0.2", Ports: []int32{80}, Source: "ui",
	})
	if err != nil || outTarget.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("越界目标应被拒绝: %v %+v", err, outTarget.GetStatus())
	}
	if !strings.Contains(outTarget.GetStatus().GetMessage(), "允许范围") {
		t.Fatalf("越界目标理由不清: %s", outTarget.GetStatus().GetMessage())
	}
	outPort, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "port_scan", Tool: tools.BuiltinPortScan,
		Target: "127.0.0.1", Ports: []int32{81}, Source: "ui",
	})
	if err != nil || outPort.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("越界端口应被拒绝: %v %+v", err, outPort.GetStatus())
	}

	// 替换基线为不允许人工重试：新尝试必须在派生时被拒绝。
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "80"
		req.AllowedActions = []string{"initial", "start"}
	})
	pending, err := tc.CreateTask(ctx, req)
	if err != nil || pending.GetStatus().GetCode() != "" {
		t.Fatalf("v2 基线建任务失败: %v %s", err, pending.GetStatus().GetMessage())
	}
	if _, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: pending.GetTask().Id}); err != nil {
		t.Fatal(err)
	}
	retried, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
		Id: pending.GetTask().Id, IdemKey: "denied-retry",
	})
	if err != nil || retried.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("基线不允许 manual_retry 时应拒绝派生: %v %+v", err, retried.GetStatus())
	}
	attempts, aerr := h.store.ListTaskAttempts(
		ctx, pending.GetTask().GetAttemptGroupId())
	if aerr != nil || len(attempts) != 1 {
		t.Fatalf("被拒的派生不应留下新尝试: %v %+v", aerr, attempts)
	}
}

func TestApprovalRequiredOneTimeConsumeAndReject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pid := rawProject(t, h, "审批绑定项目")
	cmd := fakeTool(t, "slow-ok", "exec sleep 0.3\necho ok\n")
	toolID := registerExternal(t, h, "slow-subfinder", "subfinder", cmd)
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"example.com"}
		req.ApprovalRequiredRisks = []string{"high"}
	})

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建待审批任务失败: %v %s", err, created.GetStatus().GetMessage())
	}
	taskRow := created.GetTask()
	if taskRow.Status != task.StatusPending ||
		taskRow.AuthorizationState != "approval_required" ||
		taskRow.ApprovalRequestId == "" {
		t.Fatalf("高风险任务应停在待审批: %+v", taskRow)
	}
	startResp, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskRow.Id})
	if err != nil || startResp.GetStatus().GetCode() != status.CodeApprovalRequired {
		t.Fatalf("未审批前不应启动: %v %+v", err, startResp.GetStatus())
	}
	decide, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
		Id: taskRow.ApprovalRequestId, Approve: true, Reason: "测试批准",
	})
	if err != nil || decide.GetStatus().GetCode() != "" {
		t.Fatalf("审批通过失败: %v %s", err, decide.GetStatus().GetMessage())
	}
	if decide.GetApproval().GetStatus() != storage.ApprovalApproved ||
		decide.GetApproval().GetDecidedBy() != audit.ActorUser {
		t.Fatalf("审批结果与本地操作者记录错误: %+v", decide.GetApproval())
	}
	again, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
		Id: taskRow.ApprovalRequestId, Approve: false,
	})
	if err != nil || again.GetStatus().GetCode() != status.CodeConflict {
		t.Fatalf("已审批单不能再次决定: %v %+v", err, again.GetStatus())
	}

	var wg sync.WaitGroup
	results := make([]*pb.StartTaskResponse, 2)
	errs := make([]error, 2)
	for i := 0; i < 2; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			results[i], errs[i] = tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskRow.Id})
		}(i)
	}
	wg.Wait()
	success := 0
	for i := range results {
		if errs[i] != nil {
			t.Fatalf("并发启动 %d 返回传输错误: %v", i, errs[i])
		}
		if results[i].GetStatus().GetCode() == "" {
			success++
		}
	}
	if success != 1 {
		t.Fatalf("两个并发启动只能有一个成功消费审批，实际成功 %d", success)
	}
	waitTaskStatusWithin(t, h, taskRow.Id, task.StatusSucceeded, 6*time.Second)
	auth, err := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: taskRow.Id})
	if err != nil || auth.GetApproval().GetStatus() != storage.ApprovalConsumed ||
		auth.GetApproval().GetConsumedAt() == "" {
		t.Fatalf("审批应在启动时一次性消费: %v %+v", err, auth.GetApproval())
	}

	// 拒绝路径：拒绝后任务保持等待但不可启动。
	cmd2 := fakeTool(t, "second-slow", "echo ok\n")
	tool2 := registerExternal(t, h, "second-subfinder", "subfinder", cmd2)
	other, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: tool2, Target: "example.com", Source: "ui",
	})
	if other.GetStatus().GetCode() != "" {
		t.Fatalf("创建第二个待审批任务失败: %s", other.GetStatus().GetMessage())
	}
	rejected, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
		Id: other.GetTask().GetApprovalRequestId(), Approve: false, Reason: "范围不确认",
	})
	if err != nil || rejected.GetStatus().GetCode() != "" ||
		rejected.GetApproval().GetStatus() != storage.ApprovalRejected {
		t.Fatalf("拒绝审批失败: %v %+v", err, rejected)
	}
	blocked, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: other.GetTask().GetId()})
	if err != nil || blocked.GetStatus().GetCode() != status.CodeApprovalInvalid {
		t.Fatalf("被拒绝的审批不能启动任务: %v %+v", err, blocked.GetStatus())
	}
}

func TestRetryReExecuteAndAutoRetryCreateFreshDecisions(t *testing.T) {
	t.Run("人工重试和重新执行生成新决定与新审批", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "尝试授权项目")
		cmd := fakeTool(t, "fail-high", "echo boom >&2\nexit 3\n")
		toolID := registerExternal(t, h, "fail-subfinder", "subfinder", cmd)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ApprovalRequiredRisks = []string{"high"}
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
		})
		origin := created.GetTask()
		if _, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
			Id: origin.GetApprovalRequestId(), Approve: true,
		}); err != nil {
			t.Fatal(err)
		}
		if st, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil ||
			st.GetStatus().GetCode() != "" {
			t.Fatalf("首次启动失败: %v %s", err, st.GetStatus().GetMessage())
		}
		waitTaskStatusWithin(t, h, origin.GetId(), task.StatusFailed, 6*time.Second)
		originAuth, err := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: origin.GetId()})
		if err != nil {
			t.Fatal(err)
		}
		oldDecision := originAuth.GetDecision().GetId()
		oldApproval := originAuth.GetApproval().GetId()
		if originAuth.GetApproval().GetStatus() != storage.ApprovalConsumed {
			t.Fatalf("原审批应已消费: %+v", originAuth.GetApproval())
		}
		retried, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
			Id: origin.GetId(), IdemKey: "retry-high",
		})
		if err != nil || retried.GetStatus().GetCode() != "" {
			t.Fatalf("人工重试失败: %v %s", err, retried.GetStatus().GetMessage())
		}
		next := retried.GetTask()
		if next.GetAttemptNo() != 2 ||
			next.GetAuthorizationDecisionId() == oldDecision ||
			next.GetApprovalRequestId() == oldApproval ||
			next.GetAuthorizationState() != "approval_required" ||
			next.GetStatus() != task.StatusPending {
			t.Fatalf("新尝试应生成新决定和新待审批单: %+v", next)
		}
		if st, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: next.GetId()}); st.GetStatus().GetCode() != status.CodeApprovalRequired {
			t.Fatalf("新尝试未审批前不能启动: %+v", st.GetStatus())
		}
		oldApprovalResp, _ := tc.ListApprovalRequests(ctx, &pb.ListApprovalRequestsRequest{TaskId: origin.GetId()})
		if len(oldApprovalResp.GetApprovals()) != 1 ||
			oldApprovalResp.GetApprovals()[0].GetStatus() != storage.ApprovalConsumed {
			t.Fatalf("原审批必须保持已消费且不可复用: %+v", oldApprovalResp.GetApprovals())
		}

		// 重新执行：对已完成任务派生新尝试，也必须带新的授权决定。
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "1"
		})
		done, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: tools.BuiltinPortScan,
			Target: "127.0.0.1", Ports: []int32{1}, Source: "ui",
		})
		if err != nil || done.GetStatus().GetCode() != "" {
			t.Fatalf("创建低风险任务失败: %v %s", err, done.GetStatus().GetMessage())
		}
		if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: done.GetTask().GetId()}); err != nil {
			t.Fatal(err)
		}
		waitTaskStatusWithin(t, h, done.GetTask().GetId(), task.StatusSucceeded, 6*time.Second)
		reRun, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
			Id: done.GetTask().GetId(), ReExecute: true, IdemKey: "reexec",
		})
		if err != nil || reRun.GetStatus().GetCode() != "" {
			t.Fatalf("重新执行失败: %v %s", err, reRun.GetStatus().GetMessage())
		}
		if reRun.GetTask().GetAuthorizationDecisionId() == done.GetTask().GetAuthorizationDecisionId() ||
			reRun.GetTask().GetAttemptNo() != 2 ||
			reRun.GetTask().GetStatus() != task.StatusPending {
			t.Fatalf("重新执行必须生成新决定与新尝试: %+v", reRun.GetTask())
		}
	})

	t.Run("自动重试遇到审批要求时停在待审批", func(t *testing.T) {
		h := newHarnessAutoRetry(t, 2)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "自动重试审批项目")
		cmd := fakeTool(t, "fail-auto", "echo boom >&2\nexit 4\n")
		toolID := registerExternal(t, h, "auto-fail-subfinder", "subfinder", cmd)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ApprovalRequiredRisks = []string{"high"}
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
		})
		origin := created.GetTask()
		if _, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
			Id: origin.GetApprovalRequestId(), Approve: true,
		}); err != nil {
			t.Fatal(err)
		}
		if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil {
			t.Fatal(err)
		}
		waitTaskStatusWithin(t, h, origin.GetId(), task.StatusFailed, 6*time.Second)
		jobs, lerr := h.store.ListTaskRetryJobs(ctx, origin.GetId())
		if lerr != nil || len(jobs) != 1 || jobs[0].Status != storage.RetryJobScheduled {
			t.Fatalf("失败终态应写入自动重试 job: %v %+v", lerr, jobs)
		}
		if err := runDueTaskRetries(ctx, h.deps,
			time.Now().Add(time.Hour), time.Minute); err != nil {
			t.Fatalf("执行到期自动重试失败: %v", err)
		}
		attempts, aerr := h.store.ListTaskAttempts(ctx, origin.GetAttemptGroupId())
		if aerr != nil || len(attempts) != 2 {
			t.Fatalf("应派生第 2 次尝试: %v %+v", aerr, attempts)
		}
		second := attempts[1]
		if second.Status != task.StatusPending ||
			second.AuthorizationDecisionID == origin.GetAuthorizationDecisionId() ||
			second.ApprovalRequestID == origin.GetApprovalRequestId() ||
			second.AuthorizationState != "approval_required" {
			t.Fatalf("自动重试应带新决定并停在待审批: %+v", second)
		}
		time.Sleep(150 * time.Millisecond)
		cur, _ := h.store.GetTask(ctx, second.ID)
		if cur.Status != task.StatusPending {
			t.Fatalf("需要审批的自动重试不得自动启动，当前状态 %s", cur.Status)
		}
		jobs, _ = h.store.ListTaskRetryJobs(ctx, origin.GetId())
		if len(jobs) != 1 || jobs[0].Status != storage.RetryJobDone ||
			jobs[0].DerivedTaskID != second.ID {
			t.Fatalf("自动重试 job 应指向派生尝试并完成: %+v", jobs)
		}
	})

	t.Run("自动重试到期时授权已撤销则跳过", func(t *testing.T) {
		h := newHarnessAutoRetry(t, 2)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "自动重试撤销项目")
		cmd := fakeTool(t, "auto-fail-low", "echo boom >&2\nexit 5\n")
		toolID := registerExternal(t, h, "auto-fail-low-tool", "subfinder", cmd)
		baseline := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
		})
		origin := created.GetTask()
		if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil {
			t.Fatal(err)
		}
		waitTaskStatusWithin(t, h, origin.GetId(), task.StatusFailed, 6*time.Second)
		jobs, _ := h.store.ListTaskRetryJobs(ctx, origin.GetId())
		if len(jobs) != 1 || jobs[0].Status != storage.RetryJobScheduled {
			t.Fatalf("应存在待执行自动重试 job: %+v", jobs)
		}
		if _, err := tc.RevokeAuthorizationBaseline(ctx,
			&pb.RevokeAuthorizationBaselineRequest{Id: baseline.GetId()}); err != nil {
			t.Fatal(err)
		}
		if err := runDueTaskRetries(ctx, h.deps,
			time.Now().Add(time.Hour), time.Minute); err != nil {
			t.Fatal(err)
		}
		attempts, _ := h.store.ListTaskAttempts(ctx, origin.GetAttemptGroupId())
		if len(attempts) != 1 {
			t.Fatalf("授权撤销后自动重试不得派生新尝试: %+v", attempts)
		}
		jobs, _ = h.store.ListTaskRetryJobs(ctx, origin.GetId())
		if len(jobs) != 1 || jobs[0].Status != storage.RetryJobSkipped {
			t.Fatalf("授权撤销后自动重试 job 应 skipped: %+v", jobs)
		}
	})
}

func TestBaselineRevokeSupersedeExpiryAndStopConfirmation(t *testing.T) {
	t.Run("运行中任务撤销基线后停止并确认", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "撤销运行项目")
		cmd := fakeTool(t, "slow-revoke", "exec sleep 5\n")
		toolID := registerExternal(t, h, "slow-revoke-tool", "subfinder", cmd)
		baseline := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
		})
		taskID := created.GetTask().GetId()
		if st, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskID}); err != nil ||
			st.GetStatus().GetCode() != "" {
			t.Fatalf("启动运行中任务失败: %v %s", err, st.GetStatus().GetMessage())
		}
		waitTaskStatusWithin(t, h, taskID, task.StatusRunning, 3*time.Second)
		revoked, err := tc.RevokeAuthorizationBaseline(ctx,
			&pb.RevokeAuthorizationBaselineRequest{Id: baseline.GetId(), Reason: "测试撤销"})
		if err != nil || revoked.GetStatus().GetCode() != "" {
			t.Fatalf("撤销基线失败: %v %s", err, revoked.GetStatus().GetMessage())
		}
		if revoked.GetStoppedTasks() < 1 {
			t.Fatalf("撤销应影响 1 个运行中任务，实际 %d", revoked.GetStoppedTasks())
		}
		final := waitTaskStatusWithin(t, h, taskID, task.StatusCancelled, 5*time.Second)
		if final.StopRequestedAt == "" || final.StopConfirmedAt == "" ||
			final.StopState != "stop_confirmed" {
			t.Fatalf("任务应在执行器确认后记录 stop_confirmed: %+v", final)
		}
		jobs, _ := h.store.ListTaskRetryJobs(ctx, taskID)
		if len(jobs) != 0 {
			t.Fatalf("授权撤销导致的停止不得进入自动重试: %+v", jobs)
		}
	})

	t.Run("等待中任务在基线撤销/替代/过期后无法启动", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "基线失效等待项目")
		v1 := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "1"
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: tools.BuiltinPortScan,
			Target: "127.0.0.1", Ports: []int32{1}, Source: "ui",
		})
		pendingID := created.GetTask().GetId()
		if _, err := tc.RevokeAuthorizationBaseline(ctx,
			&pb.RevokeAuthorizationBaselineRequest{Id: v1.GetId()}); err != nil {
			t.Fatal(err)
		}
		blocked, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: pendingID})
		if blocked.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("基线撤销后等待任务应被拒绝启动: %+v", blocked.GetStatus())
		}
		taskAuth, _ := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: pendingID})
		if taskAuth.GetAuthorizationState() != storage.BaselineStatusRevoked {
			t.Fatalf("等待任务应显示授权已撤销: %+v", taskAuth)
		}
		// 恢复授权后必须派生新 Attempt、生成新决定，不能复用被撤销基线的旧决定。
		v2 := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "1"
		})
		if _, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: pendingID}); err != nil {
			t.Fatal(err)
		}
		recovered, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
			Id: pendingID, IdemKey: "recover-after-revoke",
		})
		if err != nil || recovered.GetStatus().GetCode() != "" {
			t.Fatalf("新基线后恢复应能派生新尝试: %v %s", err, recovered.GetStatus().GetMessage())
		}
		if recovered.GetTask().GetAuthorizationDecisionId() ==
			created.GetTask().GetAuthorizationDecisionId() ||
			recovered.GetTask().GetAttemptNo() != 2 ||
			recovered.GetTask().GetAuthorizationState() != "allowed" {
			t.Fatalf("恢复必须是新 Attempt + 新授权决定: %+v", recovered.GetTask())
		}

		// 在 v2 下建一个等待任务，再用 v3 替代 → 旧等待任务被替代。
		created2, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: tools.BuiltinPortScan,
			Target: "127.0.0.1", Ports: []int32{1}, Source: "ui",
		})
		v3 := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "1"
		})
		if v3.Version != 3 || v2.Version != 2 {
			t.Fatalf("基线版本应递增: v2=%d v3=%d", v2.Version, v3.Version)
		}
		blocked2, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: created2.GetTask().GetId()})
		if blocked2.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("基线被替代后旧等待任务应无法启动: %+v", blocked2.GetStatus())
		}
		auth2, _ := tc.GetTaskAuthorization(ctx,
			&pb.GetTaskAuthorizationRequest{Id: created2.GetTask().GetId()})
		if auth2.GetAuthorizationState() != storage.BaselineStatusSuperseded {
			t.Fatalf("旧任务应显示授权已被替代: %+v", auth2)
		}
		_ = pendingID
	})

	t.Run("基线到期后等待任务不能启动、运行任务收到停止请求", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "到期项目")
		cmd := fakeTool(t, "slow-expire", "exec sleep 5\n")
		toolID := registerExternal(t, h, "slow-expire-tool", "subfinder", cmd)
		expires := time.Now().UTC().Add(2 * time.Second).Format(time.RFC3339)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ExpiresAt = expires
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
		})
		pendingTask, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: tools.BuiltinPortScan,
			Target: "example.com", Ports: []int32{1}, Source: "ui",
		})
		if pendingTask.GetStatus().GetCode() != "" {
			t.Fatalf("到期前创建等待任务失败: %s", pendingTask.GetStatus().GetMessage())
		}
		taskID := created.GetTask().GetId()
		if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskID}); err != nil {
			t.Fatal(err)
		}
		waitTaskStatusWithin(t, h, taskID, task.StatusRunning, 3*time.Second)
		if err := runAuthorizationExpirySweep(ctx, h.deps, time.Now().UTC().Add(3*time.Second)); err != nil {
			t.Fatalf("执行到期清扫失败: %v", err)
		}
		final := waitTaskStatusWithin(t, h, taskID, task.StatusCancelled, 5*time.Second)
		if final.StopRequestedAt == "" || final.StopConfirmedAt == "" {
			t.Fatalf("到期后运行中任务应停止并确认: %+v", final)
		}
		// 新建一个等待任务，在已经到期的基线下无法启动。
		expiredBase, _ := tc.GetAuthorizationBaseline(ctx, &pb.GetAuthorizationBaselineRequest{})
		if expiredBase.GetActive() != nil {
			t.Fatalf("到期基线不应再显示 active: %+v", expiredBase.GetActive())
		}
		blocked, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: pendingTask.GetTask().GetId()})
		if blocked.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("基线到期后等待任务不能启动: %+v", blocked.GetStatus())
		}
		blockedAuth, _ := tc.GetTaskAuthorization(ctx,
			&pb.GetTaskAuthorizationRequest{Id: pendingTask.GetTask().GetId()})
		if blockedAuth.GetAuthorizationState() != storage.BaselineStatusExpired {
			t.Fatalf("等待任务应显示授权已过期: %+v", blockedAuth)
		}
	})

	t.Run("执行器无法确认停止时保留 stop_unconfirmed", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pid := rawProject(t, h, "停止无法确认项目")
		baseline := createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "1"
		})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: "port_scan", Tool: tools.BuiltinPortScan,
			Target: "127.0.0.1", Ports: []int32{1}, Source: "ui",
		})
		taskID := created.GetTask().GetId()
		// 模拟“库里 running、但本进程执行器没有该任务句柄”的现场。
		if _, err := h.store.Writer().ExecContext(ctx,
			`UPDATE tasks SET status='running', started_at=? WHERE id=?`,
			time.Now().UTC().Format(time.RFC3339), taskID,
		); err != nil {
			t.Fatal(err)
		}
		if _, err := tc.RevokeAuthorizationBaseline(ctx,
			&pb.RevokeAuthorizationBaselineRequest{Id: baseline.GetId()}); err != nil {
			t.Fatal(err)
		}
		row, gerr := h.store.GetTask(ctx, taskID)
		if gerr != nil {
			t.Fatal(gerr)
		}
		if row.StopRequestedAt == "" || row.StopUnconfirmedAt == "" ||
			row.StopConfirmedAt != "" || row.StopState != "stop_unconfirmed" ||
			row.Status != task.StatusRunning {
			t.Fatalf("无法确认停止时不得伪造已停止: %+v", row)
		}
	})
}

func TestAuthorizationFailClosedOnToolFingerprintChangeAndLegacyTasks(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pid := rawProject(t, h, "指纹与历史项目")
	cmd := fakeTool(t, "fingerprint-tool", "echo ok\n")
	toolID := registerExternal(t, h, "fingerprint-subfinder", "subfinder", cmd)
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"example.com"}
	})
	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: toolID, Target: "example.com", Source: "ui",
	})
	taskID := created.GetTask().GetId()

	// 修改外部工具登记命令/版本 → 旧授权决定指纹失效。
	raw := h.store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	entries := tools.ParseExternal(raw)
	if len(entries) != 1 {
		t.Fatalf("应有一条外部工具登记，实际 %d", len(entries))
	}
	entries[0].Version = "9.9.9"
	updated, _ := json.Marshal(entries)
	if _, err := h.store.Writer().ExecContext(ctx,
		`UPDATE settings SET value = ? WHERE key = ?`, string(updated), tools.ExternalSettingKey,
	); err != nil {
		t.Fatal(err)
	}
	blocked, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: taskID})
	if err != nil || blocked.GetStatus().GetCode() != status.CodeAuthorizationStale ||
		!strings.Contains(blocked.GetStatus().GetMessage(), "指纹") {
		t.Fatalf("工具指纹变化后必须 fail-closed: %v %+v", err, blocked.GetStatus())
	}

	// 历史 pending 任务无决定：启动前生成新的 start 决定，而不是直接放行或伪造旧依据。
	hist, terr := storage.NewTask(pid, "recon", tools.BuiltinPortScan, "127.0.0.1", "ui", []int{1})
	if terr != nil {
		t.Fatal(terr)
	}
	hist.SpecHash = ""
	if err := h.store.CreateTask(ctx, hist); err != nil {
		t.Fatal(err)
	}
	old, _ := tc.GetTask(ctx, &pb.GetTaskRequest{Id: hist.ID})
	if old.GetTask().AuthorizationState != "unrecorded" {
		t.Fatalf("历史任务应显示未记录授权依据: %+v", old.GetTask())
	}
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "1"
	})
	started, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: hist.ID})
	if err != nil || started.GetStatus().GetCode() != "" {
		t.Fatalf("历史等待任务补授权后应能启动: %v %s", err, started.GetStatus().GetMessage())
	}
	after, _ := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: hist.ID})
	if after.GetDecision() == nil || after.GetDecision().GetAction() != "start" ||
		after.GetDecision().GetDecision() != storage.DecisionAllowed {
		t.Fatalf("历史任务启动前应生成新的 start 授权决定: %+v", after)
	}
	waitTaskStatusWithin(t, h, hist.ID, task.StatusSucceeded, 6*time.Second)
}

func TestAllSourceChannelsUseSameAuthorizationGuard(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	pid := rawProject(t, h, "全来源无基线项目")
	for _, source := range []string{"ui", "ai", "workflow", "scheduler", "mcp"} {
		_, serr := createTaskCore(ctx, h.deps, createTaskArgs{
			ProjectID: pid,
			Type:      "port_scan",
			Tool:      tools.BuiltinPortScan,
			Target:    "127.0.0.1",
			Ports:     []int{1},
			Source:    source,
			Actor:     audit.ActorUser,
			Origin: storage.TaskOriginRow{
				Channel: source, Label: "来源测试",
			},
			Purpose: "测试",
		})
		if serr == nil || serr.Code != status.CodeAuthorizationDenied {
			t.Fatalf("来源 %s 无基线时也必须经过同一授权守卫，实际 %+v", source, serr)
		}
	}
	// 同一项目配置基线后，各来源使用同一 createTaskCore 都能获得 decision。
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "1"
	})
	for _, source := range []string{"ui", "ai", "workflow", "scheduler", "mcp"} {
		row, serr := createTaskCore(ctx, h.deps, createTaskArgs{
			ProjectID: pid,
			Type:      "port_scan",
			Tool:      tools.BuiltinPortScan,
			Target:    "127.0.0.1",
			Ports:     []int{1},
			Source:    source,
			Actor:     audit.ActorUser,
			Origin: storage.TaskOriginRow{
				Channel: source, Label: "来源测试",
			},
			Purpose: "测试",
		})
		if serr != nil || row.AuthorizationState != "allowed" ||
			row.AuthorizationDecisionID == "" {
			t.Fatalf("来源 %s 建任务应生成授权决定: %v %+v", source, serr, row)
		}
	}
}
