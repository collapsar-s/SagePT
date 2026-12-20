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
	"github.com/sagept/sagept/core/internal/capability"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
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
	if _, serr := projectIDFromContext(ctx); serr != nil {
		return scopeGrpcError(serr)
	}
	sess, serr := s.deps.Store.GetSession(ctx, sessionID)
	if serr != nil {
		return scopeGrpcError(serr)
	}

	// 历史窗口在**追加本轮提问之前**读：本轮内容单独作为 user 消息给模型，
	// 不与历史重复。
	historyRows, _, herr := s.deps.Store.ListRecentMessages(ctx, sessionID, 200)
	if herr != nil {
		return herr
	}
	history := make([]aichat.HistoryMessage, 0, len(historyRows))
	for _, row := range historyRows {
		// Historical messages from a session assigned after quarantine stay
		// read-only in the ledger and never enter the new model context.
		if sess.LegacyHistory && isLegacyHistoryMessage(row.CreatedAt, sess.LegacyCutoverAt) {
			continue
		}
		history = append(history, aichat.HistoryMessage{Role: row.Role, Content: row.Content})
	}
	history = aichat.Window(history, aichat.DefaultHistoryMaxChars)

	userMsg := storage.NewMessage(sessionID, storage.AIMessageRoleUser, req.GetContent())
	replyMsg := storage.NewMessage(sessionID, storage.AIMessageRoleAssistant, "")
	catalog := capabilityToolCatalog(ctx, s.deps, sess, capability.CallerAIChat)
	toolsJSON, terr := json.Marshal(catalog)
	if terr != nil {
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "想把这轮可用的平台能力清单交给 AI 时出错了，这一轮对话没有开始：" + terr.Error()},
		}})
		return nil
	}
	allowedCapabilities := make([]string, 0, len(catalog))
	for _, item := range catalog {
		if id, ok := item["capability_id"].(string); ok {
			allowedCapabilities = append(allowedCapabilities, id)
		}
	}
	auth, aerr := issueExecutionAuthorization(ctx, s.deps, executionauth.IssueRequest{
		Kind: executionauth.KindChat, ProjectID: sess.ProjectID, SessionID: sess.ID,
		Caller: "ai_chat", UserMessageID: userMsg.ID,
		Capabilities: allowedCapabilities,
	})
	if aerr != nil {
		return scopeGrpcError(aerr)
	}
	defer s.deps.ExecAuth.Revoke(auth.Token)
	initialAuth, authCtx, verr := validateExecutionAuthorization(
		ctx, s.deps, auth.Token, executionauth.KindChat, "")
	if verr != nil || initialAuth.SessionID != sess.ID ||
		initialAuth.ProjectID != sess.ProjectID {
		if verr == nil {
			verr = status.ProjectScopeClosed("对话执行授权与会话不匹配")
		}
		return scopeGrpcError(verr)
	}
	if err := s.appendMessageWithAudit(authCtx, userMsg, "ai_message_user_intent",
		audit.ActorUser, audit.SourceUI, ""); err != nil {
		return err
	}

	if s.deps.AIBridge == nil {
		stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
			Error: &pb.ChatError{Code: "AI_CHAT_FAILED",
				Message: "AI 进程当前不可用（未接线）：你的问题已记入对话账本，稍后可以再问"},
		}})
		return nil
	}

	onEvent := func(method string, params json.RawMessage) {
		if authCtx.Err() != nil {
			return
		}
		ev := chatEventFromNotification(replyMsg.ID, method, params)
		if ev != nil {
			_ = stream.Send(ev)
		}
	}
	bridgeParams := aibridgeChatParams(content, history, req.GetChannelId(), toolsJSON, auth.Token)
	raw, cerr := s.deps.AIBridge.Chat(authCtx, bridgeParams, onEvent)
	if cerr != nil {
		if authCtx.Err() == nil {
			stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Error{
				Error: &pb.ChatError{Code: "AI_CHAT_FAILED", Message: cerr.Error()},
			}})
		}
		return nil
	}

	finalAuth, finalCtx, ferr := validateExecutionAuthorization(
		ctx, s.deps, auth.Token, executionauth.KindChat, "")
	if ferr != nil || finalCtx.Err() != nil ||
		finalAuth.SessionID != sess.ID || finalAuth.ProjectID != sess.ProjectID {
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
	// 回复时间以**真正落账时刻**为准；NewMessage 在调用模型前只为先拿稳定 id，
	// 不能把 AI 回复的时间记成提问开始的时刻。
	replyMsg.CreatedAt = time.Now().UTC().Format(time.RFC3339Nano)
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
		replyMsg.RagRefs = s.buildCitationsJSON(finalCtx, sess.ProjectID, reply.ToolCalls)
	}
	if err := s.appendMessageWithAudit(finalCtx, replyMsg, "ai_message_assistant_intent",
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
	done.Citations = toPBCitations(s.resolveStoredCitations(finalCtx, sess, replyMsg))
	stream.Send(&pb.ChatEvent{MessageId: replyMsg.ID, Payload: &pb.ChatEvent_Done{Done: done}})
	return nil
}

// storageToolCall 是账本里 tool_calls 列（JSON）的条目形状。
type storageToolCall struct {
	ID           string `json:"id"`
	Name         string `json:"name"`
	Arguments    string `json:"arguments"`
	TaskID       string `json:"task_id,omitempty"`
	Status       string `json:"status,omitempty"`
	Summary      string `json:"summary,omitempty"`
	Error        string `json:"error,omitempty"`
	CapabilityID string `json:"capability_id,omitempty"`
	// Data 是能力返回的白名单结构化摘要。它随账本 tool_calls JSON 列一起
	// 落库，重开会话时结果卡仍能还原；完整能力结果不在这里重复存大字段。
	Data any `json:"data,omitempty"`
}

func toPBToolCall(tc storageToolCall) *pb.ChatToolCall {
	return &pb.ChatToolCall{
		Id: tc.ID, Name: tc.Name, Arguments: tc.Arguments,
		TaskId: tc.TaskID, Status: tc.Status,
		Summary:      tc.Summary, // 任务失败时这里放的是错误原文（界面如实显示）
		DataJson:     toolCallDataJSON(tc.Data),
		CapabilityId: tc.CapabilityID,
	}
}

func toolCallDataJSON(data any) string {
	if data == nil {
		return ""
	}
	raw, err := json.Marshal(data)
	if err != nil || string(raw) == "null" {
		return ""
	}
	return string(raw)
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
			ID           string          `json:"id"`
			Name         string          `json:"name"`
			TaskID       string          `json:"task_id"`
			Status       string          `json:"status"`
			Summary      string          `json:"summary"`
			Error        string          `json:"error"`
			CapabilityID string          `json:"capability_id"`
			Data         json.RawMessage `json:"data"`
		}
		if json.Unmarshal(params, &p) != nil {
			return nil
		}
		summary := p.Summary
		if summary == "" {
			summary = p.Error // 失败时把原因说出去，不发空气事件
		}
		dataJSON := strings.TrimSpace(string(p.Data))
		if dataJSON == "null" {
			dataJSON = ""
		}
		return &pb.ChatEvent{MessageId: messageID, Payload: &pb.ChatEvent_ToolResult{
			ToolResult: &pb.ChatToolCall{Id: p.ID, Name: p.Name, TaskId: p.TaskID,
				Status: p.Status, Summary: summary, DataJson: dataJSON,
				CapabilityId: p.CapabilityID}}}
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
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return serr
	}
	detail, _ := json.Marshal(map[string]any{
		"message_id": msg.ID, "session_id": msg.SessionID,
		"role": msg.Role, "token_used": msg.TokenUsed,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: intentEvent,
		Actor:     actor,
		Source:    source,
		ProjectID: projectID,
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
func aibridgeChatParams(content string,
	history []aichat.HistoryMessage, channelID string, toolsJSON json.RawMessage,
	executionAuth string) aibridge.ChatStreamParams {
	msgs := make([]aibridge.ChatHistoryMessage, 0, len(history))
	for _, h := range history {
		msgs = append(msgs, aibridge.ChatHistoryMessage{Role: h.Role, Content: h.Content})
	}
	def := aichat.DefaultLimits().Sanitize()
	return aibridge.ChatStreamParams{
		ExecutionAuth: executionAuth,
		Content:       content,
		History:       msgs,
		ChannelID:     strings.TrimSpace(channelID),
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
