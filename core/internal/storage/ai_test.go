package storage

import (
	"context"
	"database/sql"
	"testing"
	"time"
)

// tsOffset 相对当前 UTC 时刻取 RFC3339 时间戳。
//
// ⚠️ 不写死日期：AppendMessageTx / RenameSessionTx 落的是真实时钟的 now()，
// 假如测试里的"假时间"落在未来，now() 反而更早，排序与"前移"断言全反
// （Python 侧 test_api_provider 修过的"日期漂移"是同一类病）。
func tsOffset(d time.Duration) string {
	return time.Now().UTC().Add(d).Format(time.RFC3339)
}

func newBoundTestSession(t *testing.T, s *Store, title string) AISessionRow {
	t.Helper()
	project := mustProject(t, s, "会话项目-"+title)
	return NewSession(title, project.ID)
}

// AI 对话账本的竖切最短路（存储层）：建会话 → 追加消息 → 读回来逐字段一致。
//
// 顺带验会话侧的**累计**：token_used 是各条消息之和、updated_at 随追加前移 ——
// 这两处不一致就是脏数据（"会话显示 0 token 但里面有回复"），所以放在同一条
// 竖切里验（AppendMessageTx 把两件事锁在同一个事务里）。
func TestAISessionMessageRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "外网资产分析")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}

	m1 := NewMessage(sess.ID, AIMessageRoleUser, "当前项目有多少高危漏洞？")
	m1.CreatedAt = tsOffset(-2 * time.Second)
	m2 := NewMessage(sess.ID, AIMessageRoleAssistant, "共 3 条高危漏洞。")
	m2.CreatedAt = tsOffset(-1 * time.Second)
	m2.TokenUsed = 1200
	m2.Untrusted = true
	m2.AuditSeq = 42
	m2.ToolCalls = `[{"tool":"vuln_list","args":{"severity":"high"}}]`
	for _, m := range []AIMessageRow{m1, m2} {
		if err := s.AppendMessage(ctx, m); err != nil {
			t.Fatalf("追加消息失败: %v", err)
		}
	}

	// 时间戳在测试里是显式给定的，这里只验"读回来按发生顺序"
	rows, total, err := s.ListMessages(ctx, sess.ID, 0, 0)
	if err != nil {
		t.Fatalf("读消息失败: %v", err)
	}
	if total != 2 || len(rows) != 2 {
		t.Fatalf("应有 2 条消息，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].Role != AIMessageRoleUser || rows[0].Content != m1.Content {
		t.Fatalf("第一条消息回读不一致: %+v", rows[0])
	}
	got := rows[1]
	if got.Role != AIMessageRoleAssistant || !got.Untrusted ||
		got.TokenUsed != 1200 || got.AuditSeq != 42 ||
		got.ToolCalls != m2.ToolCalls || got.CreatedAt != m2.CreatedAt {
		t.Fatalf("助手消息回读不一致: %+v", got)
	}

	after, err := s.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("回读会话失败: %v", err)
	}
	if after.TokenUsed != 1200 {
		t.Fatalf("会话 token 累计应为 1200（各条消息之和），实际 %d", after.TokenUsed)
	}
	if after.UpdatedAt < m2.CreatedAt {
		t.Fatalf("追加消息后 updated_at 应前移：updated_at=%s 消息=%s", after.UpdatedAt, m2.CreatedAt)
	}
}

func TestGetMessageReturnsRealLedgerRow(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	sess := newBoundTestSession(t, s, "消息关联")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	msg := NewMessage(sess.ID, AIMessageRoleUser, "查看当前项目资产")
	if err := s.AppendMessage(ctx, msg); err != nil {
		t.Fatalf("追加消息失败: %v", err)
	}
	got, err := s.GetMessage(ctx, msg.ID)
	if err != nil {
		t.Fatalf("读取消息失败: %v", err)
	}
	if got.ID != msg.ID || got.SessionID != sess.ID ||
		got.Role != AIMessageRoleUser || got.Content != msg.Content {
		t.Fatalf("消息回读不一致: %+v", got)
	}
	if _, err := s.GetMessage(ctx, "msg-missing"); err == nil ||
		err.Code != "NOT_FOUND" {
		t.Fatalf("不存在的消息应返回 NOT_FOUND，实际 %+v", err)
	}
}

// 长会话取历史必须从尾部取，再按时间升序交还；否则超过 200 条后模型永远
// 看到最早的消息，最新上下文反而丢了。
func TestListRecentMessagesReturnsTailInChronologicalOrder(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "长会话")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	for i, content := range []string{"m0", "m1", "m2", "m3", "m4"} {
		m := NewMessage(sess.ID, AIMessageRoleUser, content)
		m.CreatedAt = tsOffset(time.Duration(i) * time.Second)
		if err := s.AppendMessage(ctx, m); err != nil {
			t.Fatalf("追加消息失败: %v", err)
		}
	}

	rows, total, err := s.ListRecentMessages(ctx, sess.ID, 2)
	if err != nil {
		t.Fatalf("读最近消息失败: %v", err)
	}
	if total != 5 || len(rows) != 2 {
		t.Fatalf("应回读 total=5 / rows=2，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].Content != "m3" || rows[1].Content != "m4" {
		t.Fatalf("最近窗口应按时间升序返回 m3,m4，实际 %q,%q",
			rows[0].Content, rows[1].Content)
	}
}

// 同一秒内写入的消息必须按**真实插入顺序**读回。
// 旧实现用随机 UUID 作为 created_at 的次级排序键，重新打开会话时 AI 回复
// 会偶发跑到用户提问上方。这里故意让 assistant 的 UUID 字典序更小。
func TestAIMessagesSameSecondKeepInsertionOrder(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	sess := newBoundTestSession(t, s, "同秒消息顺序")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	at := time.Now().UTC().Format(time.RFC3339)
	user := NewMessage(sess.ID, AIMessageRoleUser, "我的提问")
	user.ID = "zz-user"
	user.CreatedAt = at
	assistant := NewMessage(sess.ID, AIMessageRoleAssistant, "AI 回复")
	assistant.ID = "aa-assistant"
	assistant.CreatedAt = at

	for _, msg := range []AIMessageRow{user, assistant} {
		if err := s.AppendMessage(ctx, msg); err != nil {
			t.Fatalf("追加消息失败: %v", err)
		}
	}

	rows, _, err := s.ListMessages(ctx, sess.ID, 0, 0)
	if err != nil || len(rows) != 2 {
		t.Fatalf("读取消息失败: len=%d err=%v", len(rows), err)
	}
	if rows[0].ID != user.ID || rows[1].ID != assistant.ID {
		t.Fatalf("同秒消息必须按插入顺序返回，实际 %s, %s",
			rows[0].ID, rows[1].ID)
	}
	recent, _, rerr := s.ListRecentMessages(ctx, sess.ID, 2)
	if rerr != nil || len(recent) != 2 ||
		recent[0].ID != user.ID || recent[1].ID != assistant.ID {
		t.Fatalf("最近窗口也必须按插入顺序返回: %+v err=%v", recent, rerr)
	}
}

// 角色白名单在**存储层**也拦：写消息的调用方传什么不算数（单点强制在核心）。
func TestAppendMessageRejectsUnknownRole(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "角色校验")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	for _, bad := range []string{"", "Admin", "bot", "AI"} {
		m := NewMessage(sess.ID, bad, "x")
		if err := s.AppendMessage(ctx, m); err == nil {
			t.Fatalf("角色「%s」应当被拒绝，实际通过了", bad)
		}
	}
	// 合法的四个角色必须全部通过（白名单别把合法值挡在门外）
	for i, role := range AIMessageRoles() {
		m := NewMessage(sess.ID, role, "x")
		m.CreatedAt = time.Now().UTC().Format(time.RFC3339)
		m.TokenUsed = int64(i) // 避免同秒排序歧义不影响本用例，仅区分消息
		if err := s.AppendMessage(ctx, m); err != nil {
			t.Fatalf("合法角色「%s」被误拒: %v", role, err)
		}
	}
}

// tool_calls / rag_refs 是 JSON 列：非空就必须是合法 JSON ——
// 垃圾字节进了库，将来对话回放与界面渲染都会在各自的地方炸。
func TestAppendMessageRejectsInvalidJSON(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "JSON 校验")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	m := NewMessage(sess.ID, AIMessageRoleAssistant, "x")
	m.ToolCalls = `不是json`
	if err := s.AppendMessage(ctx, m); err == nil {
		t.Fatalf("tool_calls 塞垃圾字节应当被拒绝，实际通过了")
	}
	m2 := NewMessage(sess.ID, AIMessageRoleAssistant, "x")
	m2.RagRefs = `{"不是":"数组"}` // 合法 JSON 即可通过：结构归对话主流程管
	if err := s.AppendMessage(ctx, m2); err != nil {
		t.Fatalf("合法 JSON 被误拒: %v", err)
	}
}

// 「0 条」和「不存在」是两件事：读一场**不存在**的会话的消息要报 NOT_FOUND，
// 不能返回空的"共 0 条"（那会让界面把"会话没了"显示成"空对话"）。
func TestListMessagesOfMissingSessionIsNotFound(t *testing.T) {
	s := openTestStore(t)
	if _, _, err := s.ListMessages(context.Background(), "不存在的会话", 0, 0); err == nil {
		t.Fatalf("不存在的会话应报 NOT_FOUND，而不是空的「共 0 条」")
	}
}

// 改名与删除的基本盘：改名换标题且 updated_at 前移；删除是硬删，
// 消息级联消失、会话本身 NOT_FOUND。
func TestAISessionRenameAndDeleteCascade(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "旧标题")
	sess.UpdatedAt = tsOffset(-4 * time.Hour)
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	m := NewMessage(sess.ID, AIMessageRoleUser, "在吗")
	m.CreatedAt = tsOffset(-1 * time.Second)
	if err := s.AppendMessage(ctx, m); err != nil {
		t.Fatalf("追加消息失败: %v", err)
	}
	if n, err := s.CountSessionMessages(ctx, sess.ID); err != nil || n != 1 {
		t.Fatalf("删除前应统计到 1 条消息，实际 n=%d err=%v", n, err)
	}

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, err := s.RenameSessionTx(ctx, tx, sess.ID, "新标题")
		if err != nil {
			return err
		}
		if n != 1 {
			t.Fatalf("改名应影响 1 行，实际 %d", n)
		}
		return nil
	}); err != nil {
		t.Fatalf("改名失败: %v", err)
	}
	renamed, err := s.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("回读会话失败: %v", err)
	}
	if renamed.Title != "新标题" || renamed.UpdatedAt <= sess.UpdatedAt {
		t.Fatalf("改名后标题/活动时间不对: %+v（改名前 updated_at=%s）", renamed, sess.UpdatedAt)
	}

	var affected int64
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var derr error
		affected, derr = s.DeleteSessionTx(ctx, tx, sess.ID)
		return derr
	}); err != nil {
		t.Fatalf("删除失败: %v", err)
	}
	if affected != 1 {
		t.Fatalf("删除应影响 1 行，实际 %d", affected)
	}
	if _, err := s.GetSession(ctx, sess.ID); err == nil {
		t.Fatalf("删除后 GetSession 应报 NOT_FOUND")
	}
	if _, _, err := s.ListMessages(ctx, sess.ID, 0, 0); err == nil {
		t.Fatalf("删除后消息应随会话一起消失（级联删除），实际还能读出来")
	}
	// 删第二条：0 行，不存在不能报成"删除成功"
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, derr := s.DeleteSessionTx(ctx, tx, sess.ID)
		affected = n
		return derr
	}); err != nil {
		t.Fatalf("重复删除不应报错: %v", err)
	}
	if affected != 0 {
		t.Fatalf("重复删除应影响 0 行，实际 %d", affected)
	}
}

// 会话列表按**最后活动**倒序：刚聊过的排最前（哪怕它建得更早）。
// 时间戳在测试里显式给定（RFC3339 秒级精度 + 真实时钟会撞同一秒，排序断言会闪）。
func TestListSessionsOrderByUpdatedAt(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	old := newBoundTestSession(t, s, "先建的")
	old.CreatedAt = tsOffset(-8 * time.Hour)
	old.UpdatedAt = old.CreatedAt
	recent := newBoundTestSession(t, s, "后建的")
	recent.CreatedAt = tsOffset(-4 * time.Hour)
	recent.UpdatedAt = recent.CreatedAt
	for _, sess := range []AISessionRow{old, recent} {
		if err := s.CreateSession(ctx, sess); err != nil {
			t.Fatalf("建会话失败: %v", err)
		}
	}
	m := NewMessage(old.ID, AIMessageRoleUser, "我又回来了")
	m.CreatedAt = tsOffset(-1 * time.Second)
	if err := s.AppendMessage(ctx, m); err != nil {
		t.Fatalf("追加消息失败: %v", err)
	}

	rows, total, err := s.ListSessions(ctx, "", "", 0, 0)
	if err != nil {
		t.Fatalf("列会话失败: %v", err)
	}
	if total != 2 || len(rows) != 2 {
		t.Fatalf("应有 2 场会话，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].ID != old.ID {
		t.Fatalf("刚活动过的会话应排最前：第一应是「先建的」，实际「%s」", rows[0].Title)
	}

	// 按项目过滤 + 关键词过滤的口径
	p := mustProject(t, s, "有项目的会话")
	bound := NewSession("项目内对话", p.ID)
	if err := s.CreateSession(ctx, bound); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}
	if rows, total, err := s.ListSessions(ctx, p.ID, "", 0, 0); err != nil ||
		total != 1 || len(rows) != 1 || rows[0].ID != bound.ID {
		t.Fatalf("按项目过滤应为 1 场，实际 total=%d rows=%v err=%v", total, rows, err)
	}
	if _, total, err := s.ListSessions(ctx, "", "先建", 0, 0); err != nil || total != 1 {
		t.Fatalf("按标题关键词应命中 1 场，实际 total=%d err=%v", total, err)
	}
}

// 会话模型"最新答话为准"（第九批起）：对话内换模型后，会话行的模型跟着
// 最近一轮走 —— 每一条是谁答的由 ai_messages.model 逐条记，这行只是"当前"。
// 空 model 不写（没答话就没模型）。旧口径"首写为准"已随对话内换模型作废。
func TestUpdateSessionModelLatestWriteWins(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "模型回填")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateSessionModelTx(ctx, tx, sess.ID, "deepseek-flash")
	}); err != nil {
		t.Fatalf("首写模型失败: %v", err)
	}
	// 第二轮换了模型 —— 覆盖（第九批口径：model = 最近一轮答话的模型）
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateSessionModelTx(ctx, tx, sess.ID, "另一个模型")
	}); err != nil {
		t.Fatalf("二次写模型失败: %v", err)
	}
	// 空 model：直接跳过（不把会话行抹成空）
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateSessionModelTx(ctx, tx, sess.ID, "")
	}); err != nil {
		t.Fatalf("空模型写入应无副作用: %v", err)
	}

	got, gerr := s.GetSession(ctx, sess.ID)
	if gerr != nil {
		t.Fatalf("回读会话失败: %v", gerr)
	}
	if got.Model != "另一个模型" {
		t.Fatalf("会话模型应保持最新答话的 另一个模型，实际 %q", got.Model)
	}
}

// 消息行逐条记模型（迁移 0020）：assistant 行带上 model，user 行不写；
// 会话不存在时由外键拦下这条不变量也顺带覆盖。
func TestAppendMessageKeepsPerMessageModel(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "逐条模型")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}

	userMsg := NewMessage(sess.ID, AIMessageRoleUser, "你好")
	replyA := NewMessage(sess.ID, AIMessageRoleAssistant, "第一段由 A 答")
	replyA.Model = "model-a"
	replyB := NewMessage(sess.ID, AIMessageRoleAssistant, "换模型后由 B 答")
	replyB.Model = "model-b"
	for _, msg := range []AIMessageRow{userMsg, replyA, replyB} {
		if err := s.AppendMessage(ctx, msg); err != nil {
			t.Fatalf("追加消息失败: %v", err)
		}
	}

	rows, _, serr := s.ListMessages(ctx, sess.ID, 100, 0)
	if serr != nil {
		t.Fatalf("读消息失败: %v", serr)
	}
	if len(rows) != 3 {
		t.Fatalf("应有 3 条消息，实际 %d", len(rows))
	}
	// ⚠️ 同秒落账时行序按 id（UUID）不稳定（与 TestSessionRoundtrip 同款注意），
	//    按内容找，不按位置。
	byContent := map[string]AIMessageRow{}
	for _, row := range rows {
		byContent[row.Content] = row
	}
	if m := byContent["你好"].Model; m != "" {
		t.Fatalf("user 行不该有模型，实际 %q", m)
	}
	if m := byContent["第一段由 A 答"].Model; m != "model-a" {
		t.Fatalf("assistant 行应记 model-a，实际 %q", m)
	}
	if m := byContent["换模型后由 B 答"].Model; m != "model-b" {
		t.Fatalf("换模型后的 assistant 行应记 model-b，实际 %q", m)
	}
}

// 思考过程随回复行落账（第十一批·迁移 0021）：assistant 行存 thinking，
// user 行为空；模型没吐思考就是空串 —— 不造假思考。
func TestAppendMessageKeepsThinking(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess := newBoundTestSession(t, s, "思考落账")
	if err := s.CreateSession(ctx, sess); err != nil {
		t.Fatalf("建会话失败: %v", err)
	}

	reply := NewMessage(sess.ID, AIMessageRoleAssistant, "答案是 3 个资产")
	reply.Thinking = "先查资产清单……\n\n再数一遍……"
	if err := s.AppendMessage(ctx, reply); err != nil {
		t.Fatalf("追加回复失败: %v", err)
	}
	plain := NewMessage(sess.ID, AIMessageRoleAssistant, "没有思考的回复")
	if err := s.AppendMessage(ctx, plain); err != nil {
		t.Fatalf("追加回复失败: %v", err)
	}

	rows, _, serr := s.ListMessages(ctx, sess.ID, 100, 0)
	if serr != nil {
		t.Fatalf("读消息失败: %v", serr)
	}
	byContent := map[string]AIMessageRow{}
	for _, row := range rows {
		byContent[row.Content] = row
	}
	if got := byContent["答案是 3 个资产"].Thinking; got != "先查资产清单……\n\n再数一遍……" {
		t.Fatalf("思考应随回复行落账，实际 %q", got)
	}
	if got := byContent["没有思考的回复"].Thinking; got != "" {
		t.Fatalf("没吐思考的回复不该有思考，实际 %q", got)
	}
}
