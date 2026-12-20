package server

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
	"google.golang.org/protobuf/proto"
)

func epTestSteps() []*pb.ExecutionPlanStepInput {
	return []*pb.ExecutionPlanStepInput{{
		StepKey: "step-1", StepNo: 1, Title: "入口端口探测",
		Action: "port_scan", ToolId: tools.BuiltinPortScan,
		Target: "127.0.0.1", Ports: []int32{80}, ParamsJson: "{}",
		RiskLevel: "low", ExpectedOutputs: "[]", DependsOn: "[]",
		StopCondition: "完成端口探测后结束",
	}}
}

func TestExecutionPlanVersionApprovalAndTaskBinding(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pc := pb.NewExecutionPlanServiceClient(conn)
	pid := rawProject(t, h, "执行计划绑定项目")
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "80"
	})

	createResp, err := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
		Title: "入口探测计划", Goal: "确认入口开放端口",
		Steps: epTestSteps(),
	})
	if err != nil || createResp.GetStatus().GetCode() != "" {
		t.Fatalf("创建计划草稿失败: %v %s", err, createResp.GetStatus().GetMessage())
	}
	plan := createResp.GetPlan()
	steps := createResp.GetSteps()
	if plan.GetStatus() != storage.PlanStatusDraft || plan.GetVersion() != 1 ||
		plan.GetContentHash() == "" || len(steps) != 1 || steps[0].GetSpecHash() == "" {
		t.Fatalf("草稿计划字段不完整: %+v %+v", plan, steps)
	}
	if plan.GetStepCount() != 1 || plan.GetBaselineVersion() != 1 {
		t.Fatalf("计划应绑定基线 v1 且有 1 个步骤: %+v", plan)
	}

	boundReq := &pb.CreateTaskRequest{
		Type: steps[0].GetAction(), Tool: steps[0].GetToolId(),
		Target: steps[0].GetTarget(), Ports: steps[0].GetPorts(),
		Config: steps[0].GetParamsJson(), Source: "ui",
		PlanVersionId: plan.GetId(), PlanStepId: steps[0].GetId(),
		Origin: &pb.TaskOrigin{Channel: "ui", Label: "计划步骤任务"},
	}
	denied, err := tc.CreateTask(ctx, boundReq)
	if err != nil || denied.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("draft 计划不能授权创建任务: %v %+v", err, denied.GetStatus())
	}
	if !strings.Contains(denied.GetStatus().GetMessage(), "草稿") {
		t.Fatalf("拒绝理由应说明计划仍是草稿: %s", denied.GetStatus().GetMessage())
	}
	_, total, _ := h.store.ListTasks(ctx, storage.TaskFilter{ProjectID: pid})
	if total != 0 {
		t.Fatalf("被拒的计划绑定任务不应落库，实际 %d", total)
	}
	var deniedDecisions int
	if err := h.store.Reader().QueryRowContext(ctx, `
		SELECT COUNT(*) FROM authorization_decisions
		 WHERE plan_ref = ? AND step_ref = ? AND decision = 'denied' AND reason_code = 'plan_draft'`,
		plan.GetId(), steps[0].GetId()).Scan(&deniedDecisions); err != nil {
		t.Fatal(err)
	}
	if deniedDecisions != 1 {
		t.Fatalf("被拒计划绑定应留下带 plan_ref/step_ref 的决定，实际 %d", deniedDecisions)
	}

	submitResp, err := pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
	if err != nil || submitResp.GetStatus().GetCode() != "" ||
		submitResp.GetPlan().GetStatus() != storage.PlanStatusPendingApproval {
		t.Fatalf("提交计划失败: %v %+v", err, submitResp)
	}
	approveResp, err := pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{
		Id: plan.GetId(), Reason: "批准入口探测",
	})
	if err != nil || approveResp.GetStatus().GetCode() != "" ||
		approveResp.GetPlan().GetStatus() != storage.PlanStatusApproved ||
		!approveResp.GetPlan().GetEffectiveValid() {
		t.Fatalf("批准计划失败: %v %+v", err, approveResp)
	}
	detail, err := pc.GetExecutionPlan(ctx, &pb.GetExecutionPlanRequest{Id: plan.GetId()})
	if err != nil || detail.GetPlan().GetStatus() != storage.PlanStatusApproved ||
		len(detail.GetSteps()) != 1 || len(detail.GetReviews()) != 2 {
		t.Fatalf("计划详情应含步骤与两条审批记录: %v %+v", err, detail)
	}
	if detail.GetReviews()[0].GetAction() != storage.PlanReviewSubmitted ||
		detail.GetReviews()[1].GetAction() != storage.PlanReviewApproved {
		t.Fatalf("计划审批记录顺序错误: %+v", detail.GetReviews())
	}
	var taskCount, approvalCount int
	_ = h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM tasks WHERE project_id = ?`, pid).Scan(&taskCount)
	_ = h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM approval_requests WHERE project_id = ?`, pid).Scan(&approvalCount)
	if taskCount != 0 || approvalCount != 0 {
		t.Fatalf("计划批准不得自动创建任务或执行审批: tasks=%d approvals=%d",
			taskCount, approvalCount)
	}

	created, err := tc.CreateTask(ctx, boundReq)
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("approved 计划匹配步骤应能创建任务: %v %s",
			err, created.GetStatus().GetMessage())
	}
	taskRow := created.GetTask()
	if taskRow.GetPlanVersionId() != plan.GetId() ||
		taskRow.GetPlanStepId() != steps[0].GetId() ||
		taskRow.GetPlanKey() != plan.GetPlanKey() ||
		taskRow.GetPlanVersionNo() != 1 ||
		taskRow.GetPlanStatus() != storage.PlanStatusApproved ||
		taskRow.GetPlanStepNo() != 1 ||
		taskRow.GetAuthorizationState() != "allowed" {
		t.Fatalf("计划绑定任务字段错误: %+v", taskRow)
	}
	authResp, err := tc.GetTaskAuthorization(ctx,
		&pb.GetTaskAuthorizationRequest{Id: taskRow.GetId()})
	if err != nil || authResp.GetDecision().GetPlanRef() != plan.GetId() ||
		authResp.GetDecision().GetStepRef() != steps[0].GetId() ||
		authResp.GetPlan().GetId() != plan.GetId() ||
		authResp.GetPlanStep().GetId() != steps[0].GetId() {
		t.Fatalf("决定与任务授权查询应记录计划/步骤绑定: %v %+v", err, authResp)
	}

	mismatches := []struct {
		name   string
		mutate func(*pb.CreateTaskRequest)
		want   string
	}{
		{"only-plan-id", func(req *pb.CreateTaskRequest) {
			req.PlanStepId = ""
		}, "同时提供"},
		{"ports", func(req *pb.CreateTaskRequest) {
			req.Ports = []int32{81}
		}, "端口"},
		{"target", func(req *pb.CreateTaskRequest) {
			req.Target = "127.0.0.2"
		}, "目标"},
		{"tool", func(req *pb.CreateTaskRequest) {
			req.Tool = tools.BuiltinHttpProbe
			req.Type = "recon"
		}, "工具"},
		{"action", func(req *pb.CreateTaskRequest) {
			req.Type = "recon"
		}, "动作"},
		{"config-spec", func(req *pb.CreateTaskRequest) {
			req.Config = `{"x":1}`
		}, "参数摘要"},
		{"step-missing", func(req *pb.CreateTaskRequest) {
			req.PlanStepId = "missing-step"
		}, "步骤"},
	}
	for _, item := range mismatches {
		req := proto.Clone(boundReq).(*pb.CreateTaskRequest)
		item.mutate(req)
		resp, cerr := tc.CreateTask(ctx, req)
		if item.name == "step-missing" {
			// P1：按对象 ID 找不到所属步骤与跨项目引用统一为 PROJECT_OBJECT_NOT_FOUND，
			// 不能借错误差异探测其他项目是否存在该步骤。
			if cerr != nil || resp.GetStatus().GetCode() != status.CodeProjectObjectNotFound {
				t.Fatalf("%s 应返回统一不存在错误: %v %+v", item.name, cerr, resp.GetStatus())
			}
			continue
		}
		if cerr != nil || resp.GetStatus().GetCode() != status.CodeAuthorizationDenied {
			t.Fatalf("%s 应 fail-closed 拒绝: %v %+v", item.name, cerr, resp.GetStatus())
		}
		if item.want != "" && !strings.Contains(resp.GetStatus().GetMessage(), item.want) {
			t.Fatalf("%s 拒绝理由应包含「%s」: %s",
				item.name, item.want, resp.GetStatus().GetMessage())
		}
	}

	if _, err := h.store.Writer().ExecContext(ctx, `
		UPDATE execution_plan_steps SET params_json = '{"x":1}' WHERE id = ?`,
		steps[0].GetId()); err != nil {
		t.Fatal(err)
	}
	tampered, err := tc.CreateTask(ctx, boundReq)
	if err != nil || tampered.GetStatus().GetCode() != status.CodeAuthorizationDenied ||
		!strings.Contains(tampered.GetStatus().GetMessage(), "摘要") {
		t.Fatalf("摘要被篡改的计划步骤必须拒绝: %v %+v", err, tampered.GetStatus())
	}
}

func TestExecutionPlanApprovalLayeringRetryAndRevocation(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pc := pb.NewExecutionPlanServiceClient(conn)
	pid := rawProject(t, h, "计划审批分层项目")
	cmd := fakeTool(t, "ep-slow-ok", "exec sleep 0.2\necho ok\n")
	toolID := registerExternal(t, h, "ep-subfinder", "subfinder", cmd)
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"example.com"}
		req.ApprovalRequiredRisks = []string{"high"}
	})
	createResp, err := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
		Title: "高风险计划", Steps: []*pb.ExecutionPlanStepInput{{
			StepKey: "step-high", StepNo: 1, Title: "子域枚举",
			Action: "recon", ToolId: toolID, Target: "example.com",
			ParamsJson: "{}", RiskLevel: "high",
			ExpectedOutputs: "[]", DependsOn: "[]",
		}},
	})
	if err != nil || createResp.GetStatus().GetCode() != "" {
		t.Fatalf("创建高风险计划失败: %v %+v", err, createResp)
	}
	plan := createResp.GetPlan()
	step := createResp.GetSteps()[0]
	if _, err := pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()}); err != nil {
		t.Fatal(err)
	}
	if _, err := pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()}); err != nil {
		t.Fatal(err)
	}
	var approvalCount int
	_ = h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM approval_requests WHERE project_id = ?`, pid).Scan(&approvalCount)
	if approvalCount != 0 {
		t.Fatalf("计划审批不得写入执行审批表: %d", approvalCount)
	}

	boundReq := &pb.CreateTaskRequest{
		Type: step.GetAction(), Tool: step.GetToolId(),
		Target: step.GetTarget(), Config: step.GetParamsJson(), Source: "ui",
		PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		Origin: &pb.TaskOrigin{Channel: "ui", Label: "计划高风险步骤"},
	}
	created, err := tc.CreateTask(ctx, boundReq)
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("计划步骤任务创建失败: %v %+v", err, created.GetStatus())
	}
	origin := created.GetTask()
	if origin.GetAuthorizationState() != "approval_required" ||
		origin.GetApprovalRequestId() == "" || origin.GetStatus() != task.StatusPending {
		t.Fatalf("计划批准不能替代单步审批: %+v", origin)
	}
	blockedStart, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()})
	if blockedStart.GetStatus().GetCode() != status.CodeApprovalRequired {
		t.Fatalf("未审批的单步不得启动: %+v", blockedStart.GetStatus())
	}
	approvalResp, err := tc.ListApprovalRequests(ctx,
		&pb.ListApprovalRequestsRequest{TaskId: origin.GetId()})
	if err != nil || len(approvalResp.GetApprovals()) != 1 {
		t.Fatalf("应有一条绑定任务的执行审批: %v %+v", err, approvalResp)
	}
	var scope map[string]any
	if err := json.Unmarshal(
		[]byte(approvalResp.GetApprovals()[0].GetScopeSnapshot()), &scope,
	); err != nil {
		t.Fatal(err)
	}
	if scope["plan_version_id"] != plan.GetId() ||
		scope["plan_step_id"] != step.GetId() ||
		scope["plan_content_hash"] != plan.GetContentHash() ||
		scope["step_key"] != step.GetStepKey() {
		t.Fatalf("执行审批快照必须绑定计划与步骤: %+v", scope)
	}
	if _, err := tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
		Id: origin.GetApprovalRequestId(), Approve: true,
	}); err != nil {
		t.Fatal(err)
	}
	if started, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil ||
		started.GetStatus().GetCode() != "" {
		t.Fatalf("批准后应能启动计划步骤任务: %v %+v", err, started.GetStatus())
	}
	waitTaskStatusWithin(t, h, origin.GetId(), task.StatusSucceeded, 6*time.Second)
	originAuth, _ := tc.GetTaskAuthorization(ctx, &pb.GetTaskAuthorizationRequest{Id: origin.GetId()})
	if originAuth.GetApproval().GetStatus() != storage.ApprovalConsumed ||
		originAuth.GetDecision().GetPlanRef() != plan.GetId() ||
		originAuth.GetDecision().GetStepRef() != step.GetId() {
		t.Fatalf("原审批应消费且决定绑定计划: %+v", originAuth)
	}

	retried, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
		Id: origin.GetId(), ReExecute: true, IdemKey: "ep-retry",
	})
	if err != nil || retried.GetStatus().GetCode() != "" {
		t.Fatalf("人工重试失败: %v %+v", err, retried.GetStatus())
	}
	second := retried.GetTask()
	if second.GetAttemptNo() != 2 ||
		second.GetPlanVersionId() != plan.GetId() ||
		second.GetPlanStepId() != step.GetId() ||
		second.GetAuthorizationDecisionId() == origin.GetAuthorizationDecisionId() ||
		second.GetApprovalRequestId() == origin.GetApprovalRequestId() ||
		second.GetAuthorizationState() != "approval_required" {
		t.Fatalf("重试应继承计划/步骤并生成新决定新审批: %+v", second)
	}
	if st, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: second.GetId()}); st.GetStatus().GetCode() != status.CodeApprovalRequired {
		t.Fatalf("新尝试不得复用旧审批: %+v", st.GetStatus())
	}

	revoked, err := pc.RevokeExecutionPlan(ctx, &pb.RevokeExecutionPlanRequest{
		Id: plan.GetId(), Reason: "测试撤销计划",
	})
	if err != nil || revoked.GetStatus().GetCode() != "" ||
		revoked.GetPlan().GetStatus() != storage.PlanStatusRevoked {
		t.Fatalf("撤销计划失败: %v %+v", err, revoked)
	}
	newApproval, _ := tc.ListApprovalRequests(ctx,
		&pb.ListApprovalRequestsRequest{TaskId: second.GetId()})
	if len(newApproval.GetApprovals()) != 1 ||
		newApproval.GetApprovals()[0].GetStatus() != storage.ApprovalRevoked {
		t.Fatalf("计划撤销后未消费审批应失效: %+v", newApproval.GetApprovals())
	}
	blocked, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: second.GetId()})
	if blocked.GetStatus().GetCode() != status.CodeAuthorizationStale ||
		!strings.Contains(blocked.GetStatus().GetMessage(), "撤销") {
		t.Fatalf("计划撤销后等待任务不能启动: %+v", blocked.GetStatus())
	}
	secondAuth, _ := tc.GetTaskAuthorization(ctx,
		&pb.GetTaskAuthorizationRequest{Id: second.GetId()})
	if secondAuth.GetAuthorizationState() != storage.PlanStatusRevoked {
		t.Fatalf("计划撤销后任务授权状态应显示 revoked: %+v", secondAuth)
	}
	if cancelled, cerr := tc.CancelTask(ctx,
		&pb.TaskControlRequest{Id: second.GetId()}); cerr != nil ||
		cancelled.GetStatus().GetCode() != "" {
		t.Fatalf("取消等待任务失败: %v %+v", cerr, cancelled)
	}
	retryBlocked, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{
		Id: second.GetId(), IdemKey: "ep-retry-after-revoke",
	})
	if err != nil || retryBlocked.GetStatus().GetCode() != status.CodeAuthorizationDenied {
		t.Fatalf("旧计划失效后不得派生重试: %v %+v", err, retryBlocked.GetStatus())
	}
	attempts, _ := h.store.ListTaskAttempts(ctx, origin.GetAttemptGroupId())
	if len(attempts) != 2 {
		t.Fatalf("被拒的旧计划派生不应新增尝试: %+v", attempts)
	}
}

func TestExecutionPlanInvalidationBaselineStopAndExpiry(t *testing.T) {
	t.Run("撤销计划使运行中任务停止并确认", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划撤销停止项目")
		cmd := fakeTool(t, "ep-slow-stop", "exec sleep 5\n")
		toolID := registerExternal(t, h, "ep-slow-stop-tool", "subfinder", cmd)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ApprovalRequiredRisks = []string{"high"}
		})
		createResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "停止测试计划", Steps: []*pb.ExecutionPlanStepInput{{
				StepKey: "s1", StepNo: 1, Action: "recon", ToolId: toolID,
				Target: "example.com", ParamsJson: "{}", RiskLevel: "high",
			}},
		})
		plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
		_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		origin := created.GetTask()
		_, _ = tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
			Id: origin.GetApprovalRequestId(), Approve: true,
		})
		if st, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil ||
			st.GetStatus().GetCode() != "" {
			t.Fatalf("启动计划任务失败: %v %+v", err, st.GetStatus())
		}
		waitTaskStatusWithin(t, h, origin.GetId(), task.StatusRunning, 3*time.Second)
		revoked, err := pc.RevokeExecutionPlan(ctx, &pb.RevokeExecutionPlanRequest{
			Id: plan.GetId(), Reason: "停止计划",
		})
		if err != nil || revoked.GetStoppedTasks() < 1 {
			t.Fatalf("撤销计划应请求停止运行中任务: %v %+v", err, revoked)
		}
		final := waitTaskStatusWithin(t, h, origin.GetId(), task.StatusCancelled, 5*time.Second)
		if final.StopRequestedAt == "" || final.StopConfirmedAt == "" ||
			final.StopState != "stop_confirmed" {
			t.Fatalf("运行中任务应确认停止: %+v", final)
		}
		jobs, _ := h.store.ListTaskRetryJobs(ctx, origin.GetId())
		if len(jobs) != 0 {
			t.Fatalf("计划撤销导致停止不得进入自动重试: %+v", jobs)
		}
	})

	t.Run("执行器无法确认时保留 stop_unconfirmed", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划停止无法确认项目")
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "80"
		})
		createResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "停止确认计划", Steps: epTestSteps(),
		})
		plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
		_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Ports: step.GetPorts(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		taskID := created.GetTask().GetId()
		if _, err := h.store.Writer().ExecContext(ctx, `
			UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?`,
			time.Now().UTC().Format(time.RFC3339), taskID); err != nil {
			t.Fatal(err)
		}
		if _, err := pc.RevokeExecutionPlan(ctx, &pb.RevokeExecutionPlanRequest{
			Id: plan.GetId(), Reason: "测试无法确认停止",
		}); err != nil {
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

	t.Run("计划到期后等待任务不可启动且审批过期", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划到期项目")
		cmd := fakeTool(t, "ep-expire-high", "exec sleep 0.2\necho ok\n")
		toolID := registerExternal(t, h, "ep-expire-high-tool", "subfinder", cmd)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ApprovalRequiredRisks = []string{"high"}
		})
		expires := time.Now().UTC().Add(2 * time.Second).Format(time.RFC3339)
		createResp, err := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "到期计划", ExpiresAt: expires,
			Steps: []*pb.ExecutionPlanStepInput{{
				StepKey: "s1", StepNo: 1, Action: "recon", ToolId: toolID,
				Target: "example.com", ParamsJson: "{}", RiskLevel: "high",
			}},
		})
		if err != nil || createResp.GetStatus().GetCode() != "" {
			t.Fatalf("创建到期计划失败: %v %+v", err, createResp)
		}
		plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
		_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		pendingTask := created.GetTask()
		if err := runAuthorizationExpirySweep(ctx, h.deps,
			time.Now().UTC().Add(3*time.Second)); err != nil {
			t.Fatalf("执行到期清扫失败: %v", err)
		}
		detail, _ := pc.GetExecutionPlan(ctx, &pb.GetExecutionPlanRequest{Id: plan.GetId()})
		if detail.GetPlan().GetStatus() != storage.PlanStatusExpired ||
			detail.GetPlan().GetEffectiveValid() {
			t.Fatalf("计划应标记过期: %+v", detail.GetPlan())
		}
		approvals, _ := tc.ListApprovalRequests(ctx,
			&pb.ListApprovalRequestsRequest{TaskId: pendingTask.GetId()})
		if len(approvals.GetApprovals()) == 1 &&
			approvals.GetApprovals()[0].GetStatus() != storage.ApprovalExpired {
			t.Fatalf("计划到期后未消费审批应过期: %+v", approvals.GetApprovals())
		}
		blocked, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: pendingTask.GetId()})
		if blocked.GetStatus().GetCode() != status.CodeAuthorizationStale ||
			!strings.Contains(blocked.GetStatus().GetMessage(), "过期") {
			t.Fatalf("计划到期后等待任务不能启动: %+v", blocked.GetStatus())
		}
		expiredCreate, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		if expiredCreate.GetStatus().GetCode() != status.CodeAuthorizationDenied ||
			!strings.Contains(expiredCreate.GetStatus().GetMessage(), "过期") {
			t.Fatalf("过期计划不能授权新任务: %+v", expiredCreate.GetStatus())
		}
	})

	t.Run("基线变化后旧计划不可再授权", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划基线变化项目")
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "80"
		})
		createResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "基线绑定计划", Steps: epTestSteps(),
		})
		plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
		_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()})
		created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Ports: step.GetPorts(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		pending := created.GetTask()
		if created.GetStatus().GetCode() != "" {
			t.Fatalf("v1 基线建任务失败: %s", created.GetStatus().GetMessage())
		}
		staleDraftResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "基线变化草稿", Steps: epTestSteps(),
		})
		staleDraft := staleDraftResp.GetPlan()
		stalePendingResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "基线变化待审批", Steps: epTestSteps(),
		})
		stalePending := stalePendingResp.GetPlan()
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{
			Id: stalePending.GetId(),
		})
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "80"
		})
		staleSubmit, _ := pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{
			Id: staleDraft.GetId(),
		})
		if staleSubmit.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("基线变化后旧草稿提交审批应被拒: %+v", staleSubmit.GetStatus())
		}
		staleApprove, _ := pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{
			Id: stalePending.GetId(),
		})
		if staleApprove.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("基线变化后旧待审批版本不能批准: %+v", staleApprove.GetStatus())
		}
		detail, _ := pc.GetExecutionPlan(ctx, &pb.GetExecutionPlanRequest{Id: plan.GetId()})
		if detail.GetPlan().GetBaselineCurrent() || detail.GetPlan().GetEffectiveValid() ||
			detail.GetPlan().GetInvalidReason() == "" {
			t.Fatalf("基线变化后旧计划应显示基线失效: %+v", detail.GetPlan())
		}
		blockedStart, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: pending.GetId()})
		if blockedStart.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("旧计划等待任务在基线变化后不能启动: %+v", blockedStart.GetStatus())
		}
		newTask, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Ports: step.GetPorts(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		if newTask.GetStatus().GetCode() != status.CodeAuthorizationDenied ||
			!strings.Contains(newTask.GetStatus().GetMessage(), "基线") {
			t.Fatalf("基线变化后旧计划不能授权新任务: %+v", newTask.GetStatus())
		}
		oldAuth, _ := tc.GetTaskAuthorization(ctx,
			&pb.GetTaskAuthorizationRequest{Id: pending.GetId()})
		if oldAuth.GetAuthorizationState() != "superseded" {
			t.Fatalf("等待任务应显示授权已替代/基线变化: %+v", oldAuth)
		}
	})

	t.Run("拒绝的计划版本不能授权", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划拒绝项目")
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"127.0.0.1"}
			req.AllowedPorts = "80"
		})
		createResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "被拒计划", Steps: epTestSteps(),
		})
		plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
		rejected, err := pc.RejectExecutionPlan(ctx, &pb.RejectExecutionPlanRequest{
			Id: plan.GetId(), Reason: "范围不清",
		})
		if err != nil || rejected.GetPlan().GetStatus() != storage.PlanStatusRejected {
			t.Fatalf("拒绝计划失败: %v %+v", err, rejected)
		}
		denied, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step.GetAction(), Tool: step.GetToolId(),
			Target: step.GetTarget(), Ports: step.GetPorts(), Source: "ui",
			PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
		})
		if denied.GetStatus().GetCode() != status.CodeAuthorizationDenied ||
			!strings.Contains(denied.GetStatus().GetMessage(), "拒绝") {
			t.Fatalf("被拒计划版本不能授权任务: %+v", denied.GetStatus())
		}
	})

	t.Run("新版本批准替代旧版本并使旧审批失效", func(t *testing.T) {
		h := newHarness(t)
		conn := dialWithToken(t, h.addr)
		ctx := context.Background()
		tc := pb.NewTaskServiceClient(conn)
		pc := pb.NewExecutionPlanServiceClient(conn)
		pid := rawProject(t, h, "计划版本替代项目")
		cmd := fakeTool(t, "ep-super-slow", "exec sleep 0.2\necho ok\n")
		toolID := registerExternal(t, h, "ep-super-tool", "subfinder", cmd)
		createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
			req.AllowedTargets = []string{"example.com"}
			req.ApprovalRequiredRisks = []string{"high"}
		})
		steps := []*pb.ExecutionPlanStepInput{{
			StepKey: "s1", StepNo: 1, Action: "recon", ToolId: toolID,
			Target: "example.com", ParamsJson: "{}", RiskLevel: "high",
		}}
		v1Resp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			Title: "版本替代计划", Steps: steps,
		})
		v1, step1 := v1Resp.GetPlan(), v1Resp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: v1.GetId()})
		_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: v1.GetId()})
		oldTaskResp, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step1.GetAction(), Tool: step1.GetToolId(),
			Target: step1.GetTarget(), Source: "ui",
			PlanVersionId: v1.GetId(), PlanStepId: step1.GetId(),
		})
		oldTask := oldTaskResp.GetTask()
		if oldTask.GetAuthorizationState() != "approval_required" {
			t.Fatalf("v1 任务应待审批: %+v", oldTask)
		}
		v2Resp, err := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			PlanKey: v1.GetPlanKey(), Title: "版本替代计划",
			Description: "v2 调整说明", Steps: steps,
		})
		if err != nil || v2Resp.GetStatus().GetCode() != "" || v2Resp.GetPlan().GetVersion() != 2 {
			t.Fatalf("创建 v2 失败: %v %+v", err, v2Resp)
		}
		v2, step2 := v2Resp.GetPlan(), v2Resp.GetSteps()[0]
		_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: v2.GetId()})
		approved, err := pc.ApproveExecutionPlan(ctx,
			&pb.ApproveExecutionPlanRequest{Id: v2.GetId()})
		if err != nil || approved.GetSupersededVersions() != 1 {
			t.Fatalf("批准 v2 应替代 v1: %v %+v", err, approved)
		}
		oldPlan, _ := pc.GetExecutionPlan(ctx, &pb.GetExecutionPlanRequest{Id: v1.GetId()})
		if oldPlan.GetPlan().GetStatus() != storage.PlanStatusSuperseded ||
			oldPlan.GetPlan().GetSupersededBy() != v2.GetId() {
			t.Fatalf("v1 应标记 superseded: %+v", oldPlan.GetPlan())
		}
		oldApprovals, _ := tc.ListApprovalRequests(ctx,
			&pb.ListApprovalRequestsRequest{TaskId: oldTask.GetId()})
		if len(oldApprovals.GetApprovals()) != 1 ||
			oldApprovals.GetApprovals()[0].GetStatus() != storage.ApprovalRevoked {
			t.Fatalf("旧版本未消费审批应失效: %+v", oldApprovals.GetApprovals())
		}
		blocked, _ := tc.StartTask(ctx, &pb.StartTaskRequest{Id: oldTask.GetId()})
		if blocked.GetStatus().GetCode() != status.CodeAuthorizationStale {
			t.Fatalf("旧版本等待任务不能启动: %+v", blocked.GetStatus())
		}
		oldPlanTask, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step1.GetAction(), Tool: step1.GetToolId(),
			Target: step1.GetTarget(), Source: "ui",
			PlanVersionId: v1.GetId(), PlanStepId: step1.GetId(),
		})
		if oldPlanTask.GetStatus().GetCode() != status.CodeAuthorizationDenied {
			t.Fatalf("被替代版本不能授权新任务: %+v", oldPlanTask.GetStatus())
		}
		newTaskResp, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
			Type: step2.GetAction(), Tool: step2.GetToolId(),
			Target: step2.GetTarget(), Source: "ui",
			PlanVersionId: v2.GetId(), PlanStepId: step2.GetId(),
		})
		if newTaskResp.GetTask().GetPlanVersionId() != v2.GetId() ||
			newTaskResp.GetTask().GetAuthorizationState() != "approval_required" {
			t.Fatalf("新版本应能创建新任务并重新审批: %+v", newTaskResp)
		}
	})
}

func TestExecutionPlanAutoRetryInheritsPlanAndFreshApproval(t *testing.T) {
	h := newHarnessAutoRetry(t, 2)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	pc := pb.NewExecutionPlanServiceClient(conn)
	pid := rawProject(t, h, "计划自动重试项目")
	cmd := fakeTool(t, "ep-auto-fail", "echo boom >&2\nexit 7\n")
	toolID := registerExternal(t, h, "ep-auto-fail-tool", "subfinder", cmd)
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"example.com"}
		req.ApprovalRequiredRisks = []string{"high"}
	})
	createResp, _ := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
		Title: "自动重试计划", Steps: []*pb.ExecutionPlanStepInput{{
			StepKey: "s1", StepNo: 1, Action: "recon", ToolId: toolID,
			Target: "example.com", ParamsJson: "{}", RiskLevel: "high",
		}},
	})
	plan, step := createResp.GetPlan(), createResp.GetSteps()[0]
	_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: plan.GetId()})
	_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: plan.GetId()})
	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		Type: step.GetAction(), Tool: step.GetToolId(),
		Target: step.GetTarget(), Source: "ui",
		PlanVersionId: plan.GetId(), PlanStepId: step.GetId(),
	})
	origin := created.GetTask()
	_, _ = tc.DecideApproval(ctx, &pb.DecideApprovalRequest{
		Id: origin.GetApprovalRequestId(), Approve: true,
	})
	if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: origin.GetId()}); err != nil {
		t.Fatal(err)
	}
	waitTaskStatusWithin(t, h, origin.GetId(), task.StatusFailed, 6*time.Second)
	if err := runDueTaskRetries(ctx, h.deps,
		time.Now().Add(time.Hour), time.Minute); err != nil {
		t.Fatalf("到期自动重试失败: %v", err)
	}
	attempts, _ := h.store.ListTaskAttempts(ctx, origin.GetAttemptGroupId())
	if len(attempts) != 2 {
		t.Fatalf("应派生第 2 次尝试: %+v", attempts)
	}
	second := attempts[1]
	if second.PlanVersionID != plan.GetId() || second.PlanStepID != step.GetId() ||
		second.AuthorizationDecisionID == origin.GetAuthorizationDecisionId() ||
		second.ApprovalRequestID == origin.GetApprovalRequestId() ||
		second.AuthorizationState != "approval_required" ||
		second.Status != task.StatusPending {
		t.Fatalf("自动重试应继承计划并生成新决定新审批：%+v", second)
	}
}

func TestExecutionPlanAuditThreePhaseAndPreflightFailure(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pc := pb.NewExecutionPlanServiceClient(conn)
	pid := rawProject(t, h, "计划审计项目")
	createTestBaseline(t, h, pid, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
		req.AllowedPorts = "80"
	})
	createResp, err := pc.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
		Title: "审计计划", Steps: epTestSteps(),
	})
	if err != nil || createResp.GetStatus().GetCode() != "" {
		t.Fatalf("创建计划失败: %v %+v", err, createResp)
	}
	planID := createResp.GetPlan().GetId()
	_, _ = pc.SubmitExecutionPlan(ctx, &pb.SubmitExecutionPlanRequest{Id: planID})
	_, _ = pc.ApproveExecutionPlan(ctx, &pb.ApproveExecutionPlanRequest{Id: planID})
	_, _ = pc.RevokeExecutionPlan(ctx, &pb.RevokeExecutionPlanRequest{Id: planID})
	for _, eventType := range []string{
		"execution_plan_created_intent",
		"execution_plan_submitted_intent",
		"execution_plan_approved_intent",
		"execution_plan_revoked_intent",
	} {
		recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{
			EventType: eventType,
		})
		if qerr != nil {
			t.Fatalf("查询审计 %s 失败: %s", eventType, qerr.Message)
		}
		if len(recs) == 0 {
			t.Fatalf("计划操作 %s 必须写入审计", eventType)
		}
		foundCommitted := false
		for _, rec := range recs {
			if rec.Status == audit.StatusCommitted && rec.Actor == audit.ActorUser {
				foundCommitted = true
			}
		}
		if !foundCommitted {
			t.Fatalf("计划操作 %s 缺少 committed 审计记录: %+v", eventType, recs)
		}
	}

	// 审计预写入失败必须拒绝业务写入（不留计划行与步骤行）。
	failHarness := newHarness(t)
	failConn := dialWithToken(t, failHarness.addr)
	failPC := pb.NewExecutionPlanServiceClient(failConn)
	failPID := rawProject(t, failHarness, "审计失败项目")
	createTestBaseline(t, failHarness, failPID, func(req *pb.CreateAuthorizationBaselineRequest) {
		req.AllowedTargets = []string{"127.0.0.1"}
	})
	if err := failHarness.auditLg.DB().Close(); err != nil {
		t.Fatalf("模拟审计库不可用失败: %v", err)
	}
	failed, err := failPC.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
		Title: "不应落库", Steps: epTestSteps(),
	})
	if err != nil {
		t.Fatalf("调用创建计划失败: %v", err)
	}
	if failed.GetStatus().GetCode() == "" {
		t.Fatalf("审计预写失败时创建计划必须被拒绝: %+v", failed)
	}
	var planCount int
	if err := failHarness.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM execution_plans WHERE project_id = ?`, failPID,
	).Scan(&planCount); err != nil {
		t.Fatal(err)
	}
	if planCount != 0 {
		t.Fatalf("审计预写失败不得写入执行计划，实际 %d 条", planCount)
	}
}
