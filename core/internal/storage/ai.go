package storage

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// AISessionRow 对应 ai_sessions 表（migrations/sqlite/0019，逐字段对应设计方案 V6.2 §7.3.6）。
type AISessionRow struct {
	ID        string
	ProjectID string // 必填：AI 会话必须绑定项目，创建后不可变更
	Title     string
	Model     string // 对话发生时由核心写入；刚建的会话为空是实话
	TokenUsed int64
	CreatedAt string
	UpdatedAt string
	LegacyHistory  bool   // 隔离改造前历史（不自动进入模型上下文）
	LegacyCutoverAt string // 归入项目的时间；之后的新消息才进入新上下文窗口
}

// AIMessageRow 对应 ai_messages 表（逐字段对应 §7.3.6）。
type AIMessageRow struct {
	ID        string
	SessionID string
	Role      string
	// Content 可能是**摘要**：正文 > 32KB 时只存前 500 字符，全文在 ContentRef
	// 指向的外置文件里。外置动作由写消息的对话主流程执行，本包只如实搬运。
	Content    string
	ContentRef string
	// ToolCalls / RagRefs 是 JSON 文本。结构归对话主流程定，本包只校验
	// "非空时是合法 JSON"（挡手滑写进垃圾字节，不约束语义）。
	ToolCalls string
	RagRefs   string
	Untrusted bool // L3 提示注入防护的判据来源（§5.10.2）
	TokenUsed int64
	// Model 是产生本条回复的模型名；只有 assistant 行非空（迁移 0020）。
	// 会话中途换模型后每条回复各记各的 —— "这一条是谁答的"以它为准。
	Model string
	// Thinking 是本条回复的思考过程（答前先想的那段话，迁移 0021）；
	// 只有 assistant 行可能非空，模型没吐思考就是空 —— 不造假思考。
	Thinking string
	// PromptTokens 是本条回复的输入 token 消耗（迁移 0022）；只有 assistant
	// 行非零 —— 会话级总花费按条折算的另一半账本依据。旧行为 0（当时没记）。
	PromptTokens int64
	AuditSeq     int64 // 关联的审计链序号；0 = 未关联
	CreatedAt    string
}

// AI 消息角色。**唯一出处就是这里**（§7.3.6 的 role 注释）。
const (
	AIMessageRoleUser      = "user"
	AIMessageRoleAssistant = "assistant"
	AIMessageRoleTool      = "tool" // 工具执行结果的回填，不是"AI 说的某句话"
	AIMessageRoleSystem    = "system"
)

var aiMessageRoles = map[string]bool{
	AIMessageRoleUser:      true,
	AIMessageRoleAssistant: true,
	AIMessageRoleTool:      true,
	AIMessageRoleSystem:    true,
}

// ValidAIMessageRole 供服务层在入口处校验（单点强制，调用方传什么不算数）。
func ValidAIMessageRole(code string) bool { return aiMessageRoles[code] }

// AIMessageRoles 列出全部合法角色（顺序固定，供断言与展示用）。
func AIMessageRoles() []string {
	return []string{AIMessageRoleUser, AIMessageRoleAssistant, AIMessageRoleTool, AIMessageRoleSystem}
}

// NewSession 构造一场待建的会话。id 与时间戳在这里生成。
func NewSession(title, projectID string) AISessionRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return AISessionRow{
		ID:        uuid.NewString(),
		ProjectID: strings.TrimSpace(projectID),
		Title:     strings.TrimSpace(title),
		CreatedAt: now,
		UpdatedAt: now,
	}
}

// NewMessage 构造一条待追加的消息。id 与时间戳在这里生成。
//
// 时间戳保留纳秒：同一秒内用户消息与回复必须仍有稳定顺序。真正落账前
// 调用方可以覆盖 `CreatedAt`（AI 回复应在完成时重新取时间）。
func NewMessage(sessionID, role, content string) AIMessageRow {
	return AIMessageRow{
		ID:        uuid.NewString(),
		SessionID: sessionID,
		Role:      role,
		Content:   content,
		CreatedAt: time.Now().UTC().Format(time.RFC3339Nano),
	}
}

const aiSessionSelect = `SELECT id, COALESCE(project_id,''), COALESCE(title,''),
	COALESCE(model,''), token_used, created_at, updated_at,
	COALESCE(legacy_history,0), COALESCE(legacy_cutover_at,'') FROM ai_sessions`

const aiMessageSelect = `SELECT id, session_id, COALESCE(role,''), COALESCE(content,''),
	COALESCE(content_ref,''), COALESCE(tool_calls,''), COALESCE(rag_refs,''),
	untrusted, COALESCE(token_used,0), COALESCE(model,''), COALESCE(thinking,''),
	COALESCE(prompt_tokens,0), COALESCE(audit_seq,0), created_at FROM ai_messages`

// CreateSessionTx 在事务里写入会话（供服务层把业务写入与审计三段式放进同一事务）。
func (s *Store) CreateSessionTx(ctx context.Context, tx *sql.Tx, sess AISessionRow) error {
	projectID, serr := scopeProjectID(ctx, sess.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		sess.ProjectID = projectID
	}
	if strings.TrimSpace(sess.ProjectID) == "" {
		return status.InvalidArgument("AI 会话必须绑定项目")
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?)`,
		sess.ID, nullable(sess.ProjectID), nullable(sess.Title), nullable(sess.Model),
		sess.TokenUsed, sess.CreatedAt, sess.UpdatedAt)
	if err != nil {
		return fmt.Errorf("写入 AI 会话失败: %w", err)
	}
	return nil
}

// CreateSession 自己开事务（仅供内部/测试使用）。
func (s *Store) CreateSession(ctx context.Context, sess AISessionRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateSessionTx(ctx, tx, sess) })
}

// GetSession 按 id 读取。
func (s *Store) GetSession(ctx context.Context, id string) (AISessionRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AISessionRow{}, serr
	}
	query := aiSessionSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row := s.reader.QueryRowContext(ctx, query, args...)
	sess, err := scanSession(row)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AISessionRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AISessionRow{}, status.NotFound("会话不存在：%s", id)
	}
	if err != nil {
		return AISessionRow{}, status.Internal("读取 AI 会话失败: %v", err)
	}
	return sess, nil
}

// ListSessions 列会话，可按项目过滤，keyword 匹配标题。
//
// 排序按**最后活动时间**倒序：会话列表"最近聊过的排最前"（updated_at 随每次
// 追加消息前移，见 AppendMessageTx）。
func (s *Store) ListSessions(ctx context.Context, projectID, keyword string, limit, offset int) ([]AISessionRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	cond := "1=1"
	args := []any{}
	if projectID != "" {
		cond += " AND project_id = ?"
		args = append(args, projectID)
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		cond += " AND title LIKE ?"
		args = append(args, "%"+kw+"%")
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM ai_sessions WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计 AI 会话失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		aiSessionSelect+" WHERE "+cond+" ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询 AI 会话失败: %v", err)
	}
	defer rows.Close()

	var out []AISessionRow
	for rows.Next() {
		sess, err := scanSession(rows)
		if err != nil {
			return nil, 0, status.Internal("解析 AI 会话行失败: %v", err)
		}
		out = append(out, sess)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历 AI 会话失败: %v", err)
	}
	return out, total, nil
}

// RenameSessionTx 改会话标题，并把 updated_at 前移（改名也是活动，列表排序要跟上）。
//
// 返回影响的行数：0 表示会话不存在（调用方据此报 NOT_FOUND，而不是"改名成功"）。
func (s *Store) RenameSessionTx(ctx context.Context, tx *sql.Tx, id, title string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `UPDATE ai_sessions SET title = ?, updated_at = ? WHERE id = ?`
	args := []any{strings.TrimSpace(title), time.Now().UTC().Format(time.RFC3339), id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("改名 AI 会话失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取改名影响行数失败: %w", err)
	}
	return n, nil
}

// CountSessionMessages 统计一场会话的消息条数。
//
// 用途是**删除前的快照**：删会话是硬删（消息级联删除），审计与确认弹窗里
// "会连带删掉多少条消息"只能趁删除前问。
func (s *Store) CountSessionMessages(ctx context.Context, sessionID string) (int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `SELECT COUNT(*) FROM ai_messages m JOIN ai_sessions s ON s.id = m.session_id
		WHERE m.session_id = ?`
	args := []any{sessionID}
	if projectID != "" {
		query += ` AND s.project_id = ?`
		args = append(args, projectID)
	}
	var n int64
	if err := s.reader.QueryRowContext(ctx, query, args...).Scan(&n); err != nil {
		return 0, status.Internal("统计 AI 消息失败: %v", err)
	}
	return n, nil
}

// DeleteSessionTx 在事务里删掉一场会话（消息随 ON DELETE CASCADE 级联删除）。
//
// ⚠️ **是硬删行**。可以这样做而不丢可追溯性：审计链在**独立库**（§7.1），
// 删除动作走审计三段式且留**删除前的快照**（标题 / 消息数）——
// "删的是哪场会话、谁在什么时候删的"仍然答得出来。
//
// 返回删掉的**行数**：0 表示会话不存在（调用方据此报 NOT_FOUND）。
func (s *Store) DeleteSessionTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `DELETE FROM ai_sessions WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("删除 AI 会话失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	return n, nil
}

// AppendMessageTx 在事务里追加一条消息，并在**同一事务**里把会话的
// token 累计与最后活动时间前移。
//
// 为什么两件事必须同事务：账本的两端（消息条数 ↔ 会话的 token_used/updated_at）
// 不一致就是脏数据 —— "会话显示消耗 0 token 但里面明明有回复"。
// 会话不存在时由外键约束拦下（foreign_keys=1）。
func (s *Store) AppendMessageTx(ctx context.Context, tx *sql.Tx, msg AIMessageRow) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	var sessionProject string
	err := tx.QueryRowContext(ctx, `
		SELECT COALESCE(project_id,'') FROM ai_sessions WHERE id = ?`,
		msg.SessionID).Scan(&sessionProject)
	if errors.Is(err, sql.ErrNoRows) || sessionProject == "" ||
		(projectID != "" && sessionProject != projectID) {
		return status.ProjectObjectNotFound("当前项目内不存在")
	}
	if err != nil {
		return fmt.Errorf("校验 AI 消息所属会话失败: %w", err)
	}
	if !ValidAIMessageRole(msg.Role) {
		return status.InvalidArgument(
			"AI 消息角色必须是 %v 之一，收到「%s」", AIMessageRoles(), msg.Role)
	}
	for name, v := range map[string]string{"tool_calls": msg.ToolCalls, "rag_refs": msg.RagRefs} {
		if strings.TrimSpace(v) != "" && !json.Valid([]byte(v)) {
			return status.InvalidArgument("%s 不是合法 JSON", name)
		}
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO ai_messages
		  (id, session_id, role, content, content_ref, tool_calls, rag_refs,
		   untrusted, token_used, model, thinking, prompt_tokens, audit_seq, created_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		msg.ID, msg.SessionID, msg.Role, nullable(msg.Content), nullable(msg.ContentRef),
		nullable(msg.ToolCalls), nullable(msg.RagRefs), boolToInt(msg.Untrusted),
		msg.TokenUsed, nullable(msg.Model), nullable(msg.Thinking),
		nullableInt(msg.PromptTokens), nullableInt(msg.AuditSeq), msg.CreatedAt); err != nil {
		return fmt.Errorf("写入 AI 消息失败: %w", err)
	}
	updateQuery := `UPDATE ai_sessions
		SET token_used = token_used + ?, updated_at = ?
		WHERE id = ?`
	updateArgs := []any{msg.TokenUsed, time.Now().UTC().Format(time.RFC3339), msg.SessionID}
	if projectID != "" {
		updateQuery += ` AND project_id = ?`
		updateArgs = append(updateArgs, projectID)
	}
	if _, err := tx.ExecContext(ctx, updateQuery, updateArgs...); err != nil {
		return fmt.Errorf("更新 AI 会话累计失败: %w", err)
	}
	return nil
}

// AppendMessage 自己开事务（仅供内部/测试使用；对话主流程落地后由它调用）。
func (s *Store) AppendMessage(ctx context.Context, msg AIMessageRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.AppendMessageTx(ctx, tx, msg) })
}

// UpdateSessionModelTx 在同一事务里把"这场对话当前用的模型"写进会话行。
//
// proto 口径（第九批起）：`model` 是**最近一轮答话的模型** —— 每轮 AI 回复
// 落账时覆盖写入（对话内换模型后，头部标签要跟着最新的一次走；
// "每一条是谁答的"由 ai_messages.model 逐条记，不靠这一行）。
// 空 model 直接跳过：没答话就没模型，不冒充。
func (s *Store) UpdateSessionModelTx(ctx context.Context, tx *sql.Tx, sessionID, model string) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	if strings.TrimSpace(model) == "" {
		return nil
	}
	query := `UPDATE ai_sessions SET model = ? WHERE id = ?`
	args := []any{model, sessionID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	if _, err := tx.ExecContext(ctx, query, args...); err != nil {
		return fmt.Errorf("写入 AI 会话模型失败: %w", err)
	}
	return nil
}

// SessionHasUntrusted 报告会话里是否存在带不可信标记的消息（L3 权限降级的跨轮判据）。
//
// 设计 §5.10.2：含不可信内容 → 只允许白名单只读工具。判据来源就是
// `ai_messages.untrusted` 这一列（proto 原文："决定本轮能不能用危险工具"）。
// ⚠️ **一旦出现过就持续成立**：不可信内容即使后来被历史窗口截掉、甚至被
// 当轮上下文忘掉，会话也不自动"解毒" —— 解除降级的方式只有新开会话。
// 这是刻意的 fail-closed：宁可少放行一次，不可多放行一次危险工具。
func (s *Store) SessionHasUntrusted(ctx context.Context, sessionID string) (bool, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT EXISTS(
		SELECT 1 FROM ai_messages m JOIN ai_sessions s ON s.id = m.session_id
		 WHERE m.session_id = ? AND m.untrusted = 1`
	args := []any{sessionID}
	if projectID != "" {
		query += ` AND s.project_id = ?`
		args = append(args, projectID)
	}
	query += `)`
	var exists bool
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(&exists)
	if err != nil {
		return false, fmt.Errorf("查询会话不可信标记失败: %w", err)
	}
	return exists, nil
}

// ListMessages 按会话列消息，按发生顺序升序（对话是按时序读的）。
//
// 会话不存在时返回 NOT_FOUND，而不是"共 0 条" —— **「0 条」和「不存在」是两件事**。
func (s *Store) ListMessages(ctx context.Context, sessionID string, limit, offset int) ([]AIMessageRow, int64, *status.Error) {
	if _, err := s.GetSession(ctx, sessionID); err != nil {
		return nil, 0, err
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM ai_messages WHERE session_id = ?`, sessionID).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计 AI 消息失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 100
	}
	rows, err := s.reader.QueryContext(ctx,
		// rowid 是插入顺序的稳定兜底：历史数据只精确到秒，不能再用随机 UUID
		// 充当同一秒内的排序键（否则重新打开会话时回复可能跑到用户提问前面）。
		aiMessageSelect+` WHERE session_id = ?
		 ORDER BY created_at, rowid LIMIT ? OFFSET ?`,
		sessionID, limit, offset)
	if err != nil {
		return nil, 0, status.Internal("查询 AI 消息失败: %v", err)
	}
	defer rows.Close()

	var out []AIMessageRow
	for rows.Next() {
		msg, err := scanMessage(rows)
		if err != nil {
			return nil, 0, status.Internal("解析 AI 消息行失败: %v", err)
		}
		out = append(out, msg)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历 AI 消息失败: %v", err)
	}
	return out, total, nil
}

// ListRecentMessages 返回最近 limit 条消息，并**按发生顺序升序**返回。
//
// 长对话不能从第一页开始取：会话超过 200 条后，`ListMessages(..., 200, 0)`
// 永远只拿最早 200 条，模型反而看不到最新上下文。这里先用倒序取尾部，
// 再翻回升序，调用方可以继续按"历史是按时序的"消费。
func (s *Store) ListRecentMessages(ctx context.Context, sessionID string, limit int) ([]AIMessageRow, int64, *status.Error) {
	if _, err := s.GetSession(ctx, sessionID); err != nil {
		return nil, 0, err
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM ai_messages WHERE session_id = ?`, sessionID).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计 AI 消息失败: %v", err)
	}
	if limit <= 0 || limit > 200 {
		limit = 100
	}
	rows, err := s.reader.QueryContext(ctx,
		aiMessageSelect+` WHERE session_id = ?
		 ORDER BY created_at DESC, rowid DESC LIMIT ?`,
		sessionID, limit)
	if err != nil {
		return nil, 0, status.Internal("查询最近 AI 消息失败: %v", err)
	}
	defer rows.Close()

	var out []AIMessageRow
	for rows.Next() {
		msg, err := scanMessage(rows)
		if err != nil {
			return nil, 0, status.Internal("解析 AI 消息行失败: %v", err)
		}
		out = append(out, msg)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历 AI 消息失败: %v", err)
	}
	// 倒序读、升序交还：调用方仍按正常对话时序消费。
	for i, j := 0, len(out)-1; i < j; i, j = i+1, j-1 {
		out[i], out[j] = out[j], out[i]
	}
	return out, total, nil
}

// GetMessage 按消息编号读取一条 AI 对话消息。
//
// 能力审计用它验证“这条调用属于哪条原始用户消息”。调用方仍须自行核对
// session_id 与 role —— 这里只提供真实账本行，不替能力入口做权限判断。
func (s *Store) GetMessage(ctx context.Context, id string) (AIMessageRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AIMessageRow{}, serr
	}
	query := aiMessageSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND session_id IN (SELECT id FROM ai_sessions WHERE project_id = ?)`
		args = append(args, projectID)
	}
	msg, err := scanMessage(s.reader.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AIMessageRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AIMessageRow{}, status.NotFound("AI 消息不存在：%s", id)
	}
	if err != nil {
		return AIMessageRow{}, status.Internal("读取 AI 消息失败: %v", err)
	}
	return msg, nil
}

func scanSession(r rowScanner) (AISessionRow, error) {
	var sess AISessionRow
	var legacy int64
	if err := r.Scan(&sess.ID, &sess.ProjectID, &sess.Title, &sess.Model,
		&sess.TokenUsed, &sess.CreatedAt, &sess.UpdatedAt, &legacy, &sess.LegacyCutoverAt); err != nil {
		return AISessionRow{}, err
	}
	sess.LegacyHistory = legacy != 0
	return sess, nil
}

func scanMessage(r rowScanner) (AIMessageRow, error) {
	var msg AIMessageRow
	var untrusted, auditSeq int64
	if err := r.Scan(&msg.ID, &msg.SessionID, &msg.Role, &msg.Content, &msg.ContentRef,
		&msg.ToolCalls, &msg.RagRefs, &untrusted, &msg.TokenUsed, &msg.Model,
		&msg.Thinking, &msg.PromptTokens, &auditSeq, &msg.CreatedAt); err != nil {
		return AIMessageRow{}, err
	}
	msg.Untrusted = untrusted != 0
	msg.AuditSeq = auditSeq
	return msg, nil
}

// ---------------------------------------------------------------- 小工具

// nullableInt 0 写 NULL（"未关联审计链"与"关联了 0 号"是两件事）。
func nullableInt(n int64) any {
	if n == 0 {
		return nil
	}
	return n
}
