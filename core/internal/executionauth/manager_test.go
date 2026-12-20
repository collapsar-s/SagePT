package executionauth_test

import (
	"context"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/projectscope"
)

func resolvedContext(scope projectscope.Scope) context.Context {
	return projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ScopeID: scope.ID,
		WindowID: scope.WindowID, ProjectID: scope.ProjectID,
		Generation: scope.Generation,
	})
}

func TestChatAuthorizationIsBoundToInitiatingScopeAndGeneration(t *testing.T) {
	scopes := projectscope.NewManager(time.Hour)
	manager := executionauth.NewManager(scopes, nil, time.Minute)
	scope, serr := scopes.Open("project-a", "window-a")
	if serr != nil {
		t.Fatal(serr)
	}
	auth, serr := manager.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindChat, ProjectID: "project-a",
		ScopeID: scope.ID, WindowID: scope.WindowID,
		Generation: scope.Generation, SessionID: "session-a",
		Capabilities: []string{"agent.list"}, Tools: []string{"port_scan"},
	})
	if serr != nil {
		t.Fatal(serr)
	}
	if !auth.AllowsCapability("agent.list") || !auth.AllowsTool("port_scan") ||
		auth.AllowsCapability("knowledge.search") {
		t.Fatalf("能力/工具允许集合不准确: %+v", auth)
	}
	if _, serr := manager.Validate(
		context.Background(), auth.Token, executionauth.KindChat, "",
	); serr != nil {
		t.Fatalf("活动作用域内授权应有效: %s", serr.Message)
	}
	reopened, serr := scopes.Open("project-a", "window-a")
	if serr != nil {
		t.Fatal(serr)
	}
	if reopened.Generation == scope.Generation {
		t.Fatal("同一窗口重新打开项目必须递增代次")
	}
	if _, serr := manager.Validate(
		context.Background(), auth.Token, executionauth.KindChat, "",
	); serr == nil {
		t.Fatal("发起作用域被同窗口新代次替换后授权必须失效")
	}
}

func TestRunAuthorizationUsesAnyActiveScopeOfProject(t *testing.T) {
	scopes := projectscope.NewManager(time.Hour)
	manager := executionauth.NewManager(scopes, nil, time.Minute)
	first, _ := scopes.Open("project-a", "window-1")
	second, _ := scopes.Open("project-a", "window-2")
	auth, serr := manager.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindAgentRun, ProjectID: "project-a",
		RunID: "run-a", Tools: []string{"port_scan"},
	})
	if serr != nil {
		t.Fatal(serr)
	}
	scopes.Close(first.ID, first.WindowID)
	if _, serr := manager.Validate(
		context.Background(), auth.Token, executionauth.KindAgentRun, "run-a",
	); serr != nil {
		t.Fatalf("同一项目仍有其他窗口作用域时运行授权应有效: %s", serr.Message)
	}
	scopes.Close(second.ID, second.WindowID)
	if _, serr := manager.Validate(
		context.Background(), auth.Token, executionauth.KindAgentRun, "run-a",
	); serr == nil {
		t.Fatal("最后一个项目作用域关闭后运行授权必须失效")
	}
}

func TestAuthorizationExpiresAndRevokesOnRestartManager(t *testing.T) {
	scopes := projectscope.NewManager(time.Hour)
	now := time.Date(2026, 12, 19, 0, 0, 0, 0, time.UTC)
	manager := executionauth.NewManagerWithClock(
		scopes, nil, time.Minute, func() time.Time { return now },
	)
	scope, _ := scopes.Open("project-a", "window-a")
	auth, serr := manager.Issue(executionauth.IssueRequest{
		Kind: executionauth.KindWorkflowRun, ProjectID: "project-a",
		ScopeID: scope.ID, WindowID: scope.WindowID,
		Generation: scope.Generation, RunID: "run-a",
	})
	if serr != nil {
		t.Fatal(serr)
	}
	now = now.Add(2 * time.Minute)
	if _, serr := manager.Validate(
		context.Background(), auth.Token, executionauth.KindWorkflowRun, "run-a",
	); serr == nil {
		t.Fatal("超过短期生命周期的执行授权必须拒绝")
	}
	fresh := executionauth.NewManager(scopes, nil, time.Minute)
	if _, serr := fresh.Validate(
		context.Background(), auth.Token, executionauth.KindWorkflowRun, "run-a",
	); serr == nil {
		t.Fatal("核心重启后的新管理器不得接受旧授权")
	}
}

func TestMCPBindingIsMemoryOnlyAndRevokedByScopeClose(t *testing.T) {
	scopes := projectscope.NewManager(time.Hour)
	bindings := executionauth.NewMcpBindingManager(scopes, nil)
	scopeA, _ := scopes.Open("project-a", "window-a")
	binding, serr := bindings.Bind(resolvedContext(scopeA))
	if serr != nil {
		t.Fatal(serr)
	}
	if binding.ProjectID != "project-a" {
		t.Fatalf("绑定的项目不正确: %+v", binding)
	}
	if got, serr := bindings.Resolve(context.Background(), executionauth.MCPServiceName); serr != nil || got.ProjectID != "project-a" {
		t.Fatalf("活动作用域内绑定应可解析: %+v %+v", got, serr)
	}
	scopeB, _ := scopes.Open("project-b", "window-b")
	if _, serr := bindings.Bind(resolvedContext(scopeB)); serr == nil {
		t.Fatal("同一服务不能在原绑定仍有效时改绑到另一项目")
	}
	scopes.Close(scopeA.ID, scopeA.WindowID)
	if _, serr := bindings.Resolve(context.Background(), executionauth.MCPServiceName); serr == nil {
		t.Fatal("绑定作用域关闭后调用必须拒绝")
	}
	if _, serr := bindings.Bind(resolvedContext(scopeB)); serr != nil {
		t.Fatalf("旧绑定失效后应能重新绑定当前项目: %s", serr.Message)
	}
	restarted := executionauth.NewMcpBindingManager(scopes, nil)
	if _, serr := restarted.Resolve(context.Background(), executionauth.MCPServiceName); serr == nil {
		t.Fatal("核心重启后的新绑定管理器不得保留旧绑定")
	}
}
