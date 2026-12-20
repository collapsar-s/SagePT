package server

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	mcpinvoke "github.com/sagept/sagept/core/internal/mcp"
	appstatus "github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

func TestP1PlatformMethodsCatalogsAndSettingsStayAvailable(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "平台边界 A")
	newProject(t, conn, "平台边界 B")
	scopeA := openTestScope(t, conn, projectA, "platform-a")
	ctxA := scopedContext(scopeA, "platform-a")

	health, err := pb.NewSystemServiceClient(conn).HealthCheck(
		context.Background(), &pb.HealthCheckRequest{},
	)
	if err != nil || health.GetStatus().GetCode() != "" || !health.GetHealthy() {
		t.Fatalf("平台健康检查应可用: %v %+v", err, health)
	}
	projects, err := pb.NewProjectServiceClient(conn).ListProjects(
		context.Background(), &pb.ListProjectsRequest{},
	)
	if err != nil || projects.GetStatus().GetCode() != "" || len(projects.GetProjects()) != 2 {
		t.Fatalf("平台项目目录应可读: %v %+v", err, projects)
	}

	// Payload 是平台目录：无作用域可读，带项目作用域必须被拒绝。
	payloads, err := pb.NewKnowledgeServiceClient(conn).ListPayloadItems(
		context.Background(), &pb.ListPayloadItemsRequest{Kind: storage.PayloadKindPayload},
	)
	if err != nil || payloads.GetStatus().GetCode() != "" {
		t.Fatalf("平台 Payload 目录应可读: %v %+v", err, payloads)
	}
	_, err = pb.NewKnowledgeServiceClient(conn).ListPayloadItems(
		ctxA, &pb.ListPayloadItemsRequest{Kind: storage.PayloadKindPayload},
	)
	requireGRPCReason(t, err, appstatus.CodePlatformScopeRejected)

	// 平台预置技能导入：无作用域可用，重复执行幂等，不能读/写项目业务数据。
	skills := pb.NewSkillServiceClient(conn)
	first, err := skills.ImportPresetSkills(
		context.Background(), &pb.ImportPresetSkillsRequest{},
	)
	if err != nil || first.GetStatus().GetCode() != "" || first.GetInstalled() == 0 ||
		len(first.GetFailed()) != 0 {
		t.Fatalf("平台预置技能首次导入失败: %v %+v", err, first)
	}
	second, err := skills.ImportPresetSkills(
		context.Background(), &pb.ImportPresetSkillsRequest{},
	)
	if err != nil || second.GetStatus().GetCode() != "" ||
		second.GetInstalled() != 0 || second.GetSkipped() != first.GetInstalled() {
		t.Fatalf("平台预置技能重复导入应幂等: %v %+v", err, second)
	}
	_, err = skills.ImportPresetSkills(ctxA, &pb.ImportPresetSkillsRequest{})
	requireGRPCReason(t, err, appstatus.CodePlatformScopeRejected)
	var platformSkills int
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM skills WHERE owner_kind = 'platform' AND project_id IS NULL`).
		Scan(&platformSkills); err != nil || platformSkills != int(first.GetInstalled()) {
		t.Fatalf("预置技能必须归属平台只读目录: count=%d err=%v", platformSkills, err)
	}

	// 旧全局统计/趋势已从公开契约移除（P5，描述符测试另验）；平台方法不能替代项目统计或日志读取。
	_, err = pb.NewSystemServiceClient(conn).QueryLogs(
		context.Background(), &pb.QueryLogsRequest{},
	)
	requireGRPCReason(t, err, appstatus.CodeProjectCapabilityUnavailable)
	_, err = pb.NewDashboardServiceClient(conn).GetProjectStats(
		context.Background(), &pb.GetProjectStatsRequest{},
	)
	requireGRPCReason(t, err, appstatus.CodeProjectScopeRequired)

	// 未打开项目不能创建 AI 会话；请求体不再有 project_id 选择器。
	_, err = pb.NewAIServiceClient(conn).CreateAISession(
		context.Background(), &pb.CreateAISessionRequest{Title: "无作用域会话"},
	)
	requireGRPCReason(t, err, appstatus.CodeProjectScopeRequired)
	docsA, err := pb.NewKnowledgeServiceClient(conn).ListKnowledgeDocs(
		ctxA, &pb.ListKnowledgeDocsRequest{},
	)
	if err != nil || docsA.GetStatus().GetCode() != "" || len(docsA.GetDocs()) != 0 {
		t.Fatalf("P4 项目知识入口应按作用域恢复且初始为空: %v %+v", err, docsA)
	}
	created, err := pb.NewAIServiceClient(conn).CreateAISession(
		ctxA, &pb.CreateAISessionRequest{Title: "能力上下文项目会话"},
	)
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("项目内创建会话失败: %v %+v", err, created)
	}
	contextResp, err := pb.NewAIServiceClient(conn).GetAICapabilityContext(
		ctxA, &pb.GetAICapabilityContextRequest{SessionId: created.GetSession().GetId()},
	)
	if err != nil || contextResp.GetStatus().GetCode() != "" {
		t.Fatalf("项目内能力上下文应可读取: %v %+v", err, contextResp)
	}
	skillRows, err := pb.NewSkillServiceClient(conn).ListSkills(ctxA, &pb.ListSkillsRequest{})
	if err != nil || skillRows.GetStatus().GetCode() != "" {
		t.Fatalf("项目技能目录应仅按当前项目作用域恢复: %v %+v", err, skillRows)
	}
	_, err = pb.NewPocServiceClient(conn).ListPocs(
		context.Background(), &pb.ListPocsRequest{},
	)
	requireGRPCReason(t, err, appstatus.CodeProjectCapabilityUnavailable)
}

func TestP1SeedPresetSkillsKeepsPlatformNamespaceSeparate(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "预置命名空间 A")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "preset-seed"), "preset-seed")

	// 项目里可以有与预置同名的技能；平台导入不能把它当成“平台已有”而跳过。
	projectSkill := storage.NewProjectSkill(
		projectA, "端口探测", storage.SkillCategoryRecon, tools.BuiltinPortScan,
		string(tools.AIToolParameters()), storage.SkillStatusEnabled,
	)
	if err := h.store.WithWriteTx(ctxA, func(tx *sql.Tx) error {
		return h.store.CreateSkillTx(ctxA, tx, projectSkill)
	}); err != nil {
		t.Fatalf("创建项目同名技能失败: %v", err)
	}
	n, serr := SeedPresetSkills(context.Background(), h.deps)
	if serr != nil || n != len(presetSkillList()) {
		t.Fatalf("平台预置技能应独立装入: n=%d err=%v", n, serr)
	}
	var platformCount, projectCount int
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM skills WHERE owner_kind='platform' AND project_id IS NULL`).
		Scan(&platformCount); err != nil || platformCount != len(presetSkillList()) {
		t.Fatalf("平台预置技能数量不对: %d %v", platformCount, err)
	}
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM skills WHERE owner_kind='project' AND project_id=? AND name='端口探测'`,
		projectA).Scan(&projectCount); err != nil || projectCount != 1 {
		t.Fatalf("项目同名技能必须保持项目归属: %d %v", projectCount, err)
	}
}

func TestP1ExecutionPlansScopedAndVersionedPerProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "计划隔离 A")
	projectB := newProject(t, conn, "计划隔离 B")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "plan-a"), "plan-a")
	ctxB := scopedContext(openTestScope(t, conn, projectB, "plan-b"), "plan-b")
	plans := pb.NewExecutionPlanServiceClient(conn)

	create := func(ctx context.Context, projectID, title string) *pb.ExecutionPlan {
		t.Helper()
		resp, err := plans.CreateExecutionPlan(ctx, &pb.CreateExecutionPlanRequest{
			PlanKey: "shared-plan-key", Title: title,
			Goal: "同一个 plan_key 在不同项目互不冲突", Steps: epTestSteps(),
		})
		if err != nil || resp.GetStatus().GetCode() != "" {
			t.Fatalf("创建执行计划失败: %v %+v", err, resp)
		}
		return resp.GetPlan()
	}
	planA1 := create(ctxA, projectA, "A v1")
	planB1 := create(ctxB, projectB, "B v1")
	planA2 := create(ctxA, projectA, "A v2")
	if planA1.GetVersion() != 1 || planB1.GetVersion() != 1 || planA2.GetVersion() != 2 {
		t.Fatalf("plan_key+version 必须按项目独立递增: A1=%d B1=%d A2=%d",
			planA1.GetVersion(), planB1.GetVersion(), planA2.GetVersion())
	}

	auditBefore, _ := h.auditLg.Head()
	crossCalls := []func() *pb.Status{
		func() *pb.Status {
			r, err := plans.GetExecutionPlan(ctxB, &pb.GetExecutionPlanRequest{Id: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.ListExecutionPlanSteps(ctxB, &pb.ListExecutionPlanStepsRequest{PlanId: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.ListExecutionPlanReviews(ctxB, &pb.ListExecutionPlanReviewsRequest{PlanId: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.SubmitExecutionPlan(ctxB, &pb.SubmitExecutionPlanRequest{Id: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.ApproveExecutionPlan(ctxB, &pb.ApproveExecutionPlanRequest{Id: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.RejectExecutionPlan(ctxB, &pb.RejectExecutionPlanRequest{Id: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
		func() *pb.Status {
			r, err := plans.RevokeExecutionPlan(ctxB, &pb.RevokeExecutionPlanRequest{Id: planA1.GetId()})
			if err != nil {
				t.Fatal(err)
			}
			return r.GetStatus()
		},
	}
	for i, call := range crossCalls {
		requireStatus(t, call(), appstatus.CodeProjectObjectNotFound)
		if i == len(crossCalls)-1 {
			if seq, _ := h.auditLg.Head(); seq != auditBefore {
				t.Fatalf("跨项目执行计划控制不得写审计: before=%d after=%d", auditBefore, seq)
			}
		}
	}
	// A 草稿与审批记录必须原样未动。
	detailA, err := plans.GetExecutionPlan(ctxA, &pb.GetExecutionPlanRequest{Id: planA1.GetId()})
	if err != nil || detailA.GetPlan().GetStatus() != storage.PlanStatusDraft ||
		len(detailA.GetReviews()) != 0 {
		t.Fatalf("跨项目拒绝后 A 的计划被改动: %v %+v", err, detailA)
	}

	// 两个项目各自批准自己的计划，不互相替代。
	for _, item := range []struct {
		ctx context.Context
		id  string
	}{
		{ctxB, planB1.GetId()},
		{ctxA, planA2.GetId()},
	} {
		sub, err := plans.SubmitExecutionPlan(item.ctx, &pb.SubmitExecutionPlanRequest{Id: item.id})
		if err != nil || sub.GetStatus().GetCode() != "" {
			t.Fatalf("提交计划失败: %v %+v", err, sub)
		}
		app, err := plans.ApproveExecutionPlan(item.ctx, &pb.ApproveExecutionPlanRequest{Id: item.id})
		if err != nil || app.GetStatus().GetCode() != "" {
			t.Fatalf("批准计划失败: %v %+v", err, app)
		}
	}
	planA3 := create(ctxA, projectA, "A v3")
	sub, err := plans.SubmitExecutionPlan(ctxA, &pb.SubmitExecutionPlanRequest{Id: planA3.GetId()})
	if err != nil || sub.GetStatus().GetCode() != "" {
		t.Fatalf("提交 A v3 失败: %v %+v", err, sub)
	}
	app, err := plans.ApproveExecutionPlan(ctxA, &pb.ApproveExecutionPlanRequest{Id: planA3.GetId()})
	if err != nil || app.GetStatus().GetCode() != "" {
		t.Fatalf("批准 A v3 失败: %v %+v", err, app)
	}
	bDetail, err := plans.GetExecutionPlan(ctxB, &pb.GetExecutionPlanRequest{Id: planB1.GetId()})
	if err != nil || bDetail.GetPlan().GetStatus() != storage.PlanStatusApproved {
		t.Fatalf("A 批准新版本不得影响 B: %v %+v", err, bDetail)
	}
	a2Detail, err := plans.GetExecutionPlan(ctxA, &pb.GetExecutionPlanRequest{Id: planA2.GetId()})
	if err != nil || a2Detail.GetPlan().GetStatus() != storage.PlanStatusSuperseded {
		t.Fatalf("A 旧已批准版本应被 A 新版本替代: %v %+v", err, a2Detail)
	}
}

func TestP1CrossProjectControlsAndReadsLeaveNoTrace(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "越权检查 A")
	projectB := newProject(t, conn, "越权检查 B")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "cross-a"), "cross-a")
	ctxB := scopedContext(openTestScope(t, conn, projectB, "cross-b"), "cross-b")

	taskA := createScopedTask(t, conn, ctxA, projectA, "task-a", "10.0.0.1")
	_ = taskA
	taskB := createScopedTask(t, conn, ctxB, projectB, "task-b", "10.0.0.2")

	vulnClient := pb.NewVulnServiceClient(conn)
	vulnB, err := vulnClient.CreateVuln(ctxB, &pb.CreateVulnRequest{
		Title: "B 漏洞哨兵", Severity: "high",
	})
	if err != nil || vulnB.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 漏洞失败: %v %+v", err, vulnB)
	}

	findingB := storage.FindingRow{
		ID: "finding-sentinel-b", TaskID: taskB.GetId(), ProjectID: projectB,
		FindingType: storage.FindingTypeSubdomain, Value: "sentinel-b.example",
		SourceTarget: "example.com", IngestState: storage.FindingPending,
		FoundAt: time.Now().UTC().Format(time.RFC3339),
	}
	if err := h.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return h.store.InsertFindingsTx(context.Background(), tx, []storage.FindingRow{findingB})
	}); err != nil {
		t.Fatalf("写入 B 发现失败: %v", err)
	}

	aiClient := pb.NewAIServiceClient(conn)
	sessionB, err := aiClient.CreateAISession(ctxB, &pb.CreateAISessionRequest{Title: "B 会话哨兵"})
	if err != nil || sessionB.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 会话失败: %v %+v", err, sessionB)
	}

	reportB, err := pb.NewReportServiceClient(conn).GenerateReport(ctxB, &pb.GenerateReportRequest{
		Title: "B 报告哨兵", Format: "md",
		FilePath: "sentinel-b.md", TextPayload: "B report sentinel",
	})
	if err != nil || reportB.GetStatus().GetCode() != "" {
		t.Fatalf("生成 B 报告失败: %v %+v", err, reportB)
	}
	reportBPath := filepath.Join(h.deps.Cfg.DataRoot, "projects", projectB,
		"reports", "sentinel-b.md")

	// 为 B 建一条需要人工审批的任务，验证跨项目审批决定被拒。
	baselineResp, err := pb.NewTaskServiceClient(conn).CreateAuthorizationBaseline(
		ctxB, &pb.CreateAuthorizationBaselineRequest{
			AllowedActions:        append([]string{}, storage.ValidAuthorizationActions...),
			AllowedTargets:        []string{"*"},
			ApprovalRequiredRisks: []string{"low", "high", "destructive"},
			BudgetJson:            "{}",
		})
	if err != nil || baselineResp.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 审批基线失败: %v %+v", err, baselineResp)
	}
	approvalTask := createScopedTask(t, conn, ctxB, projectB, "approval-task", "10.0.0.3")
	approvals, err := pb.NewTaskServiceClient(conn).ListApprovalRequests(
		ctxB, &pb.ListApprovalRequestsRequest{TaskId: approvalTask.GetId()},
	)
	if err != nil || len(approvals.GetApprovals()) != 1 {
		t.Fatalf("应生成 B 审批单: %v %+v", err, approvals)
	}
	approvalB := approvals.GetApprovals()[0]

	tasks := pb.NewTaskServiceClient(conn)
	reports := pb.NewReportServiceClient(conn)
	auditBefore, _ := h.auditLg.Head()
	eventsBefore := len(h.bus.Recent("", 2000))

	statuses := []*pb.Status{}
	mustStatus := func(resp *pb.Status, err error) {
		t.Helper()
		if err != nil {
			t.Fatalf("跨项目拒绝不应是协议错误: %v", err)
		}
		statuses = append(statuses, resp)
	}
	// 任务详情/控制/输出/尝试/授权/审批。
	r1, e := tasks.GetTask(ctxA, &pb.GetTaskRequest{Id: taskB.GetId()})
	mustStatus(r1.GetStatus(), e)
	r2, e := tasks.CancelTask(ctxA, &pb.TaskControlRequest{Id: taskB.GetId()})
	mustStatus(r2.GetStatus(), e)
	r3, e := tasks.StartTask(ctxA, &pb.StartTaskRequest{Id: taskB.GetId()})
	mustStatus(r3.GetStatus(), e)
	r4, e := tasks.RetryTask(ctxA, &pb.RetryTaskRequest{Id: taskB.GetId()})
	mustStatus(r4.GetStatus(), e)
	r5, e := tasks.GetTaskOutput(ctxA, &pb.GetTaskOutputRequest{Id: taskB.GetId()})
	mustStatus(r5.GetStatus(), e)
	r6, e := tasks.GetTaskLogs(ctxA, &pb.GetTaskLogsRequest{Id: taskB.GetId()})
	mustStatus(r6.GetStatus(), e)
	r7, e := tasks.ListTaskTransitions(ctxA, &pb.ListTaskTransitionsRequest{Id: taskB.GetId()})
	mustStatus(r7.GetStatus(), e)
	r8, e := tasks.ListTaskResults(ctxA, &pb.ListTaskResultsRequest{Id: taskB.GetId()})
	mustStatus(r8.GetStatus(), e)
	r9, e := tasks.ListTaskAttempts(ctxA, &pb.ListTaskAttemptsRequest{TaskId: taskB.GetId()})
	mustStatus(r9.GetStatus(), e)
	r9b, e := tasks.ListTaskAttempts(ctxA, &pb.ListTaskAttemptsRequest{
		AttemptGroupId: taskB.GetAttemptGroupId(),
	})
	mustStatus(r9b.GetStatus(), e)
	r10, e := tasks.GetTaskAuthorization(ctxA, &pb.GetTaskAuthorizationRequest{Id: taskB.GetId()})
	mustStatus(r10.GetStatus(), e)
	r10b, e := tasks.ListScanResults(ctxA, &pb.ListScanResultsRequest{
		TaskId: taskB.GetId(),
	})
	mustStatus(r10b.GetStatus(), e)
	r10c, e := tasks.ListFindings(ctxA, &pb.ListFindingsRequest{
		TaskId: taskB.GetId(),
	})
	mustStatus(r10c.GetStatus(), e)
	r11, e := tasks.ListApprovalRequests(ctxA, &pb.ListApprovalRequestsRequest{
		TaskId: approvalTask.GetId(),
	})
	mustStatus(r11.GetStatus(), e)
	r12, e := tasks.DecideApproval(ctxA, &pb.DecideApprovalRequest{
		Id: approvalB.GetId(), Approve: false,
	})
	mustStatus(r12.GetStatus(), e)
	// 漏洞详情/编辑/状态流转；发现复核；报告校验。
	v1, e := vulnClient.GetVuln(ctxA, &pb.GetVulnRequest{Id: vulnB.GetVuln().GetId()})
	mustStatus(v1.GetStatus(), e)
	v2, e := vulnClient.UpdateVuln(ctxA, &pb.UpdateVulnRequest{
		Id: vulnB.GetVuln().GetId(), Title: "越权改", Severity: "high",
	})
	mustStatus(v2.GetStatus(), e)
	v3, e := vulnClient.UpdateVulnStatus(ctxA, &pb.UpdateVulnStatusRequest{
		Id: vulnB.GetVuln().GetId(), ToStatus: "confirmed",
	})
	mustStatus(v3.GetStatus(), e)
	f1, e := tasks.ReviewFinding(ctxA, &pb.ReviewFindingRequest{
		Id: findingB.ID, State: storage.FindingIgnored,
	})
	mustStatus(f1.GetStatus(), e)
	rep, e := reports.VerifyReport(ctxA, &pb.VerifyReportRequest{ReportId: reportB.GetRecord().GetId()})
	mustStatus(rep.GetStatus(), e)
	// AI 会话：改名、删会话、读消息。
	m1, e := aiClient.RenameAISession(ctxA, &pb.RenameAISessionRequest{
		Id: sessionB.GetSession().GetId(), Title: "越权改",
	})
	mustStatus(m1.GetStatus(), e)
	m2, e := aiClient.DeleteAISession(ctxA, &pb.DeleteAISessionRequest{Id: sessionB.GetSession().GetId()})
	mustStatus(m2.GetStatus(), e)
	m3, e := aiClient.ListAIMessages(ctxA, &pb.ListAIMessagesRequest{SessionId: sessionB.GetSession().GetId()})
	mustStatus(m3.GetStatus(), e)
	for index, item := range statuses {
		requireStatus(t, item, appstatus.CodeProjectObjectNotFound)
		_ = index
	}

	// 数据库/审计/事件均无副作用，B 的数据和文件保持不变。
	if seq, _ := h.auditLg.Head(); seq != auditBefore {
		t.Fatalf("跨项目拒绝不得写审计: before=%d after=%d", auditBefore, seq)
	}
	if got := len(h.bus.Recent("", 2000)); got != eventsBefore {
		t.Fatalf("跨项目拒绝不得投递事件: before=%d after=%d", eventsBefore, got)
	}
	gotTask, gerr := h.store.GetTask(context.Background(), taskB.GetId())
	if gerr != nil || gotTask.Status != "pending" || gotTask.PlanVersionID != "" {
		t.Fatalf("B 任务被跨项目操作改动: %v %+v", gerr, gotTask)
	}
	var vCount int
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM tasks WHERE id = ?`, taskB.GetId()).Scan(&vCount); err != nil || vCount != 1 {
		t.Fatalf("B 任务不存在或重复: %v %d", err, vCount)
	}
	var vulnStatus, vulnTitle string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT status, title FROM vulns WHERE id = ?`, vulnB.GetVuln().GetId()).
		Scan(&vulnStatus, &vulnTitle); err != nil || vulnStatus != "discovered" ||
		vulnTitle != "B 漏洞哨兵" {
		t.Fatalf("B 漏洞被跨项目操作改动: %v %s %s", err, vulnStatus, vulnTitle)
	}
	var findingState string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT ingest_state FROM findings WHERE id = ?`, findingB.ID).Scan(&findingState); err != nil ||
		findingState != storage.FindingPending {
		t.Fatalf("B 发现被跨项目复核改动: %v %s", err, findingState)
	}
	var approvalStatus string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT status FROM approval_requests WHERE id = ?`, approvalB.GetId()).Scan(&approvalStatus); err != nil ||
		approvalStatus != storage.ApprovalPending {
		t.Fatalf("B 审批单被跨项目决定改动: %v %s", err, approvalStatus)
	}
	if data, err := os.ReadFile(reportBPath); err != nil || string(data) != "B report sentinel" {
		t.Fatalf("B 报告文件被跨项目影响: %v %q", err, data)
	}
	sessions, err := aiClient.ListAISessions(ctxB, &pb.ListAISessionsRequest{})
	if err != nil || len(sessions.GetSessions()) != 1 ||
		sessions.GetSessions()[0].GetTitle() != "B 会话哨兵" {
		t.Fatalf("B 会话被跨项目操作改动: %v %+v", err, sessions)
	}
}

func TestP1CrossProjectTaskAssociationsAreRejectedBeforeAudit(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "关联拒绝 A")
	projectB := newProject(t, conn, "关联拒绝 B")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "assoc-a"), "assoc-a")
	ctxB := scopedContext(openTestScope(t, conn, projectB, "assoc-b"), "assoc-b")

	taskB := createScopedTask(t, conn, ctxB, projectB, "assoc-task-b", "10.1.0.1")
	planResp, err := pb.NewExecutionPlanServiceClient(conn).CreateExecutionPlan(
		ctxB, &pb.CreateExecutionPlanRequest{
			Title: "B 计划", Steps: epTestSteps(),
		})
	if err != nil || planResp.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 计划失败: %v %+v", err, planResp)
	}
	planB := planResp.GetPlan()
	stepB := planResp.GetSteps()[0]

	auditBefore, _ := h.auditLg.Head()
	eventsBefore := len(h.bus.Recent("", 2000))
	tasks := pb.NewTaskServiceClient(conn)
	baseReq := func() *pb.CreateTaskRequest {
		return &pb.CreateTaskRequest{
			Type: "port_scan", Tool: "内置 portscan",
			Target: "10.1.0.2", Ports: []int32{80}, Source: "ui",
		}
	}
	badParent := baseReq()
	badParent.IdemKey = "bad-parent"
	badParent.ParentTaskId = taskB.GetId()
	resp, err := tasks.CreateTask(ctxA, badParent)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, resp.GetStatus(), appstatus.CodeProjectObjectNotFound)

	badPlan := baseReq()
	badPlan.IdemKey = "bad-plan"
	badPlan.PlanVersionId = planB.GetId()
	badPlan.PlanStepId = stepB.GetId()
	resp, err = tasks.CreateTask(ctxA, badPlan)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, resp.GetStatus(), appstatus.CodeProjectObjectNotFound)

	if seq, _ := h.auditLg.Head(); seq != auditBefore {
		t.Fatalf("跨项目关联拒绝不应产生审计 intent/abort: before=%d after=%d", auditBefore, seq)
	}
	if got := len(h.bus.Recent("", 2000)); got != eventsBefore {
		t.Fatalf("跨项目关联拒绝不应投递事件: before=%d after=%d", eventsBefore, got)
	}
	if _, total, serr := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectA}); serr != nil || total != 0 {
		t.Fatalf("A 不应新增任务: %v %d", serr, total)
	}
	var decisions int
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM authorization_decisions WHERE project_id = ?`, projectA).
		Scan(&decisions); err != nil || decisions != 0 {
		t.Fatalf("A 不应新增授权决定: %v %d", err, decisions)
	}
}

func TestP1ReportFilesAreProjectScopedAndLegacyExternalPathsUnreadable(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "文件隔离 A")
	projectB := newProject(t, conn, "文件隔离 B")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "file-a"), "file-a")
	ctxB := scopedContext(openTestScope(t, conn, projectB, "file-b"), "file-b")
	reports := pb.NewReportServiceClient(conn)

	sameReq := func(projectID, content string) *pb.GenerateReportRequest {
		return &pb.GenerateReportRequest{
			Title: "同名报告", Format: "md",
			FilePath: "same-name.md", TextPayload: content,
		}
	}
	ra, err := reports.GenerateReport(ctxA, sameReq(projectA, "A sentinel"))
	if err != nil || ra.GetStatus().GetCode() != "" {
		t.Fatalf("A 生成报告失败: %v %+v", err, ra)
	}
	rb, err := reports.GenerateReport(ctxB, sameReq(projectB, "B sentinel"))
	if err != nil || rb.GetStatus().GetCode() != "" {
		t.Fatalf("B 生成报告失败: %v %+v", err, rb)
	}
	pathA := filepath.Join(h.deps.Cfg.DataRoot, "projects", projectA, "reports", "same-name.md")
	pathB := filepath.Join(h.deps.Cfg.DataRoot, "projects", projectB, "reports", "same-name.md")
	if data, err := os.ReadFile(pathA); err != nil || string(data) != "A sentinel" {
		t.Fatalf("A 报告文件错误: %v %q", err, data)
	}
	if data, err := os.ReadFile(pathB); err != nil || string(data) != "B sentinel" {
		t.Fatalf("B 报告文件错误: %v %q", err, data)
	}
	_, err = reports.VerifyReport(ctxA, &pb.VerifyReportRequest{ReportId: rb.GetRecord().GetId()})
	if err != nil {
		t.Fatal(err)
	}
	// 路径穿越必须在落盘前拒绝，且不改变外部文件。
	outside := filepath.Join(t.TempDir(), "outside.md")
	if err := os.WriteFile(outside, []byte("outside"), 0o600); err != nil {
		t.Fatal(err)
	}
	bad, err := reports.GenerateReport(ctxA, &pb.GenerateReportRequest{
		Title: "穿越报告", Format: "md",
		FilePath: "../outside.md", TextPayload: "evil",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, bad.GetStatus(), appstatus.CodeInvalidArgument)
	if data, err := os.ReadFile(outside); err != nil || string(data) != "outside" {
		t.Fatalf("路径穿越不得改写外部文件: %v %q", err, data)
	}

	// 历史绝对路径报告台账保留，但核心不得把它当项目文件读取。
	external := filepath.Join(t.TempDir(), "legacy-external.md")
	if err := os.WriteFile(external, []byte("legacy outside"), 0o600); err != nil {
		t.Fatal(err)
	}
	legacy := storage.NewReport(projectA, "历史外部报告", storage.ReportFormatMD,
		external, "deadbeef", "hmac", 0)
	if err := h.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return h.store.CreateReportTx(context.Background(), tx, legacy)
	}); err != nil {
		t.Fatalf("插入历史报告失败: %v", err)
	}
	verified, err := reports.VerifyReport(ctxA, &pb.VerifyReportRequest{ReportId: legacy.ID})
	if err != nil || verified.GetStatus().GetCode() != "" ||
		verified.GetVerifyStatus() != "file_missing" {
		t.Fatalf("历史外部路径不得作为项目文件读取: %v %+v", err, verified)
	}
	if data, err := os.ReadFile(external); err != nil || string(data) != "legacy outside" {
		t.Fatalf("外部历史文件不应被修改: %v %q", err, data)
	}
}

func TestP1MigrationGateAndScopeInvalidationAcrossEntrances(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "迁移门禁 A")
	scopeA := openTestScope(t, conn, projectA, "gate-a")
	ctxA := scopedContext(scopeA, "gate-a")
	tasks := pb.NewTaskServiceClient(conn)
	if _, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("迁移完成时项目接口应可用: %v", err)
	}
	if _, err := h.store.Writer().ExecContext(context.Background(),
		`UPDATE isolation_migration SET state = 'pending' WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	_, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeIsolationMigrationRequired)
	open, err := pb.NewProjectServiceClient(conn).OpenProjectScope(
		context.Background(),
		&pb.OpenProjectScopeRequest{ProjectId: projectA, WindowId: "gate-new"},
	)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, open.GetStatus(), appstatus.CodeIsolationMigrationRequired)
	_, err = pb.NewAIServiceClient(conn).CreateAISession(ctxA, &pb.CreateAISessionRequest{
		Title: "迁移中会话",
	})
	requireGRPCReason(t, err, appstatus.CodeIsolationMigrationRequired)
	_, serr := NewMCPInvoker(h.deps).Invoke(context.Background(), mcpinvoke.InvokeRequest{
		Tool: "port_scan", Target: "example.com",
	})
	if serr == nil || serr.Code != appstatus.CodeIsolationMigrationRequired {
		t.Fatalf("迁移中 MCP 必须返回迁移未完成: %+v", serr)
	}
	if err := runDueTaskRetries(context.Background(), h.deps,
		time.Now().Add(time.Hour), time.Minute); err == nil ||
		!strings.Contains(err.Error(), appstatus.CodeIsolationMigrationRequired) {
		t.Fatalf("迁移中后台自动重试必须明确拒绝: %v", err)
	}
	// 平台项目目录在维护模式下仍可用。
	projects, err := pb.NewProjectServiceClient(conn).ListProjects(
		context.Background(), &pb.ListProjectsRequest{},
	)
	if err != nil || projects.GetStatus().GetCode() != "" {
		t.Fatalf("迁移中平台项目目录应可用: %v %+v", err, projects)
	}
	// 恢复完成态后，原有有效作用域重新可用。
	if _, err := h.store.Writer().ExecContext(context.Background(),
		`UPDATE isolation_migration SET state = 'complete' WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	if _, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("迁移完成后有效作用域应恢复: %v", err)
	}
}

func TestP1AutoRetryMigrationGateDoesNotConsumeJobs(t *testing.T) {
	h := newHarnessAutoRetry(t, 3)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "重试迁移项目")
	scopeID := openTestScope(t, conn, projectID, "retry-migration")
	ctx := scopedContext(scopeID, "retry-migration")
	cmd := fakeTool(t, "fail-migration", "echo boom >&2\nexit 7\n")
	registerExternal(t, h, "subfinder", "subfinder", cmd)
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: "subfinder", Target: "example.com", Source: "ui",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建任务失败: %v %+v", err, created)
	}
	taskID := created.GetTask().GetId()
	if _, err := pb.NewTaskServiceClient(conn).StartTask(ctx, &pb.StartTaskRequest{Id: taskID}); err != nil {
		t.Fatal(err)
	}
	waitTaskStatusWithin(t, h, taskID, "failed", 8*time.Second)
	jobs, lerr := h.store.ListTaskRetryJobs(context.Background(), taskID)
	if lerr != nil || len(jobs) != 1 {
		t.Fatalf("应生成自动重试任务: %v %+v", lerr, jobs)
	}
	if _, err := h.store.Writer().ExecContext(context.Background(),
		`UPDATE isolation_migration SET state = 'pending' WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	err = runDueTaskRetries(context.Background(), h.deps,
		time.Now().Add(time.Hour), time.Minute)
	if err == nil || !strings.Contains(err.Error(), appstatus.CodeIsolationMigrationRequired) {
		t.Fatalf("迁移未完成时不得领取自动重试: %v", err)
	}
	after, lerr := h.store.ListTaskRetryJobs(context.Background(), taskID)
	if lerr != nil || len(after) != 1 || after[0].Status != storage.RetryJobScheduled {
		t.Fatalf("迁移门禁不得消费到期重试任务: %+v %v", after, lerr)
	}
	var attempts int
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT COUNT(*) FROM tasks WHERE attempt_group_id = ?`, taskID).Scan(&attempts); err != nil ||
		attempts != 1 {
		t.Fatalf("迁移期间不得派生新尝试: %v %d", err, attempts)
	}
}

func TestP1ResetAndProjectArchiveInvalidateScopes(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "归档重置 A")
	projectB := newProject(t, conn, "归档重置 B")
	scopeA := openTestScope(t, conn, projectA, "reset-a")
	scopeB := openTestScope(t, conn, projectB, "reset-b")
	ctxA := scopedContext(scopeA, "reset-a")
	ctxB := scopedContext(scopeB, "reset-b")
	tasks := pb.NewTaskServiceClient(conn)
	if _, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{}); err != nil {
		t.Fatal(err)
	}
	if _, err := tasks.ListTasks(ctxB, &pb.ListTasksRequest{}); err != nil {
		t.Fatal(err)
	}
	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(
		context.Background(), &pb.ArchiveProjectRequest{Id: projectB},
	); err != nil {
		t.Fatal(err)
	}
	_, err := tasks.ListTasks(ctxB, &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	if _, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("归档 B 不得影响 A 作用域: %v", err)
	}
	if _, err := pb.NewSystemServiceClient(conn).ResetBusinessData(
		context.Background(), &pb.ResetBusinessDataRequest{},
	); err != nil {
		t.Fatal(err)
	}
	_, err = tasks.ListTasks(ctxA, &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
}

func TestP1MultiWindowSwitchIsIndependent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "多窗口 A")
	projectB := newProject(t, conn, "多窗口 B")
	w1A := openTestScope(t, conn, projectA, "multi-w1")
	w2A := openTestScope(t, conn, projectA, "multi-w2")
	w1B := openTestScope(t, conn, projectB, "multi-w1")
	tasks := pb.NewTaskServiceClient(conn)
	_, err := tasks.ListTasks(scopedContext(w1A, "multi-w1"), &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	if _, err := tasks.ListTasks(scopedContext(w2A, "multi-w2"), &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("窗口 1 切到 B 不得撤销窗口 2 的 A 作用域: %v", err)
	}
	if _, err := tasks.ListTasks(scopedContext(w1B, "multi-w1"), &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("窗口 1 的 B 作用域应有效: %v", err)
	}
	// 同窗口打开失败也必须撤销旧作用域。
	//nolint:errcheck
	_, _ = pb.NewProjectServiceClient(conn).OpenProjectScope(
		context.Background(),
		&pb.OpenProjectScopeRequest{ProjectId: "missing-project", WindowId: "multi-w2"},
	)
	_, err = tasks.ListTasks(scopedContext(w2A, "multi-w2"), &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
}

func TestP1ScopeRenewAndCloseWiring(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "续租关闭项目")
	scopeID := openTestScope(t, conn, projectID, "renew-window")
	pc := pb.NewProjectServiceClient(conn)

	renewed, err := pc.RenewProjectScope(context.Background(), &pb.RenewProjectScopeRequest{
		ScopeId: scopeID, WindowId: "renew-window",
	})
	if err != nil || renewed.GetStatus().GetCode() != "" ||
		renewed.GetScope().GetScopeId() != scopeID ||
		renewed.GetScope().GetProjectId() != projectID {
		t.Fatalf("续租应保留同一 scope 与项目: %v %+v", err, renewed)
	}
	wrongWindow, err := pc.RenewProjectScope(context.Background(), &pb.RenewProjectScopeRequest{
		ScopeId: scopeID, WindowId: "other-window",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, wrongWindow.GetStatus(), appstatus.CodeProjectScopeClosed)

	closed, err := pc.CloseProjectScope(context.Background(), &pb.CloseProjectScopeRequest{
		ScopeId: scopeID, WindowId: "renew-window",
	})
	if err != nil || closed.GetStatus().GetCode() != "" {
		t.Fatalf("关闭作用域失败: %v %+v", err, closed)
	}
	_, err = pb.NewTaskServiceClient(conn).ListTasks(
		scopedContext(scopeID, "renew-window"), &pb.ListTasksRequest{},
	)
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
}

func TestP1SchedulerIsDormant(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "调度休眠项目")
	now := time.Now().UTC()
	if _, err := h.store.Writer().ExecContext(context.Background(), `
		INSERT INTO scheduled_plans
		  (id, name, project_id, tool, target, ports, schedule_kind, schedule_value,
		   enabled, next_run_at, created_at, updated_at)
		VALUES ('dormant-plan', '休眠计划', ?, '内置 portscan', '10.9.9.9', NULL,
		        'daily', '09:00', 1, ?, ?, ?)`,
		projectID, now.Add(-time.Minute).Format(time.RFC3339),
		now.Format(time.RFC3339), now.Format(time.RFC3339)); err != nil {
		t.Fatalf("写入休眠计划失败: %v", err)
	}
	stop := StartScheduler(context.Background(), h.deps)
	schedulerTick(context.Background(), h.deps, map[string]string{},
		now.Add(time.Hour), "test")
	time.Sleep(50 * time.Millisecond)
	stop()
	if _, total, serr := h.store.ListTasks(context.Background(),
		storage.TaskFilter{ProjectID: projectID}); serr != nil || total != 0 {
		t.Fatalf("休眠的计划不得因调度触发任务: %v %d", serr, total)
	}
}
