package storage

// knowledge.go —— 知识库存储：唯一写者（设计方案 V6.2 §7.3.6 + §7.3.6.1 定稿 DDL）。
//
// ⚠️ 三条结构性口径（改任一条都要先改设计）：
//
//  1. **切片写入只有一条路**：任何往 knowledge_chunks 插行的代码都必须经
//     `WriteChunkTx`（设计 G9"唯一 WriteChunk"）。文档+切片+FTS 索引必须与文档
//     写入同一事务（G-3），半截数据比没有更糟。
//  2. **删除连带**（G-5）：删文档必须同事务删切片 —— 走 `DeleteKnowledgeDocTx`，
//     kb_fts 由触发器连带清（0025 迁移内建的三个触发器）。
//     直写 knowledge_chunks / knowledge_docs 的其它路径都是违规。
//  3. **检索分词 = trigram**（P0-3 裁定）：≥3 字符中英文子串可搜；
//     **<3 字符查询 MATCH 必然空**（trigram 原理性短板，已实测 SQLite 3.53.4），
//     `SearchKnowledge` 对短查询走 LIKE 兜底 —— 调用方不用知道这件事。

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// 知识集合（§6.3.2）。**落库代号唯一出处就是这里**。
//
// R-2 口径：第一批只写 user_notes；technique_knowledge / tool_manual 两个投影
// 集合只由 Payloader 同步链路写入（B3），不开放人工上传。
const (
	KnowledgeCollectionUserNotes = "user_notes"
	// 以下三个 B1 只建表；写入者是后续批的同步链路 / POC 联动，本包不开放。
	KnowledgeCollectionTechnique  = "technique_knowledge"
	KnowledgeCollectionToolManual = "tool_manual"
	KnowledgeCollectionPOC        = "poc_knowledge"
	KnowledgeCollectionFixGuide   = "fix_guide"
	KnowledgeCollectionSystem     = "system_knowledge"
)

// source_type：来源种类。
const (
	KnowledgeSourceFile = "file" // 人工上传（第一批）
	KnowledgeSourceSync = "sync" // Payloader 投影（B3）
)

const KnowledgeTokenizerTrigram = "trigram"

var knowledgeCollections = map[string]bool{
	KnowledgeCollectionUserNotes:  true,
	KnowledgeCollectionTechnique:  true,
	KnowledgeCollectionToolManual: true,
	KnowledgeCollectionPOC:        true,
	KnowledgeCollectionFixGuide:   true,
	KnowledgeCollectionSystem:     true,
}

// ValidKnowledgeCollection 供服务层在入口处校验（单点强制）。
func ValidKnowledgeCollection(code string) bool { return knowledgeCollections[code] }

// KnowledgeDocRow 对应 knowledge_docs 表（0025，逐字段对应 §7.3.6.1 定稿 DDL）。
//
// 可空字段（ProjectID/SourceID/FilePath/Meta）以**空串代表 NULL**：
// 写入时空串落 NULL，读出时 NULL 扫成空串 —— 调用方不需要碰 sql.NullString。
type KnowledgeDocRow struct {
	ID               string
	OwnerKind        string
	ProjectID        string // 仅 project 归属非空；空字符串不代表全局
	LogicalID        string // 平台共享发布版本的稳定逻辑条目
	VersionNo        int64  // 平台共享发布版本号（0 = 非发布版本）
	SystemVersion    string // 系统知识随安装构建确定的版本
	OriginKind       string
	OriginLogicalID  string
	OriginVersionNo  int64
	OriginTitle      string
	OriginDocID      string
	Collection       string
	SourceType       string
	SourceID         string // 空 = 无外部来源 id（人工上传）；投影记录非空且受唯一索引保护
	Title            string
	FilePath         string // 原文相对 APP_DATA_DIR；第一批不落原文文件，恒为空
	ContentHash      string
	ChunkCount       int64
	Meta             string // JSON 文本（R-1：format/标签/平台/难度/来源许可等）
	VectorStatus     string // 第一批恒为 pending（向量第二批）
	RetryCount       int64
	Error            string
	EmbedModel       string
	EmbedDim         int64 // 0 = NULL
	TokenizerVersion string
	UpdatedAt        string
}

// KnowledgeChunkRow 对应 knowledge_chunks 表的一行切片。
type KnowledgeChunkRow struct {
	ID         string // {collection}:{doc_id}:{chunk_index}
	DocID      string
	ChunkIndex int64
	Text       string
	TokenCount int64
}

// KnowledgeHit 是一次检索命中：切片原文 + 它出自哪份文档（§5.9 溯源的最小集）。
// SourceID/Meta 是 B3 投影溯源面：命中项能跳回速查台原条目（I-9）、
// 能上屏出处元数据（R-3：source/license 在 meta JSON 里）。
type KnowledgeHit struct {
	ChunkID       string
	DocID         string
	DocTitle      string
	Collection    string
	SourceType    string
	SourceID      string
	Meta          string
	ChunkIndex    int64
	Text          string
	Rank          float64 // trigram 路 = bm25 分（越小越相关）；LIKE 兜底路 = 0
	OwnerKind     string
	LogicalID     string
	VersionNo     int64
	SystemVersion string
	ContentHash   string
}

// NewKnowledgeDoc 构造一份人工上传的文档行（id / 时间戳由核心生成）。
func NewKnowledgeDoc(collection, sourceType, sourceID, title string) KnowledgeDocRow {
	return KnowledgeDocRow{
		ID:               uuid.NewString(),
		OwnerKind:        "platform",
		Collection:       collection,
		SourceType:       sourceType,
		SourceID:         sourceID,
		Title:            strings.TrimSpace(title),
		VectorStatus:     "pending",
		TokenizerVersion: KnowledgeTokenizerTrigram,
		UpdatedAt:        time.Now().UTC().Format(time.RFC3339),
	}
}

// NewSystemKnowledgeDoc constructs a built-in system knowledge document.
func NewSystemKnowledgeDoc(systemVersion, collection, logicalID, title string) KnowledgeDocRow {
	doc := NewKnowledgeDoc(collection, KnowledgeSourceFile, "", title)
	doc.OwnerKind = "system"
	doc.SystemVersion = systemVersion
	doc.LogicalID = logicalID
	return doc
}

// NewPlatformVersionDoc constructs the immutable document carrier for a
// published platform version. The version row is inserted by the domain layer
// in the same transaction.
func NewPlatformVersionDoc(logicalID string, versionNo int64, collection, title string) KnowledgeDocRow {
	doc := NewKnowledgeDoc(collection, "platform", "", title)
	doc.OwnerKind = "platform"
	doc.LogicalID = logicalID
	doc.VersionNo = versionNo
	return doc
}

func NewProjectKnowledgeDoc(
	projectID, collection, sourceType, sourceID, title string,
) KnowledgeDocRow {
	doc := NewKnowledgeDoc(collection, sourceType, sourceID, title)
	doc.OwnerKind = "project"
	doc.ProjectID = strings.TrimSpace(projectID)
	return doc
}

// ---------------------------------------------------------------------------
// 切片器（§6.3.2 表格 + §7.3.6.1 口径的落地）
// ---------------------------------------------------------------------------

const (
	chunkTargetTokens  = 512 // 目标 512 token
	chunkOverlapTokens = 64  // 重叠 64 token
)

// estimateTokens 估算一段文本的 token 数（§7.3.6.1 口径：CJK 1 字 1 token，
// ASCII 约 4 字符 1 token）。它是**估算**不是精确计数 —— 切片尺寸只需要量级正确。
func estimateTokens(s string) int {
	cjk, other := 0, 0
	for _, r := range s {
		if r >= 0x2E80 { // CJK 部首/汉字/日文假名等宽字符区
			cjk++
		} else {
			other++
		}
	}
	return cjk + (other+3)/4
}

type contentBlock struct {
	text string
	// fenced = 该块是一个 ``` 代码围栏（含起止行）。代码块保护（§6.3.2）：
	// 围栏整体成段、绝不与别的块拼进同一切片，除非它自己超长。
	fenced bool
	// heading = 该块是一个 Markdown 标题（标题感知）：标题必须起新切片，
	// 不与前一段内容同片。
	heading bool
}

// splitBlocks 把文档切成"块"：Markdown 标题起新块（标题感知），``` 围栏整体一块
// （代码块保护），其余按空行分段。
func splitBlocks(content string) []contentBlock {
	lines := strings.Split(content, "\n")
	var blocks []contentBlock
	var buf []string
	flush := func() {
		if t := strings.Trim(strings.Join(buf, "\n"), "\n"); t != "" {
			blocks = append(blocks, contentBlock{text: t})
		}
		buf = buf[:0]
	}
	for i := 0; i < len(lines); i++ {
		line := lines[i]
		trimmed := strings.TrimSpace(line)
		switch {
		case strings.HasPrefix(trimmed, "```"):
			// 代码围栏：先收掉普通段落，然后整段吞到闭围栏为止。
			flush()
			fence := []string{line}
			i++
			for ; i < len(lines); i++ {
				fence = append(fence, lines[i])
				if strings.TrimSpace(lines[i]) == trimmed && len(fence) > 1 {
					break // 闭围栏（与开围栏同标记）
				}
				if strings.TrimSpace(lines[i]) == "```" {
					break
				}
			}
			blocks = append(blocks, contentBlock{text: strings.Join(fence, "\n"), fenced: true})
		case strings.HasPrefix(trimmed, "#"):
			// 标题起新块（标题感知）。
			flush()
			blocks = append(blocks, contentBlock{text: line, heading: true})
		case trimmed == "":
			flush()
		default:
			buf = append(buf, line)
		}
	}
	flush()
	return blocks
}

// ChunkContent 把文档切片：标题感知 + 代码块保护 + 目标 512 token / 重叠 64。
//
// 超长围栏（比目标还大的代码块）按窗口硬切 —— 切了总比没有强，但"绝不切开正常
// 大小的代码块"这条红线不破：只有超长围栏才走硬切。
func ChunkContent(content string) []string {
	blocks := splitBlocks(content)
	var chunks []string
	var cur []string
	curTokens := 0

	appendChunk := func(texts []string) {
		if t := strings.TrimSpace(strings.Join(texts, "\n\n")); t != "" {
			chunks = append(chunks, t)
		}
	}
	overlapTail := func(text string) string {
		// 取上一片尾部约 overlapTokens 的内容拼到下一片开头（§6.3.2 重叠 64）。
		runes := []rune(text)
		want := chunkOverlapTokens * 2 // 粗换算：重叠按"字符窗口"取，宽一点无妨
		if want > len(runes) {
			want = len(runes)
		}
		return string(runes[len(runes)-want:])
	}

	for _, b := range blocks {
		bt := estimateTokens(b.text)
		if b.heading && len(cur) > 0 {
			// 标题必须起新切片（标题感知）：不与前一段内容同片，也不做重叠
			// —— 跨标题重叠会把上一节的内容挂到下一节头上，检索时会串节。
			appendChunk(cur)
			cur, curTokens = nil, 0
		}
		if bt > chunkTargetTokens {
			// 超长块（通常是超长围栏）：先收掉当前片，再把块硬切成 ≤ 目标的窗口。
			appendChunk(cur)
			cur, curTokens = nil, 0
			runes := []rune(b.text)
			// 窗口大小按 token 换算成字符数：CJK 密时 1 token≈1 字，取保守窗口。
			win := chunkTargetTokens
			for start := 0; start < len(runes); {
				end := start + win
				if end > len(runes) {
					end = len(runes)
				}
				piece := string(runes[start:end])
				if start > 0 && chunkOverlapTokens > 0 {
					piece = overlapTail(string(runes[start-chunkOverlapTokens:start])) + "\n" + piece
				}
				chunks = append(chunks, piece)
				start = end
			}
			continue
		}
		if curTokens+bt > chunkTargetTokens && len(cur) > 0 {
			// 装不下了：收片，下一片以重叠开头。
			prev := strings.Join(cur, "\n\n")
			appendChunk(cur)
			cur, curTokens = nil, 0
			if !b.fenced && chunkOverlapTokens > 0 {
				tail := overlapTail(prev)
				cur = append(cur, tail)
				curTokens = estimateTokens(tail)
			}
		}
		cur = append(cur, b.text)
		curTokens += bt
	}
	appendChunk(cur)
	if len(chunks) == 0 && strings.TrimSpace(content) != "" {
		chunks = []string{strings.TrimSpace(content)}
	}
	return chunks
}

// ---------------------------------------------------------------------------
// 写路径（唯一写者）
// ---------------------------------------------------------------------------

// WriteChunkTx 写入一条切片 —— **全仓往 knowledge_chunks 插行的唯一入口**（G-9）。
//
// kb_fts 不在这里写：0025 的触发器盯着 knowledge_chunks（R-4：trigram 口径只监听
// text 一列），切片落行的同时索引自动跟上，且与外层事务同生共死。
func (s *Store) WriteChunkTx(ctx context.Context, tx *sql.Tx, ch KnowledgeChunkRow) error {
	if ch.DocID == "" {
		return status.InvalidArgument("切片缺少所属文档 id")
	}
	if strings.TrimSpace(ch.Text) == "" {
		return status.InvalidArgument("切片原文不能为空")
	}
	if ch.ChunkIndex < 0 {
		return status.InvalidArgument("切片序号不合法：%d", ch.ChunkIndex)
	}
	if ch.TokenCount == 0 {
		ch.TokenCount = int64(estimateTokens(ch.Text))
	}
	if ch.ID == "" {
		return status.InvalidArgument("切片 id 不能为空（{collection}:{doc_id}:{chunk_index}）")
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_chunks (id, doc_id, chunk_index, text, token_count)
		VALUES (?, ?, ?, ?, ?)`,
		ch.ID, ch.DocID, ch.ChunkIndex, ch.Text, nullableInt(ch.TokenCount)); err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("切片已存在：%s（幂等 upsert 之外的重写属违规路径）", ch.ID)
		}
		return fmt.Errorf("写入切片失败: %w", err)
	}
	return nil
}

// CreateKnowledgeDocTx 新建一份文档并连带写入全部切片 —— **必须运行在写事务里**。
// 调用方（服务层）负责审计三段式与本事务的提交/回滚：任一切片失败，整体回滚，
// 不留"文档在、切片丢"的半截状态（G-3）。
func (s *Store) CreateKnowledgeDocTx(ctx context.Context, tx *sql.Tx, doc KnowledgeDocRow, chunkTexts []string) error {
	ownerKind, projectID, serr := catalogOwnership(ctx, doc.OwnerKind, doc.ProjectID)
	if serr != nil {
		return serr
	}
	doc.OwnerKind = ownerKind
	doc.ProjectID = projectID
	if doc.ID == "" {
		return status.InvalidArgument("文档 id 不能为空（由核心生成）")
	}
	if !ValidKnowledgeCollection(doc.Collection) {
		return status.InvalidArgument("知识集合不认识：%s", doc.Collection)
	}
	if strings.TrimSpace(doc.Title) == "" {
		return status.InvalidArgument("文档标题不能为空")
	}
	if doc.ContentHash == "" {
		return status.InvalidArgument("文档缺少内容指纹（content_hash）")
	}
	doc.ChunkCount = int64(len(chunkTexts))
	_, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_docs
		  (id, owner_kind, project_id, logical_id, version_no, system_version,
		   origin_kind, origin_logical_id, origin_version_no, origin_title, origin_doc_id,
		   collection, source_type, source_id, title, file_path,
		   content_hash, chunk_count, meta, vector_status, retry_count, error,
		   embed_model, embed_dim, tokenizer_version, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, NULL, ?, ?)`,
		doc.ID, doc.OwnerKind, nullable(doc.ProjectID), nullable(doc.LogicalID),
		nullableInt(doc.VersionNo), nullable(doc.SystemVersion),
		doc.OriginKind, doc.OriginLogicalID, doc.OriginVersionNo, doc.OriginTitle, doc.OriginDocID,
		doc.Collection, doc.SourceType,
		nullable(doc.SourceID), doc.Title, nullable(doc.FilePath), doc.ContentHash,
		doc.ChunkCount, nullable(doc.Meta), doc.VectorStatus,
		doc.TokenizerVersion, doc.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("同一来源记录只允许一份知识文档（source_type+source_id 已存在）")
		}
		return fmt.Errorf("写入知识文档失败: %w", err)
	}
	for i, text := range chunkTexts {
		ch := KnowledgeChunkRow{
			ID:         fmt.Sprintf("%s:%s:%d", doc.Collection, doc.ID, i),
			DocID:      doc.ID,
			ChunkIndex: int64(i),
			Text:       text,
		}
		if err := s.WriteChunkTx(ctx, tx, ch); err != nil {
			return err
		}
	}
	return nil
}

// DeleteKnowledgeDocTx 删除一份文档并**同事务连带删掉全部切片**（G-5）。
// 返回删除前的标题（删除前快照由服务层取并写审计）。kb_fts 由触发器连带清。
func (s *Store) DeleteKnowledgeDocTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	var ownerKind, ownerProject string
	err := tx.QueryRowContext(ctx, `
		SELECT owner_kind, COALESCE(project_id,'')
		  FROM knowledge_docs WHERE id = ?`, id).
		Scan(&ownerKind, &ownerProject)
	if errors.Is(err, sql.ErrNoRows) {
		return 0, status.NotFound("知识文档不存在：%s", id)
	}
	if err != nil {
		return 0, fmt.Errorf("读取知识文档归属失败: %w", err)
	}
	if resolved, ok := projectscope.FromContext(ctx); ok {
		allowed := false
		switch resolved.Class {
		case projectscope.ClassProject:
			allowed = ownerKind == "project" && ownerProject == resolved.ProjectID
		case projectscope.ClassPlatform:
			allowed = ownerKind == "platform" || ownerKind == "system"
		}
		if !allowed {
			return 0, status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	res, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, id)
	if err != nil {
		return 0, fmt.Errorf("删除切片失败: %w", err)
	}
	n, _ := res.RowsAffected()
	res2, err := tx.ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id = ?`, id)
	if err != nil {
		return 0, fmt.Errorf("删除知识文档失败: %w", err)
	}
	if m, _ := res2.RowsAffected(); m == 0 {
		return 0, status.NotFound("知识文档不存在：%s", id)
	}
	return n, nil
}

// ---------------------------------------------------------------------------
// 读路径
// ---------------------------------------------------------------------------

const knowledgeDocCols = `
  id, owner_kind, COALESCE(project_id,''), COALESCE(logical_id,''), COALESCE(version_no,0),
  COALESCE(system_version,''), COALESCE(origin_kind,''), COALESCE(origin_logical_id,''),
  COALESCE(origin_version_no,0), COALESCE(origin_title,''), COALESCE(origin_doc_id,''),
  collection, source_type, COALESCE(source_id,''),
  title, COALESCE(file_path,''), content_hash, chunk_count, COALESCE(meta,''),
  vector_status, retry_count, COALESCE(error,''), COALESCE(embed_model,''),
  COALESCE(embed_dim,0), tokenizer_version, updated_at`

func scanKnowledgeDoc(row interface{ Scan(...any) error }) (KnowledgeDocRow, error) {
	var d KnowledgeDocRow
	err := row.Scan(&d.ID, &d.OwnerKind, &d.ProjectID, &d.LogicalID, &d.VersionNo,
		&d.SystemVersion, &d.OriginKind, &d.OriginLogicalID, &d.OriginVersionNo,
		&d.OriginTitle, &d.OriginDocID, &d.Collection, &d.SourceType, &d.SourceID,
		&d.Title, &d.FilePath, &d.ContentHash, &d.ChunkCount, &d.Meta,
		&d.VectorStatus, &d.RetryCount, &d.Error, &d.EmbedModel, &d.EmbedDim,
		&d.TokenizerVersion, &d.UpdatedAt)
	return d, err
}

// ListKnowledgeDocs 列文档（updated_at 倒序）。keyword 匹配标题；fileType 匹配
// meta.format（R-1 的 JSON 元数据列）；collection/source_type 不设筛选 ——
// 第一批只有 user_notes 有数据，B3 投影出现后按需再加。
func (s *Store) ListKnowledgeDocs(ctx context.Context, keyword, fileType string, limit, offset int64) ([]KnowledgeDocRow, int64, error) {
	return s.listKnowledgeDocs(ctx, nil, keyword, fileType, limit, offset)
}

// ListKnowledgeDocsScoped 按 AI 会话知识范围列文档：
// 全局文档始终可见；绑定了项目时再加当前项目文档，其他项目私有文档不可见。
// projectID 为空表示“没有项目上下文”，此时只返回全局文档。
func (s *Store) ListKnowledgeDocsScoped(
	ctx context.Context, projectID, keyword, fileType string, limit, offset int64,
) ([]KnowledgeDocRow, int64, error) {
	return s.listKnowledgeDocs(ctx, &projectID, keyword, fileType, limit, offset)
}

func knowledgeScopeFilter(ctx context.Context) (string, []any, *status.Error) {
	return knowledgeScopeFilterFor(ctx, "")
}

// knowledgeAllowedProjectFilter is the single formula for project-visible
// knowledge: current system release ∪ explicitly selected platform versions ∪
// the project's own documents. It never includes unselected platform versions,
// other projects' documents, quarantined rows, or legacy global documents.
func knowledgeAllowedProjectFilter(prefix, projectID string) (string, []any) {
	cond := ` AND (` +
		prefix + `owner_kind = 'system' AND COALESCE(` + prefix + `system_version,'') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1),'') OR ` +
		`(` + prefix + `owner_kind = 'platform' AND EXISTS (` +
		`SELECT 1 FROM knowledge_project_selections s WHERE s.project_id = ? AND s.logical_id = ` + prefix + `logical_id AND s.version_no = ` + prefix + `version_no)) OR ` +
		`(` + prefix + `owner_kind = 'project' AND ` + prefix + `project_id = ?))`
	return cond, []any{projectID, projectID}
}

func knowledgeScopeFilterFor(ctx context.Context, prefix string) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		// Internal maintenance may still scan physical rows, but quarantined
		// unassigned documents never participate in any search/read path.
		return " AND " + prefix + "owner_kind <> 'unassigned'", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return " AND " + prefix + "owner_kind IN ('platform', 'system')", nil, nil
	case projectscope.ClassProject:
		cond, args := knowledgeAllowedProjectFilter(prefix, resolved.ProjectID)
		return cond, args, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效知识访问作用域")
	}
}

func (s *Store) listKnowledgeDocs(
	ctx context.Context, scopeProject *string, keyword, fileType string,
	limit, offset int64,
) ([]KnowledgeDocRow, int64, error) {
	where := " WHERE 1=1"
	var args []any
	if scopeProject != nil {
		projectID, serr := scopeProjectID(ctx, *scopeProject)
		if serr != nil {
			return nil, 0, serr
		}
		if projectID == "" {
			return nil, 0, status.ProjectScopeRequired("知识检索必须绑定项目")
		}
		cond, condArgs := knowledgeAllowedProjectFilter("", projectID)
		where += cond
		args = append(args, condArgs...)
	} else {
		scopeCond, scopeArgs, serr := knowledgeScopeFilter(ctx)
		if serr != nil {
			return nil, 0, serr
		}
		where += scopeCond
		args = append(args, scopeArgs...)
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		where += " AND title LIKE ? ESCAPE '\\'"
		args = append(args, "%"+escapeLike(kw)+"%")
	}
	if fileType != "" {
		where += " AND json_extract(meta, '$.format') = ?"
		args = append(args, fileType)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT count(*) FROM knowledge_docs"+where, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("统计知识文档失败: %w", err)
	}
	if limit <= 0 {
		limit = 200
	}
	q := "SELECT " + knowledgeDocCols + " FROM knowledge_docs" + where +
		" ORDER BY updated_at DESC LIMIT ? OFFSET ?"
	args = append(args, limit, offset)
	rows, err := s.reader.QueryContext(ctx, q, args...)
	if err != nil {
		return nil, 0, fmt.Errorf("列知识文档失败: %w", err)
	}
	defer rows.Close()
	var out []KnowledgeDocRow
	for rows.Next() {
		d, err := scanKnowledgeDoc(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, d)
	}
	return out, total, rows.Err()
}

// GetKnowledgeDoc 读单份文档；不存在报 NOT_FOUND（不返回"看起来像空"的零值）。
func (s *Store) GetKnowledgeDoc(ctx context.Context, id string) (KnowledgeDocRow, error) {
	scopeCond, scopeArgs, serr := knowledgeScopeFilter(ctx)
	if serr != nil {
		return KnowledgeDocRow{}, serr
	}
	d, err := scanKnowledgeDoc(s.reader.QueryRowContext(ctx,
		"SELECT "+knowledgeDocCols+" FROM knowledge_docs WHERE id = ?"+scopeCond,
		append([]any{id}, scopeArgs...)...))
	if err != nil {
		if err == sql.ErrNoRows {
			if _, ok := projectscope.FromContext(ctx); ok {
				return KnowledgeDocRow{}, status.ProjectObjectNotFound("当前项目内不存在")
			}
			return KnowledgeDocRow{}, status.NotFound("知识文档不存在：%s", id)
		}
		return KnowledgeDocRow{}, fmt.Errorf("读知识文档失败: %w", err)
	}
	return d, nil
}

// GetKnowledgeChunks 读一份文档的全部切片（按序）—— 溯源"点开看原文"的取数。
func (s *Store) GetKnowledgeChunks(ctx context.Context, docID string) ([]KnowledgeChunkRow, error) {
	if _, err := s.GetKnowledgeDoc(ctx, docID); err != nil {
		return nil, err
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT id, doc_id, chunk_index, text, COALESCE(token_count,0)
		FROM knowledge_chunks WHERE doc_id = ? ORDER BY chunk_index`, docID)
	if err != nil {
		return nil, fmt.Errorf("读切片失败: %w", err)
	}
	defer rows.Close()
	var out []KnowledgeChunkRow
	for rows.Next() {
		var c KnowledgeChunkRow
		if err := rows.Scan(&c.ID, &c.DocID, &c.ChunkIndex, &c.Text, &c.TokenCount); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

// SearchKnowledge 关键字检索（第一批唯一检索路）：
//   - ≥3 字符：kb_fts trigram MATCH（phrase 引号包裹，含空格/标点的整串子串匹配），
//     按 bm25 相关度排序；
//   - <3 字符：trigram 原理性搜不到（已实测），走 LIKE 兜底全表扫 ——
//     本次量级（千条内切片）成本可忽略，调用方不需要感知这条分岔。
//
// 每条命中都带着"出自哪份文档"（§5.9 溯源），调用方不给就展示不了出处。
func (s *Store) SearchKnowledge(ctx context.Context, keyword string, topK int) ([]KnowledgeHit, error) {
	if topK <= 0 {
		topK = 5
	}
	if topK > 50 {
		topK = 50
	}
	hits, _, err := s.SearchKnowledgePaged(ctx, keyword, topK, 0)
	return hits, err
}

// SearchKnowledgePaged 关键字检索的分页变体（2026-10-04 检索分页批）：
// 返回 [offset, offset+limit) 区间的命中与**命中总数**（total 与排序口径
// 与单页一致：≥3 字符 bm25 序 / 更短 LIKE rowid 序）。
//
//   - limit 上限 **500**：混合检索的融合候选池（AI 侧作用域向量查询取全量候选
//     再 RRF 排序）需要比界面单页（≤50）宽得多的窗口；单查询命中超过 500
//     按池上限如实截断 —— 界面总数与页数都基于它，不虚报也不猜。
//   - 排序加 c.rowid 兜底：bm25 同分时 SQLite 的顺序不保证稳定，分页跨页
//     会"重复/漏条" —— rowid（插入序）做平局裁决，两页之间才有确定的边界。
func (s *Store) SearchKnowledgePaged(ctx context.Context, keyword string, limit, offset int) ([]KnowledgeHit, int, error) {
	return s.searchKnowledgePaged(ctx, keyword, limit, offset, nil)
}

// SearchKnowledgePagedScoped 与 SearchKnowledgePaged 使用同一套分词、排序与
// 分页实现，只额外套上项目范围：全局知识 + 当前项目知识；无项目时只返回全局。
func (s *Store) SearchKnowledgePagedScoped(
	ctx context.Context, projectID, keyword string, limit, offset int,
) ([]KnowledgeHit, int, error) {
	return s.searchKnowledgePaged(ctx, keyword, limit, offset, &projectID)
}

func (s *Store) searchKnowledgePaged(
	ctx context.Context, keyword string, limit, offset int, scopeProject *string,
) ([]KnowledgeHit, int, error) {
	kw := strings.TrimSpace(keyword)
	if kw == "" {
		return nil, 0, status.InvalidArgument("检索关键词不能为空")
	}
	if limit <= 0 {
		limit = 5
	}
	if limit > 500 {
		limit = 500
	}
	if offset < 0 {
		offset = 0
	}
	const hitCols = `
	  c.id, c.doc_id, d.title, d.collection, d.source_type,
	  COALESCE(d.source_id,''), COALESCE(d.meta,''), c.chunk_index, c.text,
	  d.owner_kind, COALESCE(d.logical_id,''), COALESCE(d.version_no,0),
	  COALESCE(d.system_version,''), d.content_hash`
	const hitJoin = `
	  FROM knowledge_chunks c
	  JOIN knowledge_docs d ON d.id = c.doc_id`
	var scopeSQL string
	var scopeArgs []any
	if scopeProject != nil {
		projectID, serr := scopeProjectID(ctx, *scopeProject)
		if serr != nil {
			return nil, 0, serr
		}
		if projectID == "" {
			return nil, 0, status.ProjectScopeRequired("知识检索必须绑定项目")
		}
		scopeSQL, scopeArgs = knowledgeAllowedProjectFilter("d.", projectID)
	} else {
		scopeCond, scopeFilterArgs, serr := knowledgeScopeFilterFor(ctx, "d.")
		if serr != nil {
			return nil, 0, serr
		}
		scopeSQL = scopeCond
		scopeArgs = append(scopeArgs, scopeFilterArgs...)
	}

	if utf8.RuneCountInString(kw) >= 3 {
		phrase := `"` + strings.ReplaceAll(kw, `"`, `""`) + `"`
		var total int
		if err := s.reader.QueryRowContext(ctx,
			`SELECT COUNT(*)
			   FROM kb_fts f
			   JOIN knowledge_chunks c ON c.rowid = f.rowid
			   JOIN knowledge_docs d ON d.id = c.doc_id
			  WHERE kb_fts MATCH ?`+scopeSQL,
			append([]any{phrase}, scopeArgs...)...).Scan(&total); err != nil {
			return nil, 0, fmt.Errorf("知识检索计数失败: %w", err)
		}
		rows, err := s.reader.QueryContext(ctx, `
		  SELECT`+hitCols+`, bm25(kb_fts) AS rank
		  FROM kb_fts f
		  JOIN knowledge_chunks c ON c.rowid = f.rowid
		  JOIN knowledge_docs d ON d.id = c.doc_id
		  WHERE kb_fts MATCH ?`+scopeSQL+`
		  ORDER BY rank, c.rowid
		  LIMIT ? OFFSET ?`,
			append(append([]any{phrase}, scopeArgs...), limit, offset)...)
		if err != nil {
			return nil, 0, fmt.Errorf("知识检索失败: %w", err)
		}
		hits, err := scanHits(rows)
		return hits, total, err
	}

	// 短查询兜底：LIKE 全表扫（escape % 和 _）。
	like := "%" + escapeLike(kw) + "%"
	var total int
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*)`+hitJoin+` WHERE c.text LIKE ? ESCAPE '\'`+scopeSQL,
		append([]any{like}, scopeArgs...)...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("知识检索计数（短查询兜底）失败: %w", err)
	}
	rows, err := s.reader.QueryContext(ctx, `
	  SELECT`+hitCols+`, 0.0 AS rank`+hitJoin+`
	  WHERE c.text LIKE ? ESCAPE '\'`+scopeSQL+`
	  ORDER BY c.rowid
	  LIMIT ? OFFSET ?`,
		append(append([]any{like}, scopeArgs...), limit, offset)...)
	if err != nil {
		return nil, 0, fmt.Errorf("知识检索（短查询兜底）失败: %w", err)
	}
	hits, err := scanHits(rows)
	return hits, total, err
}

func scanHits(rows *sql.Rows) ([]KnowledgeHit, error) {
	defer rows.Close()
	var out []KnowledgeHit
	for rows.Next() {
		var h KnowledgeHit
		if err := rows.Scan(&h.ChunkID, &h.DocID, &h.DocTitle, &h.Collection,
			&h.SourceType, &h.SourceID, &h.Meta, &h.ChunkIndex, &h.Text,
			&h.OwnerKind, &h.LogicalID, &h.VersionNo, &h.SystemVersion, &h.ContentHash, &h.Rank); err != nil {
			return nil, err
		}
		out = append(out, h)
	}
	return out, rows.Err()
}

// escapeLike 转义 LIKE 通配符（配合 ESCAPE '\'）。
func escapeLike(s string) string {
	s = strings.ReplaceAll(s, `\`, `\\`)
	s = strings.ReplaceAll(s, `%`, `\%`)
	return strings.ReplaceAll(s, `_`, `\_`)
}

// ---------------------------------------------------------------------------
// 向量状态（2026-10-03 向量批批次③）。0025 建的列从这批起真推进 ——
// 不再恒 pending；写入口**只有**本文件的 SetKnowledgeDocVectorStatus。
// ---------------------------------------------------------------------------

// vector_status 的取值（0025 定稿 DDL；取值集合是契约，别在调用方即兴造）。
const (
	VectorStatusPending    = "pending"
	VectorStatusInProgress = "in_progress"
	VectorStatusDone       = "done"
	VectorStatusFailed     = "failed"
)

var vectorStatuses = map[string]bool{
	VectorStatusPending: true, VectorStatusInProgress: true,
	VectorStatusDone: true, VectorStatusFailed: true,
}

// KnowledgeCollectionStat 是一个知识集合在当前检索范围内的文档与切片规模。
type KnowledgeCollectionStat struct {
	Collection string
	DocCount   int64
	ChunkCount int64
}

// ListKnowledgeCollectionsScoped 按当前项目的允许知识集合汇总集合。
func (s *Store) ListKnowledgeCollectionsScoped(
	ctx context.Context, projectID string,
) ([]KnowledgeCollectionStat, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	if projectID == "" {
		return []KnowledgeCollectionStat{}, nil
	}
	cond, args := knowledgeAllowedProjectFilter("", projectID)
	rows, err := s.reader.QueryContext(ctx, `
		SELECT collection, COUNT(*), COALESCE(SUM(chunk_count),0)
		  FROM knowledge_docs WHERE 1=1`+cond+`
		 GROUP BY collection ORDER BY collection`, args...)
	if err != nil {
		return nil, fmt.Errorf("汇总知识集合失败: %w", err)
	}
	defer rows.Close()
	out := []KnowledgeCollectionStat{}
	for rows.Next() {
		var r KnowledgeCollectionStat
		if err := rows.Scan(&r.Collection, &r.DocCount, &r.ChunkCount); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

// ListKnowledgeDocIDsScoped 返回当前项目允许集合内的全部文档 id。
func (s *Store) ListKnowledgeDocIDsScoped(ctx context.Context, projectID string) ([]string, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	if projectID == "" {
		return []string{}, nil
	}
	cond, args := knowledgeAllowedProjectFilter("", projectID)
	rows, err := s.reader.QueryContext(ctx, `SELECT id FROM knowledge_docs WHERE 1=1`+cond, args...)
	if err != nil {
		return nil, fmt.Errorf("列当前范围知识文档 id 失败: %w", err)
	}
	defer rows.Close()
	out := []string{}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, err
		}
		out = append(out, id)
	}
	return out, rows.Err()
}

// CountKnowledgeDocsByVectorStatusScoped 只统计当前项目允许集合内的文档。
func (s *Store) CountKnowledgeDocsByVectorStatusScoped(
	ctx context.Context, projectID string,
) (map[string]int64, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	if projectID == "" {
		return map[string]int64{}, nil
	}
	cond, args := knowledgeAllowedProjectFilter("", projectID)
	rows, err := s.reader.QueryContext(ctx, `
		SELECT vector_status, COUNT(*) FROM knowledge_docs WHERE 1=1`+cond+`
		 GROUP BY vector_status`, args...)
	if err != nil {
		return nil, fmt.Errorf("统计当前范围向量状态失败: %w", err)
	}
	defer rows.Close()
	out := map[string]int64{}
	for rows.Next() {
		var st string
		var n int64
		if err := rows.Scan(&st, &n); err != nil {
			return nil, err
		}
		out[st] = n
	}
	return out, rows.Err()
}

// ScopedKnowledgeDocIDs 返回任意允许过滤条件下的文档 id（供作用域向量维护）。
func (s *Store) ListKnowledgeDocIDsForScope(ctx context.Context, projectID string) ([]string, error) {
	return s.ListKnowledgeDocIDsScoped(ctx, projectID)
}

// AllowedKnowledgeDocs 返回当前项目允许集合的完整文档行。
func (s *Store) AllowedKnowledgeDocs(ctx context.Context, projectID string) ([]KnowledgeDocRow, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	if projectID == "" {
		return nil, status.ProjectScopeRequired("知识访问必须绑定项目")
	}
	cond, args := knowledgeAllowedProjectFilter("", projectID)
	rows, err := s.reader.QueryContext(ctx,
		`SELECT `+knowledgeDocCols+` FROM knowledge_docs WHERE 1=1`+cond+` ORDER BY updated_at ASC`, args...)
	if err != nil {
		return nil, fmt.Errorf("列允许知识文档失败: %w", err)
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

// SetKnowledgeDocVectorStatus 推进单份文档的向量状态（状态机唯一写入口）。
//
//   - done 必须带模型指纹（embed_model / embed_dim 落行 —— D-27 第④道界面常驻
//     显示的数据来源）；pending 会清掉旧指纹（内容已变，旧模型的记录不再属实）。
//   - failed 记原因并 retry_count+1；错误文案截断到 500 字符，防脏数据撑爆行。
func (s *Store) SetKnowledgeDocVectorStatus(ctx context.Context, docID, newStatus,
	modelID string, dim int64, errMsg string) error {
	if !vectorStatuses[newStatus] {
		return status.InvalidArgument("向量状态不认识：%q（只认 pending/in_progress/done/failed）", newStatus)
	}
	if strings.TrimSpace(docID) == "" {
		return status.InvalidArgument("doc_id 不能为空")
	}
	var err error
	m := &modelID
	switch newStatus {
	case VectorStatusDone:
		if strings.TrimSpace(modelID) == "" || dim <= 0 {
			return status.InvalidArgument("标 done 必须带模型指纹（model_id / dim）")
		}
		err = s.writeVectorStatus(ctx, docID, newStatus, m, &dim, nil)
	case VectorStatusPending:
		err = s.writeVectorStatus(ctx, docID, newStatus, nil, nil, nil)
	case VectorStatusInProgress:
		err = s.writeVectorStatus(ctx, docID, newStatus, nil, nil, nil)
	case VectorStatusFailed:
		msg := errMsg
		if len(msg) > 500 {
			msg = msg[:500]
		}
		err = s.writeVectorStatus(ctx, docID, newStatus, nil, nil, &msg)
	}
	if err != nil {
		return err
	}
	return nil
}

func (s *Store) writeVectorStatus(ctx context.Context, docID, newStatus string,
	modelID *string, dim *int64, errMsg *string) error {
	q := `UPDATE knowledge_docs SET vector_status=?, error=?, embed_model=?, embed_dim=?,
	      retry_count = retry_count + ? WHERE id=? AND owner_kind <> 'unassigned'`
	retry := int64(0)
	if newStatus == VectorStatusFailed {
		retry = 1
	}
	res, err := s.writer.ExecContext(ctx, q, newStatus, errMsg, modelID, dim, retry, docID)
	if err != nil {
		return fmt.Errorf("推进向量状态失败: %w", err)
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return status.NotFound("知识文档不存在：%s", docID)
	}
	return nil
}

// VectorCollectionRow 是 vector_collections 的一行（索引的模型指纹登记）。
type VectorCollectionRow struct {
	Collection string
	EmbedModel string
	EmbedDim   int64
	DocCount   int64
	ChunkCount int64
	UpdatedAt  string
	ScopeKind  string
	ScopeID    string
	LogicalID  string
	VersionNo  int64
}

// GetVectorCollectionInfo 读集合登记；不存在返回 (nil, nil) ——
// "还没建过索引"与"读失败"是两种事实，调用方必须能分清
// （界面据此如实显示"尚未建立索引"，而不是显示 0 冒充）。
func (s *Store) GetVectorCollectionInfo(ctx context.Context, collection string) (*VectorCollectionRow, error) {
	var r VectorCollectionRow
	err := s.reader.QueryRowContext(ctx,
		`SELECT collection, embed_model, embed_dim, doc_count, chunk_count, updated_at,
		        COALESCE(scope_kind,'legacy'), COALESCE(scope_id,''),
		        COALESCE(logical_id,''), COALESCE(version_no,0)
		   FROM vector_collections WHERE collection = ?`, collection).
		Scan(&r.Collection, &r.EmbedModel, &r.EmbedDim, &r.DocCount, &r.ChunkCount, &r.UpdatedAt,
			&r.ScopeKind, &r.ScopeID, &r.LogicalID, &r.VersionNo)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		return nil, nil
	case err != nil:
		return nil, fmt.Errorf("读向量集合登记失败: %w", err)
	}
	return &r, nil
}
