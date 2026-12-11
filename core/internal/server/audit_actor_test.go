package server

import (
	"context"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/tools"
)

// R-12 的**真链路**那一条：任务由外部 MCP 创建后，执行器写下的
// `task_start_intent` 必须是 `mcp-client` / `mcp`，不是 `user` / `ui`。
//
// 为什么不能只验纯函数：`auditActorOf` 单测绿着，Start 里照样可以写死
// `audit.ActorUser` —— 那种"函数对了、调用点没用"的假绿本项目踩过。
// 这条从建任务一路走到执行，直接读审计库。
func TestStartAuditActorFollowsTaskSource(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "执行来源照实记")

	spec, ok := tools.GetByAIAlias("port_scan")
	if !ok {
		t.Fatal("注册表里应有 port_scan")
	}

	ctx := context.Background()
	row, serr := createTaskCore(ctx, h.deps, createTaskArgs{
		ProjectID: pid,
		Type:      taskTypeForTool(spec.Name),
		Tool:      spec.Name,
		Target:    "127.0.0.1",
		Ports:     []int{1}, // 本机 1 号端口必然不通，扫得很快
		Source:    audit.SourceMCP,
		Actor:     audit.ActorMCPClient,
	})
	if serr != nil {
		t.Fatalf("建任务失败：%s", serr.Message)
	}

	if _, serr := h.deps.Executor.Start(ctx, row.ID); serr != nil {
		t.Fatalf("开始执行失败：%s", serr.Message)
	}
	// 等它跑完再收尾：否则 goroutine 会活到测试清理之后，报"数据库已关闭"。
	waitTaskTerminal(ctx, h.deps, row.ID, 20*time.Second)

	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{
		EventType: "task_start_intent",
	})
	if qerr != nil {
		t.Fatalf("查审计失败：%s", qerr.Message)
	}
	if len(recs) == 0 {
		t.Fatal("「开始执行」必须留下审计记录")
	}

	got := recs[0]
	if got.Actor != audit.ActorMCPClient {
		t.Fatalf("外部 MCP 建的任务，执行那条的操作者应是 %q，实际 %q"+
			"（写死 user 会让审计在这条链上断掉）",
			audit.ActorMCPClient, got.Actor)
	}
	if got.Source != audit.SourceMCP {
		t.Fatalf("执行那条的来源应是 %q，实际 %q", audit.SourceMCP, got.Source)
	}
}
