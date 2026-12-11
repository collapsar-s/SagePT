package server

import (
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// seedSkillForTest 建一条技能（直接走存储层）。
//
// 用在这里的断言验的是"**能力清单从哪来**"，不是"技能怎么建" ——
// 所以不绕 `SkillService`（那条路有自己的用例）。
func seedSkillForTest(t *testing.T, h *harness, name, tool, skillStatus string) {
	t.Helper()
	sk := storage.NewSkill(name, storage.SkillCategoryRecon, tool,
		presetSkillInputSchema(), skillStatus)
	if err := h.store.CreateSkill(context.Background(), sk); err != nil {
		t.Fatalf("建技能「%s」失败: %v", name, err)
	}
}

// chatCollect 收一个流式对话的全部事件。
// waitAIReady 等假 AI 子进程完成握手（监督者拉起子进程是异步的）。
func waitAIReady(t *testing.T, h *harness) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		if st := h.deps.AIBridge.Status(); st.State == aibridge.StateReady {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("假 AI 子进程 10 秒内没就绪: %+v", h.deps.AIBridge.Status())
}

func chatCollect(t *testing.T, conn *grpc.ClientConn, sessionID, content string, channel ...string) ([]*pb.ChatEvent, error) {
	t.Helper()
	channelID := ""
	if len(channel) > 0 {
		channelID = channel[0]
	}
	stream, err := pb.NewAIServiceClient(conn).Chat(context.Background(),
		&pb.ChatRequest{SessionId: sessionID, Content: content, ChannelId: channelID})
	if err != nil {
		return nil, err
	}
	var events []*pb.ChatEvent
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

// 最小 AI 循环的竖切最短路：问一句 →（假对端扮演的）AI 真的回话 →
// 增量逐段到达 → 账本里多了"提问"与"回复"两条消息 → 审计各留一笔。
//
// ⚠️ 假对端只扮演 **Python 进程**；核心侧的编排、账本、审计全是真的。
// 真模型调用属"要不要花钱"的真机验收（见交付说明），不打进单测。
func TestChatOverRPCLedgersAndAudits(t *testing.T) {
	h := newHarnessOpt(t, "chat-simple")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "对话竖切"})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建会话失败 [%s]", code)
	}
	sessID := created.GetSession().GetId()

	events, err := chatCollect(t, conn, sessID, "现在有多少个资产？")
	if err != nil {
		t.Fatalf("Chat RPC 失败: %v", err)
	}

	// 事件形状：两个增量 + 一个 done，全部带同一条消息 id
	var deltas []string
	var done *pb.ChatDone
	messageIDs := map[string]bool{}
	for _, ev := range events {
		messageIDs[ev.GetMessageId()] = true
		switch p := ev.Payload.(type) {
		case *pb.ChatEvent_Delta:
			deltas = append(deltas, p.Delta)
		case *pb.ChatEvent_Done:
			done = p.Done
		}
	}
	if len(deltas) != 2 || deltas[0] != "当前项目" || deltas[1] != "共有 3 个资产。" {
		dump, _ := json.Marshal(events)
		t.Fatalf("增量应按序到达: %v（事件=%s）", deltas, dump)
	}
	if done == nil {
		t.Fatalf("缺 done 终态事件")
	}
	if done.GetPromptTokens() != 100 || done.GetCompletionTokens() != 20 || done.GetEstimated() {
		t.Fatalf("用量回读不一致: %+v", done)
	}
	if len(messageIDs) != 1 {
		t.Fatalf("所有事件应归属同一条 AI 消息，实际 %v", messageIDs)
	}

	// 账本：提问 + 回复两条，token 记在回复名下，会话累计 = 两者之和
	msgs, total, merr := h.store.ListMessages(ctx, sessID, 0, 0)
	if merr != nil || total != 2 {
		t.Fatalf("账本应有 2 条消息，实际 total=%d err=%v", total, merr)
	}
	// ⚠️ 两条消息可能在同一秒落账（RFC3339 秒级精度），按 id 排序会闪 ——
	//    这里按**角色**找，不按位置。
	var userRow, replyRow *storage.AIMessageRow
	for i := range msgs {
		switch msgs[i].Role {
		case "user":
			userRow = &msgs[i]
		case "assistant":
			replyRow = &msgs[i]
		}
	}
	if userRow == nil || userRow.Content != "现在有多少个资产？" {
		t.Fatalf("提问未如实落账: %+v", msgs)
	}
	if replyRow == nil || replyRow.Content != "当前项目共有 3 个资产。" {
		t.Fatalf("回复未如实落账: %+v", msgs)
	}
	if replyRow.TokenUsed != 20 {
		t.Fatalf("回复消息应记输出 20 tok，实际 %d", replyRow.TokenUsed)
	}
	sess, gerr := h.store.GetSession(ctx, sessID)
	if gerr != nil || sess.TokenUsed != 20 {
		t.Fatalf("会话 token 累计应为 20: %+v err=%v", sess, gerr)
	}
	// 这场对话用的模型随回复落账写进会话行（第九批起最新答话为准）——
	// 回复消息行也逐条记模型（迁移 0020）
	if gerr != nil || sess.Model != "fake-model" {
		t.Fatalf("会话应记下真答话的模型 fake-model: %+v err=%v", sess, gerr)
	}
	if replyRow.Model != "fake-model" {
		t.Fatalf("回复消息应逐条记模型 fake-model，实际 %q", replyRow.Model)
	}

	// 审计：提问记 user 名下、回复记 ai-agent 名下 —— 谁说的谁留痕
	for _, tc := range []struct {
		actor, event string
		want         int64
	}{
		{"user", "ai_message_user_intent", 1},
		{"ai-agent", "ai_message_assistant_intent", 1},
	} {
		records, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{Actor: tc.actor, EventType: tc.event, Limit: 50})
		if qerr != nil || total != tc.want || len(records) != int(tc.want) {
			t.Fatalf("审计应恰好 %d 条 [%s/%s]，实际 total=%d err=%v",
				tc.want, tc.actor, tc.event, total, qerr)
		}
	}
}

// 对话内换模型（第九批）：ChatRequest.channel_id 必须**原样透传**到 Python 侧
// （假对端把它回显成模型名 echo-<id>），回复消息行逐条记模型、done 事件带上、
// 会话行跟随最新一轮。三处任何一处断了，界面就会出现"换了模型标签不变"的谎报。
func TestChatChannelPassesThroughToLedger(t *testing.T) {
	h := newHarnessOpt(t, "chat-channel")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "换模型竖切"})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建会话失败 [%s]", code)
	}
	sessID := created.GetSession().GetId()

	events, err := chatCollect(t, conn, sessID, "换个模型答一次", "ch-b")
	if err != nil {
		t.Fatalf("Chat RPC 失败: %v", err)
	}
	var done *pb.ChatDone
	for _, ev := range events {
		if p, ok := ev.Payload.(*pb.ChatEvent_Done); ok {
			done = p.Done
		}
	}
	if done == nil || done.GetModel() != "echo-ch-b" {
		t.Fatalf("done 事件应带回显模型 echo-ch-b: %+v", done)
	}

	msgs, _, merr := h.store.ListMessages(ctx, sessID, 0, 0)
	if merr != nil {
		t.Fatalf("读消息失败: %v", merr)
	}
	var replyRow *storage.AIMessageRow
	for i := range msgs {
		if msgs[i].Role == "assistant" {
			replyRow = &msgs[i]
		}
	}
	if replyRow == nil || replyRow.Model != "echo-ch-b" {
		t.Fatalf("回复行应逐条记模型 echo-ch-b: %+v", msgs)
	}
	sess, gerr := h.store.GetSession(ctx, sessID)
	if gerr != nil || sess.Model != "echo-ch-b" {
		t.Fatalf("会话行应跟随最新答话模型 echo-ch-b: %+v err=%v", sess, gerr)
	}
}

// 思考折叠（第十一批）竖切：思考增量先于正文作为 thinking_delta 事件到达、
// 思考全文随回复行落账（迁移 0021）—— 断了任何一处，界面就"看不到过程"
// 或"重开会话思考消失"。
func TestChatThinkingStreamsAndLedgers(t *testing.T) {
	h := newHarnessOpt(t, "chat-thinking")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "思考竖切"})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建会话失败 [%s]", code)
	}
	sessID := created.GetSession().GetId()

	events, err := chatCollect(t, conn, sessID, "现在有多少个资产？")
	if err != nil {
		t.Fatalf("Chat RPC 失败: %v", err)
	}
	// 事件形状：两段思考 → 一段正文 → done，全部同一条消息 id
	var thoughts, deltas []string
	var done *pb.ChatDone
	for _, ev := range events {
		switch p := ev.Payload.(type) {
		case *pb.ChatEvent_ThinkingDelta:
			thoughts = append(thoughts, p.ThinkingDelta)
		case *pb.ChatEvent_Delta:
			deltas = append(deltas, p.Delta)
		case *pb.ChatEvent_Done:
			done = p.Done
		}
	}
	if len(thoughts) != 2 || thoughts[0] != "先查资产清单……" || thoughts[1] != "再数一遍……" {
		dump, _ := json.Marshal(events)
		t.Fatalf("思考增量应按序先于正文到达: %v（事件=%s）", thoughts, dump)
	}
	if len(deltas) != 1 || deltas[0] != "当前项目共有 3 个资产。" {
		t.Fatalf("正文增量应只有一段: %v", deltas)
	}
	if done == nil {
		t.Fatalf("缺 done 终态事件")
	}
	if done.GetElapsedMs() < 0 {
		t.Fatalf("done 应如实带本轮用时（毫秒）: %+v", done)
	}

	msgs, _, merr := h.store.ListMessages(ctx, sessID, 0, 0)
	if merr != nil {
		t.Fatalf("读消息失败: %v", merr)
	}
	var replyRow *storage.AIMessageRow
	for i := range msgs {
		if msgs[i].Role == "assistant" {
			replyRow = &msgs[i]
		}
	}
	if replyRow == nil || replyRow.Thinking != "先查资产清单……再数一遍……" {
		t.Fatalf("思考应随回复行落账: %+v", msgs)
	}
	if replyRow.PromptTokens != 100 {
		t.Fatalf("输入 token 应随回复行落账（迁移 0022，会话总花费的另一半依据），实际 %d",
			replyRow.PromptTokens)
	}
}

// 参数与会话存在性在**首个事件之前**就用 gRPC 错误如实拒绝。
func TestChatRejectsBadInputBeforeStreaming(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	if _, err := chatCollect(t, conn, "", "问题"); err == nil {
		t.Fatalf("缺会话编号应报错")
	}
	if _, err := chatCollect(t, conn, "不存在的会话", "问题"); err == nil {
		t.Fatalf("不存在的会话应报 NOT_FOUND，而不是空流")
	}
	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "空提问"})
	if _, err := chatCollect(t, conn, created.GetSession().GetId(), "  "); err == nil {
		t.Fatalf("空提问应报错（空话不必问模型）")
	}
}

// AI 进程不可用时：事件流里给出**带原因**的 error 事件（不是空气泡、不是永远转圈）。
func TestChatReportsBridgeFailureInBand(t *testing.T) {
	// harness 没有 AI 子进程（Deps.AIBridge == nil）→ Chat 应该走"不可用"路径。
	// ⚠️ Chat 目前直接解引用 deps.AIBridge —— nil 时必须给出诚实错误而不是 panic。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "桥不可用"})

	events, err := chatCollect(t, conn, created.GetSession().GetId(), "问题")
	if err != nil {
		t.Fatalf("Chat RPC 本身失败: %v", err)
	}
	sawError := false
	for _, ev := range events {
		if e := ev.GetError(); e != nil && e.GetCode() == "AI_CHAT_FAILED" {
			sawError = true
		}
	}
	if sawError {
		return
	}
	t.Fatalf("应在事件流里如实报 AI_CHAT_FAILED，实际 %d 个事件", len(events))
}

// AI 动手链路（2026-09-28）：**能力清单必须真的过桥**。
//
// 背景：在此之前核心发的 `llm.chat` 载荷里根本没有 tools ——
// 模型拿不到任何工具，于是"AI 自己动手建任务"在真机上一歩都走不到
// （协议 / 执行 / 审计 / 回显全都写好了，只是没人喂清单）。
// 而单测与 E2E 全是**自己注入工具**，所以没有任何一条断言发现这件事。
//
// 这条断言咬的是"核心到底有没有把清单发出去"：假对端把收到的清单
// **回显进回复正文**，于是账本里存的那句话就是证据。
func TestChatCarriesAIToolListOverBridge(t *testing.T) {
	h := newHarnessOpt(t, "chat-tools")
	waitAIReady(t, h)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// 先备好"已启用的技能" —— 能力清单**按已启用技能派生**（2026-09-28）：
	// 八个非破坏性工具各建一条并启用；全端口扫描那条**建成停用**。
	// 于是两件事同时被验到：清单确实来自技能表，且**停用的技能 AI 看不见**。
	for _, tool := range []string{
		tools.BuiltinPortScan, tools.BuiltinSubdomain, tools.BuiltinDnsRecords,
		tools.BuiltinHttpProbe, tools.BuiltinIpSweep, tools.BuiltinFingerprint,
		tools.BuiltinDirscan, tools.BuiltinVulnScan,
	} {
		seedSkillForTest(t, h, "技能-"+tool, tool, storage.SkillStatusEnabled)
	}
	seedSkillForTest(t, h, "技能-全端口", tools.FullPortScan, storage.SkillStatusDisabled)

	created := createAISession(t, conn, &pb.CreateAISessionRequest{Title: "AI 动手链路"})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建会话失败 [%s]", code)
	}
	sessID := created.GetSession().GetId()

	if _, err := chatCollect(t, conn, sessID, "帮我扫一下 example.com 的端口"); err != nil {
		t.Fatalf("Chat RPC 失败: %v", err)
	}

	msgs, total, merr := h.store.ListMessages(ctx, sessID, 0, 0)
	if merr != nil || total != 2 {
		t.Fatalf("账本应有 2 条消息，实际 total=%d err=%v", total, merr)
	}
	var reply string
	for i := range msgs {
		if msgs[i].Role == "assistant" {
			reply = msgs[i].Content
		}
	}
	if reply == "" {
		t.Fatalf("回复未落账: %+v", msgs)
	}

	// 假对端回显的形状：`tools=<别名>:<风险级别>,...`
	const prefix = "tools="
	if !strings.HasPrefix(reply, prefix) {
		t.Fatalf("回复正文应是工具清单的回显（%q 开头），实际 %q —— 说明核心没把清单带上桥",
			prefix, reply)
	}
	got := make(map[string]string) // 别名 → 风险级别
	for _, item := range strings.Split(strings.TrimPrefix(reply, prefix), ",") {
		if item == "" {
			continue
		}
		alias, risk, ok := strings.Cut(item, ":")
		if !ok {
			t.Fatalf("清单项形状不对: %q", item)
		}
		got[alias] = risk
	}

	// 该给的都在：绑了工具且**技能已启用**的逐条对上
	for _, want := range []string{
		"port_scan", "subdomain_enum", "dns_records", "http_probe",
		"ip_sweep", "fingerprint", "content_discovery", "vuln_scan",
	} {
		if _, ok := got[want]; !ok {
			t.Errorf("清单里少了 %q，实际 %v", want, got)
		}
	}
	// ⚠️ 全端口扫描不在清单里，原因是**那条技能被建成停用**（不是风险级别硬拦 ——
	// 那个硬拦已按 2026-09-28 裁定去掉，护栏改由"破坏性技能默认停用"承担）。
	// 这条断言就是"**停用的技能 AI 看不见**"的第一半。
	if _, ok := got["port_scan_full"]; ok {
		t.Errorf("停用的技能绑的工具不该给 AI，实际清单 %v", got)
	}
	if len(got) != 8 {
		t.Errorf("清单应有 8 项（八条已启用的技能），实际 %d 项: %v", len(got), got)
	}
	// 风险级别如实带上（模型据此判断要不要先问一句）
	if got["vuln_scan"] != "high" {
		t.Errorf("漏洞扫描的风险级别应是 high，实际 %q", got["vuln_scan"])
	}
}
