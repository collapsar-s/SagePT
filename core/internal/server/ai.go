package server

import (
	"context"
	"database/sql"
	"encoding/json"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// aiServer 实现 AI 对话账本服务（设计方案 V6.2 §7.3.6 + §8.1 + §8.2）。
//
// 已落地：会话建 / 列 / 改名 / 删 + 按会话读消息。
//
// 边界（如实写明，别让调用方以为能对话）：**对话主流程还没有** ——
// 流式的 Chat / CancelChat 随"AI 专线"批次追加，本文件与 ai.proto 都**不声明**它
// （声明了会生成"调了必然失败"的桩，等于给调用方一个假入口）。
// 消息的写入方是核心自己的对话编排（唯一写者），**没有**对外的
// AppendAIMessage 写入口 —— 那会成为绕过编排不变量（untrusted 判定、
// audit_seq 关联、正文外置）的第二条写路径，本项目同类漏洞已出过两次。
type aiServer struct {
	pb.UnimplementedAIServiceServer
	deps Deps
}

func toPBAISession(sess storage.AISessionRow) *pb.AISession {
	return &pb.AISession{
		Id:        sess.ID,
		ProjectId: sess.ProjectID,
		Title:     sess.Title,
		Model:     sess.Model,
		TokenUsed: sess.TokenUsed,
		CreatedAt: sess.CreatedAt,
		UpdatedAt: sess.UpdatedAt,
	}
}

func toPBAIMessage(msg storage.AIMessageRow) *pb.AIMessage {
	return &pb.AIMessage{
		Id:           msg.ID,
		SessionId:    msg.SessionID,
		Role:         msg.Role,
		Content:      msg.Content,
		ContentRef:   msg.ContentRef,
		ToolCalls:    msg.ToolCalls,
		RagRefs:      msg.RagRefs,
		Untrusted:    msg.Untrusted,
		TokenUsed:    msg.TokenUsed,
		Model:        msg.Model,
		Thinking:     msg.Thinking,
		PromptTokens: msg.PromptTokens,
		AuditSeq:     msg.AuditSeq,
		CreatedAt:    msg.CreatedAt,
	}
}

// CreateAISession 新建一场会话，走审计三段式。
//
// project_id 给了就必须是真实存在的项目：外键也会拦，但这里先拦能给出
// 中文的人话（"项目不存在"），而不是把 SQLite 的约束报错原样抛给界面。
func (s *aiServer) CreateAISession(ctx context.Context, req *pb.CreateAISessionRequest) (*pb.CreateAISessionResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateAISessionResponse{Status: ToPB(pserr)}, nil
	}
	if projectID == "" {
		return &pb.CreateAISessionResponse{Status: ToPB(status.ProjectScopeRequired(
			"AI 会话必须绑定当前打开项目"))}, nil
	}
	if _, err := s.deps.Store.GetProject(ctx, projectID); err != nil {
		return &pb.CreateAISessionResponse{Status: ToPB(err)}, nil
	}

	sess := storage.NewSession(req.GetTitle(), projectID)
	detail, _ := json.Marshal(map[string]any{
		"session_id": sess.ID,
		"title":      sess.Title,
		"project_id": sess.ProjectID,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "ai_session_created_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: sess.ProjectID,
		Target:    sess.Title,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.CreateAISessionResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateSessionTx(ctx, tx, sess)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.CreateAISessionResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, sess.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"AI 会话创建的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	// 回读一次再返回：给调用方的是"真的存下去的那条"，不是内存里准备存的那份。
	stored, gerr := s.deps.Store.GetSession(ctx, sess.ID)
	if gerr != nil {
		return &pb.CreateAISessionResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.CreateAISessionResponse{Session: toPBAISession(stored), Status: OK()}, nil
}

func (s *aiServer) ListAISessions(ctx context.Context, req *pb.ListAISessionsRequest) (*pb.ListAISessionsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListAISessionsResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListSessions(ctx, projectID, req.GetKeyword(),
		limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListAISessionsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListAISessionsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, sess := range rows {
		out.Sessions = append(out.Sessions, toPBAISession(sess))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// RenameAISession 改会话标题，走审计三段式。
func (s *aiServer) RenameAISession(ctx context.Context, req *pb.RenameAISessionRequest) (*pb.RenameAISessionResponse, error) {
	id := trimEmpty(req.GetId())
	title := trimEmpty(req.GetTitle())
	if id == "" {
		return &pb.RenameAISessionResponse{Status: ToPB(status.InvalidArgument("会话编号不能为空"))}, nil
	}
	if title == "" {
		return &pb.RenameAISessionResponse{Status: ToPB(status.InvalidArgument("新标题不能为空 —— 想清空请直接删除会话"))}, nil
	}
	// 先回读：① 不存在要如实报 NOT_FOUND（不能"改名成功"却什么都没改）；
	//          ② 拿旧标题做审计快照。
	before, gerr := s.deps.Store.GetSession(ctx, id)
	if gerr != nil {
		return &pb.RenameAISessionResponse{Status: ToPB(gerr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"session_id": id,
		"old_title":  before.Title,
		"new_title":  title,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "ai_session_renamed_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: before.ProjectID,
		Target:    title,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.RenameAISessionResponse{Status: ToPB(aerr)}, nil
	}

	var affected int64
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var derr error
		affected, derr = s.deps.Store.RenameSessionTx(ctx, tx, id, title)
		return derr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.RenameAISessionResponse{Status: ToPB(status.As(werr))}, nil
	}
	if affected == 0 {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "目标已不存在")
		return &pb.RenameAISessionResponse{Status: ToPB(status.NotFound(
			"这场会话已经不在了：%s", id))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"AI 会话改名的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	stored, gerr := s.deps.Store.GetSession(ctx, id)
	if gerr != nil {
		return &pb.RenameAISessionResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.RenameAISessionResponse{Session: toPBAISession(stored), Status: OK()}, nil
}

// DeleteAISession 删除一场会话（**硬删行**：消息随级联删除）。
//
// ⚠️ 这是全平台**唯一不走审计三段式**的写路径 —— 所有者拍板按需求原话执行
// （"删除历史对话……不进安全审计链"，2026-09-27 拍板）：私人的对话历史
// 属于"删掉就好"的数据，与扫描任务、项目变更这类必须可追责的操作不同类。
// 连带多少条消息仍如实回告调用方（确认弹窗靠它把话说全），
// 删除前的会话快照也随之不再产生 —— 这是刻意的，不是漏写。
func (s *aiServer) DeleteAISession(ctx context.Context, req *pb.DeleteAISessionRequest) (*pb.DeleteAISessionResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeleteAISessionResponse{Status: ToPB(status.InvalidArgument("会话编号不能为空"))}, nil
	}
	if _, gerr := s.deps.Store.GetSession(ctx, id); gerr != nil {
		return &pb.DeleteAISessionResponse{Status: ToPB(gerr)}, nil
	}
	msgCount, cerr := s.deps.Store.CountSessionMessages(ctx, id)
	if cerr != nil {
		return &pb.DeleteAISessionResponse{Status: ToPB(cerr)}, nil
	}

	var affected int64
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var derr error
		affected, derr = s.deps.Store.DeleteSessionTx(ctx, tx, id)
		return derr
	})
	if werr != nil {
		return &pb.DeleteAISessionResponse{Status: ToPB(status.As(werr))}, nil
	}
	if affected == 0 {
		// 回读与删除之间它已经不在了（单操作者场景下极少见，但**绝不能报"删除成功"**）。
		return &pb.DeleteAISessionResponse{Status: ToPB(status.NotFound(
			"这场会话已经不在了：%s", id))}, nil
	}
	if s.deps.ExecAuth != nil {
		s.deps.ExecAuth.RevokeSession(id)
	}

	return &pb.DeleteAISessionResponse{DeletedMessages: msgCount, Status: OK()}, nil
}

func (s *aiServer) ListAIMessages(ctx context.Context, req *pb.ListAIMessagesRequest) (*pb.ListAIMessagesResponse, error) {
	sessionID := trimEmpty(req.GetSessionId())
	if sessionID == "" {
		return &pb.ListAIMessagesResponse{Status: ToPB(status.InvalidArgument("会话编号不能为空"))}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 100
	}
	rows, total, err := s.deps.Store.ListMessages(ctx, sessionID, limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListAIMessagesResponse{Status: ToPB(err)}, nil
	}

	sess, serr := s.deps.Store.GetSession(ctx, sessionID)
	if serr != nil {
		return &pb.ListAIMessagesResponse{Status: ToPB(serr)}, nil
	}
	out := &pb.ListAIMessagesResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, msg := range rows {
		pbMsg := toPBAIMessage(msg)
		pbMsg.Citations = toPBCitations(s.resolveStoredCitations(ctx, sess, msg))
		pbMsg.LegacyHistory = sess.LegacyHistory && isLegacyHistoryMessage(msg.CreatedAt, sess.LegacyCutoverAt)
		out.Messages = append(out.Messages, pbMsg)
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}
