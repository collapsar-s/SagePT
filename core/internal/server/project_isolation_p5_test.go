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
	"github.com/sagept/sagept/core/internal/aibridge"
	appstatus "github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// TestP5SentinelMatrixTwoProjects 用两个真实项目 A/B + 唯一哨兵值覆盖 §10 的
// 核心隔离矩阵：项目业务对象、会话、知识、报告文件、事件、审计、统计。
// 证据全部来自直接 gRPC 与核心存储，不依赖界面隐藏。
func TestP5SentinelMatrixTwoProjects(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P5 哨兵项目 A")
	projectB := newProject(t, conn, "P5 哨兵项目 B")
	scopeA := openTestScope(t, conn, projectA, "p5-window-a")
	scopeB := openTestScope(t, conn, projectB, "p5-window-b")
	ctxA := scopedContext(scopeA, "p5-window-a")
	ctxB := scopedContext(scopeB, "p5-window-b")

	// ---- 1) 两个项目各写一套唯一哨兵值 ----
	taskA := createScopedTask(t, conn, ctxA, projectA, "p5-a-task", "p5-a-target.example")
	taskB := createScopedTask(t, conn, ctxB, projectB, "p5-b-task", "p5-b-target.example")

	vulnClient := pb.NewVulnServiceClient(conn)
	vulnA, err := vulnClient.CreateVuln(ctxA, &pb.CreateVulnRequest{
		Title: "P5-A-VULN-SENTINEL", Severity: "high",
	})
	if err != nil || vulnA.GetStatus().GetCode() != "" {
		t.Fatalf("创建 A 漏洞失败: %v %+v", err, vulnA)
	}
	vulnB, err := vulnClient.CreateVuln(ctxB, &pb.CreateVulnRequest{
		Title: "P5-B-VULN-SENTINEL", Severity: "high",
	})
	if err != nil || vulnB.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 漏洞失败: %v %+v", err, vulnB)
	}

	reportClient := pb.NewReportServiceClient(conn)
	reportA, err := reportClient.GenerateReport(ctxA, &pb.GenerateReportRequest{
		Title: "P5-A-REPORT-SENTINEL", Format: "md",
		FilePath: "p5-a-report.md", TextPayload: "P5-A-REPORT-BODY-SENTINEL",
	})
	if err != nil || reportA.GetStatus().GetCode() != "" {
		t.Fatalf("生成 A 报告失败: %v %+v", err, reportA)
	}
	reportB, err := reportClient.GenerateReport(ctxB, &pb.GenerateReportRequest{
		Title: "P5-B-REPORT-SENTINEL", Format: "md",
		FilePath: "p5-b-report.md", TextPayload: "P5-B-REPORT-BODY-SENTINEL",
	})
	if err != nil || reportB.GetStatus().GetCode() != "" {
		t.Fatalf("生成 B 报告失败: %v %+v", err, reportB)
	}

	planClient := pb.NewExecutionPlanServiceClient(conn)
	planA, err := planClient.CreateExecutionPlan(ctxA, &pb.CreateExecutionPlanRequest{
		Title: "P5-A-PLAN-SENTINEL", Steps: epTestSteps(),
	})
	if err != nil || planA.GetStatus().GetCode() != "" {
		t.Fatalf("创建 A 执行计划失败: %v %+v", err, planA)
	}
	planB, err := planClient.CreateExecutionPlan(ctxB, &pb.CreateExecutionPlanRequest{
		Title: "P5-B-PLAN-SENTINEL", Steps: epTestSteps(),
	})
	if err != nil || planB.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 执行计划失败: %v %+v", err, planB)
	}

	workflowA := p3CreateEnabledWorkflow(t, ctxA, conn, projectA,
		"P5-A-WORKFLOW-SENTINEL", p3WorkflowDefinition(tools.BuiltinPortScan))
	workflowB := p3CreateEnabledWorkflow(t, ctxB, conn, projectB,
		"P5-B-WORKFLOW-SENTINEL", p3WorkflowDefinition(tools.BuiltinPortScan))

	agentA, _ := p3SeedAgent(t, h, projectA, "P5-A-AGENT-SENTINEL", tools.BuiltinPortScan, false)
	agentB, _ := p3SeedAgent(t, h, projectB, "P5-B-AGENT-SENTINEL", tools.BuiltinPortScan, false)

	aiClient := pb.NewAIServiceClient(conn)
	sessionA, err := aiClient.CreateAISession(ctxA, &pb.CreateAISessionRequest{Title: "P5-A-SESSION-SENTINEL"})
	if err != nil || sessionA.GetStatus().GetCode() != "" {
		t.Fatalf("创建 A 会话失败: %v %+v", err, sessionA)
	}
	sessionB, err := aiClient.CreateAISession(ctxB, &pb.CreateAISessionRequest{Title: "P5-B-SESSION-SENTINEL"})
	if err != nil || sessionB.GetStatus().GetCode() != "" {
		t.Fatalf("创建 B 会话失败: %v %+v", err, sessionB)
	}

	knowledge := pb.NewKnowledgeServiceClient(conn)
	docA, err := knowledge.UpsertKnowledgeDoc(ctxA, &pb.UpsertKnowledgeDocRequest{
		Title: "P5-A-DOC-SENTINEL", FileType: "md",
		Content: "# P5-A\n\nP5-A-KNOWLEDGE-SENTINEL 只在 A 的资料里",
	})
	if err != nil || docA.GetStatus().GetCode() != "" {
		t.Fatalf("上传 A 文档失败: %v %+v", err, docA)
	}
	docB, err := knowledge.UpsertKnowledgeDoc(ctxB, &pb.UpsertKnowledgeDocRequest{
		Title: "P5-B-DOC-SENTINEL", FileType: "md",
		Content: "# P5-B\n\nP5-B-KNOWLEDGE-SENTINEL 只在 B 的资料里",
	})
	if err != nil || docB.GetStatus().GetCode() != "" {
		t.Fatalf("上传 B 文档失败: %v %+v", err, docB)
	}

	// 资产与发现（经核心存储真实写入路径，归属各自项目）。
	seedP5Asset := func(projectID, taskID, host string) {
		t.Helper()
		ctx := p3ProjectContext(projectID)
		if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, err := h.store.UpsertAssetsTx(ctx, tx, taskID, []storage.ScanResultRow{
				{ProjectID: projectID, Host: host, Port: 443, State: "open"},
			})
			return err
		}); err != nil {
			t.Fatalf("写入 %s 资产失败: %v", projectID, err)
		}
	}
	seedP5Asset(projectA, taskA.GetId(), "p5-a-host.example")
	seedP5Asset(projectB, taskB.GetId(), "p5-b-host.example")

	findingA := storage.FindingRow{
		ID: "p5-finding-a-sentinel", TaskID: taskA.GetId(), ProjectID: projectA,
		FindingType: storage.FindingTypeSubdomain, Value: "p5-a-sub.example",
		SourceTarget: "p5-a-target.example", IngestState: storage.FindingPending,
		FoundAt: time.Now().UTC().Format(time.RFC3339),
	}
	findingB := storage.FindingRow{
		ID: "p5-finding-b-sentinel", TaskID: taskB.GetId(), ProjectID: projectB,
		FindingType: storage.FindingTypeSubdomain, Value: "p5-b-sub.example",
		SourceTarget: "p5-b-target.example", IngestState: storage.FindingPending,
		FoundAt: time.Now().UTC().Format(time.RFC3339),
	}
	if err := h.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return h.store.InsertFindingsTx(context.Background(), tx, []storage.FindingRow{findingA, findingB})
	}); err != nil {
		t.Fatalf("写入发现失败: %v", err)
	}

	// ---- 2) A 作用域只看到 A 的哨兵；B 的哨兵一个都不出现 ----
	containsB := func(text string) bool {
		return strings.Contains(text, "P5-B-") || strings.Contains(text, "p5-b-")
	}
	tasksA, err := pb.NewTaskServiceClient(conn).ListTasks(ctxA, &pb.ListTasksRequest{})
	if err != nil || len(tasksA.GetTasks()) != 1 || tasksA.GetTasks()[0].GetId() != taskA.GetId() {
		t.Fatalf("A 任务列表应只含 A: %v %+v", err, tasksA)
	}
	vulnsA, err := vulnClient.ListVulns(ctxA, &pb.ListVulnsRequest{})
	if err != nil || len(vulnsA.GetVulns()) != 1 ||
		vulnsA.GetVulns()[0].GetId() != vulnA.GetVuln().GetId() {
		t.Fatalf("A 漏洞列表应只含 A: %v %+v", err, vulnsA)
	}
	reportsA, err := reportClient.ListReports(ctxA, &pb.ListReportsRequest{})
	if err != nil || len(reportsA.GetReports()) != 1 ||
		reportsA.GetReports()[0].GetId() != reportA.GetRecord().GetId() {
		t.Fatalf("A 报告列表应只含 A: %v %+v", err, reportsA)
	}
	plansA, err := planClient.ListExecutionPlans(ctxA, &pb.ListExecutionPlansRequest{})
	if err != nil || len(plansA.GetPlans()) != 1 || plansA.GetPlans()[0].GetId() != planA.GetPlan().GetId() {
		t.Fatalf("A 执行计划列表应只含 A: %v %+v", err, plansA)
	}
	workflowsA, err := pb.NewWorkflowServiceClient(conn).ListWorkflows(ctxA, &pb.ListWorkflowsRequest{})
	if err != nil || len(workflowsA.GetWorkflows()) != 1 || workflowsA.GetWorkflows()[0].GetId() != workflowA {
		t.Fatalf("A 工作流列表应只含 A: %v %+v", err, workflowsA)
	}
	agentsA, err := pb.NewAgentServiceClient(conn).ListAgents(ctxA, &pb.ListAgentsRequest{})
	if err != nil || len(agentsA.GetAgents()) != 1 || agentsA.GetAgents()[0].GetId() != agentA.ID {
		t.Fatalf("A 智能体列表应只含 A: %v %+v", err, agentsA)
	}
	skillsA, err := pb.NewSkillServiceClient(conn).ListSkills(ctxA, &pb.ListSkillsRequest{})
	if err != nil {
		t.Fatalf("A 技能列表失败: %v", err)
	}
	for _, sk := range skillsA.GetSkills() {
		if strings.Contains(sk.GetName(), "P5-B-") {
			t.Fatalf("A 技能列表混入 B: %+v", sk)
		}
	}
	sessionsA, err := aiClient.ListAISessions(ctxA, &pb.ListAISessionsRequest{})
	if err != nil || len(sessionsA.GetSessions()) != 1 ||
		sessionsA.GetSessions()[0].GetId() != sessionA.GetSession().GetId() {
		t.Fatalf("A 会话列表应只含 A: %v %+v", err, sessionsA)
	}
	docsA, err := knowledge.ListKnowledgeDocs(ctxA, &pb.ListKnowledgeDocsRequest{})
	if err != nil || len(docsA.GetDocs()) != 1 || docsA.GetDocs()[0].GetId() != docA.GetDoc().GetId() {
		t.Fatalf("A 知识列表应只含 A 项目文档: %v %+v", err, docsA)
	}
	assetsA, err := pb.NewAssetServiceClient(conn).ListAssets(ctxA, &pb.ListAssetsRequest{})
	if err != nil || len(assetsA.GetAssets()) != 1 ||
		assetsA.GetAssets()[0].GetHost() != "p5-a-host.example" {
		t.Fatalf("A 资产列表应只含 A: %v %+v", err, assetsA)
	}
	findingsA, err := pb.NewTaskServiceClient(conn).ListFindings(ctxA, &pb.ListFindingsRequest{})
	if err != nil || len(findingsA.GetFindings()) != 1 ||
		findingsA.GetFindings()[0].GetId() != findingA.ID {
		t.Fatalf("A 发现列表应只含 A: %v %+v", err, findingsA)
	}

	// 事件与审计：A 看不到 B 的哨兵内容。
	eventsA, err := pb.NewEventServiceClient(conn).GetRecentEvents(ctxA, &pb.GetRecentEventsRequest{Limit: 500})
	if err != nil {
		t.Fatalf("A 事件补拉失败: %v", err)
	}
	for _, ev := range eventsA.GetEvents() {
		if ev.GetProjectId() != projectA {
			t.Fatalf("A 事件流混入其他项目事件: %+v", ev)
		}
		if containsB(ev.GetPayload()) || containsB(ev.GetTaskId()) {
			t.Fatalf("A 事件含 B 哨兵: %+v", ev)
		}
	}
	auditA, err := pb.NewAuditServiceClient(conn).QueryAuditLog(ctxA, &pb.QueryAuditLogRequest{Page: &pb.PageRequest{PageSize: 200}})
	if err != nil {
		t.Fatalf("A 审计查询失败: %v", err)
	}
	for _, rec := range auditA.GetRecords() {
		if rec.GetProjectId() != projectA {
			t.Fatalf("A 审计混入其他项目记录: %+v", rec)
		}
		if containsB(rec.GetTarget()) || containsB(rec.GetDetail()) {
			t.Fatalf("A 审计含 B 哨兵: %+v", rec)
		}
	}

	// 项目统计只统计当前项目。
	statsA, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctxA, &pb.GetProjectStatsRequest{})
	if err != nil || statsA.GetStatus().GetCode() != "" {
		t.Fatalf("A 项目统计失败: %v %+v", err, statsA)
	}
	if statsA.GetTasks().GetTotal() != 1 || statsA.GetSecurity().GetVulns() != 1 {
		t.Fatalf("A 统计应只含 A 的 1 任务 / 1 漏洞: %+v", statsA)
	}
	statsB, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctxB, &pb.GetProjectStatsRequest{})
	if err != nil || statsB.GetStatus().GetCode() != "" {
		t.Fatalf("B 项目统计失败: %v %+v", err, statsB)
	}
	if statsB.GetTasks().GetTotal() != 1 || statsB.GetSecurity().GetVulns() != 1 {
		t.Fatalf("B 统计应只含 B 的 1 任务 / 1 漏洞: %+v", statsB)
	}

	// 报告文件只落在各自项目目录。
	root := h.deps.Cfg.DataRoot
	for _, rel := range []string{"p5-a-report.md", "p5-b-report.md"} {
		pathA := filepath.Join(root, "projects", projectA, "reports", rel)
		pathB := filepath.Join(root, "projects", projectB, "reports", rel)
		_, errA := os.Stat(pathA)
		_, errB := os.Stat(pathB)
		if rel == "p5-a-report.md" {
			if errA != nil || !os.IsNotExist(errB) {
				t.Fatalf("A 报告文件位置错误: errA=%v errB=%v", errA, errB)
			}
		} else {
			if errB != nil || !os.IsNotExist(errA) {
				t.Fatalf("B 报告文件位置错误: errA=%v errB=%v", errA, errB)
			}
		}
	}

	// ---- 3) A 作用域用 B 的对象 ID：统一 PROJECT_OBJECT_NOT_FOUND 且无副作用 ----
	auditBefore, _ := h.auditLg.Head()
	eventsBefore := len(h.bus.Recent("", 2000))
	taskClient := pb.NewTaskServiceClient(conn)
	crossChecks := []struct {
		name string
		call func() *pb.Status
	}{
		{"task-get", func() *pb.Status {
			r, e := taskClient.GetTask(ctxA, &pb.GetTaskRequest{Id: taskB.GetId()})
			if e != nil {
				t.Fatalf("跨项目 task-get 不应是协议错误: %v", e)
			}
			return r.GetStatus()
		}},
		{"task-cancel", func() *pb.Status {
			r, e := taskClient.CancelTask(ctxA, &pb.TaskControlRequest{Id: taskB.GetId()})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"vuln-get", func() *pb.Status {
			r, e := vulnClient.GetVuln(ctxA, &pb.GetVulnRequest{Id: vulnB.GetVuln().GetId()})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"report-verify", func() *pb.Status {
			r, e := reportClient.VerifyReport(ctxA, &pb.VerifyReportRequest{
				ReportId: reportB.GetRecord().GetId(),
			})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"plan-get", func() *pb.Status {
			r, e := planClient.GetExecutionPlan(ctxA, &pb.GetExecutionPlanRequest{
				Id: planB.GetPlan().GetId(),
			})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"workflow-get", func() *pb.Status {
			r, e := pb.NewWorkflowServiceClient(conn).GetWorkflow(ctxA, &pb.GetWorkflowRequest{Id: workflowB})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"session-rename", func() *pb.Status {
			r, e := aiClient.RenameAISession(ctxA, &pb.RenameAISessionRequest{
				Id: sessionB.GetSession().GetId(), Title: "越权改",
			})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"doc-get", func() *pb.Status {
			r, e := knowledge.GetKnowledgeDoc(ctxA, &pb.GetKnowledgeDocRequest{Id: docB.GetDoc().GetId()})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"doc-delete", func() *pb.Status {
			r, e := knowledge.DeleteKnowledgeDoc(ctxA, &pb.DeleteKnowledgeDocRequest{Id: docB.GetDoc().GetId()})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
		{"agent-delete", func() *pb.Status {
			r, e := pb.NewAgentServiceClient(conn).DeleteAgent(ctxA, &pb.DeleteAgentRequest{Id: agentB.ID})
			if e != nil {
				t.Fatal(e)
			}
			return r.GetStatus()
		}},
	}
	for _, item := range crossChecks {
		requireStatus(t, item.call(), appstatus.CodeProjectObjectNotFound)
	}
	if seq, _ := h.auditLg.Head(); seq != auditBefore {
		t.Fatalf("跨项目拒绝不得写审计: before=%d after=%d", auditBefore, seq)
	}
	if got := len(h.bus.Recent("", 2000)); got != eventsBefore {
		t.Fatalf("跨项目拒绝不得投递事件: before=%d after=%d", eventsBefore, got)
	}

	// ---- 4) 核心存储直接核对：哨兵归属正确、无跨项目污染 ----
	var taskProject string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT project_id FROM tasks WHERE id = ?`, taskB.GetId()).Scan(&taskProject); err != nil ||
		taskProject != projectB {
		t.Fatalf("B 任务归属被改动: %v %s", err, taskProject)
	}
	var docBTitle string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT title FROM knowledge_docs WHERE id = ?`, docB.GetDoc().GetId()).Scan(&docBTitle); err != nil ||
		docBTitle != "P5-B-DOC-SENTINEL" {
		t.Fatalf("B 文档被跨项目删除/改动: %v %s", err, docBTitle)
	}
	var sessionBTitle string
	if err := h.store.Reader().QueryRowContext(context.Background(),
		`SELECT title FROM ai_sessions WHERE id = ?`, sessionB.GetSession().GetId()).Scan(&sessionBTitle); err != nil ||
		sessionBTitle != "P5-B-SESSION-SENTINEL" {
		t.Fatalf("B 会话被跨项目改动: %v %s", err, sessionBTitle)
	}

	// ---- 5) 关闭 A 作用域：A 失效、B 仍可用；归档 B 使 B 作用域失效 ----
	closed, err := pb.NewProjectServiceClient(conn).CloseProjectScope(context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "p5-window-a"})
	if err != nil || closed.GetStatus().GetCode() != "" {
		t.Fatalf("关闭 A 作用域失败: %v %+v", err, closed)
	}
	_, err = taskClient.ListTasks(ctxA, &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	if _, err := taskClient.ListTasks(ctxB, &pb.ListTasksRequest{}); err != nil {
		t.Fatalf("关闭 A 不得影响 B 的作用域: %v", err)
	}
	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(context.Background(),
		&pb.ArchiveProjectRequest{Id: projectB}); err != nil {
		t.Fatalf("归档 B 失败: %v", err)
	}
	_, err = taskClient.ListTasks(ctxB, &pb.ListTasksRequest{})
	requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
}

// TestP5UnopenedProjectSurfaceAndPlatformBoundary 覆盖 §10 场景 1/14：
// 未打开项目时所有项目业务方法统一拒绝；平台方法可用但不返回项目业务内容。
func TestP5UnopenedProjectSurfaceAndPlatformBoundary(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "P5 平台边界项目")
	scope := openTestScope(t, conn, projectID, "p5-platform-window")
	ctx := scopedContext(scope, "p5-platform-window")

	// 先在项目内写一条任务哨兵，供后面确认平台接口看不到它。
	createScopedTask(t, conn, ctx, projectID, "p5-platform-task", "p5-platform-target.example")

	ctxBG := context.Background()
	projectCalls := []struct {
		name string
		call func() error
	}{
		{"ListTasks", func() error {
			_, err := pb.NewTaskServiceClient(conn).ListTasks(ctxBG, &pb.ListTasksRequest{})
			return err
		}},
		{"ListVulns", func() error {
			_, err := pb.NewVulnServiceClient(conn).ListVulns(ctxBG, &pb.ListVulnsRequest{})
			return err
		}},
		{"ListAssets", func() error {
			_, err := pb.NewAssetServiceClient(conn).ListAssets(ctxBG, &pb.ListAssetsRequest{})
			return err
		}},
		{"ListReports", func() error {
			_, err := pb.NewReportServiceClient(conn).ListReports(ctxBG, &pb.ListReportsRequest{})
			return err
		}},
		{"ListWorkflows", func() error {
			_, err := pb.NewWorkflowServiceClient(conn).ListWorkflows(ctxBG, &pb.ListWorkflowsRequest{})
			return err
		}},
		{"ListAgents", func() error {
			_, err := pb.NewAgentServiceClient(conn).ListAgents(ctxBG, &pb.ListAgentsRequest{})
			return err
		}},
		{"ListSkills", func() error {
			_, err := pb.NewSkillServiceClient(conn).ListSkills(ctxBG, &pb.ListSkillsRequest{})
			return err
		}},
		{"ListAISessions", func() error {
			_, err := pb.NewAIServiceClient(conn).ListAISessions(ctxBG, &pb.ListAISessionsRequest{})
			return err
		}},
		{"ListKnowledgeDocs", func() error {
			_, err := pb.NewKnowledgeServiceClient(conn).ListKnowledgeDocs(ctxBG, &pb.ListKnowledgeDocsRequest{})
			return err
		}},
		{"GetProjectStats", func() error {
			_, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctxBG, &pb.GetProjectStatsRequest{})
			return err
		}},
		{"GetRecentEvents", func() error {
			_, err := pb.NewEventServiceClient(conn).GetRecentEvents(ctxBG, &pb.GetRecentEventsRequest{})
			return err
		}},
		{"QueryAuditLog", func() error {
			_, err := pb.NewAuditServiceClient(conn).QueryAuditLog(ctxBG, &pb.QueryAuditLogRequest{})
			return err
		}},
	}
	for _, item := range projectCalls {
		err := item.call()
		if err == nil {
			t.Errorf("未打开项目时 %s 必须被拒绝", item.name)
			continue
		}
		requireGRPCReason(t, err, appstatus.CodeProjectScopeRequired)
	}

	// 平台方法仍可用，且不返回项目业务内容。
	projects, err := pb.NewProjectServiceClient(conn).ListProjects(ctxBG, &pb.ListProjectsRequest{})
	if err != nil || projects.GetStatus().GetCode() != "" || len(projects.GetProjects()) == 0 {
		t.Fatalf("平台项目目录应可用: %v %+v", err, projects)
	}
	for _, p := range projects.GetProjects() {
		if p.GetName() == "P5 平台边界项目" && p.GetStatus() == "" {
			t.Fatalf("项目目录应返回元数据: %+v", p)
		}
	}
	health, err := pb.NewSystemServiceClient(conn).HealthCheck(ctxBG, &pb.HealthCheckRequest{})
	if err != nil || health.GetStatus().GetCode() != "" || !health.GetHealthy() {
		t.Fatalf("平台健康检查应可用: %v %+v", err, health)
	}
	isolation, err := pb.NewKnowledgeServiceClient(conn).GetIsolationStatus(ctxBG, &pb.GetIsolationStatusRequest{})
	if err != nil || isolation.GetStatus().GetCode() != "" {
		t.Fatalf("平台隔离状态应可用: %v %+v", err, isolation)
	}
}

// TestP5AIBridgeWhitelistIsNarrow 直接验证 AI 桥只保留三条受授权入口，
// 旧无作用域知识/向量方法不在白名单（AI 桥侧的直接证据）。
func TestP5AIBridgeWhitelistIsNarrow(t *testing.T) {
	for _, allowed := range []string{"execution.check", "capability.invoke", "tool.invoke"} {
		if !aibridge.PeerMethodAllowed(allowed) {
			t.Errorf("AI 桥合法入口应放行: %s", allowed)
		}
	}
	for _, removed := range []string{
		"knowledge.search", "rag.search", "knowledge.chunks", "knowledge.vector_report",
		"vector.rebuild", "vector.reconcile",
	} {
		if aibridge.PeerMethodAllowed(removed) {
			t.Errorf("旧无作用域 AI 桥入口必须拒绝: %s", removed)
		}
	}
}
