package server

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"google.golang.org/genproto/googleapis/rpc/errdetails"
	"google.golang.org/grpc"
	"google.golang.org/grpc/metadata"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	mcpinvoke "github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/projectscope"
	appstatus "github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
)

func openTestScope(
	t *testing.T, conn *grpc.ClientConn, projectID, windowID string,
) string {
	t.Helper()
	resp, err := pb.NewProjectServiceClient(conn).OpenProjectScope(
		context.Background(),
		&pb.OpenProjectScopeRequest{ProjectId: projectID, WindowId: windowID},
	)
	if err != nil {
		t.Fatalf("打开项目作用域 RPC 失败: %v", err)
	}
	if resp.GetStatus().GetCode() != "" {
		t.Fatalf("打开项目作用域失败 [%s] %s",
			resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	return resp.GetScope().GetScopeId()
}

func scopedContext(scopeID, windowID string) context.Context {
	return metadata.AppendToOutgoingContext(
		context.Background(),
		projectscope.ScopeHeader, scopeID,
		projectscope.WindowHeader, windowID,
	)
}

func requireGRPCReason(t *testing.T, err error, want string) {
	t.Helper()
	if err == nil {
		t.Fatalf("应返回 gRPC 错误 %s，实际成功", want)
	}
	status, ok := grpcstatus.FromError(err)
	if !ok {
		t.Fatalf("应返回 gRPC status，实际 %v", err)
	}
	for _, detail := range status.Details() {
		if info, ok := detail.(*errdetails.ErrorInfo); ok && info.GetReason() == want {
			return
		}
	}
	t.Fatalf("gRPC 错误缺少 reason=%s，实际 code=%s message=%q",
		want, status.Code(), status.Message())
}

func requireStatus(t *testing.T, got *pb.Status, want string) {
	t.Helper()
	if got.GetCode() != want {
		t.Fatalf("错误码应为 %s，实际 %s（%s）", want, got.GetCode(), got.GetMessage())
	}
}

func createScopedTask(
	t *testing.T, conn *grpc.ClientConn, ctx context.Context, projectID, idemKey, target string,
) *pb.Task {
	t.Helper()
	resp, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type:      "port_scan",
		Tool:      "内置 portscan",
		Target:    target,
		Ports:     []int32{80},
		Source:    "ui",
		IdemKey:   idemKey,
	})
	if err != nil {
		t.Fatalf("创建任务 RPC 失败: %v", err)
	}
	if resp.GetStatus().GetCode() != "" {
		t.Fatalf("创建任务失败 [%s] %s",
			resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	return resp.GetTask()
}

func TestP1ScopeLifecycleAndCrossProjectObjectIDs(t *testing.T) {
	h := newHarnessWithLease(t, "", 0, 2*time.Minute)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "隔离项目 A")
	projectB := newProject(t, conn, "隔离项目 B")

	scopeA := openTestScope(t, conn, projectA, "window-a")
	scopeB := openTestScope(t, conn, projectB, "window-b")
	ctxA := scopedContext(scopeA, "window-a")
	ctxB := scopedContext(scopeB, "window-b")

	taskA := createScopedTask(t, conn, ctxA, projectA, "same-key", "10.0.0.1")
	taskB := createScopedTask(t, conn, ctxB, projectB, "same-key", "10.0.0.2")
	if taskA.GetId() == taskB.GetId() || taskA.GetProjectId() != projectA ||
		taskB.GetProjectId() != projectB {
		t.Fatalf("相同幂等键必须在各项目内分别生效: A=%+v B=%+v", taskA, taskB)
	}

	tasks := pb.NewTaskServiceClient(conn)
	noScope, err := tasks.ListTasks(context.Background(), &pb.ListTasksRequest{})
	if err == nil {
		t.Fatalf("无作用域必须拒绝，实际返回 %d 条", len(noScope.GetTasks()))
	}
	requireGRPCReason(t, err, appstatus.CodeProjectScopeRequired)

	// P5：项目业务请求已无 project_id 选择器，只能按作用域取项目。
	onlyA, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{})
	if err != nil || len(onlyA.GetTasks()) != 1 || onlyA.GetTasks()[0].GetProjectId() != projectA {
		t.Fatalf("A 作用域只能列出 A 的任务: %v %+v", err, onlyA)
	}

	wrongWindowCtx := scopedContext(scopeA, "window-b")
	if _, err := tasks.ListTasks(wrongWindowCtx, &pb.ListTasksRequest{}); err == nil {
		t.Fatal("错误窗口不能复用作用域")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}

	crossGet, err := tasks.GetTask(ctxB, &pb.GetTaskRequest{Id: taskA.GetId()})
	if err != nil {
		t.Fatal(err)
	}
	if crossGet.GetTask() != nil {
		t.Fatal("B 作用域不得读取 A 的任务")
	}
	requireStatus(t, crossGet.GetStatus(), appstatus.CodeProjectObjectNotFound)

	crossCancel, err := tasks.CancelTask(ctxB, &pb.TaskControlRequest{Id: taskA.GetId()})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, crossCancel.GetStatus(), appstatus.CodeProjectObjectNotFound)
	stillA, err := tasks.GetTask(ctxA, &pb.GetTaskRequest{Id: taskA.GetId()})
	if err != nil || stillA.GetTask().GetStatus() != "pending" {
		t.Fatalf("跨项目取消不得产生副作用: %v %+v", err, stillA.GetTask())
	}

	firstWindowA := openTestScope(t, conn, projectA, "window-independent")
	secondWindowA := openTestScope(t, conn, projectA, "window-independent-2")
	if _, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: firstWindowA, WindowId: "window-independent"},
	); err != nil {
		t.Fatal(err)
	}
	if _, err := tasks.ListTasks(
		scopedContext(secondWindowA, "window-independent-2"),
		&pb.ListTasksRequest{},
	); err != nil {
		t.Fatalf("关闭窗口 1 不得撤销窗口 2 的作用域: %v", err)
	}

	oldScopeA := openTestScope(t, conn, projectA, "window-switch")
	newScopeB := openTestScope(t, conn, projectB, "window-switch")
	if _, err := tasks.ListTasks(
		scopedContext(oldScopeA, "window-switch"), &pb.ListTasksRequest{},
	); err == nil {
		t.Fatal("同窗口切换项目后旧作用域必须失效")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}
	if _, err := tasks.ListTasks(
		scopedContext(newScopeB, "window-switch"), &pb.ListTasksRequest{},
	); err != nil {
		t.Fatalf("切换后的新作用域应有效: %v", err)
	}

	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(
		context.Background(), &pb.ArchiveProjectRequest{Id: projectA},
	); err != nil {
		t.Fatal(err)
	}
	if _, err := tasks.ListTasks(ctxA, &pb.ListTasksRequest{}); err == nil {
		t.Fatal("归档后旧作用域必须失效")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}
	reopen, err := pb.NewProjectServiceClient(conn).OpenProjectScope(
		context.Background(),
		&pb.OpenProjectScopeRequest{ProjectId: projectA, WindowId: "window-reopen"},
	)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, reopen.GetStatus(), appstatus.CodeProjectArchived)

	// 核心重启后不读取任何持久授权；模拟新进程作用域表为空。
	h.srv.deps.Scopes = projectscope.NewManager(time.Minute)
	if _, err := tasks.ListTasks(ctxB, &pb.ListTasksRequest{}); err == nil {
		t.Fatal("核心重启后旧作用域必须失效")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}
}

func TestP1ScopeLeaseExpires(t *testing.T) {
	h := newHarnessWithLease(t, "", 0, 60*time.Millisecond)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "租约项目")
	scopeID := openTestScope(t, conn, projectID, "lease-window")
	ctx := scopedContext(scopeID, "lease-window")
	if _, err := pb.NewTaskServiceClient(conn).ListTasks(ctx, &pb.ListTasksRequest{}); err != nil {
		t.Fatal(err)
	}
	time.Sleep(120 * time.Millisecond)
	if _, err := pb.NewTaskServiceClient(conn).ListTasks(ctx, &pb.ListTasksRequest{}); err == nil {
		t.Fatal("过期作用域必须失效")
	} else {
		requireGRPCReason(t, err, appstatus.CodeProjectScopeClosed)
	}
}

func TestP1AIAndUnadaptedDomainsFailClosed(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "AI 项目 A")
	projectB := newProject(t, conn, "AI 项目 B")
	scopeA := openTestScope(t, conn, projectA, "ai-a")
	scopeB := openTestScope(t, conn, projectB, "ai-b")
	ctxA := scopedContext(scopeA, "ai-a")
	ctxB := scopedContext(scopeB, "ai-b")
	aiClient := pb.NewAIServiceClient(conn)

	created, err := aiClient.CreateAISession(ctxA, &pb.CreateAISessionRequest{Title: "A 会话"})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("项目内创建会话应成功: %v %+v", err, created)
	}
	if created.GetSession().GetProjectId() != projectA {
		t.Fatalf("会话必须绑定核心作用域项目，实际 %s", created.GetSession().GetProjectId())
	}
	sessionID := created.GetSession().GetId()

	renamed, err := aiClient.RenameAISession(ctxB, &pb.RenameAISessionRequest{
		Id: sessionID, Title: "越权改名",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, renamed.GetStatus(), appstatus.CodeProjectObjectNotFound)

	listed, err := aiClient.ListAISessions(ctxB, &pb.ListAISessionsRequest{})
	if err != nil || len(listed.GetSessions()) != 0 {
		t.Fatalf("B 不得列出 A 的会话: %v %+v", err, listed.GetSessions())
	}
	messages, err := aiClient.ListAIMessages(ctxB, &pb.ListAIMessagesRequest{SessionId: sessionID})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, messages.GetStatus(), appstatus.CodeProjectObjectNotFound)

	stream, err := aiClient.Chat(ctxA, &pb.ChatRequest{SessionId: sessionID, Content: "hello"})
	if err != nil {
		t.Fatalf("有效项目作用域下对话入口应进入授权链: %v", err)
	}
	event, err := stream.Recv()
	if err != nil || event.GetError() == nil {
		t.Fatalf("无 AI 进程时应以流内错误如实说明，而不是能力关闭: ev=%+v err=%v", event, err)
	}

	workflows, err := pb.NewWorkflowServiceClient(conn).ListWorkflows(
		ctxA, &pb.ListWorkflowsRequest{},
	)
	if err != nil || workflows.GetStatus().GetCode() != "" {
		t.Fatalf("工作流读入口应按项目作用域恢复: %v %+v", err, workflows)
	}
	knowledgeA, err := pb.NewKnowledgeServiceClient(conn).ListKnowledgeDocs(
		ctxA, &pb.ListKnowledgeDocsRequest{},
	)
	if err != nil || knowledgeA.GetStatus().GetCode() != "" || len(knowledgeA.GetDocs()) != 0 {
		t.Fatalf("P4 项目知识入口应按作用域恢复且初始为空: %v %+v", err, knowledgeA)
	}
	agents, err := pb.NewAgentServiceClient(conn).ListAgents(ctxA, &pb.ListAgentsRequest{})
	if err != nil || agents.GetStatus().GetCode() != "" {
		t.Fatalf("智能体读入口应按项目作用域恢复: %v %+v", err, agents)
	}

	_, err = pb.NewProjectServiceClient(conn).ListProjects(
		ctxA, &pb.ListProjectsRequest{},
	)
	requireGRPCReason(t, err, appstatus.CodePlatformScopeRejected)
}

func TestP1EventsAuditAndPlatformViewsStayScoped(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "事件项目 A")
	projectB := newProject(t, conn, "事件项目 B")
	scopeA := openTestScope(t, conn, projectA, "event-a")
	scopeB := openTestScope(t, conn, projectB, "event-b")
	ctxA := scopedContext(scopeA, "event-a")
	ctxB := scopedContext(scopeB, "event-b")

	h.bus.Publish(event.Event{Type: "project_probe", ProjectID: projectB, Payload: `{"sentinel":"B"}`})
	h.bus.Publish(event.Event{Type: "project_probe", ProjectID: projectA, Payload: `{"sentinel":"A"}`})
	recent, err := pb.NewEventServiceClient(conn).GetRecentEvents(
		ctxA, &pb.GetRecentEventsRequest{Limit: 20},
	)
	if err != nil || recent.GetStatus().GetCode() != "" {
		t.Fatalf("读取项目事件失败: %v %+v", err, recent)
	}
	if len(recent.GetEvents()) == 0 {
		t.Fatal("应返回当前项目事件")
	}
	for _, item := range recent.GetEvents() {
		if item.GetProjectId() != projectA {
			t.Fatalf("项目事件流泄漏其他项目: %+v", item)
		}
	}

	streamCtx, cancel := context.WithTimeout(ctxA, 2*time.Second)
	defer cancel()
	stream, err := pb.NewEventServiceClient(conn).SubscribeEvents(
		streamCtx, &pb.SubscribeEventsRequest{},
	)
	if err != nil {
		t.Fatal(err)
	}
	h.bus.Publish(event.Event{Type: "task_status_changed", ProjectID: projectB, Payload: `{}`})
	h.bus.Publish(event.Event{Type: "task_status_changed", ProjectID: projectA, Payload: `{}`})
	delivered, err := stream.Recv()
	if err != nil {
		t.Fatalf("订阅当前项目事件失败: %v", err)
	}
	if delivered.GetProjectId() != projectA {
		t.Fatalf("订阅流泄漏其他项目事件: %+v", delivered)
	}
	if _, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "event-a"},
	); err != nil {
		t.Fatal(err)
	}
	streamEnd := make(chan error, 1)
	go func() {
		for {
			trailing, err := stream.Recv()
			if err != nil {
				streamEnd <- err
				return
			}
			if trailing.GetProjectId() != projectA {
				streamEnd <- fmt.Errorf("关闭后流中出现其他项目事件: %+v", trailing)
				return
			}
		}
	}()
	select {
	case err := <-streamEnd:
		if err != nil && !strings.Contains(err.Error(), "其他项目事件") {
			// io.EOF / context canceled 都是订阅已终止的正常结果。
			break
		}
		if err != nil {
			t.Fatal(err)
		}
		if err == nil {
			t.Fatal("作用域关闭后项目事件流必须终止")
		}
	case <-time.After(2 * time.Second):
		t.Fatal("作用域关闭后项目事件流未取消")
	}
	scopeA = openTestScope(t, conn, projectA, "event-a")
	ctxA = scopedContext(scopeA, "event-a")

	for _, item := range []struct {
		project string
		detail  string
	}{{projectA, "audit-A"}, {projectB, "audit-B"}} {
		if _, err := h.auditLg.Append(context.Background(), audit.Record{
			EventType: "isolation_probe",
			Actor:     audit.ActorUser,
			Source:    "test",
			ProjectID: item.project,
			Target:    item.project,
			Detail:    item.detail,
		}); err != nil {
			t.Fatal(err)
		}
	}
	auditResp, err := pb.NewAuditServiceClient(conn).QueryAuditLog(
		ctxA, &pb.QueryAuditLogRequest{EventType: "isolation_probe"},
	)
	if err != nil || auditResp.GetStatus().GetCode() != "" {
		t.Fatalf("项目审计查询失败: %v %+v", err, auditResp)
	}
	if len(auditResp.GetRecords()) != 1 ||
		auditResp.GetRecords()[0].GetProjectId() != projectA {
		t.Fatalf("项目审计查询不得返回其他项目记录: %+v", auditResp.GetRecords())
	}
	_ = ctxB

	projects, err := pb.NewProjectServiceClient(conn).ListProjects(
		context.Background(), &pb.ListProjectsRequest{},
	)
	if err != nil || projects.GetStatus().GetCode() != "" {
		t.Fatalf("项目目录应可读: %v %+v", err, projects)
	}
	if len(projects.GetProjects()) < 2 {
		t.Fatalf("平台项目目录应返回项目元数据: %+v", projects.GetProjects())
	}
}

func TestP1MCPInvokerIsClosedAndWritesNothing(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "MCP 隔离项目")
	_ = openTestScope(t, conn, projectID, "mcp-scope")

	_, serr := NewMCPInvoker(h.deps).Invoke(context.Background(), mcpinvoke.InvokeRequest{
		Tool: "port_scan", Target: "example.com",
	})
	if serr == nil || serr.Code != appstatus.CodeProjectScopeRequired {
		t.Fatalf("未开启/未绑定外部 MCP 必须明确拒绝，实际 %+v", serr)
	}
	if tasks, total, err := h.store.ListTasks(
		context.Background(), storage.TaskFilter{ProjectID: projectID},
	); err != nil || total != 0 || len(tasks) != 0 {
		t.Fatalf("MCP 被拒后不得创建任务: %v %+v", err, tasks)
	}
}

func TestP1MigrationGateAndCrossEntityAssociations(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "关联项目 A")
	projectB := newProject(t, conn, "关联项目 B")
	scopeA := openTestScope(t, conn, projectA, "assoc-a")
	scopeB := openTestScope(t, conn, projectB, "assoc-b")
	ctxA := scopedContext(scopeA, "assoc-a")
	ctxB := scopedContext(scopeB, "assoc-b")

	taskA := createScopedTask(t, conn, ctxA, projectA, "task-a", "10.0.1.1")
	taskB := createScopedTask(t, conn, ctxB, projectB, "task-b", "10.0.2.1")

	badParent, err := pb.NewTaskServiceClient(conn).CreateTask(ctxA, &pb.CreateTaskRequest{
		ParentTaskId: taskB.GetId(),
		Type:         "port_scan",
		Tool:         "内置 portscan",
		Target:       "10.0.1.2",
		Ports:        []int32{443},
		Source:       "ui",
		IdemKey:      "cross-parent",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, badParent.GetStatus(), appstatus.CodeProjectObjectNotFound)

	vulnA, err := pb.NewVulnServiceClient(conn).CreateVuln(ctxA, &pb.CreateVulnRequest{
		Title:     "A 的漏洞",
		Severity:  "high",
	})
	if err != nil || vulnA.GetStatus().GetCode() != "" {
		t.Fatalf("创建 A 漏洞失败: %v %+v", err, vulnA)
	}
	crossVuln, err := pb.NewVulnServiceClient(conn).GetVuln(
		ctxB, &pb.GetVulnRequest{Id: vulnA.GetVuln().GetId()},
	)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, crossVuln.GetStatus(), appstatus.CodeProjectObjectNotFound)

	crossResults, err := pb.NewTaskServiceClient(conn).ListTaskResults(
		ctxB, &pb.ListTaskResultsRequest{Id: taskA.GetId()},
	)
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, crossResults.GetStatus(), appstatus.CodeProjectObjectNotFound)

	// 维护门禁在数据已存在时也必须优先于旧查询执行。
	if _, err := h.store.Writer().ExecContext(context.Background(),
		`UPDATE isolation_migration SET state = 'pending' WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	if _, err := pb.NewTaskServiceClient(conn).ListTasks(
		ctxA, &pb.ListTasksRequest{},
	); err == nil {
		t.Fatal("迁移未完成时项目业务接口必须保持关闭")
	} else {
		requireGRPCReason(t, err, appstatus.CodeIsolationMigrationRequired)
	}
	projects, err := pb.NewProjectServiceClient(conn).ListProjects(
		context.Background(), &pb.ListProjectsRequest{},
	)
	if err != nil || projects.GetStatus().GetCode() != "" {
		t.Fatalf("迁移期间平台项目目录仍应可用: %v %+v", err, projects)
	}
}

func TestP1AutoRetryRequiresOpenScopeWithoutCatchUp(t *testing.T) {
	h := newHarnessAutoRetry(t, 3)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "后台重试项目")
	taskID, _ := makeFailingRetryTask(t, h, projectID)

	// makeFailingRetryTask 通过项目窗口完成了启动；现在模拟窗口关闭。
	h.deps.Scopes.InvalidateProject(projectID)
	origin, gerr := h.store.GetTask(context.Background(), taskID)
	if gerr != nil {
		t.Fatal(gerr)
	}
	if err := runDueTaskRetries(
		context.Background(), h.deps, time.Now().Add(time.Hour), time.Minute,
	); err != nil {
		t.Fatalf("关闭项目后的自动重试轮次不应报基础设施错误: %v", err)
	}
	jobs, lerr := h.store.ListTaskRetryJobs(context.Background(), taskID)
	if lerr != nil {
		t.Fatal(lerr)
	}
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobSkipped ||
		!strings.Contains(jobs[0].LastError, "没有打开") {
		t.Fatalf("项目关闭时到期重试应标记跳过，实际 %+v", jobs)
	}
	attempts, aerr := h.store.ListTaskAttempts(context.Background(), origin.AttemptGroupID)
	if aerr != nil || len(attempts) != 1 {
		t.Fatalf("关闭期间不得派生新的自动重试尝试: %v %+v", aerr, attempts)
	}
}

func TestP1SingleStartedAttemptCompletesAfterScopeCloses(t *testing.T) {
	h := newHarnessAutoRetry(t, 3)
	conn := dialWithToken(t, h.addr)
	projectID := newProject(t, conn, "在途任务项目")
	cmd := fakeTool(t, "slow-fail", "sleep 1\necho boom >&2\nexit 7\n")
	toolID := registerExternal(t, h, "subfinder", "subfinder", cmd)
	ctx := scopedContext(
		openTestScope(t, conn, projectID, "inflight-window"), "inflight-window",
	)
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type:      "recon",
		Tool:      toolID,
		Target:    "example.com",
		Source:    "ui",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建在途任务失败: %v %+v", err, created)
	}
	taskID := created.GetTask().GetId()
	if _, err := pb.NewTaskServiceClient(conn).StartTask(
		ctx, &pb.StartTaskRequest{Id: taskID},
	); err != nil {
		t.Fatal(err)
	}
	h.deps.Scopes.InvalidateProject(projectID)
	waitTaskStatusWithin(t, h, taskID, task.StatusFailed, 8*time.Second)
	stored, gerr := h.store.GetTask(context.Background(), taskID)
	if gerr != nil || stored.ProjectID != projectID || stored.Status != task.StatusFailed {
		t.Fatalf("已启动尝试应只写回原项目并到达终态: %v %+v", gerr, stored)
	}
}

func TestP1ReportFilesStayInsideProjectDirectory(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "报告项目 A")
	scopeA := openTestScope(t, conn, projectA, "report-window")
	ctxA := scopedContext(scopeA, "report-window")
	reports := pb.NewReportServiceClient(conn)

	outside := filepath.Join(t.TempDir(), "outside.md")
	rejected, err := reports.GenerateReport(ctxA, &pb.GenerateReportRequest{
		Title:       "越界报告",
		Format:      "md",
		FilePath:    outside,
		TextPayload: "不应写到项目目录之外",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, rejected.GetStatus(), appstatus.CodeInvalidArgument)
	if _, err := os.Stat(outside); !os.IsNotExist(err) {
		t.Fatalf("绝对路径不得被写入: %v", err)
	}

	created, err := reports.GenerateReport(ctxA, &pb.GenerateReportRequest{
		Title:       "项目报告",
		Format:      "md",
		FilePath:    "example.md",
		TextPayload: "只在项目目录内",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("项目内报告生成失败: %v %+v", err, created)
	}
	record := created.GetRecord()
	if record.GetFilePath() != "reports/example.md" {
		t.Fatalf("台账应记录项目逻辑相对路径，实际 %q", record.GetFilePath())
	}
	absolute := filepath.Join(
		h.deps.Cfg.DataRoot, "projects", projectA, filepath.FromSlash(record.GetFilePath()),
	)
	if data, err := os.ReadFile(absolute); err != nil || string(data) != "只在项目目录内" {
		t.Fatalf("报告文件不在项目目录或内容错误: %v %q", err, data)
	}
	verified, err := reports.VerifyReport(ctxA, &pb.VerifyReportRequest{ReportId: record.GetId()})
	if err != nil || verified.GetVerifyStatus() != "ok" {
		t.Fatalf("项目内报告校验应通过: %v %+v", err, verified)
	}
}
