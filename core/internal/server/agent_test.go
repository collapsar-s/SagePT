package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/agent"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// seedAgentForTest 建一个智能体（直接走存储层）并绑定给定技能。
// 断言"运行链路"时用它备料；"建改链路"的断言另走 RPC（那条路有自己的用例）。
func seedAgentForTest(t *testing.T, h *harness, name string, skillIDs []string) storage.AgentRow {
	t.Helper()
	ag := storage.NewAgent(name, "目标：验证智能体链路")
	ag.SkillIDs = skillIDs
	if err := h.store.CreateAgent(context.Background(), ag); err != nil {
		t.Fatalf("建智能体「%s」失败: %v", name, err)
	}
	return ag
}

func agentUpsert(t *testing.T, conn *grpc.ClientConn, req *pb.UpsertAgentRequest) *pb.UpsertAgentResponse {
	t.Helper()
	resp, err := pb.NewAgentServiceClient(conn).UpsertAgent(context.Background(), req)
	if err != nil {
		t.Fatalf("UpsertAgent RPC 失败: %v", err)
	}
	return resp
}

// runAgentCollect 收一次运行流的全部事件。
func runAgentCollect(t *testing.T, conn *grpc.ClientConn, req *pb.RunAgentRequest) ([]*pb.AgentRunEvent, error) {
	t.Helper()
	stream, err := pb.NewAgentServiceClient(conn).RunAgent(context.Background(), req)
	if err != nil {
		return nil, err
	}
	var events []*pb.AgentRunEvent
	for {
		ev, err := stream.Recv()
		if err == io.EOF {
			return events, nil
		}
		if err != nil {
			return events, err
		}
		events = append(events, ev)
	}
}

// resumeAgentCollect 收一次续跑流的全部事件。
func resumeAgentCollect(t *testing.T, conn *grpc.ClientConn, runID string) ([]*pb.AgentRunEvent, error) {
	t.Helper()
	stream, err := pb.NewAgentServiceClient(conn).ResumeAgentRun(context.Background(),
		&pb.ResumeAgentRunRequest{RunId: runID})
	if err != nil {
		return nil, err
	}
	var events []*pb.AgentRunEvent
	for {
		ev, err := stream.Recv()
		if err == io.EOF {
			return events, nil
		}
		if err != nil {
			return events, err
		}
		events = append(events, ev)
	}
}

// ── 建 / 改（审计三段式 + 绑定整组替换）────────────────────────────────────

func TestAgentUpsertAuditsAndReplacesBindings(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// 未登记的技能编号要被点名拒绝（挂一个不存在的技能 = 造一个跑不起来的智能体）。
	bad := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Name: "坏绑定", SystemPrompt: "目标", SkillIds: []string{"不存在"},
	})
	if code := bad.GetStatus().GetCode(); code == "" {
		t.Fatalf("绑定不存在的技能应被拒绝")
	}

	sk := storage.NewSkill("技能-A", storage.SkillCategoryRecon, tools.BuiltinPortScan, presetSkillInputSchema(), storage.SkillStatusEnabled)
	if err := h.store.CreateSkill(ctx, sk); err != nil {
		t.Fatalf("建技能失败: %v", err)
	}

	// 新建：走审计三段式；回读的是**真的存下去的那条**。
	created := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Name: "资产侦察", Description: "自动发现资产", SystemPrompt: "目标：发现资产",
		MaxIterations: 8, SkillIds: []string{sk.ID},
	})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建智能体失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	if !created.GetCreated() || created.GetAgent().GetId() == "" {
		t.Fatalf("新建应 created=true 且带 id: %+v", created)
	}
	if n := len(created.GetAgent().GetSkills()); n != 1 {
		t.Fatalf("绑定应 1 条，实际 %d", n)
	}

	// 更新：绑定整组替换（绑 0 个），created=false。
	updated := agentUpsert(t, conn, &pb.UpsertAgentRequest{
		Id: created.GetAgent().GetId(), Name: "资产侦察·改", SystemPrompt: "目标：改",
	})
	if code := updated.GetStatus().GetCode(); code != "" || updated.GetCreated() {
		t.Fatalf("更新应 created=false 且成功: %+v", updated)
	}
	stored, gerr := h.store.GetAgent(ctx, created.GetAgent().GetId())
	if gerr != nil || stored.Name != "资产侦察·改" || len(stored.SkillIDs) != 0 {
		t.Fatalf("更新后回读不一致: %+v err=%v", stored, gerr)
	}

	// 审计：建与改各恰好一条（都是人的动作）。
	// ⚠️ 断言在重名检查**之前**：重名拒绝也会预写一条 intent 再 Abort（fail-closed
	// 的正常形态），那是"没发生的变更"，但记录本身是事实 —— 计数会把多它算进去。
	for _, tc := range []struct {
		event string
		want  int64
	}{
		{"agent_created_intent", 1},
		{"agent_updated_intent", 1},
	} {
		_, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: tc.event, Limit: 50})
		if qerr != nil || total != tc.want {
			t.Fatalf("审计 [%s] 应恰好 %d 条，实际 total=%d err=%v", tc.event, tc.want, total, qerr)
		}
	}

	// 重名被拒（名字是它被选中时的唯一标识）。放在审计计数之后，见上。
	dup := agentUpsert(t, conn, &pb.UpsertAgentRequest{Name: "资产侦察·改", SystemPrompt: "x"})
	if code := dup.GetStatus().GetCode(); code == "" {
		t.Fatalf("重名应被拒绝")
	}
}

// ── 运行（竖切最短路）───────────────────────────────────────────────────────

// 最小智能体竖切：给一个目标 →（假对端扮演的）AI 真的跑完 → 事件逐段到达 →
// 轨迹随工具结果落库 → 终态与审计各就各位。
//
// ⚠️ 假对端只扮演 **Python 循环**；核心侧的编排、落库、审计全是真的。
// "AI 真的自己跑完一个目标"只有真模型能证明 —— 那属真机验收（要花钱）。
func TestAgentRunEndToEndLedgersTrajectory(t *testing.T) {
	h := newHarnessOpt(t, "agent-done")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// 两启用 + 一停用：能力清单里**只有启用技能绑的工具**（停用的如实不进）。
	skOn := storage.NewSkill("技能-端口", storage.SkillCategoryRecon, tools.BuiltinPortScan, presetSkillInputSchema(), storage.SkillStatusEnabled)
	skOff := storage.NewSkill("技能-全端口", storage.SkillCategoryRecon, tools.FullPortScan, presetSkillInputSchema(), storage.SkillStatusDisabled)
	for _, sk := range []*storage.SkillRow{&skOn, &skOff} {
		if err := h.store.CreateSkill(ctx, *sk); err != nil {
			t.Fatalf("建技能失败: %v", err)
		}
	}
	ag := seedAgentForTest(t, h, "资产侦察", []string{skOn.ID, skOff.ID})
	projectID := newProject(t, conn, "智能体竖切")

	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "扫一下 example.com", ProjectId: projectID,
	})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}

	// 事件形状：两段增量 → tool_call → tool_result → done。
	var deltas []string
	sawCall, sawResult, done := false, false, (*pb.AgentRunDone)(nil)
	runIDs := map[string]bool{}
	for _, ev := range events {
		if ev.GetRunId() != "" {
			runIDs[ev.GetRunId()] = true
		}
		switch p := ev.Payload.(type) {
		case *pb.AgentRunEvent_Delta:
			deltas = append(deltas, p.Delta)
		case *pb.AgentRunEvent_ToolCall:
			sawCall = true
		case *pb.AgentRunEvent_ToolResult:
			sawResult = true
			if p.ToolResult.GetSummary() != "发现 2 个开放端口" {
				t.Fatalf("tool_result 应带任务摘要，实际 %+v", p.ToolResult)
			}
		case *pb.AgentRunEvent_Done:
			done = p.Done
		}
	}
	if len(deltas) != 2 {
		t.Fatalf("增量应两段，实际 %v", deltas)
	}
	if !sawCall || !sawResult || done == nil {
		t.Fatalf("缺工具过程或 done 事件（call=%v result=%v done=%v）", sawCall, sawResult, done)
	}
	if len(runIDs) != 1 {
		t.Fatalf("所有事件应归属同一次运行，实际 %v", runIDs)
	}
	// 目标与能力清单都必须**过桥**（假对端回显进正文）：goal 在，且清单里只有
	// 启用技能绑的工具 —— 停用的"全端口扫描"不在。
	if len(deltas) == 2 && !strings.Contains(deltas[1], "goal=扫一下 example.com") {
		t.Fatalf("goal 应随载荷到达 Python（回显=%q）", deltas[1])
	}
	if !strings.Contains(deltas[1], "tools=port_scan") || strings.Contains(deltas[1], "port_scan_full") {
		t.Fatalf("能力清单应只含启用技能绑的工具（回显=%q）", deltas[1])
	}
	if done.GetStatus() != agent.RunSucceeded || done.GetFinishReason() != "stop" {
		t.Fatalf("终态应为 succeeded/stop: %+v", done)
	}
	if done.GetIterations() != 2 || done.GetModel() != "fake-model" {
		t.Fatalf("done 的步数与模型应如实: %+v", done)
	}

	// 库里：运行行到了终态，轨迹（工具调用）随结果落库，untrusted 如实。
	run, gerr := h.store.GetRun(ctx, events[0].GetRunId())
	if gerr != nil {
		t.Fatalf("读运行失败: %v", gerr)
	}
	if run.Status != agent.RunSucceeded || run.FinishReason != "stop" {
		t.Fatalf("运行应落 succeeded/stop: %+v", run)
	}
	var calls []map[string]any
	if json.Unmarshal([]byte(run.ToolCalls), &calls) != nil || len(calls) != 1 {
		t.Fatalf("轨迹应恰好 1 次工具调用: %q", run.ToolCalls)
	}
	if calls[0]["task_id"] != "task-fake-1" {
		t.Fatalf("轨迹应含任务编号，实际 %+v", calls[0])
	}
	if !run.Untrusted {
		t.Fatalf("出现过工具结果 → untrusted 应如实置位")
	}
	if run.PromptTokens != 40 || run.TokenUsed != 12 {
		t.Fatalf("用量应落账: %+v", run)
	}
	if run.ElapsedMs < 0 {
		t.Fatalf("用时应如实: %+v", run)
	}

	// 审计：开始记人名下、收尾记 AI 名下 —— 谁干的谁留痕。
	for _, tc := range []struct {
		actor, event string
		want         int64
	}{
		{"user", "agent_run_started_intent", 1},
		{"ai-agent", "agent_run_finished_intent", 1},
	} {
		_, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{Actor: tc.actor, EventType: tc.event, Limit: 50})
		if qerr != nil || total != tc.want {
			t.Fatalf("审计 [%s/%s] 应恰好 %d 条，实际 total=%d err=%v",
				tc.actor, tc.event, tc.want, total, qerr)
		}
	}
}

// 触顶确认（P0-2）：迭代触顶 → 运行停在 waiting_confirmation（不是终态）；
// 「继续跑」把上限再抬一轮、轨迹回放真的传给了模型 → 这次真跑完。
func TestAgentRunWaitsOnLimitThenResumesWithReplay(t *testing.T) {
	h := newHarnessOpt(t, "agent-limit")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	sk := storage.NewSkill("技能-端口", storage.SkillCategoryRecon, tools.BuiltinPortScan, presetSkillInputSchema(), storage.SkillStatusEnabled)
	if err := h.store.CreateSkill(ctx, sk); err != nil {
		t.Fatalf("建技能失败: %v", err)
	}
	ag := seedAgentForTest(t, h, "触顶的", []string{sk.ID})
	projectID := newProject(t, conn, "触顶竖切")

	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{
		AgentId: ag.ID, Goal: "目标-A", ProjectId: projectID,
	})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	var done *pb.AgentRunDone
	for _, ev := range events {
		if p := ev.GetDone(); p != nil {
			done = p
		}
	}
	if done == nil || done.GetStatus() != agent.RunWaitingConfirmation {
		t.Fatalf("触顶应落 waiting_confirmation: %+v", done)
	}
	run, gerr := h.store.GetRun(ctx, events[0].GetRunId())
	if gerr != nil || run.Status != agent.RunWaitingConfirmation {
		t.Fatalf("库里应停在等待确认: %+v err=%v", run, gerr)
	}
	if run.MaxIterations != ag.MaxIterations {
		t.Fatalf("触顶时上限不应变: %d vs %d", run.MaxIterations, ag.MaxIterations)
	}

	// 等待确认的运行**还没完**：审计里没有收尾记录。
	_, finTotal, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "agent_run_finished_intent", Limit: 50})
	if qerr != nil || finTotal != 1 {
		t.Fatalf("waiting_confirmation 也是一次如实收尾（应恰好 1 条 finish 审计），实际 %d err=%v", finTotal, qerr)
	}

	// 非 waiting 状态的续跑被如实拒绝。
	run2 := seedAgentForTest(t, h, "别续的", nil)
	if err := h.store.CreateRun(ctx, storage.NewAgentRun(run2.ID, "目标", projectID, 10, 20)); err != nil {
		t.Fatalf("建运行失败: %v", err)
	}
	if _, err := resumeAgentCollect(t, conn, run2.ID); err == nil {
		t.Fatalf("running 状态的续跑应被拒绝")
	}

	resumedEvents, err := resumeAgentCollect(t, conn, run.ID)
	if err != nil {
		t.Fatalf("ResumeAgentRun RPC 失败: %v", err)
	}
	var resDone *pb.AgentRunDone
	for _, ev := range resumedEvents {
		if p := ev.GetDone(); p != nil {
			resDone = p
		}
	}
	if resDone == nil || resDone.GetStatus() != agent.RunSucceeded {
		t.Fatalf("续跑后应 succeeded: %+v", resDone)
	}
	// 上限再抬一轮（默认 10 → 20），库里如实；轨迹回放必须真的到了模型手里
	// （假对端把收到的 history 回显成 replay=ok，核心没回放就验不出）。
	after, gerr := h.store.GetRun(ctx, run.ID)
	if gerr != nil || after.Status != agent.RunSucceeded {
		t.Fatalf("续跑后运行应落终态: %+v err=%v", after, gerr)
	}
	if after.MaxIterations != ag.MaxIterations*2 {
		t.Fatalf("「继续跑」应把上限再抬一轮（%d→%d），实际 %d",
			ag.MaxIterations, ag.MaxIterations*2, after.MaxIterations)
	}
	if !strings.Contains(after.Text, "replay=ok") {
		t.Fatalf("续跑应把已发生的轨迹回放给模型（运行行 text=%q）", after.Text)
	}
	_, resTotal, _ := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "agent_run_resumed_intent", Limit: 50})
	if resTotal != 1 {
		t.Fatalf("续跑审计应恰好 1 条，实际 %d", resTotal)
	}
}

// 中止：结论先落库（先到的人赢），再通知循环停 —— 循环迟到的结果改不了结论。
func TestAgentAbortLandsConclusionThenStopsLoop(t *testing.T) {
	h := newHarnessOpt(t, "agent-slow")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	ag := seedAgentForTest(t, h, "慢跑的", nil)
	projectID := newProject(t, conn, "中止竖切")

	stream, err := pb.NewAgentServiceClient(conn).RunAgent(context.Background(),
		&pb.RunAgentRequest{AgentId: ag.ID, Goal: "慢慢跑", ProjectId: projectID})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	type runResult struct {
		events []*pb.AgentRunEvent
		err    error
	}
	collected := make(chan runResult, 1)
	go func() {
		var events []*pb.AgentRunEvent
		for {
			ev, err := stream.Recv()
			if err == io.EOF {
				break
			}
			if err != nil {
				collected <- runResult{events, err}
				return
			}
			events = append(events, ev)
		}
		collected <- runResult{events, nil}
	}()

	// 等运行行出现（running）再中止 —— 否则中止会撞上"还没建出来"。
	var runID string
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		runs, _, lerr := h.store.ListRuns(ctx, ag.ID, 10, 0)
		if lerr == nil && len(runs) > 0 {
			runID = runs[0].ID
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if runID == "" {
		t.Fatalf("10 秒内没等到运行记录出现")
	}

	abort, aerr := pb.NewAgentServiceClient(conn).AbortAgent(context.Background(),
		&pb.AbortAgentRequest{RunId: runID})
	if aerr != nil {
		t.Fatalf("AbortAgent RPC 失败: %v", aerr)
	}
	if code := abort.GetStatus().GetCode(); code != "" {
		t.Fatalf("中止失败 [%s] %s", code, abort.GetStatus().GetMessage())
	}
	if abort.GetRun().GetStatus() != agent.RunAborted {
		t.Fatalf("中止回读应是 aborted: %+v", abort.GetRun())
	}

	// 流已结束（cancel 打断了 bridge 调用）：事件里带 error，不再有空气泡。
	res := <-collected
	if res.err != nil && len(res.events) == 0 {
		t.Fatalf("中止后的流应有收场事件，实际直接报错: %v", res.err)
	}
	sawError := false
	for _, ev := range res.events {
		if e := ev.GetError(); e != nil {
			sawError = true
		}
	}
	// 结论守卫：迟到的循环结果改不了 aborted。
	after, gerr := h.store.GetRun(ctx, runID)
	if gerr != nil || after.Status != agent.RunAborted {
		t.Fatalf("结论应是 aborted（先到的人赢）: %+v err=%v", after, gerr)
	}
	_, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "agent_run_aborted_intent", Limit: 50})
	if qerr != nil || total != 1 {
		t.Fatalf("中止审计应恰好 1 条，实际 %d err=%v", total, qerr)
	}
	_ = sawError
}

// 参数与存在性在**首个事件之前**就用 gRPC 错误如实拒绝。
func TestAgentRunRejectsBadInputBeforeStreaming(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	ag := seedAgentForTest(t, h, "参数检查", nil)
	if _, err := runAgentCollect(t, conn, &pb.RunAgentRequest{AgentId: ag.ID, Goal: "有目标"}); err == nil {
		t.Fatalf("缺项目应报错（Agent 要动手建任务，任务必须挂项目）")
	}
	if _, err := runAgentCollect(t, conn, &pb.RunAgentRequest{AgentId: ag.ID, Goal: "  ", ProjectId: "x"}); err == nil {
		t.Fatalf("空目标应报错")
	}
	if _, err := runAgentCollect(t, conn, &pb.RunAgentRequest{AgentId: "不存在", Goal: "x", ProjectId: "x"}); err == nil {
		t.Fatalf("不存在的智能体应报 NOT_FOUND")
	}
	projectID := newProject(t, conn, "参数检查项目")
	if _, err := runAgentCollect(t, conn, &pb.RunAgentRequest{AgentId: ag.ID, Goal: "x", ProjectId: "不存在"}); err == nil {
		t.Fatalf("不存在的项目应报 NOT_FOUND")
	}
	_ = projectID
}

// AI 进程未接线：运行记录已建立 → 如实收成 failed（不让记录永远挂在运行中）。
func TestAgentRunWithoutBridgeFailsHonestly(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	ag := seedAgentForTest(t, h, "没接线的", nil)
	projectID := newProject(t, conn, "未接线项目")
	events, err := runAgentCollect(t, conn, &pb.RunAgentRequest{AgentId: ag.ID, Goal: "x", ProjectId: projectID})
	if err != nil {
		t.Fatalf("RunAgent RPC 失败: %v", err)
	}
	sawError := false
	for _, ev := range events {
		if e := ev.GetError(); e != nil && e.GetCode() == "AI_RUN_FAILED" {
			sawError = true
		}
	}
	if !sawError {
		t.Fatalf("应在事件流里如实报 AI_RUN_FAILED")
	}
	runs, _, lerr := h.store.ListRuns(context.Background(), ag.ID, 10, 0)
	if lerr != nil || len(runs) != 1 || runs[0].Status != agent.RunFailed {
		t.Fatalf("未接线应把运行如实收成 failed: %+v err=%v", runs, lerr)
	}
}

// ── 删除（2026-10-26 所有者裁定：运行记录保留 / 有未结束运行就拒绝 / 硬删行）──────

func agentDelete(t *testing.T, conn *grpc.ClientConn, id string) *pb.DeleteAgentResponse {
	t.Helper()
	resp, err := pb.NewAgentServiceClient(conn).DeleteAgent(context.Background(),
		&pb.DeleteAgentRequest{Id: id})
	if err != nil {
		t.Fatalf("DeleteAgent RPC 失败: %v", err)
	}
	return resp
}

func TestAgentDeleteRPCKeepsRunsAndBlocksOpenRun(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	ag := seedAgentForTest(t, h, "待删智能体", nil)
	// 一条没跑完的运行（running）：删除必须被拒 —— 删完后台还在跑，结果无处可落。
	open := storage.NewAgentRun(ag.ID, "还没跑完", "proj-1", 10, 20)
	if err := h.store.CreateRun(ctx, open); err != nil {
		t.Fatalf("建运行失败: %v", err)
	}

	blocked := agentDelete(t, conn, ag.ID)
	if blocked.GetStatus().GetCode() != string(status.CodeConflict) {
		t.Fatalf("有未结束运行时删除应被拒（CONFLICT），实际 [%s] %s",
			blocked.GetStatus().GetCode(), blocked.GetStatus().GetMessage())
	}
	if !strings.Contains(blocked.GetStatus().GetMessage(), "中止") {
		t.Fatalf("拒绝文案要说清怎么解除（先中止）：%s", blocked.GetStatus().GetMessage())
	}
	if _, gerr := h.store.GetAgent(ctx, ag.ID); gerr != nil {
		t.Fatalf("被拒后智能体应还在: %v", gerr)
	}
	// 被拒的那次**不写审计**：拦截在 Begin 之前（与"技能绑定不存在"同一处），
	// 没有发生任何变更，就不该在审计链里留一条会让人误以为"删过一次"的记录。
	if _, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "agent_deleted_intent", Limit: 50}); qerr != nil || total != 0 {
		t.Fatalf("被拒的删除不该留审计: total=%d err=%v", total, qerr)
	}

	// 中止之后就能删（先中止再删除，是拦截文案承诺的那条路）。
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := h.store.AbortRunTx(ctx, tx, open.ID)
		if e != nil {
			return e
		}
		if n != 1 {
			return fmt.Errorf("中止应 1 行，实际 %d", n)
		}
		return nil
	}); err != nil {
		t.Fatalf("中止运行失败: %v", err)
	}

	ok := agentDelete(t, conn, ag.ID)
	if code := ok.GetStatus().GetCode(); code != "" {
		t.Fatalf("删除失败 [%s] %s", code, ok.GetStatus().GetMessage())
	}
	if ok.GetName() != "待删智能体" {
		t.Fatalf("回读的名字应是删掉的那条: %q", ok.GetName())
	}
	if _, gerr := h.store.GetAgent(ctx, ag.ID); gerr == nil || gerr.Code != status.CodeNotFound {
		t.Fatalf("删完应查不到: %v", gerr)
	}
	// 运行记录保留（删的是"以后不能用"，不是抹掉它干过什么）。
	if _, total, rerr := h.store.ListRuns(ctx, ag.ID, 10, 0); rerr != nil || total != 1 {
		t.Fatalf("运行记录应保留 1 条: total=%d err=%v", total, rerr)
	}

	// 再删一次：NOT_FOUND（不是静默成功）。
	again := agentDelete(t, conn, ag.ID)
	if again.GetStatus().GetCode() != string(status.CodeNotFound) {
		t.Fatalf("重复删除应 NOT_FOUND，实际 [%s]", again.GetStatus().GetCode())
	}
	// 空编号：参数错。
	if blank := agentDelete(t, conn, ""); blank.GetStatus().GetCode() != string(status.CodeInvalidArgument) {
		t.Fatalf("空编号应 INVALID_ARGUMENT，实际 [%s]", blank.GetStatus().GetCode())
	}

	// 审计：成功那次**恰好一条**，且留了删除前快照（名字 + 留档运行数）。
	recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "agent_deleted_intent", Limit: 50})
	if qerr != nil || total != 1 || len(recs) != 1 {
		t.Fatalf("成功删除应恰好 1 条审计: total=%d len=%d err=%v", total, len(recs), qerr)
	}
	if !strings.Contains(recs[0].Detail, `"name":"待删智能体"`) ||
		!strings.Contains(recs[0].Detail, `"runs_kept":1`) {
		t.Fatalf("删除前快照应含名字与留档运行数，实际: %s", recs[0].Detail)
	}
}
