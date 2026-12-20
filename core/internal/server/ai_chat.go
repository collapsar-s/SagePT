package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"strings"
	"time"

	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/aichat"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// Chat 是 AI 对话的编排入口（gRPC 服务端流，照 SubscribeEvents 先例）。
//
// 它做四件事、且只做四件事：留痕 → 准备 → 调桥转发 → 落账。
// 所有"聪明"的逻辑（历史截断 / 三级上限 / 注入防护）各有其位：
// 历史截断与上限在 aichat 纯逻辑包，循环与注入防护在 Python 侧 ——
// 这里只负责"接上"与"以库为唯一真值地记账"。
//
// 消息级联关系（都在账本，P1-1）：用户消息先落，AI 回复后落；
// 两笔各走一次审计三段式（谁说的话谁留痕：user 记 user 名下、回复记 ai-agent 名下）。
func (s *aiServer) Chat(req *pb.ChatRequest, stream pb.AIService_ChatServer) error {
	started := time.Now() // 本轮墙钟起点（done 事件如实报用时）
	ctx := stream.Context()
	sessionID := trimEmpty(req.GetSessionId())
	content := strings.TrimSpace(req.GetContent())
	// 流式 RPC 没有响应包裹可装 Status —— 首个事件之前的问题用 gRPC 错误如实报
	if sessionID == "" || content == "" {
		return grpcstatus.Error(codes.InvalidArgument, "会话编号与提问内容都不能为空")
	}
	sess, serr := s.deps.Store.GetSession(ctx, sessionID)
	if serr != nil {
		return grpcstatus.Error(codes.NotFound, serr.Message)
	}

	// 历史窗口在**追加本轮提问之前**读：本轮内容单独作为 user 消息给模型，
	// 不与历史重复。
	historyRows, _, herr := s.deps.Store.ListMessages(ctx, sessionID, 200, 0)
	if herr != nil {
		return herr
	}
	history := make([]aichat.HistoryMessage, 0, len(historyRows))
	for _, row := range historyRows {
		history = append(history, aichat.HistoryMessage{Role: row.Role, Content: row.Content})
	}
	history = aichat.Window(history, aichat.DefaultHistoryMaxChars)

	// ① 用户这一问先留痕（fail-closed：拿不到审计就不做事 —— 跨库无法回滚）。
	userMsg := storage.NewMessage(sessionID, storage.AIMessageRoleUser, req.GetContent())
	if err := s.appendMessageWithAudit(ctx, userMsg, "ai_message_user_intent",
		audit.ActorUser, audit.SourceUI, ""); err != nil {
		return err
	}

	// ② AI 回复的消息提前拿到 id：流的第一个事件就带上它，
	//    界面可以把打字机增量挂到同一条气泡上（消息在收尾时才落账）。
	replyMsg := storage.NewMessage(sessionID, storage.AIMessageRoleAssistant, "")

	// AI 层未接线（Deps.AIBridge 为 nil）：AI 不可用 ≠ 核心不可用 ——
	// 用事件流如实说，而不是让调用方等到天荒地老。
	if s.deps.AIBridge == nil {
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "AI 进程当前不可用（未接线）：你的问题已记入对话账本，稍后可以再问"},
		}})
		return nil
	}

	// ③ 调桥：llm.chat（Python 侧跑循环：调模型 → 决定调工具 → tool.invoke → 再调模型）。
	//    增量经通知帧回来（req_id 严格配对，不会串台），这里只做转发 —— 不攒批。
	//
	//    随请求下发**本轮提供给模型的能力清单**（2026-09-28）：
	//    **按已启用技能派生**（技能中心生效链路）——
	//
	//        已启用技能 → 它们绑定的工具 → tools.AITools 生成清单
	//
	//    判据（去重、解析得出来吗、有没有模型侧调用名）全在 tools 侧 —— 这里只负责
	//    "把已启用的技能读出来"，不在这里再判一次（同一条语义两处实现，正是本项目
	//    反复吃亏的形态）。
	//    绑定按技能名稳定排序：同一工具被多个技能绑定时，参数约定的合并取
	//    "第一份"的属性定义（C-42），顺序稳定结果才稳定。
	enabledSkills, serr := s.deps.Store.ListEnabledSkills(ctx)
	if serr != nil {
		// 读不出来就不发一份空清单：空清单会让使用者以为"AI 没这个能力"，
		// 而其实是核心这边读库失败了 —— 两件事必须分得开。
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "想读出这一轮 AI 可用的能力清单时出错了，这一轮对话没有开始：" + serr.Message},
		}})
		return nil
	}
	boundTools := make([]tools.AISkillBinding, 0, len(enabledSkills))
	for _, sk := range enabledSkills {
		boundTools = append(boundTools, tools.AISkillBinding{Tool: sk.Tool, Schema: sk.InputSchema})
	}
	toolsJSON, terr := json.Marshal(tools.AITools(
		s.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, ""), boundTools))
	if terr != nil {
		// 理论上到不了（清单里全是字符串与一段固定 schema）。真到了也不静默降级：
		// 如实说"这一轮 AI 不会动手"，而不是悄悄发一份空清单让使用者以为 AI 不肯干。
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "想把这轮可用的工具清单交给 AI 时出错了，这一轮对话没有开始：" + terr.Error()},
		}})
		return nil
	}
	onEvent := func(method string, params json.RawMessage) {
		ev := chatEventFromNotification(replyMsg.ID, method, params)
		if ev != nil {
			_ = stream.Send(ev) // 客户端断开时 Send 失败，ctx 会收掉整条链
		}
	}
	raw, cerr := s.deps.AIBridge.Chat(ctx,
		aibridgeChatParams(sess, content, history, req.GetChannelId(), toolsJSON), onEvent)
	if cerr != nil {
		// 桥上的失败（模型连不上 / AI 进程不在 / 上限中止）：用户消息已留痕，
		// AI 回复没有发生 —— 事件带完整原因（含"想做什么"），不发空气事件。
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED", Message: cerr.Error()},
		}})
		return nil
	}

	// ④ 收尾：AI 回复落账本 + 审计提交，然后发 done。
	var reply struct {
		Text         string `json:"text"`
		FinishReason string `json:"finish_reason"`
		// Model 是这一轮真答话的模型名 —— 逐条记进回复消息行（0020），并
		// 覆盖进会话行（第九批起"最新答话的模型"为准，配合对话内换模型）；
		// 界面头部标签、按条标签与花费折算都以它为准。
		Model string `json:"model"`
		// Thinking 是这一轮的思考过程（第十一批，随回复行落账 0021）——
		// "结束后可展开"要有内容留下来；没吐思考就是空，不造假思考。
		Thinking string `json:"thinking"`
		Usage    struct {
			PromptTokens     int64 `json:"prompt_tokens"`
			CompletionTokens int64 `json:"completion_tokens"`
			Estimated        bool  `json:"estimated"`
		} `json:"usage"`
		ToolCalls  []storageToolCall `json:"tool_calls"`
		Iterations int               `json:"iterations"`
		Untrusted  bool              `json:"untrusted"`
	}
	if err := json.Unmarshal(raw, &reply); err != nil {
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "AI 侧返回的结果不是约定形状，对话没有完成"},
		}})
		return nil
	}

	replyMsg.Content = reply.Text
	replyMsg.TokenUsed = reply.Usage.CompletionTokens
	replyMsg.Untrusted = reply.Untrusted
	// 输入 token 逐条落账（迁移 0022）：会话级总花费按条折算的另一半依据。
	// 服务商没回传真实用量时这里是 0（estimated=true）—— 0 条账不算账，
	// 界面只记输出，花费如实算不出，不猜。
	replyMsg.PromptTokens = reply.Usage.PromptTokens
	// 这条回复是谁答的：逐条记在消息行上（迁移 0020）—— 会话中途换模型后
	// 每条各记各的，界面的标签跟着账本走；会话行的 model 同事务覆盖为最新
	// （appendMessageWithAudit 的 sessionModel 参数）。
	replyMsg.Model = reply.Model
	replyMsg.Thinking = reply.Thinking
	if len(reply.ToolCalls) > 0 {
		encoded, _ := json.Marshal(reply.ToolCalls)
		replyMsg.ToolCalls = string(encoded)
	}
	if err := s.appendMessageWithAudit(ctx, replyMsg, "ai_message_assistant_intent",
		audit.ActorAIAgent, audit.SourceAI, reply.Model); err != nil {
		return err
	}

	done := &pb.ChatDone{
		FinishReason:     reply.FinishReason,
		PromptTokens:     reply.Usage.PromptTokens,
		CompletionTokens: reply.Usage.CompletionTokens,
		Estimated:        reply.Usage.Estimated,
		Model:            reply.Model,
		ElapsedMs:        time.Since(started).Milliseconds(),
	}
	for _, tc := range reply.ToolCalls {
		done.ToolCalls = append(done.ToolCalls, toPBToolCall(tc))
	}
	stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Done{Done: done}})
	return nil
}

// storageToolCall 是账本里 tool_calls 列（JSON）的条目形状。
type storageToolCall struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Arguments string `json:"arguments"`
	TaskID    string `json:"task_id,omitempty"`
	Status    string `json:"status,omitempty"`
	Summary   string `json:"summary,omitempty"`
	Error     string `json:"error,omitempty"`
}

func toPBToolCall(tc storageToolCall) *pb.ChatToolCall {
	return &pb.ChatToolCall{
		Id: tc.ID, Name: tc.Name, Arguments: tc.Arguments,
		TaskId: tc.TaskID, Status: tc.Status,
		Summary: tc.Summary, // 任务失败时这里放的是错误原文（界面如实显示）
	}
}

// chatEventFromNotification 把专线通知帧翻译成界面事件。
// 认不得的通知原样忽略（不猜）—— 新事件类型随对应批次加。
func chatEventFromNotification(messageID, method string, params json.RawMessage) *pb.ChatEvent {
	switch method {
	case "llm.chunk":
		var p struct {
			Delta string `json:"delta"`
		}
		if json.Unmarshal(params, &p) != nil || p.Delta == "" {
			return nil
		}
		return &pb.ChatEvent{MessageId: messageID, Payload: &pb.ChatEvent_Delta{Delta: p.Delta}}
	case "llm.thinking":
		var p struct {
			Delta string `json:"delta"`
		}
		if json.Unmarshal(params, &p) != nil || p.Delta == "" {
			return nil
		}
		return &pb.ChatEvent{MessageId: messageID, Payload: &pb.ChatEvent_ThinkingDelta{ThinkingDelta: p.Delta}}
	case "tool.call":
		var p struct {
			ID        string `json:"id"`
			Name      string `json:"name"`
			Arguments string `json:"arguments"`
		}
		if json.Unmarshal(params, &p) != nil {
			return nil
		}
		return &pb.ChatEvent{MessageId: messageID, Payload: &pb.ChatEvent_ToolCall{
			ToolCall: &pb.ChatToolCall{Id: p.ID, Name: p.Name, Arguments: p.Arguments}}}
	case "tool.result":
		var p struct {
			ID      string `json:"id"`
			Name    string `json:"name"`
			TaskID  string `json:"task_id"`
			Status  string `json:"status"`
			Summary string `json:"summary"`
			Error   string `json:"error"`
		}
		if json.Unmarshal(params, &p) != nil {
			return nil
		}
		summary := p.Summary
		if summary == "" {
			summary = p.Error // 失败时把原因说出去，不发空气事件
		}
		return &pb.ChatEvent{MessageId: messageID, Payload: &pb.ChatEvent_ToolResult{
			ToolResult: &pb.ChatToolCall{Id: p.ID, Name: p.Name, TaskId: p.TaskID,
				Status: p.Status, Summary: summary}}}
	default:
		return nil
	}
}

// appendMessageWithAudit 是"消息落账 + 审计三段式"的公共路径：
// Begin（预写 intent）→ 写账本 → Commit。预写失败即拒绝业务。
//
// `sessionModel` 非空时，在同一事务里把模型名覆盖写进会话行（最新答话为准）——
// 只有 AI 回复落账时才带：它与"这条回复是谁答的"同时成立，要么一起成。
func (s *aiServer) appendMessageWithAudit(
	ctx context.Context, msg storage.AIMessageRow, intentEvent, actor, source, sessionModel string,
) error {
	detail, _ := json.Marshal(map[string]any{
		"message_id": msg.ID, "session_id": msg.SessionID,
		"role": msg.Role, "token_used": msg.TokenUsed,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: intentEvent,
		Actor:     actor,
		Source:    source,
		Target:    msg.SessionID,
		Detail:    string(detail),
	})
	if aerr != nil {
		return aerr
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.deps.Store.UpdateSessionModelTx(ctx, tx, msg.SessionID, sessionModel); err != nil {
			return err
		}
		return s.deps.Store.AppendMessageTx(ctx, tx, msg)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return status.As(werr)
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, msg.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"AI 消息落账的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return nil
}

// aibridgeChatParams 组装发给 Python 的 llm.chat 载荷。
//
// channelID 原样透传（空 = 默认通道）：通道配置的事实源在 AI 层
// （.config/ai.json），核心不复制一份来校验 —— 通道不认识由那边报错，
// 错误信息里带着"想做什么"原样回到界面。
//
// toolsJSON 是本轮提供给模型的能力清单（已序列化，见调用方）——
// **AI 层只负责把它翻成各家协议要的形状，不许自己拼一份**（唯一出处是核心）。
func aibridgeChatParams(sess storage.AISessionRow, content string,
	history []aichat.HistoryMessage, channelID string, toolsJSON json.RawMessage) aibridge.ChatStreamParams {
	msgs := make([]aibridge.ChatHistoryMessage, 0, len(history))
	for _, h := range history {
		msgs = append(msgs, aibridge.ChatHistoryMessage{Role: h.Role, Content: h.Content})
	}
	def := aichat.DefaultLimits().Sanitize()
	return aibridge.ChatStreamParams{
		SessionID: sess.ID,
		ProjectID: sess.ProjectID,
		Content:   content,
		History:   msgs,
		ChannelID: strings.TrimSpace(channelID),
		// 对话路径只装三级硬上限（§5.4）。二批起 ChatLimits 不再是 aichat.Limits
		// 的同形镜像（智能体多了四个字段），这里显式装填 —— 新字段零值 =
		// 不启用，对话侧行为与二批前逐字节一致（思考型模型的长思考不受影响）。
		Limits: aibridge.ChatLimits{
			MaxIterations:       def.MaxIterations,
			MaxRetries:          def.MaxRetries,
			MaxToolCallsSession: def.MaxToolCallsSession,
		},
		Tools: toolsJSON,
	}
}
