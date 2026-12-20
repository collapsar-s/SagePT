package storage

// payload.go —— 速查台主表（payload_items / tool_commands）唯一写者。
//
// 口径（设计方案 V6.2 §7.3.6.1 DDL + §7.3.6.2 B2 补章）：
//
//  1. 这两张表是「Payload 速查」页签的"主"，知识库是它的"投影"（P-1）。
//     写入者只有两个：B2 导入（含预置种子）与 B3 同步链路 —— 全部走本文件的
//     Upsert*Tx 入口，幂等键是 external_id（部分唯一索引 idx_payload_ext /
//     idx_tool_cmd_ext 是库层保险）。
//  2. **L-2**：与「工具与集成」的已登记工具是同名不同物 —— 这两张表的数据
//     永不写入 tools 相关表，反之亦然。
//  3. **L-3**：命令文本里只有 {{目标}} 占位符与样例值；用户填写的目标值只在
//     界面内存，任何写路径都不可能收到它（proto 契约里没有这个字段）。
//  4. WAF 变体只留主表（waf_variants JSON），不进投影正文（B3 取 content）。

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// origin：条目来源。
const (
	PayloadOriginImport = "import" // 界面导入（B2 RPC）
	PayloadOriginPreset = "preset" // 随程序预置的样例（SeedPayloadSamples）
)

// sync_status：投影同步状态（B3 起有值；B2 恒为 pending——如实状态，不是"坏"）。
const (
	SyncStatusPending = "pending"
	SyncStatusSynced  = "synced"
	SyncStatusFailed  = "failed"
)

// 速查台两类主表的 kind 代号（RPC 与界面共用；中文名由界面翻译）。
const (
	PayloadKindPayload = "payload" // Payload 子页签（payload_items）
	PayloadKindTool    = "tool"    // 工具命令子页签（tool_commands）
)

// PayloadItemRow 对应 payload_items 表（0025）。可空字段以空串代表 NULL。
//
// SubCategory 不是列 —— 它在 extra JSON 里（$.subcategory），读路径展开成
// 独立字段方便调用方；写路径原样存 extra。
type PayloadItemRow struct {
	ID          string
	ExternalID  string // 来源系统侧唯一键；空 = 无（仍可导入，不参与幂等合并）
	Title       string
	Category    string // 顶级分类（zh）
	SubCategory string // 子分类（从 extra JSON 读出；写路径忽略此字段）
	Tags        string // JSON 数组
	Platform    string // all / windows / linux / 逗号组合
	Difficulty  string // beginner / intermediate / advanced（部分条目才有）
	Content     string // 普通模式命令正文（步骤标题+命令，搜索与 B3 投影吃这一列）
	WAFVariants string // JSON 数组：[{title, command, description, platform}]
	Extra       string // JSON：语法解析/攻击链/教程/防御/出处(source/license/upstream)/default_target
	Origin      string // import / preset
	KBDocID     string // 投影文档 id；空 = 未同步（B2 恒空）
	SyncStatus  string // pending / synced / failed
	CreatedAt   string
	UpdatedAt   string
}

// ToolCommandRow 对应 tool_commands 表（0025）——一行 = 一个工具。
type ToolCommandRow struct {
	ID         string
	ExternalID string
	ToolName   string
	Category   string
	Platform   string
	Install    string // 安装命令（部分工具才有）
	Commands   string // JSON 数组：[{title, command, description, platform, breakdown}]
	Refs       string // JSON：参考链接（含上游 URL 与出处，R-3）
	Extra      string // JSON：description / source / license / upstream_url / default_target
	Origin     string
	KBDocID    string
	SyncStatus string
	CreatedAt  string
	UpdatedAt  string
}

// NewPayloadItem 构造一条导入载荷行（id / 时间戳由核心生成）。
func NewPayloadItem(externalID, title, category string) PayloadItemRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return PayloadItemRow{
		ID:         uuid.NewString(),
		ExternalID: externalID,
		Title:      strings.TrimSpace(title),
		Category:   strings.TrimSpace(category),
		Origin:     PayloadOriginImport,
		SyncStatus: SyncStatusPending,
		CreatedAt:  now,
		UpdatedAt:  now,
	}
}

// NewToolCommand 构造一条导入工具行（id / 时间戳由核心生成）。
func NewToolCommand(externalID, toolName, category string) ToolCommandRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return ToolCommandRow{
		ID:         uuid.NewString(),
		ExternalID: externalID,
		ToolName:   strings.TrimSpace(toolName),
		Category:   strings.TrimSpace(category),
		Origin:     PayloadOriginImport,
		SyncStatus: SyncStatusPending,
		CreatedAt:  now,
		UpdatedAt:  now,
	}
}

// UpsertPayloadItemTx 按external_id 幂等写入一条载荷 —— **必须运行在写事务里**。
//
// overwrite=false（合并）：已存在 → 跳过（返回 false），使用者的数据不被打回；
// overwrite=true（覆盖）：已存在 → 整条替换内容字段（保留 id 与 created_at）。
// 返回 written=false 表示跳过（id 为空串）；written=true 时 id 是**落库行的真实
// id**（覆盖路径保留旧行 id，与传入 row.ID 不同）——B3 同步投影必须用它。
func (s *Store) UpsertPayloadItemTx(ctx context.Context, tx *sql.Tx, row PayloadItemRow, overwrite bool) (bool, string, error) {
	if err := ValidatePayloadRow(row); err != nil {
		return false, "", err
	}
	if row.ExternalID != "" {
		var existing string
		err := tx.QueryRowContext(ctx,
			`SELECT id FROM payload_items WHERE external_id = ?`, row.ExternalID).Scan(&existing)
		if err != nil && err != sql.ErrNoRows {
			return false, "", fmt.Errorf("查载荷 external_id 失败: %w", err)
		}
		if err == nil {
			if !overwrite {
				return false, "", nil
			}
			_, uerr := tx.ExecContext(ctx, `
				UPDATE payload_items SET title=?, category=?, tags=?, platform=?, difficulty=?,
				  content=?, waf_variants=?, extra=?, origin=?, updated_at=?
				WHERE id=?`,
				row.Title, row.Category, nullable(row.Tags), nullable(row.Platform),
				nullable(row.Difficulty), row.Content, nullable(row.WAFVariants),
				nullable(row.Extra), row.Origin, row.UpdatedAt, existing)
			if uerr != nil {
				return false, "", fmt.Errorf("覆盖载荷失败: %w", uerr)
			}
			return true, existing, nil
		}
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO payload_items
		  (id, external_id, title, category, tags, platform, difficulty, content,
		   waf_variants, extra, origin, kb_doc_id, sync_status, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)`,
		row.ID, nullable(row.ExternalID), row.Title, row.Category, nullable(row.Tags),
		nullable(row.Platform), nullable(row.Difficulty), row.Content,
		nullable(row.WAFVariants), nullable(row.Extra), row.Origin,
		row.SyncStatus, row.CreatedAt, row.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return false, "", status.AlreadyExists("载荷条目已存在（external_id=%s）", row.ExternalID)
		}
		return false, "", fmt.Errorf("写入载荷失败: %w", err)
	}
	return true, row.ID, nil
}

// UpsertToolCommandTx 按external_id 幂等写入一个工具（口径同 UpsertPayloadItemTx，
// 第二个返回值同样是**落库行的真实 id**——B3 同步投影必须用它）。
func (s *Store) UpsertToolCommandTx(ctx context.Context, tx *sql.Tx, row ToolCommandRow, overwrite bool) (bool, string, error) {
	if err := ValidateToolRow(row); err != nil {
		return false, "", err
	}
	if row.ExternalID != "" {
		var existing string
		err := tx.QueryRowContext(ctx,
			`SELECT id FROM tool_commands WHERE external_id = ?`, row.ExternalID).Scan(&existing)
		if err != nil && err != sql.ErrNoRows {
			return false, "", fmt.Errorf("查工具 external_id 失败: %w", err)
		}
		if err == nil {
			if !overwrite {
				return false, "", nil
			}
			_, uerr := tx.ExecContext(ctx, `
				UPDATE tool_commands SET tool_name=?, category=?, platform=?, install=?,
				  commands=?, refs=?, extra=?, origin=?, updated_at=?
				WHERE id=?`,
				row.ToolName, row.Category, nullable(row.Platform), nullable(row.Install),
				nullable(row.Commands), nullable(row.Refs), nullable(row.Extra),
				row.Origin, row.UpdatedAt, existing)
			if uerr != nil {
				return false, "", fmt.Errorf("覆盖工具失败: %w", uerr)
			}
			return true, existing, nil
		}
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO tool_commands
		  (id, external_id, tool_name, category, platform, install, commands,
		   refs, extra, origin, kb_doc_id, sync_status, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)`,
		row.ID, nullable(row.ExternalID), row.ToolName, row.Category,
		nullable(row.Platform), nullable(row.Install), nullable(row.Commands),
		nullable(row.Refs), nullable(row.Extra), row.Origin,
		row.SyncStatus, row.CreatedAt, row.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return false, "", status.AlreadyExists("工具条目已存在（external_id=%s）", row.ExternalID)
		}
		return false, "", fmt.Errorf("写入工具失败: %w", err)
	}
	return true, row.ID, nil
}

// ValidatePayloadRow 载荷条目落库校验（⑧ 导入预检与 UpsertPayloadItemTx **同源**
// ——预检用的就是这条函数，规则永不漂移）。
func ValidatePayloadRow(row PayloadItemRow) error {
	if row.ID == "" {
		return status.InvalidArgument("载荷条目缺少 id（由核心生成）")
	}
	if strings.TrimSpace(row.Title) == "" {
		return status.InvalidArgument("载荷条目标题不能为空")
	}
	if strings.TrimSpace(row.Category) == "" {
		return status.InvalidArgument("载荷条目缺少分类")
	}
	if strings.TrimSpace(row.Content) == "" {
		return status.InvalidArgument("载荷条目「%s」没有命令正文", row.Title)
	}
	return nil
}

// ValidateToolRow 工具条目落库校验（同上：预检与 UpsertToolCommandTx 同源）。
// ⑧ 预检同源补口：顺手试组一次投影正文（toolProjectionBody）——工具没有命令
// 条目时投影会是空文档（ Spike 实测的 xss-platform 整批拒绝正是死在这条），
// 让它坏在预检点名，不死在事务里连累整批。
func ValidateToolRow(row ToolCommandRow) error {
	if strings.TrimSpace(row.ToolName) == "" {
		return status.InvalidArgument("工具条目缺少工具名")
	}
	if strings.TrimSpace(row.Category) == "" {
		return status.InvalidArgument("工具条目缺少分类")
	}
	if row.ID == "" {
		return status.InvalidArgument("工具条目缺少 id（由核心生成）")
	}
	if _, err := toolProjectionBody(row); err != nil {
		return err
	}
	return nil
}

// ---------------------------------------------------------------------------
// 读路径
// ---------------------------------------------------------------------------

// PayloadCategoryCount 是分类树的一个节点计数（payload 带子分类，工具只有一级）。
type PayloadCategoryCount struct {
	Category    string
	SubCategory string // 工具类恒为空
	Count       int64
}

// CountPayloadCategories 分类树带条数（§2.3 I-3）。
// payload：顶级分类 → 子分类（子分类在 extra JSON 里）；tool：一级分类。
func (s *Store) CountPayloadCategories(ctx context.Context, kind string) ([]PayloadCategoryCount, error) {
	var q string
	switch kind {
	case PayloadKindPayload:
		q = `SELECT category, COALESCE(json_extract(extra,'$.subcategory'),'') AS sub,
		       COUNT(*) AS n
		     FROM payload_items GROUP BY category, sub ORDER BY category, sub`
	case PayloadKindTool:
		q = `SELECT category, '' AS sub, COUNT(*) AS n
		     FROM tool_commands GROUP BY category ORDER BY category`
	default:
		return nil, status.InvalidArgument("速查台类别不认识：%s（payload / tool）", kind)
	}
	rows, err := s.reader.QueryContext(ctx, q)
	if err != nil {
		return nil, fmt.Errorf("统计速查台分类失败: %w", err)
	}
	defer rows.Close()
	var out []PayloadCategoryCount
	for rows.Next() {
		var c PayloadCategoryCount
		if err := rows.Scan(&c.Category, &c.SubCategory, &c.Count); err != nil {
			return nil, err
		}
		out = append(out, c)
	}
	return out, rows.Err()
}

// PayloadItemLite 是列表/搜索结果的一行（不含正文——详情另取，列表不背内容）。
type PayloadItemLite struct {
	ID          string
	ExternalID  string
	Title       string
	Category    string
	SubCategory string
	Tags        string
	Platform    string
	Difficulty  string
	WafCount    int64
	CmdCount    int64
	SyncStatus  string
	UpdatedAt   string
}

// ListPayloadItems 列表 + 关键字过滤（§2.3 I-2 / I-3 同一条取数路径）：
// keyword 匹配标题 + 标签 + 命令正文（payload）／工具名 + 命令 JSON（tool）。
// 量级千条内，LIKE 全扫成本可忽略（与知识检索短查询兜底同一取舍）。
func (s *Store) ListPayloadItems(ctx context.Context, kind, category, subCategory, keyword string, limit int64) ([]PayloadItemLite, error) {
	if kind != PayloadKindPayload && kind != PayloadKindTool {
		return nil, status.InvalidArgument("速查台类别不认识：%s（payload / tool）", kind)
	}
	if limit <= 0 {
		limit = 500
	}
	kw := strings.TrimSpace(keyword)
	if kw != "" {
		kw = "%" + escapeLike(kw) + "%"
	}
	var q string
	var args []any
	switch kind {
	case PayloadKindPayload:
		q = `SELECT id, COALESCE(external_id,''), title, category,
		       COALESCE(json_extract(extra,'$.subcategory'),'') AS sub, COALESCE(tags,''),
		       COALESCE(platform,''), COALESCE(difficulty,''),
		       json_array_length(COALESCE(waf_variants,'[]')), 0, sync_status, updated_at
		     FROM payload_items WHERE 1=1`
		if category != "" {
			q += ` AND category = ?`
			args = append(args, category)
		}
		if subCategory != "" {
			q += ` AND COALESCE(json_extract(extra,'$.subcategory'),'') = ?`
			args = append(args, subCategory)
		}
		if kw != "" {
			q += ` AND (title LIKE ? ESCAPE '\' OR COALESCE(tags,'') LIKE ? ESCAPE '\'
			         OR content LIKE ? ESCAPE '\')`
			args = append(args, kw, kw, kw)
		}
		q += ` ORDER BY category, sub, title LIMIT ?`
	case PayloadKindTool:
		q = `SELECT id, COALESCE(external_id,''), tool_name, category, '',
		       '', COALESCE(platform,''), '',
		       0, json_array_length(COALESCE(commands,'[]')), sync_status, updated_at
		     FROM tool_commands WHERE 1=1`
		if category != "" {
			q += ` AND category = ?`
			args = append(args, category)
		}
		if kw != "" {
			q += ` AND (tool_name LIKE ? ESCAPE '\' OR COALESCE(commands,'') LIKE ? ESCAPE '\')`
			args = append(args, kw, kw)
		}
		q += ` ORDER BY category, tool_name LIMIT ?`
	}
	args = append(args, limit)
	rows, err := s.reader.QueryContext(ctx, q, args...)
	if err != nil {
		return nil, fmt.Errorf("列速查台条目失败: %w", err)
	}
	defer rows.Close()
	var out []PayloadItemLite
	for rows.Next() {
		var it PayloadItemLite
		if err := rows.Scan(&it.ID, &it.ExternalID, &it.Title, &it.Category,
			&it.SubCategory, &it.Tags, &it.Platform, &it.Difficulty,
			&it.WafCount, &it.CmdCount, &it.SyncStatus, &it.UpdatedAt); err != nil {
			return nil, err
		}
		out = append(out, it)
	}
	return out, rows.Err()
}

// GetPayloadItem 读单条载荷全量（详情页取数）；不存在报 NOT_FOUND。
func (s *Store) GetPayloadItem(ctx context.Context, id string) (PayloadItemRow, error) {
	row := s.reader.QueryRowContext(ctx, `
		SELECT id, COALESCE(external_id,''), title, category, COALESCE(tags,''),
		  COALESCE(platform,''), COALESCE(difficulty,''), content,
		  COALESCE(waf_variants,'[]'), COALESCE(extra,''), origin,
		  COALESCE(kb_doc_id,''), sync_status, created_at, updated_at
		FROM payload_items WHERE id = ?`, id)
	var d PayloadItemRow
	err := row.Scan(&d.ID, &d.ExternalID, &d.Title, &d.Category, &d.Tags,
		&d.Platform, &d.Difficulty, &d.Content, &d.WAFVariants, &d.Extra,
		&d.Origin, &d.KBDocID, &d.SyncStatus, &d.CreatedAt, &d.UpdatedAt)
	if err == sql.ErrNoRows {
		return PayloadItemRow{}, status.NotFound("载荷条目不存在：%s", id)
	}
	if err != nil {
		return PayloadItemRow{}, fmt.Errorf("读载荷失败: %w", err)
	}
	d.SubCategory = jsonStringField(d.Extra, "subcategory")
	return d, nil
}

// GetToolCommand 读单个工具全量；不存在报 NOT_FOUND。
func (s *Store) GetToolCommand(ctx context.Context, id string) (ToolCommandRow, error) {
	row := s.reader.QueryRowContext(ctx, `
		SELECT id, COALESCE(external_id,''), tool_name, category, COALESCE(platform,''),
		  COALESCE(install,''), COALESCE(commands,'[]'), COALESCE(refs,'[]'),
		  COALESCE(extra,''), origin, COALESCE(kb_doc_id,''), sync_status,
		  created_at, updated_at
		FROM tool_commands WHERE id = ?`, id)
	var d ToolCommandRow
	err := row.Scan(&d.ID, &d.ExternalID, &d.ToolName, &d.Category, &d.Platform,
		&d.Install, &d.Commands, &d.Refs, &d.Extra, &d.Origin, &d.KBDocID,
		&d.SyncStatus, &d.CreatedAt, &d.UpdatedAt)
	if err == sql.ErrNoRows {
		return ToolCommandRow{}, status.NotFound("工具条目不存在：%s", id)
	}
	if err != nil {
		return ToolCommandRow{}, fmt.Errorf("读工具失败: %w", err)
	}
	return d, nil
}

// PayloadExternalExists 预览用：external_id 是否已存在（导入前数"会跳过几条"）。
// isPayload 选主表；externalID 为空恒为 false（无幂等键的条目总按新增处理）。
func (s *Store) PayloadExternalExists(ctx context.Context, externalID string, isPayload bool) (bool, error) {
	if strings.TrimSpace(externalID) == "" {
		return false, nil
	}
	table := "tool_commands"
	if isPayload {
		table = "payload_items"
	}
	var one int
	err := s.reader.QueryRowContext(ctx,
		`SELECT 1 FROM `+table+` WHERE external_id = ? LIMIT 1`, externalID).Scan(&one)
	if err == sql.ErrNoRows {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("查 external_id 失败: %w", err)
	}
	return true, nil
}

// CountQuickRef 速查台两条主表的条目数（页签头统计与空态判据；不显示假 0）。
func (s *Store) CountQuickRef(ctx context.Context) (payloads, tools int64, err error) {
	if err = s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM payload_items`).Scan(&payloads); err != nil {
		return 0, 0, fmt.Errorf("统计载荷条数失败: %w", err)
	}
	if err = s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM tool_commands`).Scan(&tools); err != nil {
		return 0, 0, fmt.Errorf("统计工具条数失败: %w", err)
	}
	return payloads, tools, nil
}

// jsonStringField 从 JSON 对象文本里取一个顶层字符串字段（解析失败/缺失 → ""）。
// 只服务读路径的小工具函数；严格解析是服务层的事。
func jsonStringField(raw, field string) string {
	if raw == "" {
		return ""
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(raw), &m); err != nil {
		return ""
	}
	s, _ := m[field].(string)
	return s
}
