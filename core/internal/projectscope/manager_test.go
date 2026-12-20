package projectscope_test

import (
	"context"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

func TestScopeLifecycleIsWindowBoundAndRevocable(t *testing.T) {
	now := time.Date(2026, 12, 18, 0, 0, 0, 0, time.UTC)
	manager := projectscope.NewManagerWithClock(time.Minute, func() time.Time { return now })

	scope, serr := manager.Open("project-a", "window-1")
	if serr != nil || scope.ID == "" || scope.ProjectID != "project-a" {
		t.Fatalf("打开作用域失败: scope=%+v err=%v", scope, serr)
	}
	if _, _, _, serr := manager.Bind(
		context.Background(), scope.ID, "window-2",
	); serr == nil || serr.Code != status.CodeProjectScopeClosed {
		t.Fatalf("错误窗口必须被拒绝，实际 %v", serr)
	}

	now = now.Add(45 * time.Second)
	renewed, serr := manager.Renew(scope.ID, "window-1")
	if serr != nil || !renewed.ExpiresAt.Equal(now.Add(time.Minute)) {
		t.Fatalf("续租失败: %+v %v", renewed, serr)
	}
	now = now.Add(30 * time.Second)
	if _, _, _, serr := manager.Bind(
		context.Background(), scope.ID, "window-1",
	); serr != nil {
		t.Fatalf("续租后的作用域应有效: %v", serr)
	}

	now = now.Add(time.Minute)
	if _, _, _, serr := manager.Bind(
		context.Background(), scope.ID, "window-1",
	); serr == nil || serr.Code != status.CodeProjectScopeClosed {
		t.Fatalf("过期作用域必须拒绝，实际 %v", serr)
	}
}

func TestMultiWindowIndependentAndProjectInvalidation(t *testing.T) {
	manager := projectscope.NewManager(time.Minute)
	a1, err := manager.Open("project-a", "window-1")
	if err != nil {
		t.Fatal(err)
	}
	a2, err := manager.Open("project-a", "window-2")
	if err != nil {
		t.Fatal(err)
	}
	b, err := manager.Open("project-b", "window-3")
	if err != nil {
		t.Fatal(err)
	}

	if got := manager.InvalidateWindow("window-1"); got != 1 {
		t.Fatalf("窗口失效数应为 1，实际 %d", got)
	}
	if _, _, _, serr := manager.Bind(context.Background(), a1.ID, "window-1"); serr == nil {
		t.Fatal("已关闭窗口作用域必须失效")
	}
	if _, _, _, serr := manager.Bind(context.Background(), a2.ID, "window-2"); serr != nil {
		t.Fatalf("其他窗口的 A 作用域必须保持有效: %v", serr)
	}

	if got := manager.InvalidateProject("project-a"); got != 1 {
		t.Fatalf("项目 A 应失效一个剩余作用域，实际 %d", got)
	}
	if _, _, _, serr := manager.Bind(context.Background(), b.ID, "window-3"); serr != nil {
		t.Fatalf("项目 B 作用域必须保持有效: %v", serr)
	}
}

func TestReopenSameWindowClosesPreviousScopeAndCancelsRequests(t *testing.T) {
	manager := projectscope.NewManager(time.Minute)
	first, err := manager.Open("project-a", "window-1")
	if err != nil {
		t.Fatal(err)
	}
	requestCtx, cancel, _, serr := manager.Bind(context.Background(), first.ID, "window-1")
	if serr != nil {
		t.Fatal(serr)
	}
	defer cancel()

	second, serr := manager.Open("project-b", "window-1")
	if serr != nil {
		t.Fatal(serr)
	}
	select {
	case <-requestCtx.Done():
	case <-time.After(time.Second):
		t.Fatal("关闭旧作用域后，绑定到它的请求上下文必须取消")
	}
	if _, _, _, serr := manager.Bind(context.Background(), first.ID, "window-1"); serr == nil {
		t.Fatal("同一窗口重开项目后旧作用域必须失效")
	}
	if _, _, _, serr := manager.Bind(context.Background(), second.ID, "window-1"); serr != nil {
		t.Fatalf("新作用域应有效: %v", serr)
	}
}

func TestHasActiveProject(t *testing.T) {
	now := time.Date(2026, 12, 18, 0, 0, 0, 0, time.UTC)
	manager := projectscope.NewManagerWithClock(time.Minute, func() time.Time { return now })
	if manager.HasActiveProject("project-a") {
		t.Fatal("尚未打开项目时不得有活动作用域")
	}
	_, serr := manager.Open("project-a", "window-1")
	if serr != nil {
		t.Fatal(serr)
	}
	if !manager.HasActiveProject("project-a") || manager.HasActiveProject("project-b") {
		t.Fatal("活动项目判断错误")
	}
	now = now.Add(time.Minute)
	if manager.HasActiveProject("project-a") {
		t.Fatal("过期作用域不得让后台继续派发")
	}
}
