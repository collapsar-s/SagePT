package storage

// payload_sync.go —— 速查台 → 知识库投影的**单一同步入口**（B3，设计方案 V6.2 §7.3.6.3）。
//
// 口径（《Payloader 方案设计》§3~§4 + 分批设计清单 §四）：
//
//  1. **G-2 单一入口**：速查台主表的每条数据进知识库投影，只能经本文件的
//     SyncPayloadItemToKnowledgeTx / SyncToolCommandToKnowledgeTx —— 种子与导入
//     两条写入路径都走它。全仓禁止绕过它直写投影（INSERT INTO knowledge_docs /
//     knowledge_chunks 只允许出现在本文件与 knowledge.go；端到端有静态断言咬红）。
//  2. **G-3 同一事务**：入口必须运行在调用方的写事务里，主表行与投影文档、切片、
//     FTS 索引同生共死 —— 任一步失败整体回滚，主表那条也不落库（不留半截）。
//  3. **G-4 幂等**：按 (source_type=sync, source_id=item.id) upsert；
//     R-1 部分唯一索引是库层保险。重复同步不产生重复文档、重跑不翻倍。
//  4. **G-6 修改即重写**：投影已存在则复用文档 id（kb_doc_id 稳定），同事务
//     先删旧切片（触发器连带清 kb_fts）再写新切片。
//  5. **L-3**：投影正文是库里存的数据形态（{{目标}} 占位符与样例值）——
//     用户填写的目标值没有任何到达这里的路径。
//
// 集合对照（§7.3.6.3 ①）：payload → technique_knowledge；tool → tool_manual；
// 两者由 collection 区分，source_type 恒为 sync（0025 DDL 定稿代号）。

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// sha256Hex 投影正文的指纹（content_hash；对账用它判"投影漂没漂"）。
func sha256Hex(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

// rowQuerier 让"按来源查文档"在事务内外共用同一条 SQL（tx 与 *sql.DB 都实现它）。
type rowQuerier interface {
	QueryRowContext(ctx context.Context, query string, args ...any) *sql.Row
}

// GetKnowledgeDocBySource 按 (source_type, source_id) 查投影文档（对账与验收用）。
// 没有 → (零值, false, nil)："没同步过"是正常状态，不是错误。
func (s *Store) GetKnowledgeDocBySource(ctx context.Context, sourceType, sourceID string) (KnowledgeDocRow, bool, error) {
	return getKnowledgeDocBySource(s.reader, ctx, sourceType, sourceID)
}

// getKnowledgeDocBySource 按 (source_type, source_id) 查投影文档。
// 没有返回 (零值, false, nil) —— "没同步过"是正常状态，不是错误。
func getKnowledgeDocBySource(q rowQuerier, ctx context.Context, sourceType, sourceID string) (KnowledgeDocRow, bool, error) {
	if strings.TrimSpace(sourceID) == "" {
		return KnowledgeDocRow{}, false, status.InvalidArgument("投影来源 id 不能为空")
	}
	d, err := scanKnowledgeDoc(q.QueryRowContext(ctx,
		`SELECT `+knowledgeDocCols+` FROM knowledge_docs
		  WHERE owner_kind = 'platform' AND source_type = ? AND source_id = ?`,
		sourceType, sourceID))
	if err == sql.ErrNoRows {
		return KnowledgeDocRow{}, false, nil
	}
	if err != nil {
		return KnowledgeDocRow{}, false, fmt.Errorf("按来源查知识文档失败: %w", err)
	}
	return d, true, nil
}

// SyncPayloadItemToKnowledgeTx 把一条 payload 投影进知识库（technique_knowledge）。
// **必须运行在写事务里**（G-3）；幂等（G-4）、改了就重写切片（G-6）。
func (s *Store) SyncPayloadItemToKnowledgeTx(ctx context.Context, tx *sql.Tx, item PayloadItemRow) error {
	if strings.TrimSpace(item.ID) == "" {
		return status.InvalidArgument("载荷条目缺少 id，无法同步投影")
	}
	if strings.TrimSpace(item.Title) == "" {
		return status.InvalidArgument("载荷条目「%s」缺少标题，无法同步投影", item.ID)
	}
	body, err := payloadProjectionBody(item)
	if err != nil {
		return err
	}
	return s.syncProjectionTx(ctx, tx, projectionSpec{
		Collection: KnowledgeCollectionTechnique,
		SourceID:   item.ID,
		Title:      item.Title,
		Body:       body,
		Meta:       payloadProjectionMeta(item),
		MainTable:  "payload_items",
	})
}

// SyncToolCommandToKnowledgeTx 把一个工具投影进知识库（tool_manual）。口径同上。
func (s *Store) SyncToolCommandToKnowledgeTx(ctx context.Context, tx *sql.Tx, item ToolCommandRow) error {
	if strings.TrimSpace(item.ID) == "" {
		return status.InvalidArgument("工具条目缺少 id，无法同步投影")
	}
	if strings.TrimSpace(item.ToolName) == "" {
		return status.InvalidArgument("工具条目缺少工具名，无法同步投影")
	}
	body, err := toolProjectionBody(item)
	if err != nil {
		return err
	}
	return s.syncProjectionTx(ctx, tx, projectionSpec{
		Collection: KnowledgeCollectionToolManual,
		SourceID:   item.ID,
		Title:      item.ToolName,
		Body:       body,
		Meta:       toolProjectionMeta(item),
		MainTable:  "tool_commands",
	})
}

// projectionSpec 是两类主表投影的公共形状（入口函数负责把自己的行翻译成它）。
type projectionSpec struct {
	Collection string // technique_knowledge / tool_manual
	SourceID   string // 主表行 id
	Title      string
	Body       string // 投影正文（Markdown；content_hash 就算它）
	Meta       string // knowledge_docs.meta JSON（R-1：出处与元数据，R-3）
	MainTable  string // payload_items / tool_commands —— 回写 kb_doc_id 的那张表
}

// syncProjectionTx 单一入口的公共实现：查旧投影 → upsert 文档 → 重写切片 →
// 回写主表 kb_doc_id / sync_status。全部发生在调用方的事务里。
func (s *Store) syncProjectionTx(ctx context.Context, tx *sql.Tx, spec projectionSpec) error {
	body := strings.TrimSpace(spec.Body)
	if body == "" {
		return status.InvalidArgument("条目「%s」投影正文为空 —— 空文档切片后什么都不会剩下", spec.Title)
	}
	now := time.Now().UTC().Format(time.RFC3339)
	hash := sha256Hex(body)

	existing, found, err := getKnowledgeDocBySource(tx, ctx, KnowledgeSourceSync, spec.SourceID)
	if err != nil {
		return err
	}
	doc := existing
	if !found {
		doc = NewKnowledgeDoc(spec.Collection, KnowledgeSourceSync, spec.SourceID, spec.Title)
	} else if doc.Collection != spec.Collection {
		return status.Internal("投影文档集合不匹配（%s ≠ %s）：库层数据被绕过单一入口改过", doc.Collection, spec.Collection)
	}
	doc.Title = strings.TrimSpace(spec.Title)
	doc.ContentHash = hash
	doc.Meta = spec.Meta
	doc.UpdatedAt = now

	chunks := ChunkContent(body)
	doc.ChunkCount = int64(len(chunks))

	if found {
		// G-6 修改即重写：先删旧切片（触发器连带清 kb_fts），文档 id 保持不变
		// —— 主表侧的 kb_doc_id 因此永不失效。
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, doc.ID); err != nil {
			return fmt.Errorf("清理旧切片失败: %w", err)
		}
		// 向量态连带（2026-10-03 向量批批次③）：正文变了 = 旧向量作废 ——
		// 状态打回 pending（清旧模型指纹），建索引状态机会重新接手这份文档。
		// 这是「状态表 + 对账」降级里的 SQLite 侧；向量库侧由 Python 对账清理。
		if _, err := tx.ExecContext(ctx, `
			UPDATE knowledge_docs SET title=?, content_hash=?, chunk_count=?, meta=?, updated_at=?,
			  vector_status='pending', error=NULL, embed_model=NULL, embed_dim=NULL
			WHERE id=?`,
			doc.Title, doc.ContentHash, doc.ChunkCount, nullable(doc.Meta), doc.UpdatedAt, doc.ID); err != nil {
			return fmt.Errorf("更新投影文档失败: %w", err)
		}
	} else {
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO knowledge_docs
			  (id, owner_kind, project_id, collection, source_type, source_id, title, file_path,
			   content_hash, chunk_count, meta, vector_status, retry_count, error,
			   embed_model, embed_dim, tokenizer_version, updated_at)
			VALUES (?, 'platform', NULL, ?, ?, ?, ?, NULL, ?, ?, ?, 'pending', 0, NULL, NULL, NULL, ?, ?)`,
			doc.ID, doc.Collection, doc.SourceType, doc.SourceID, doc.Title,
			doc.ContentHash, doc.ChunkCount, nullable(doc.Meta),
			doc.TokenizerVersion, doc.UpdatedAt); err != nil {
			if isUniqueViolation(err) {
				return status.AlreadyExists("同一来源记录只允许一份知识文档（source_type+source_id 已存在）")
			}
			return fmt.Errorf("写入投影文档失败: %w", err)
		}
	}
	for i, text := range chunks {
		if err := s.WriteChunkTx(ctx, tx, KnowledgeChunkRow{
			ID:         fmt.Sprintf("%s:%s:%d", doc.Collection, doc.ID, i),
			DocID:      doc.ID,
			ChunkIndex: int64(i),
			Text:       text,
		}); err != nil {
			return err
		}
	}
	// 回写主表：双向可查（G-7）。行在同一个事务里刚写过，这里必然命中。
	if _, err := tx.ExecContext(ctx,
		`UPDATE `+spec.MainTable+` SET kb_doc_id=?, sync_status=?, updated_at=? WHERE id=?`,
		doc.ID, SyncStatusSynced, now, spec.SourceID); err != nil {
		return fmt.Errorf("回写主表同步状态失败: %w", err)
	}
	return nil
}

// ---------------------------------------------------------------------------
// 投影正文组成（§7.3.6.3 ②：§3.1 口径逐字落地）
// ---------------------------------------------------------------------------

// fenced 把一条命令包进代码围栏 —— 切片器的代码块保护保证命令块绝不切断（§3.3）。
func fenced(cmd string) string {
	return "```\n" + strings.TrimRight(cmd, "\n") + "\n```"
}

// payloadProjectionBody 组 payload 的投影正文：
// 命令内容（执行步骤，命令围栏保护）＋ 语法解析 ＋ 防御说明。
// extra.execution 缺失（手写导入）时回退 content 列原样入正文。
func payloadProjectionBody(item PayloadItemRow) (string, error) {
	extra, _ := jsonFromString(item.Extra)
	var b strings.Builder
	b.WriteString("# " + strings.TrimSpace(item.Title) + "\n")

	steps := jsonList(extra["execution"])
	wrote := false
	var syntax []string
	for _, raw := range steps {
		step, _ := raw.(map[string]any)
		cmd := jsonStr(step["command"])
		if cmd == "" {
			continue
		}
		title := jsonStr(step["title"])
		b.WriteString("\n### " + title + "\n\n" + fenced(cmd) + "\n")
		wrote = true
		for _, braw := range jsonList(step["breakdown"]) {
			bd, _ := braw.(map[string]any)
			part, expl := jsonStr(bd["part"]), jsonStr(bd["explanation"])
			if expl == "" {
				continue
			}
			syntax = append(syntax, "- "+title+" · "+part+"："+expl)
		}
	}
	if !wrote && strings.TrimSpace(item.Content) == "" {
		return "", status.InvalidArgument("载荷条目「%s」没有命令正文，投影会是空文档", item.Title)
	}
	if !wrote {
		b.WriteString("\n" + strings.TrimSpace(item.Content) + "\n")
	}

	if len(syntax) > 0 {
		b.WriteString("\n## 语法解析\n\n" + strings.Join(syntax, "\n") + "\n")
	}
	if tut, _ := extra["tutorial"].(map[string]any); tut != nil {
		if m := jsonStr(tut["mitigation"]); m != "" {
			b.WriteString("\n## 防御说明\n\n" + m + "\n")
		}
	}
	return b.String(), nil
}

// toolProjectionBody 组工具的投影正文：安装命令 ＋ 用法示例（每条命令一小节）＋ 语法解析。
func toolProjectionBody(item ToolCommandRow) (string, error) {
	cmds, err := jsonListField(item.Commands)
	if err != nil {
		return "", status.Internal("工具「%s」的命令 JSON 解析失败：%v", item.ToolName, err)
	}
	var b strings.Builder
	b.WriteString("# " + strings.TrimSpace(item.ToolName) + "\n")
	if install := strings.TrimSpace(item.Install); install != "" {
		b.WriteString("\n## 安装\n\n" + fenced(install) + "\n")
	}
	if len(cmds) == 0 {
		return "", status.InvalidArgument("工具「%s」没有命令条目，投影会是空文档", item.ToolName)
	}
	var syntax []string
	b.WriteString("\n## 用法示例\n")
	for i, raw := range cmds {
		c, _ := raw.(map[string]any)
		cmd := jsonStr(c["command"])
		if cmd == "" {
			continue
		}
		title := jsonStr(c["title"])
		name := fmt.Sprintf("%d. %s", i+1, title)
		b.WriteString("\n### " + name + "\n\n" + fenced(cmd) + "\n")
		for _, braw := range jsonList(c["breakdown"]) {
			bd, _ := braw.(map[string]any)
			part, expl := jsonStr(bd["part"]), jsonStr(bd["explanation"])
			if expl == "" {
				continue
			}
			syntax = append(syntax, "- "+name+" · "+part+"："+expl)
		}
	}
	if len(syntax) > 0 {
		b.WriteString("\n## 语法解析\n\n" + strings.Join(syntax, "\n") + "\n")
	}
	return b.String(), nil
}

// ---------------------------------------------------------------------------
// 投影元数据（R-1 列；R-3 出处随检索结果上屏的数据来源）
// ---------------------------------------------------------------------------

func payloadProjectionMeta(item PayloadItemRow) string {
	extra, _ := jsonFromString(item.Extra)
	meta := map[string]any{
		"kind":         PayloadKindPayload,
		"item_id":      item.ID,
		"category":     item.Category,
		"origin":       item.Origin,
		"source":       jsonStr(extra["source"]),
		"license":      jsonStr(extra["license"]),
		"upstream_url": jsonStr(extra["upstream_url"]),
	}
	if item.ExternalID != "" {
		meta["external_id"] = item.ExternalID
	}
	if sub := jsonStr(extra["subcategory"]); sub != "" {
		meta["subcategory"] = sub
	}
	if item.Platform != "" {
		meta["platform"] = item.Platform
	}
	if item.Difficulty != "" {
		meta["difficulty"] = item.Difficulty
	}
	if tags := jsonListFieldMust(item.Tags); tags != nil {
		meta["tags"] = tags
	}
	return mustJSON(meta)
}

func toolProjectionMeta(item ToolCommandRow) string {
	extra, _ := jsonFromString(item.Extra)
	meta := map[string]any{
		"kind":         PayloadKindTool,
		"item_id":      item.ID,
		"category":     item.Category,
		"origin":       item.Origin,
		"source":       jsonStr(extra["source"]),
		"license":      jsonStr(extra["license"]),
		"upstream_url": jsonStr(extra["upstream_url"]),
	}
	if item.ExternalID != "" {
		meta["external_id"] = item.ExternalID
	}
	if item.Platform != "" {
		meta["platform"] = item.Platform
	}
	return mustJSON(meta)
}

// ---------------------------------------------------------------------------
// 对账比对用的投影指纹（server 层 Reconcile 用；正文组成改变 ⇒ 指纹改变 ⇒ 重写）
// ---------------------------------------------------------------------------

// PayloadProjectionHash 算一条载荷**当前应有**的投影指纹（content_hash 同算法）。
func PayloadProjectionHash(p PayloadItemRow) (string, error) {
	body, err := payloadProjectionBody(p)
	if err != nil {
		return "", err
	}
	return sha256Hex(strings.TrimSpace(body)), nil
}

// ToolProjectionHash 算一个工具当前应有的投影指纹。
func ToolProjectionHash(t ToolCommandRow) (string, error) {
	body, err := toolProjectionBody(t)
	if err != nil {
		return "", err
	}
	return sha256Hex(strings.TrimSpace(body)), nil
}

// ---------------------------------------------------------------------------
// 删除连带（G-5）与对账读路径（§4.4）
// ---------------------------------------------------------------------------

// DeletePayloadItemTx 删一条载荷并**同事务**删它的投影文档与切片（G-5）。
// 投影已不存在则容忍（幂等）——将来任何删除路径都必须走这里，不许只删一边。
func (s *Store) DeletePayloadItemTx(ctx context.Context, tx *sql.Tx, id string) error {
	return s.deleteQuickRefRowTx(ctx, tx, "payload_items", id)
}

// DeleteToolCommandTx 删一个工具并同事务删它的投影文档与切片（G-5）。口径同上。
func (s *Store) DeleteToolCommandTx(ctx context.Context, tx *sql.Tx, id string) error {
	return s.deleteQuickRefRowTx(ctx, tx, "tool_commands", id)
}

func (s *Store) deleteQuickRefRowTx(ctx context.Context, tx *sql.Tx, table, id string) error {
	var docID string
	err := tx.QueryRowContext(ctx,
		`SELECT COALESCE(kb_doc_id,'') FROM `+table+` WHERE id = ?`, id).Scan(&docID)
	if err == sql.ErrNoRows {
		return status.NotFound("速查台条目不存在：%s", id)
	}
	if err != nil {
		return fmt.Errorf("读速查台条目失败: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM `+table+` WHERE id = ?`, id); err != nil {
		return fmt.Errorf("删除速查台条目失败: %w", err)
	}
	if docID != "" {
		if _, err := s.DeleteKnowledgeDocTx(ctx, tx, docID); err != nil {
			if e := status.As(err); e == nil || e.Code != status.CodeNotFound {
				return err // 投影不在是幂等容忍；别的错照常回滚
			}
		}
	}
	return nil
}

// ListOrphanProjectionDocs 对账反向查（§4.4）：source_type=sync 的投影文档里，
// 主表已经没有对应行的那批（collection 与主表一一对应，不跨表误判）。
func (s *Store) ListOrphanProjectionDocs(ctx context.Context) ([]KnowledgeDocRow, error) {
	rows, err := s.reader.QueryContext(ctx, `
		SELECT `+knowledgeDocCols+` FROM knowledge_docs d
		WHERE d.owner_kind = 'platform'
		  AND d.source_type = 'sync' AND COALESCE(d.source_id,'') <> '' AND (
		  (d.collection = '`+KnowledgeCollectionTechnique+`'
		    AND NOT EXISTS (SELECT 1 FROM payload_items p WHERE p.id = d.source_id))
		  OR
		  (d.collection = '`+KnowledgeCollectionToolManual+`'
		    AND NOT EXISTS (SELECT 1 FROM tool_commands t WHERE t.id = d.source_id)))`)
	if err != nil {
		return nil, fmt.Errorf("查孤儿投影失败: %w", err)
	}
	defer rows.Close()
	var out []KnowledgeDocRow
	for rows.Next() {
		d, err := scanKnowledgeDoc(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, d)
	}
	return out, rows.Err()
}

// AllPayloadItemsForSync 对账正向查：主表全量（对账要算每条的投影指纹，得拿全列）。
func (s *Store) AllPayloadItemsForSync(ctx context.Context) ([]PayloadItemRow, error) {
	rows, err := s.reader.QueryContext(ctx, `
		SELECT id, COALESCE(external_id,''), title, category, COALESCE(tags,''),
		  COALESCE(platform,''), COALESCE(difficulty,''), content,
		  COALESCE(waf_variants,'[]'), COALESCE(extra,''), origin,
		  COALESCE(kb_doc_id,''), sync_status, created_at, updated_at
		FROM payload_items ORDER BY id`)
	return scanPayloadRows(rows, err)
}

// AllToolCommandsForSync 对账正向查：工具主表全量。
func (s *Store) AllToolCommandsForSync(ctx context.Context) ([]ToolCommandRow, error) {
	rows, err := s.reader.QueryContext(ctx, `
		SELECT id, COALESCE(external_id,''), tool_name, category, COALESCE(platform,''),
		  COALESCE(install,''), COALESCE(commands,'[]'), COALESCE(refs,'[]'),
		  COALESCE(extra,''), origin, COALESCE(kb_doc_id,''), sync_status,
		  created_at, updated_at
		FROM tool_commands ORDER BY id`)
	if err != nil {
		return nil, fmt.Errorf("列工具主表失败: %w", err)
	}
	defer rows.Close()
	var out []ToolCommandRow
	for rows.Next() {
		var d ToolCommandRow
		if err := rows.Scan(&d.ID, &d.ExternalID, &d.ToolName, &d.Category, &d.Platform,
			&d.Install, &d.Commands, &d.Refs, &d.Extra, &d.Origin, &d.KBDocID,
			&d.SyncStatus, &d.CreatedAt, &d.UpdatedAt); err != nil {
			return nil, err
		}
		out = append(out, d)
	}
	return out, rows.Err()
}

func scanPayloadRows(rows *sql.Rows, err error) ([]PayloadItemRow, error) {
	if err != nil {
		return nil, fmt.Errorf("列载荷主表失败: %w", err)
	}
	defer rows.Close()
	var out []PayloadItemRow
	for rows.Next() {
		var d PayloadItemRow
		if err := rows.Scan(&d.ID, &d.ExternalID, &d.Title, &d.Category, &d.Tags,
			&d.Platform, &d.Difficulty, &d.Content, &d.WAFVariants, &d.Extra,
			&d.Origin, &d.KBDocID, &d.SyncStatus, &d.CreatedAt, &d.UpdatedAt); err != nil {
			return nil, err
		}
		d.SubCategory = jsonStringField(d.Extra, "subcategory")
		out = append(out, d)
	}
	return out, rows.Err()
}

// ---------------------------------------------------------------------------
// 小工具：JSON 的"宽容读"（库里的是自己写路径产的数据，缺字段按空处理）
// ---------------------------------------------------------------------------

func jsonFromString(raw string) (map[string]any, error) {
	if strings.TrimSpace(raw) == "" {
		return map[string]any{}, nil
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(raw), &m); err != nil {
		return map[string]any{}, err
	}
	return m, nil
}

func jsonListField(raw string) ([]any, error) {
	if strings.TrimSpace(raw) == "" {
		return nil, nil
	}
	var l []any
	if err := json.Unmarshal([]byte(raw), &l); err != nil {
		return nil, err
	}
	return l, nil
}

// jsonListFieldMust 是宽容版：解析失败按空列表处理（读路径不因脏数据炸）。
func jsonListFieldMust(raw string) []any {
	l, _ := jsonListField(raw)
	return l
}

func jsonList(v any) []any {
	l, _ := v.([]any)
	return l
}

func jsonStr(v any) string {
	s, _ := v.(string)
	return strings.TrimSpace(s)
}

func mustJSON(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		return ""
	}
	return string(b)
}
