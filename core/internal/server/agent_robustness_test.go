package server

// 智能体二批（2026-10-02，运行健壮性）的服务端验收：假对端扮演 Python 循环，
// 核心侧的配置装填、两级上限抬升、整跑超时、重试留痕全是真的。
// "AI 真的自己重试/超时的表现"只有真模型能证明 —— 那属真机验收批（清单 DoD）。

import (
	"context"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/agent"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

// TestAgentRunUsesAgentOwnLimits —— T1 暗病的守卫：核心下发给循环的 limits 必须
// 是智能体**自己的配置**（迭代 7 / 工具 9 / 单步 33），不是 aichat 全局默认
// （10/20）。假对端把收到的 limits 回显进正文，这里逐项对账 —— 智能体配置
// "只进台账不进循环"的暗病由这条钉死。
func TestAgentRunUsesAgentOwnLimits(t *testing.T) {
	h := newHarnessOpt(t, "agent-tool-limit")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	ag := storage.NewAgent("限额侦察", "目标：验证配置随载荷下发")
	ag.MaxIterations = 7
	ag.ToolCallLimit = 9
	ag.StepTimeoutSeconds = 33
	ag.RunTimeoutSeconds = 600
	if err := h.store.CreateAgent(ctx, ag); err != nil {
		t.Fatalf("建智能体失败: %v", err)
	}
	projectID := newProject(t, conn, "限额对账")

	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "扫一下 example.com", ProjectId: projectID,
	})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	var done *pb.AgentRunDone
	for _, ev := range events {
		if ev.GetDone() != nil {
			done = ev.GetDone()
		}
	}
	// 假对端把收到的 limits 回显进**正文**（agent.chunk 不发，见其注释）——
	// 这里从 done.text 对账。
	echo := done.GetText()
	for _, want := range []string{"tools=9", "used=0", "iter=7", "iterused=0"} {
		if !strings.Contains(echo, want) {
			t.Fatalf("智能体自己的配置必须随载荷到达循环（回显=%q，缺 %s）", echo, want)
		}
	}
	if done == nil || done.GetStatus() != agent.RunWaitingConfirmation ||
		done.GetFinishReason() != "tool_call_limit" {
		t.Fatalf("工具触顶应落 waiting_confirmation/tool_call_limit: %+v", done)
	}
	if done.GetMaxToolCalls() != 9 {
		t.Fatalf("done 应带生效工具上限 9: %+v", done)
	}
	run, gerr := h.store.GetRun(ctx, events[0].GetRunId())
	if gerr != nil {
		t.Fatalf("读运行失败: %v", gerr)
	}
	if run.Status != agent.RunWaitingConfirmation || run.FinishReason != "tool_call_limit" {
		t.Fatalf("触顶不许静默 failed（红线①）: %+v", run)
	}
	if run.MaxIterations != 7 || run.MaxToolCalls != 9 {
		t.Fatalf("运行行应带生效上限（迭代 7 / 工具 9）: %+v", run)
	}

	// 续跑：两级上限同事务抬升（迭代 7+7=14，工具 9+9=18），已用量随载荷到达。
	resumed, rerr := resumeAgentCollect(t, conn, run.ID)
	if rerr != nil {
		t.Fatalf("ResumeAgentRun RPC 失败: %v", rerr)
	}
	done2 := (*pb.AgentRunDone)(nil)
	for _, ev := range resumed {
		if ev.GetDone() != nil {
			done2 = ev.GetDone()
		}
	}
	echo2 := done2.GetText()
	for _, want := range []string{"tools=18", "iter=14", "iterused=1", "replay=ok"} {
		if !strings.Contains(echo2, want) {
			t.Fatalf("续跑应带抬升后的总量与已用量、轨迹回放（回显=%q，缺 %s）",
				echo2, want)
		}
	}
	if done2 == nil || done2.GetStatus() != agent.RunSucceeded {
		t.Fatalf("续跑段应收尾 succeeded: %+v", done2)
	}
	after, gerr := h.store.GetRun(ctx, run.ID)
	if gerr != nil {
		t.Fatalf("读运行失败: %v", gerr)
	}
	if after.MaxIterations != 14 || after.MaxToolCalls != 18 {
		t.Fatalf("抬升必须落在运行行上（迭代 14 / 工具 18）: %+v", after)
	}
}

// TestAgentStepRetryLeavesTrace —— P0-1：重试不许静默（红线②）。假对端先发两条
// agent.retry 心跳再以 step_failed 收尾：核心要 ① 把 retry 转成界面事件
// ② 每次重试落一条审计（agent_step_retried，actor=ai-agent）③ 把 step_failed
// 落成 waiting_confirmation（不许 failed）④ 原因进 run.Error（轨迹页可见）。
func TestAgentStepRetryLeavesTrace(t *testing.T) {
	h := newHarnessOpt(t, "agent-step-failed")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	ag := seedAgentForTest(t, h, "会重试的", nil)
	projectID := newProject(t, conn, "重试留痕")

	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "扫一下 example.com", ProjectId: projectID,
	})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	retries := 0
	done := (*pb.AgentRunDone)(nil)
	for _, ev := range events {
		if r := ev.GetRetry(); r != nil {
			retries++
			if r.GetStep() != 1 || r.GetAttempt() != int64(retries) || r.GetMaxAttempts() != 3 {
				t.Fatalf("重试事件形状不对: %+v", r)
			}
			if !strings.Contains(r.GetReason(), "假对端注入") {
				t.Fatalf("重试原因必须原样透传: %q", r.GetReason())
			}
		}
		if ev.GetDone() != nil {
			done = ev.GetDone()
		}
	}
	if retries != 2 {
		t.Fatalf("界面应看到 2 次重试事件，实际 %d", retries)
	}
	if done == nil || done.GetStatus() != agent.RunWaitingConfirmation ||
		done.GetFinishReason() != "step_failed" {
		t.Fatalf("重试耗尽应落 waiting_confirmation/step_failed（红线①）: %+v", done)
	}

	run, gerr := h.store.GetRun(ctx, events[0].GetRunId())
	if gerr != nil {
		t.Fatalf("读运行失败: %v", gerr)
	}
	if run.Status != agent.RunWaitingConfirmation || run.FinishReason != "step_failed" {
		t.Fatalf("运行行应 waiting_confirmation/step_failed: %+v", run)
	}
	if !strings.Contains(run.Error, "连续 4 次失败") || !strings.Contains(run.Error, "第 1 步") {
		t.Fatalf("耗尽原因应进 run.Error（轨迹页可见）: %q", run.Error)
	}

	// 审计：每次重试一条，记在 AI 名下（红线②：无审计=违例）。
	recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{
		EventType: "agent_step_retried", Actor: "ai-agent", Limit: 50,
	})
	if qerr != nil || total != 2 {
		t.Fatalf("agent_step_retried 应恰好 2 条（actor=ai-agent），实际 %d err=%v", total, qerr)
	}
	if len(recs) == 2 && (!strings.Contains(recs[0].Detail, "attempt") ||
		!strings.Contains(recs[1].Detail, "attempt")) {
		t.Fatalf("审计详情应带重试序号与原因: %q / %q", recs[0].Detail, recs[1].Detail)
	}
}

// TestAgentRunRunTimeoutFailsHonestly —— P0-3 整跑超时：循环长睡不回，核心的
// runCtx deadline 到点必须把运行收成 failed/timeout（不许永远挂在 running）。
func TestAgentRunRunTimeoutFailsHonestly(t *testing.T) {
	h := newHarnessOpt(t, "agent-hang")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	ag := storage.NewAgent("会挂死的", "目标：验证整跑超时")
	ag.RunTimeoutSeconds = 1 // 故意给 1 秒：假对端长睡 60s
	if err := h.store.CreateAgent(ctx, ag); err != nil {
		t.Fatalf("建智能体失败: %v", err)
	}
	projectID := newProject(t, conn, "整跑超时")

	started := time.Now()
	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "扫一下 example.com", ProjectId: projectID,
	})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	if time.Since(started) > 10*time.Second {
		t.Fatalf("超时应及时收场（1 秒档），实际等了 %v", time.Since(started))
	}
	sawTimeoutError := false
	for _, ev := range events {
		if e := ev.GetError(); e != nil && strings.Contains(e.GetMessage(), "整跑超过 1 秒") {
			sawTimeoutError = true
		}
	}
	if !sawTimeoutError {
		t.Fatalf("超时错误必须带\"想做什么\"与调大的指引: %+v", events)
	}
	run, gerr := h.store.GetRun(ctx, events[0].GetRunId())
	if gerr != nil {
		t.Fatalf("读运行失败: %v", gerr)
	}
	if run.Status != agent.RunFailed || run.FinishReason != "timeout" {
		t.Fatalf("整跑超时应落 failed/timeout（假诚实=waiting 是红线外另一错）: %+v", run)
	}
}

// TestAIToolBudgetSessionLimitOverride —— 硬闸的按会话覆盖：智能体运行把
// run_id 登记进共享计数器后，硬闸按运行上限放行（不再是全局默认 20）；
// 「继续跑」重登抬升后计数延续不清零。
func TestAIToolBudgetSessionLimitOverride(t *testing.T) {
	b := NewAIToolBudget()
	if ok, used := b.take("run-1", 2); !ok || used != 1 {
		t.Fatalf("第 1 次应放行: ok=%v used=%d", ok, used)
	}
	if ok, _ := b.take("run-1", 2); !ok {
		t.Fatalf("第 2 次应放行")
	}
	if ok, _ := b.take("run-1", 2); ok {
		t.Fatalf("默认上限 2 的第 3 次应被硬闸拒绝")
	}
	b.SetSessionLimit("run-1", 4) // 「继续跑」抬升：计数延续，不是重新计账
	if ok, used := b.take("run-1", 2); !ok || used != 3 {
		t.Fatalf("登记覆盖后第 3 次应放行且计数延续: ok=%v used=%d", ok, used)
	}
	if ok, _ := b.take("run-1", 2); !ok {
		t.Fatalf("第 4 次应放行（覆盖上限 4）")
	}
	if ok, _ := b.take("run-1", 2); ok {
		t.Fatalf("第 5 次应拒（覆盖上限 4）")
	}
	// 没登记的会话走全局默认，互不干扰。
	if ok, _ := b.take("chat-session", 2); !ok {
		t.Fatalf("未登记会话应按调用方给的上限放行")
	}
}

// TestAgentLimitConfigContract —— 红线③ + P1-1：API 层 0="用默认"（解析成具体值
// 落库）；存储层看到 0 一定是绕过界面的直写，当场拒（0 = 关刹车，不许可）。
func TestAgentLimitConfigContract(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// API 层：三格全 0 → 解析成设计默认落库（不是 0）。
	created := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Name: "默认档", SystemPrompt: "目标",
		ToolCallLimit: 0, StepTimeoutSeconds: 0, RunTimeoutSeconds: 0,
	})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("全 0 应解析成默认: [%s] %s", code, created.GetStatus().GetMessage())
	}
	got := created.GetAgent()
	if got.GetToolCallLimit() != storage.DefaultAgentToolCallLimit ||
		got.GetStepTimeoutSeconds() != storage.DefaultAgentStepTimeoutSeconds ||
		got.GetRunTimeoutSeconds() != storage.DefaultAgentRunTimeoutSeconds {
		t.Fatalf("0 应解析成默认（20/120/600）: %+v", got)
	}

	// API 层：越界值如实拒（工具 101 > 100；超时 0 不可能从 API 进来 ——
	// 0 已被解析成默认，这里验负数与超上限两条路）。
	for _, tc := range []struct {
		name  string
		tool  int64
		step  int64
		runTo int64
	}{
		{"工具超上限", 101, 120, 600},
		{"工具零", 0, 120, 600}, // 直接给 0 会解析成默认 —— 用存储层验（下方）
		{"单步超上限", 20, 86401, 600},
		{"整跑超上限", 20, 120, 604801},
	} {
		if tc.name == "工具零" {
			continue // 0 在 API 层是"用默认"，存储层的 0 由下面的直写用例守
		}
		resp := agentUpsert(t, conn, &pb.UpsertAgentRequest{
			Name: "越界-" + tc.name, SystemPrompt: "目标",
			ToolCallLimit: tc.tool, StepTimeoutSeconds: tc.step, RunTimeoutSeconds: tc.runTo,
		})
		if code := resp.GetStatus().GetCode(); code == "" {
			t.Fatalf("越界值应被拒（%s）", tc.name)
		}
	}

	// 存储层红线③：绕过 API 直写 0/负数/超上限 → 当场拒。
	zero := storage.NewAgent("直写零", "目标")
	zero.StepTimeoutSeconds = 0
	if err := h.store.CreateAgent(ctx, zero); err == nil {
		t.Fatalf("存储层必须拒单步超时 0（0 = 关掉刹车，红线③）")
	}
	neg := storage.NewAgent("直写负", "目标")
	neg.RunTimeoutSeconds = -1
	if err := h.store.CreateAgent(ctx, neg); err == nil {
		t.Fatalf("存储层必须拒整跑超时负数")
	}
	big := storage.NewAgent("直写爆", "目标")
	big.ToolCallLimit = 101
	if err := h.store.CreateAgent(ctx, big); err == nil {
		t.Fatalf("存储层必须拒工具上限 101（清单口径 1..100）")
	}
	one := storage.NewAgent("下限一", "目标")
	one.ToolCallLimit = 1
	if err := h.store.CreateAgent(ctx, one); err != nil {
		t.Fatalf("工具上限 1 应合法（下限就是 1）: %v", err)
	}
}

// TestAgentUpsertZeroResolvesDefaults —— API 层 0 = "用默认"：服务端解析成具体值
// 落库（三格 20/120/600）；越界值人话拒绝。与存储层拒 0（红线③）分工明确：
// 0 在 API 是"没填"，在存储层是"关刹车"。
func TestAgentUpsertZeroResolvesDefaults(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	created := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Name: "全默认", SystemPrompt: "目标：验证 0 解析默认",
	})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("全 0 应解析成默认落库: %s", created.GetStatus().GetMessage())
	}
	got := created.GetAgent()
	if got.GetToolCallLimit() != storage.DefaultAgentToolCallLimit ||
		got.GetStepTimeoutSeconds() != storage.DefaultAgentStepTimeoutSeconds ||
		got.GetRunTimeoutSeconds() != storage.DefaultAgentRunTimeoutSeconds {
		t.Fatalf("0 应解析成默认（20/120/600）: %+v", got)
	}

	bad := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Name: "工具超上限", SystemPrompt: "目标", ToolCallLimit: 101,
	})
	if bad.GetStatus().GetCode() == "" {
		t.Fatalf("工具上限 101 应被人话拒绝")
	}
	if bad.GetStatus().GetMessage() == "" {
		t.Fatalf("拒绝必须带人话原因")
	}
}
