package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/projectscope"
	appstatus "github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

func p3ProjectContext(projectID string) context.Context {
	return projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectID,
	})
}

func p3WaitAIBridgeReady(t *testing.T, h *harness) {
	t.Helper()
	deadline := time.Now().Add(8 * time.Second)
	for time.Now().Before(deadline) {
		if h.deps.AIBridge != nil &&
			h.deps.AIBridge.Status().State == aibridge.StateReady {
			return
		}
		time.Sleep(30 * time.Millisecond)
	}
	t.Fatalf("AI bridge 未在期限内就绪: %+v", h.deps.AIBridge.Status())
}

func p3SeedAgent(
	t *testing.T, h *harness, projectID, name, tool string, createRun bool,
) (storage.AgentRow, storage.AgentRunRow) {
	t.Helper()
	ctx := p3ProjectContext(projectID)
	skill := storage.NewProjectSkill(
		projectID, name+"-skill", storage.SkillCategoryRecon, tool,
		string(tools.AIToolParameters()), storage.SkillStatusEnabled,
	)
	agent := storage.NewAgentForProject(projectID, name, "只在当前项目内执行")
	agent.SkillIDs = []string{skill.ID}
	run := storage.NewAgentRun(agent.ID, "项目内目标", projectID, 10, 20)
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := h.store.CreateSkillTx(ctx, tx, skill); err != nil {
			return err
		}
		if err := h.store.CreateAgentTx(ctx, tx, agent); err != nil {
			return err
		}
		if createRun {
			return h.store.CreateRunTx(ctx, tx, run)
		}
		return nil
	}); err != nil {
		t.Fatalf("创建项目内智能体夹具失败: %v", err)
	}
	return agent, run
}

func p3JSON(t *testing.T, value any) json.RawMessage {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func TestP3ChatExecutionAuthorizationAndLateResultIsolation(t *testing.T) {
	h := newHarnessOpt(t, "p3-chat-slow")
	p3WaitAIBridgeReady(t, h)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P3 对话项目 A")
	projectB := newProject(t, conn, "P3 对话项目 B")
	scopeA := openTestScope(t, conn, projectA, "p3-chat-a")
	ctxA := scopedContext(scopeA, "p3-chat-a")
	ai := pb.NewAIServiceClient(conn)

	created, err := ai.CreateAISession(ctxA, &pb.CreateAISessionRequest{Title: "A 的对话"})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建 A 会话失败: %v %+v", err, created)
	}
	sessionID := created.GetSession().GetId()

	scopeB := openTestScope(t, conn, projectB, "p3-chat-b")
	ctxB := scopedContext(scopeB, "p3-chat-b")
	cross, err := ai.Chat(ctxB, &pb.ChatRequest{SessionId: sessionID, Content: "越权"})
	if err == nil {
		_, err = cross.Recv()
	}
	requireGRPCReason(t, err, appstatus.CodeProjectObjectNotFound)

	stream, err := ai.Chat(ctxA, &pb.ChatRequest{SessionId: sessionID, Content: "只问 A"})
	if err != nil {
		t.Fatalf("建立项目内对话流失败: %v", err)
	}
	first, err := stream.Recv()
	if err != nil || first.GetDelta() != "开始" {
		t.Fatalf("首段流式结果应来自本轮授权: ev=%+v err=%v", first, err)
	}
	late := make(chan string, 1)
	go func() {
		for {
			ev, recvErr := stream.Recv()
			if recvErr != nil {
				return
			}
			if strings.Contains(ev.GetDelta(), "迟到答案-A") {
				late <- ev.GetDelta()
				return
			}
		}
	}()
	closed, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "p3-chat-a"},
	)
	if err != nil || closed.GetStatus().GetCode() != "" {
		t.Fatalf("关闭发起对话作用域失败: %v %+v", err, closed)
	}
	select {
	case got := <-late:
		t.Fatalf("作用域关闭后不应再收到迟到文本: %q", got)
	case <-time.After(650 * time.Millisecond):
	}

	observerScope := openTestScope(t, conn, projectA, "p3-chat-observer")
	observerCtx := scopedContext(observerScope, "p3-chat-observer")
	messages, err := ai.ListAIMessages(observerCtx, &pb.ListAIMessagesRequest{SessionId: sessionID})
	if err != nil || messages.GetStatus().GetCode() != "" {
		t.Fatalf("重开 A 后读取会话账本失败: %v %+v", err, messages)
	}
	var users, assistants int
	for _, message := range messages.GetMessages() {
		if strings.Contains(message.GetContent(), "迟到答案-A") {
			t.Fatalf("迟到模型文本写入了会话: %+v", message)
		}
		if message.GetRole() == "user" {
			users++
		}
		if message.GetRole() == "assistant" {
			assistants++
		}
	}
	if users != 1 || assistants != 0 {
		t.Fatalf("取消的轮次只能留下已入账用户消息，实际 user=%d assistant=%d", users, assistants)
	}
}

func TestP3CapabilityAndToolCallbacksUseExecutionAuthorization(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P3 回调项目 A")
	projectB := newProject(t, conn, "P3 回调项目 B")
	scopeA := openTestScope(t, conn, projectA, "p3-cb-a")
	ctxA := scopedContext(scopeA, "p3-cb-a")
	scopeB := openTestScope(t, conn, projectB, "p3-cb-b")
	ctxB := scopedContext(scopeB, "p3-cb-b")

	agents := pb.NewAgentServiceClient(conn)
	for _, item := range []struct {
		ctx  context.Context
		name string
	}{{ctxA, "agent-A-sentinel"}, {ctxB, "agent-B-sentinel"}} {
		resp, err := agents.UpsertAgent(item.ctx, &pb.UpsertAgentRequest{
			Name: item.name, SystemPrompt: "测试",
		})
		if err != nil || resp.GetStatus().GetCode() != "" {
			t.Fatalf("创建智能体 %s 失败: %v %+v", item.name, err, resp)
		}
	}
	sessionA, err := pb.NewAIServiceClient(conn).CreateAISession(
		ctxA, &pb.CreateAISessionRequest{Title: "回调会话 A"},
	)
	if err != nil || sessionA.GetStatus().GetCode() != "" {
		t.Fatalf("创建回调会话失败: %v %+v", err, sessionA)
	}
	capCtx, err := pb.NewAIServiceClient(conn).GetAICapabilityContext(
		ctxA, &pb.GetAICapabilityContextRequest{SessionId: sessionA.GetSession().GetId()},
	)
	if err != nil || capCtx.GetStatus().GetCode() != "" {
		t.Fatalf("读取能力上下文失败: %v %+v", err, capCtx)
	}
	knowledgeCapabilities := 0
	for _, item := range capCtx.GetContext().GetCapabilities() {
		if strings.HasPrefix(item.GetCapabilityId(), "knowledge.") {
			knowledgeCapabilities++
			if !item.GetRequiresProject() {
				t.Fatalf("P4 恢复的知识能力必须显式依赖项目作用域: %+v", item)
			}
		}
	}
	if knowledgeCapabilities == 0 {
		t.Fatal("P4 全链路接通后模型能力清单应包含项目作用域知识能力")
	}
	sessionB, err := pb.NewAIServiceClient(conn).CreateAISession(
		ctxB, &pb.CreateAISessionRequest{Title: "回调会话 B"},
	)
	if err != nil || sessionB.GetStatus().GetCode() != "" {
		t.Fatalf("创建回调会话 B 失败: %v %+v", err, sessionB)
	}
	scopeObject, serr := h.deps.Scopes.ActiveScope(scopeA, "p3-cb-a")
	if serr != nil {
		t.Fatal(serr)
	}
	dispatch := AIDispatcherContext(h.deps)
	auth, serr := h.deps.ExecAuth.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindChat, ProjectID: projectA,
		ScopeID: scopeA, WindowID: "p3-cb-a", Generation: scopeObject.Generation,
		SessionID: sessionA.GetSession().GetId(), Caller: "test",
		Capabilities: []string{"agent.list"},
	})
	if serr != nil {
		t.Fatalf("签发测试用对话授权失败: %v", serr.Message)
	}
	raw, rerr := dispatch(context.Background(), "capability.invoke", p3JSON(t, map[string]any{
		"execution_auth": auth.Token, "capability_id": "agent.list",
		"arguments": map[string]any{"limit": 20},
	}))
	if rerr != nil {
		t.Fatalf("项目内能力调用应成功: %s", rerr.Message)
	}
	body, _ := json.Marshal(raw)
	if !strings.Contains(string(body), "agent-A-sentinel") ||
		strings.Contains(string(body), "agent-B-sentinel") {
		t.Fatalf("能力结果必须只含当前项目数据: %s", body)
	}
	auditBefore, _ := h.auditLg.Head()
	for _, forged := range []map[string]any{
		{"execution_auth": auth.Token, "capability_id": "agent.list",
			"project_id": projectB, "arguments": map[string]any{}},
		{"execution_auth": auth.Token, "capability_id": "agent.list",
			"session_id": sessionB.GetSession().GetId(), "arguments": map[string]any{}},
	} {
		if _, rerr := dispatch(context.Background(), "capability.invoke", p3JSON(t, forged)); rerr == nil {
			t.Fatalf("带伪造 ID 的能力调用必须被严格拒绝: %+v", forged)
		}
	}
	if after, _ := h.auditLg.Head(); after != auditBefore {
		t.Fatalf("伪造信封在授权解析前被拒时不得新增审计: before=%d after=%d", auditBefore, after)
	}
	if _, rerr := dispatch(context.Background(), "capability.invoke", p3JSON(t, map[string]any{
		"execution_auth": auth.Token, "capability_id": "report.generate",
		"arguments": map[string]any{},
	})); rerr == nil {
		t.Fatal("授权集合之外的能力必须拒绝")
	}
	for _, legacy := range []string{
		"knowledge.search", "rag.search", "knowledge.chunks", "knowledge.vector_report",
	} {
		if _, rerr := aibridge.DispatchPeerRequest(legacy, nil); rerr == nil {
			t.Fatalf("旧无作用域方法不得可达: %s", legacy)
		}
	}

	agentA, runA := p3SeedAgent(t, h, projectA, "tool-agent-A", tools.BuiltinPortScan, true)
	_, _ = p3SeedAgent(t, h, projectB, "tool-agent-B", tools.BuiltinPortScan, true)
	runAuth, serr := h.deps.ExecAuth.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindAgentRun, ProjectID: projectA, RunID: runA.ID,
		ScopeID: scopeA, WindowID: "p3-cb-a", Generation: scopeObject.Generation,
		Caller: "test", Tools: []string{tools.BuiltinPortScan},
	})
	if serr != nil {
		t.Fatalf("签发运行授权失败: %s", serr.Message)
	}
	toolRaw, rerr := dispatch(context.Background(), "tool.invoke", p3JSON(t, map[string]any{
		"execution_auth": runAuth.Token, "tool": tools.BuiltinPortScan,
		"target": "127.0.0.1", "ports": []int{1}, "args": map[string]any{},
		"tool_call_id": "tc-1", "untrusted_context": false,
	}))
	if rerr != nil {
		t.Fatalf("有效执行授权下的工具调用应创建任务: %s", rerr.Message)
	}
	var toolOut struct {
		TaskID string `json:"task_id"`
	}
	encoded, _ := json.Marshal(toolRaw)
	_ = json.Unmarshal(encoded, &toolOut)
	if toolOut.TaskID == "" {
		t.Fatalf("工具调用未返回任务编号: %s", encoded)
	}
	tasksA, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectA, Limit: 100})
	tasksB, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectB, Limit: 100})
	if len(tasksA) != 1 || tasksA[0].ID != toolOut.TaskID || tasksA[0].ProjectID != projectA ||
		len(tasksB) != 0 {
		t.Fatalf("工具任务必须只落在授权项目: A=%+v B=%+v", tasksA, tasksB)
	}
	afterValidAudit, _ := h.auditLg.Head()
	forgedTool := map[string]any{
		"execution_auth": runAuth.Token, "tool": tools.BuiltinPortScan,
		"target": "127.0.0.1", "ports": []int{1}, "project_id": projectB,
		"session_id": sessionA.GetSession().GetId(),
	}
	if _, rerr := dispatch(context.Background(), "tool.invoke", p3JSON(t, forgedTool)); rerr == nil {
		t.Fatal("伪造项目/会话的工具回调必须被严格拒绝")
	}
	noToolAuth, _ := h.deps.ExecAuth.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindAgentRun, ProjectID: projectA, RunID: runA.ID,
		Caller: "test",
	})
	if _, rerr := dispatch(context.Background(), "tool.invoke", p3JSON(t, map[string]any{
		"execution_auth": noToolAuth.Token, "tool": tools.BuiltinPortScan,
		"target": "127.0.0.1", "ports": []int{1},
	})); rerr == nil {
		t.Fatal("执行授权允许工具集合为空时必须拒绝")
	}
	if len(tasksB) != 0 {
		t.Fatalf("跨项目伪造调用不得在 B 创建任务: %+v", tasksB)
	}
	afterRejectedAudit, _ := h.auditLg.Head()
	if afterRejectedAudit != afterValidAudit {
		t.Fatalf("被拒工具回调不得新增任务或审计: before=%d after=%d", afterValidAudit, afterRejectedAudit)
	}

	if _, cerr := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "p3-cb-a"},
	); cerr != nil {
		t.Fatal(cerr)
	}
	beforeLate, _ := h.auditLg.Head()
	if _, rerr := dispatch(context.Background(), "execution.check", p3JSON(t, map[string]any{
		"execution_auth": auth.Token, "stage": "late",
	})); rerr == nil {
		t.Fatal("发起作用域关闭后 execution.check 必须拒绝")
	}
	if _, rerr := dispatch(context.Background(), "capability.invoke", p3JSON(t, map[string]any{
		"execution_auth": auth.Token, "capability_id": "agent.list",
		"arguments": map[string]any{},
	})); rerr == nil {
		t.Fatal("发起作用域关闭后能力回调必须拒绝")
	}
	if _, rerr := dispatch(context.Background(), "tool.invoke", p3JSON(t, map[string]any{
		"execution_auth": runAuth.Token, "tool": tools.BuiltinPortScan,
		"target": "127.0.0.1", "ports": []int{1},
	})); rerr == nil {
		t.Fatal("关闭最后一个活动作用域后工具回调必须拒绝")
	}
	if afterLate, _ := h.auditLg.Head(); afterLate != beforeLate {
		t.Fatalf("失效授权回调不得新增审计或任务: before=%d after=%d", beforeLate, afterLate)
	}
	tasksA, _, _ = h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectA, Limit: 100})
	if len(tasksA) != 1 {
		t.Fatalf("迟到/失效回调不得再次创建任务: %+v", tasksA)
	}
	_ = agentA
}

func TestP3AgentRunsUseProjectScopeAndSurviveOnlyWhileProjectOpen(t *testing.T) {
	h := newHarnessOpt(t, "p3-agent-tool")
	p3WaitAIBridgeReady(t, h)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P3 智能体 A")
	projectB := newProject(t, conn, "P3 智能体 B")
	scopeA := openTestScope(t, conn, projectA, "p3-agent-a")
	ctxA := scopedContext(scopeA, "p3-agent-a")
	agentA, _ := p3SeedAgent(t, h, projectA, "run-agent-A", tools.BuiltinPortScan, false)
	agentClient := pb.NewAgentServiceClient(conn)

	stream, err := agentClient.RunAgent(ctxA, &pb.RunAgentRequest{
		AgentId: agentA.ID, Goal: "执行项目内测试", })
	if err != nil {
		t.Fatalf("启动智能体运行失败: %v", err)
	}
	var runID, finishStatus string
	for {
		event, recvErr := stream.Recv()
		if recvErr != nil {
			break
		}
		if event.GetRunId() != "" {
			runID = event.GetRunId()
		}
		if done := event.GetDone(); done != nil {
			finishStatus = done.GetStatus()
			break
		}
		if event.GetError() != nil {
			t.Fatalf("智能体运行流报错: %s", event.GetError().GetMessage())
		}
	}
	if finishStatus != "succeeded" || runID == "" {
		t.Fatalf("正常项目内智能体运行应成功: run=%q status=%q", runID, finishStatus)
	}
	tasksA, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectA, Limit: 100})
	tasksB, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: projectB, Limit: 100})
	if len(tasksA) != 1 || tasksA[0].ProjectID != projectA || len(tasksB) != 0 {
		t.Fatalf("智能体工具任务只能落在授权项目: A=%+v B=%+v", tasksA, tasksB)
	}
	otherScope := openTestScope(t, conn, projectB, "p3-agent-b")
	otherCtx := scopedContext(otherScope, "p3-agent-b")
	foreign, err := agentClient.GetAgentTrace(otherCtx, &pb.GetAgentTraceRequest{RunId: runID})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, foreign.GetStatus(), appstatus.CodeProjectObjectNotFound)

	// One of two windows on the same project closes: the run keeps going.
	h2 := newHarnessOpt(t, "p3-agent-slow")
	p3WaitAIBridgeReady(t, h2)
	conn2 := dialWithTokenRaw(t, h2.addr)
	project := newProject(t, conn2, "P3 多窗口智能体")
	w1 := openTestScope(t, conn2, project, "p3-agent-w1")
	w2 := openTestScope(t, conn2, project, "p3-agent-w2")
	ctxW1 := scopedContext(w1, "p3-agent-w1")
	ctxW2 := scopedContext(w2, "p3-agent-w2")
	ag, _ := p3SeedAgent(t, h2, project, "multi-window-agent", tools.BuiltinPortScan, false)
	multiStream, err := pb.NewAgentServiceClient(conn2).RunAgent(ctxW1, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "多窗口继续", })
	if err != nil {
		t.Fatal(err)
	}
	if _, err := multiStream.Recv(); err != nil {
		t.Fatalf("读取多窗口运行首事件失败: %v", err)
	}
	if _, err := pb.NewProjectServiceClient(conn2).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: w1, WindowId: "p3-agent-w1"},
	); err != nil {
		t.Fatal(err)
	}
	deadline := time.Now().Add(4 * time.Second)
	var final pb.AgentRun
	for time.Now().Before(deadline) {
		resp, _ := pb.NewAgentServiceClient(conn2).ListAgentRuns(ctxW2, &pb.ListAgentRunsRequest{})
		if resp != nil && len(resp.GetRuns()) > 0 {
			final = *resp.GetRuns()[0]
			if final.Status == "succeeded" || final.Status == "aborted" || final.Status == "failed" {
				break
			}
		}
		time.Sleep(40 * time.Millisecond)
	}
	if final.Status != "succeeded" || !strings.Contains(final.GetText(), "迟到-A") {
		t.Fatalf("另一窗口仍打开时运行不应中断: %+v", final)
	}

	// Closing the last project scope aborts and discards the late model result.
	h3 := newHarnessOpt(t, "p3-agent-slow")
	p3WaitAIBridgeReady(t, h3)
	conn3 := dialWithTokenRaw(t, h3.addr)
	project3 := newProject(t, conn3, "P3 最后窗口智能体")
	only := openTestScope(t, conn3, project3, "p3-agent-only")
	onlyCtx := scopedContext(only, "p3-agent-only")
	ag3, _ := p3SeedAgent(t, h3, project3, "last-scope-agent", tools.BuiltinPortScan, false)
	onlyStream, err := pb.NewAgentServiceClient(conn3).RunAgent(onlyCtx, &pb.RunAgentRequest{
		AgentId: ag3.ID, Goal: "最后窗口关闭", })
	if err != nil {
		t.Fatal(err)
	}
	firstEvent, err := onlyStream.Recv()
	if err != nil {
		t.Fatalf("读取最后窗口首事件失败: %v", err)
	}
	runID3 := firstEvent.GetRunId()
	if _, err := pb.NewProjectServiceClient(conn3).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: only, WindowId: "p3-agent-only"},
	); err != nil {
		t.Fatal(err)
	}
	time.Sleep(600 * time.Millisecond)
	run3, rerr := h3.store.GetRun(context.Background(), runID3)
	if rerr != nil {
		t.Fatalf("读取中止后的运行失败: %s", rerr.Message)
	}
	if run3.Status != "aborted" || strings.Contains(run3.Text, "迟到-A") {
		t.Fatalf("最后作用域关闭后运行应中止且丢弃迟到文本: %+v", run3)
	}
}

func p3WorkflowDefinition(toolID string) string {
	return fmt.Sprintf(`{"nodes":[
	  {"id":"n1","type":"start","title":"开始"},
	  {"id":"n2","type":"tool","title":"第一步","config":{"tool":%q,"target":"example.com"}},
	  {"id":"n3","type":"tool","title":"第二步","config":{"tool":%q,"target":"example.com"}},
	  {"id":"n4","type":"end","title":"结束"}],
	 "edges":[["n1","n2"],["n2","n3"],["n3","n4"]]}`, toolID, toolID)
}

func p3CreateEnabledWorkflow(
	t *testing.T, ctx context.Context, conn *grpc.ClientConn, projectID, name, def string,
) string {
	t.Helper()
	client := pb.NewWorkflowServiceClient(conn)
	created, err := client.CreateWorkflow(ctx, &pb.CreateWorkflowRequest{
		Name: name, })
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建工作流失败: %v %+v", err, created)
	}
	saved, err := client.SaveWorkflow(ctx, &pb.SaveWorkflowRequest{
		Id: created.GetWorkflow().GetId(), Definition: def,
		Version: created.GetWorkflow().GetVersion(),
	})
	if err != nil || saved.GetStatus().GetCode() != "" {
		t.Fatalf("保存工作流失败: %v %+v", err, saved)
	}
	enabled, err := client.UpdateWorkflow(ctx, &pb.UpdateWorkflowRequest{
		Id: created.GetWorkflow().GetId(), Status: storage.WorkflowStatusEnabled,
	})
	if err != nil || enabled.GetStatus().GetCode() != "" {
		t.Fatalf("启用工作流失败: %v %+v", err, enabled)
	}
	return created.GetWorkflow().GetId()
}

func p3WaitTaskCount(t *testing.T, h *harness, projectID string, want int) []storage.TaskRow {
	t.Helper()
	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		rows, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{
			ProjectID: projectID, Limit: 100,
		})
		if len(rows) >= want {
			return rows
		}
		time.Sleep(30 * time.Millisecond)
	}
	t.Fatalf("项目 %s 未在期限内产生 %d 条任务", projectID, want)
	return nil
}

func p3WaitWorkflowTerminal(t *testing.T, h *harness, runID string) storage.WorkflowRunRow {
	t.Helper()
	deadline := time.Now().Add(6 * time.Second)
	for time.Now().Before(deadline) {
		run, err := h.store.GetWorkflowRun(context.Background(), runID)
		if err == nil {
			switch run.Status {
			case storage.WorkflowRunSucceeded, storage.WorkflowRunFailed,
				storage.WorkflowRunCancelled, storage.WorkflowRunStopped:
				return run
			}
		}
		time.Sleep(40 * time.Millisecond)
	}
	t.Fatalf("工作流运行 %s 未在期限内结束", runID)
	return storage.WorkflowRunRow{}
}

func TestP3WorkflowRunsStopOnLastScopeAndContinueWithAnotherWindow(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P3 工作流 A")
	projectB := newProject(t, conn, "P3 工作流 B")
	toolID := registerExternal(t, h, "subfinder", "subfinder",
		fakeTool(t, "p3-slow-subfinder", "sleep 0.6\necho done\n"))
	scopeA := openTestScope(t, conn, projectA, "p3-wf-a")
	ctxA := scopedContext(scopeA, "p3-wf-a")
	scopeB := openTestScope(t, conn, projectB, "p3-wf-b")
	ctxB := scopedContext(scopeB, "p3-wf-b")
	wfDef := p3WorkflowDefinition(toolID)
	wfA := p3CreateEnabledWorkflow(t, ctxA, conn, projectA, "同名流程", wfDef)
	wfB := p3CreateEnabledWorkflow(t, ctxB, conn, projectB, "同名流程", wfDef)
	wfClient := pb.NewWorkflowServiceClient(conn)

	foreign, err := wfClient.GetWorkflow(ctxA, &pb.GetWorkflowRequest{Id: wfB})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, foreign.GetStatus(), appstatus.CodeProjectObjectNotFound)
	foreignRun, err := wfClient.RunWorkflow(ctxA, &pb.RunWorkflowRequest{
		WorkflowId: wfB, Target: "example.com",
	})
	if err != nil {
		t.Fatal(err)
	}
	requireStatus(t, foreignRun.GetStatus(), appstatus.CodeProjectObjectNotFound)
	listA, err := wfClient.ListWorkflows(ctxA, &pb.ListWorkflowsRequest{})
	if err != nil || listA.GetStatus().GetCode() != "" {
		t.Fatalf("列出项目工作流失败: %v %+v", err, listA)
	}
	if len(listA.GetWorkflows()) != 1 || listA.GetWorkflows()[0].GetId() != wfA {
		t.Fatalf("工作流列表不得跨项目命中: %+v", listA.GetWorkflows())
	}

	started, err := wfClient.RunWorkflow(ctxA, &pb.RunWorkflowRequest{
		WorkflowId: wfA, Target: "example.com",
	})
	if err != nil || started.GetStatus().GetCode() != "" {
		t.Fatalf("启动工作流失败: %v %+v", err, started)
	}
	runID := started.GetRun().GetId()
	p3WaitTaskCount(t, h, projectA, 1)
	if _, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "p3-wf-a"},
	); err != nil {
		t.Fatal(err)
	}
	finished := p3WaitWorkflowTerminal(t, h, runID)
	if finished.Status != storage.WorkflowRunFailed ||
		(!strings.Contains(finished.Error, "执行授权") &&
			!strings.Contains(finished.Error, "作用域")) {
		t.Fatalf("关闭最后作用域后运行应明确因授权失效收尾: %+v", finished)
	}
	rowsA, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectA, Limit: 100,
	})
	rowsB, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectB, Limit: 100,
	})
	if len(rowsA) != 1 || len(rowsB) != 0 {
		t.Fatalf("关闭后不得再派发第二个节点，已派发单任务保留在 A: A=%d B=%d", len(rowsA), len(rowsB))
	}
	waitCtx, cancel := context.WithTimeout(p3ProjectContext(projectA), 3*time.Second)
	defer cancel()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		task, gerr := h.store.GetTask(waitCtx, rowsA[0].ID)
		if gerr == nil && (task.Status == "succeeded" || task.Status == "failed") {
			break
		}
		time.Sleep(30 * time.Millisecond)
	}

	// Two windows on one project: closing one does not interrupt its run.
	h2 := newHarness(t)
	conn2 := dialWithTokenRaw(t, h2.addr)
	project := newProject(t, conn2, "P3 多窗口工作流")
	toolID2 := registerExternal(t, h2, "subfinder", "subfinder",
		fakeTool(t, "p3-multi-subfinder", "sleep 0.6\necho done\n"))
	w1 := openTestScope(t, conn2, project, "p3-wf-w1")
	w2 := openTestScope(t, conn2, project, "p3-wf-w2")
	ctxW1 := scopedContext(w1, "p3-wf-w1")
	ctxW2 := scopedContext(w2, "p3-wf-w2")
	wf := p3CreateEnabledWorkflow(t, ctxW1, conn2, project, "多窗口流程",
		p3WorkflowDefinition(toolID2))
	run, err := pb.NewWorkflowServiceClient(conn2).RunWorkflow(ctxW1, &pb.RunWorkflowRequest{
		WorkflowId: wf, Target: "example.com",
	})
	if err != nil || run.GetStatus().GetCode() != "" {
		t.Fatalf("启动多窗口工作流失败: %v %+v", err, run)
	}
	p3WaitTaskCount(t, h2, project, 1)
	if _, err := pb.NewProjectServiceClient(conn2).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: w1, WindowId: "p3-wf-w1"},
	); err != nil {
		t.Fatal(err)
	}
	multiFinal := p3WaitWorkflowTerminal(t, h2, run.GetRun().GetId())
	if multiFinal.Status != storage.WorkflowRunSucceeded {
		t.Fatalf("另一个窗口仍打开时工作流应继续完成: %+v", multiFinal)
	}
	_ = ctxW2
	rows, _, _ := h2.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: project, Limit: 100,
	})
	if len(rows) != 2 {
		t.Fatalf("多窗口场景两个节点都应派发，实际任务 %d", len(rows))
	}
}

func TestP3AutoRetrySkipsWithoutScopeAndClaimsConcurrentlyOnce(t *testing.T) {
	h := newHarnessAutoRetry(t, 1)
	conn := dialWithTokenRaw(t, h.addr)
	project := newProject(t, conn, "P3 自动重试项目")
	scope := openTestScope(t, conn, project, "p3-retry-a")
	ctx := scopedContext(scope, "p3-retry-a")
	registerExternal(t, h, "subfinder", "subfinder",
		fakeTool(t, "p3-retry-fail", "echo boom >&2\nexit 7\n"))
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		Type: "recon", Tool: "subfinder",
		Target: "example.com", Source: "ui", IdemKey: "p3-retry-origin",
	})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建重试源任务失败: %v %+v", err, created)
	}
	taskID := created.GetTask().GetId()
	if _, err := pb.NewTaskServiceClient(conn).StartTask(ctx, &pb.StartTaskRequest{Id: taskID}); err != nil {
		t.Fatal(err)
	}
	waitTaskStatusWithin(t, h, taskID, "failed", 8*time.Second)
	jobs, serr := h.store.ListTaskRetryJobs(context.Background(), taskID)
	if serr != nil || len(jobs) != 1 || jobs[0].Status != storage.RetryJobScheduled {
		t.Fatalf("应生成待执行自动重试任务: %v %+v", serr, jobs)
	}
	if _, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scope, WindowId: "p3-retry-a"},
	); err != nil {
		t.Fatal(err)
	}
	if err := runDueTaskRetries(context.Background(), h.deps,
		time.Now().Add(time.Hour), time.Minute); err != nil {
		t.Fatalf("无活动作用域时 worker 应跳过而不是报错拒绝整批: %v", err)
	}
	jobs, _ = h.store.ListTaskRetryJobs(context.Background(), taskID)
	attempts, _ := h.store.ListTaskAttempts(context.Background(), tasksAttemptGroup(t, h, taskID))
	if len(jobs) != 1 || jobs[0].Status != storage.RetryJobSkipped ||
		!strings.Contains(jobs[0].LastError, "没有打开的有效作用域") || len(attempts) != 1 {
		t.Fatalf("无作用域应跳过且留真实原因: jobs=%+v attempts=%d", jobs, len(attempts))
	}
	reopen := openTestScope(t, conn, project, "p3-retry-reopen")
	_ = scopedContext(reopen, "p3-retry-reopen")
	if err := runDueTaskRetries(context.Background(), h.deps,
		time.Now().Add(2*time.Hour), time.Minute); err != nil {
		t.Fatal(err)
	}
	attempts, _ = h.store.ListTaskAttempts(context.Background(), tasksAttemptGroup(t, h, taskID))
	if len(attempts) != 1 {
		t.Fatalf("重新打开项目后不得自动补跑跳过次数: %d", len(attempts))
	}

	// Concurrent workers claim the same due job only once.
	h2 := newHarnessAutoRetry(t, 1)
	conn2 := dialWithTokenRaw(t, h2.addr)
	project2 := newProject(t, conn2, "P3 并发重试项目")
	scope2 := openTestScope(t, conn2, project2, "p3-retry-c")
	ctx2 := scopedContext(scope2, "p3-retry-c")
	registerExternal(t, h2, "subfinder", "subfinder",
		fakeTool(t, "p3-concurrent-fail", "echo boom >&2\nexit 7\n"))
	made, err := pb.NewTaskServiceClient(conn2).CreateTask(ctx2, &pb.CreateTaskRequest{
		Type: "recon", Tool: "subfinder",
		Target: "example.com", Source: "ui", IdemKey: "p3-concurrent-origin",
	})
	if err != nil || made.GetStatus().GetCode() != "" {
		t.Fatalf("创建并发重试源任务失败: %v %+v", err, made)
	}
	if _, err := pb.NewTaskServiceClient(conn2).StartTask(
		ctx2, &pb.StartTaskRequest{Id: made.GetTask().GetId()},
	); err != nil {
		t.Fatal(err)
	}
	waitTaskStatusWithin(t, h2, made.GetTask().GetId(), "failed", 8*time.Second)
	var wg sync.WaitGroup
	errs := make(chan error, 8)
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			errs <- runDueTaskRetries(context.Background(), h2.deps,
				time.Now().Add(time.Hour), time.Minute)
		}()
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatalf("并发自动重试 worker 不应吞掉/报错整批领取: %v", err)
		}
	}
	group := tasksAttemptGroup(t, h2, made.GetTask().GetId())
	attempts2, aerr := h2.store.ListTaskAttempts(context.Background(), group)
	if aerr != nil || len(attempts2) != 2 {
		t.Fatalf("并发领取同一自动重试任务只应派生 1 条新尝试: %v %+v", aerr, attempts2)
	}
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		allTerminal := true
		for _, attempt := range attempts2 {
			row, err := h2.store.GetTask(context.Background(), attempt.ID)
			if err != nil || (row.Status != "failed" && row.Status != "succeeded" &&
				row.Status != "cancelled" && row.Status != "interrupted") {
				allTerminal = false
				break
			}
		}
		if allTerminal {
			break
		}
		time.Sleep(30 * time.Millisecond)
	}
}

func tasksAttemptGroup(t *testing.T, h *harness, taskID string) string {
	t.Helper()
	row, err := h.store.GetTask(context.Background(), taskID)
	if err != nil {
		t.Fatal(err)
	}
	return row.AttemptGroupID
}

func TestP3MCPBindingIsScopedAndRevocable(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P3 MCP 项目 A")
	projectB := newProject(t, conn, "P3 MCP 项目 B")
	scopeA := openTestScope(t, conn, projectA, "p3-mcp-a")
	scopeB := openTestScope(t, conn, projectB, "p3-mcp-b")

	mcpSvc := mcp.New(mcp.Config{
		DataRoot: h.deps.Cfg.DataRoot, Port: freePort(t),
		Version: "test", Invoker: NewMCPInvoker(h.deps),
	})
	t.Cleanup(func() { _ = mcpSvc.Stop(context.Background()) })
	h.deps.McpBindings.SetServiceCheck(func() (bool, bool) {
		st := mcpSvc.Status()
		return st.State == mcp.StateRunning, st.HighRiskAllowed
	})
	if err := mcpSvc.Start(context.Background()); err != nil {
		t.Fatalf("启动 MCP 测试服务失败: %v", err)
	}
	invoker := NewMCPInvoker(h.deps)
	if _, serr := invoker.Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Target: "127.0.0.1", Ports: []int{1},
	}); serr == nil || serr.Code != appstatus.CodeProjectScopeRequired {
		t.Fatalf("未绑定项目时 MCP 调用必须拒绝: %+v", serr)
	}

	scopeObjectA, serr := h.deps.Scopes.ActiveScope(scopeA, "p3-mcp-a")
	if serr != nil {
		t.Fatal(serr)
	}
	projectCtxA := projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectA,
		ScopeID: scopeA, WindowID: "p3-mcp-a", Generation: scopeObjectA.Generation,
	})
	service := mcpServiceServer{deps: Deps{
		Mcp: mcpSvc, McpBindings: h.deps.McpBindings, Store: h.store,
	}}
	bound, err := service.BindMcpToCurrentProject(
		projectCtxA, &pb.BindMcpToCurrentProjectRequest{},
	)
	if err != nil || bound.GetStatus().GetCode() != "" ||
		bound.GetBinding().GetProjectId() != projectA {
		t.Fatalf("显式绑定当前打开项目失败: %v %+v", err, bound)
	}
	resultA, serr := invoker.Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Target: "127.0.0.1", Ports: []int{1}, IdemKey: "mcp-a",
	})
	if serr != nil || resultA.TaskID == "" || resultA.Err != "" {
		t.Fatalf("绑定后 MCP 调用应在 A 执行: %+v serr=%+v", resultA, serr)
	}
	tasksA, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectA, Limit: 100,
	})
	tasksB, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectB, Limit: 100,
	})
	if len(tasksA) != 1 || tasksA[0].ID != resultA.TaskID || len(tasksB) != 0 {
		t.Fatalf("MCP 任务只能属于绑定项目 A: A=%+v B=%+v", tasksA, tasksB)
	}

	scopeObjectB, serr := h.deps.Scopes.ActiveScope(scopeB, "p3-mcp-b")
	if serr != nil {
		t.Fatal(serr)
	}
	projectCtxB := projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectB,
		ScopeID: scopeB, WindowID: "p3-mcp-b", Generation: scopeObjectB.Generation,
	})
	conflict, err := service.BindMcpToCurrentProject(
		projectCtxB, &pb.BindMcpToCurrentProjectRequest{},
	)
	if err != nil || conflict.GetStatus().GetCode() == "" {
		t.Fatalf("同一 MCP 服务不能同时绑定到另一个打开项目: %v %+v", err, conflict)
	}
	if _, err := pb.NewProjectServiceClient(conn).CloseProjectScope(
		context.Background(),
		&pb.CloseProjectScopeRequest{ScopeId: scopeA, WindowId: "p3-mcp-a"},
	); err != nil {
		t.Fatal(err)
	}
	before, _ := h.auditLg.Head()
	if _, serr := invoker.Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Target: "127.0.0.1", Ports: []int{1}, IdemKey: "mcp-after-close",
	}); serr == nil {
		t.Fatal("绑定作用域关闭后 MCP 调用必须拒绝")
	}
	if after, _ := h.auditLg.Head(); after != before {
		t.Fatalf("失效绑定的 MCP 调用不得产生审计/任务: before=%d after=%d", before, after)
	}

	rebound, err := service.BindMcpToCurrentProject(
		projectCtxB, &pb.BindMcpToCurrentProjectRequest{},
	)
	if err != nil || rebound.GetStatus().GetCode() != "" {
		t.Fatalf("旧绑定失效后应可在 B 显式重新绑定: %v %+v", err, rebound)
	}
	resultB, serr := invoker.Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Target: "127.0.0.1", Ports: []int{1}, IdemKey: "mcp-b",
	})
	if serr != nil || resultB.TaskID == "" {
		t.Fatalf("B 显式绑定后的调用应执行: %+v serr=%+v", resultB, serr)
	}
	tasksA, _, _ = h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectA, Limit: 100,
	})
	tasksB, _, _ = h.store.ListTasks(context.Background(), storage.TaskFilter{
		ProjectID: projectB, Limit: 100,
	})
	if len(tasksA) != 1 || len(tasksB) != 1 || tasksB[0].ID != resultB.TaskID {
		t.Fatalf("重新绑定只作用于 B，不得改写 A: A=%d B=%+v", len(tasksA), tasksB)
	}
	unbound, err := service.UnbindMcpFromCurrentProject(
		projectCtxB, &pb.UnbindMcpFromCurrentProjectRequest{},
	)
	if err != nil || unbound.GetStatus().GetCode() != "" {
		t.Fatalf("解绑当前项目失败: %v %+v", err, unbound)
	}
	if _, serr := invoker.Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Target: "127.0.0.1", Ports: []int{1}, IdemKey: "mcp-unbound",
	}); serr == nil {
		t.Fatal("解绑后 MCP 调用必须拒绝")
	}
}
