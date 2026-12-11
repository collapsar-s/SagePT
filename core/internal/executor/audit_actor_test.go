package executor

import (
	"testing"

	"github.com/sagept/sagept/core/internal/audit"
)

// R-12：执行阶段的审计必须跟着**任务来源**走，不许写死 user / ui。
//
// 这条为什么重要：外部 MCP 客户端建的任务，建任务记录是 `mcp-client`，
// 而原先「开始执行」这一步写死 `user` / `ui` —— 同一条任务在审计里
// 前后两个身份，事后追"这活是谁触发的"正好断在最关键的一步。
// （2026-10-18 所有者截图实测：任务由 MCP 建、执行那条显示「人工操作」。）
func TestAuditActorOfFollowsTaskSource(t *testing.T) {
	cases := []struct {
		source string
		actor  string
		from   string
	}{
		{audit.SourceUI, audit.ActorUser, audit.SourceUI},
		{audit.SourceAI, audit.ActorAIAgent, audit.SourceAI},
		{audit.SourceMCP, audit.ActorMCPClient, audit.SourceMCP},
		{audit.SourceWorkflow, audit.ActorUser, audit.SourceWorkflow},
		{audit.SourceScheduler, audit.ActorSystem, audit.SourceScheduler},
		// 老数据（2026-10-17 前没有来源）按历史行为记，不崩、不编。
		{"", audit.ActorUser, audit.SourceUI},
		// 未来新增的来源：按"人"记，但来源**照抄** —— 不许改写成 ui。
		{"agent", audit.ActorUser, "agent"},
	}
	for _, c := range cases {
		actor, from := auditActorOf(c.source)
		if actor != c.actor || from != c.from {
			t.Fatalf("来源 %q 应记成 %q / %q，实际 %q / %q",
				c.source, c.actor, c.from, actor, from)
		}
	}
}

// 盯住"别退回去写死"：MCP 与 AI 两种情况必须与 user 不同。
// 单独一条是因为上面那条即使 Start 又改回常量也照样绿（它只验纯函数）。
func TestAuditActorOfNeverCollapsesToUser(t *testing.T) {
	for _, src := range []string{audit.SourceMCP, audit.SourceAI, audit.SourceScheduler} {
		if actor, _ := auditActorOf(src); actor == audit.ActorUser {
			t.Fatalf("来源 %q 不许记成 user —— 那会把「谁干的」抹平", src)
		}
	}
}
