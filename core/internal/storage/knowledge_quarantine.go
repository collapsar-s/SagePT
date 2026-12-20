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
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// QuarantineItemRow maps one isolated legacy object awaiting explicit disposal.
type QuarantineItemRow struct {
	ID             int64
	Kind           string
	LegacyID       string
	Reason         string
	Payload        string
	Status         string
	Disposition    string
	DispositionRef string
	CreatedAt      string
	UpdatedAt      string
}

type QuarantineCount struct {
	Kind  string
	Count int64
}

const quarantineCols = `id, kind, legacy_id, reason, COALESCE(payload,'{}'), status,
	COALESCE(disposition,''), COALESCE(disposition_ref,''), created_at, updated_at`

func scanQuarantine(row interface{ Scan(...any) error }) (QuarantineItemRow, error) {
	var q QuarantineItemRow
	err := row.Scan(&q.ID, &q.Kind, &q.LegacyID, &q.Reason, &q.Payload, &q.Status,
		&q.Disposition, &q.DispositionRef, &q.CreatedAt, &q.UpdatedAt)
	return q, err
}

func (s *Store) ListQuarantineItems(ctx context.Context, kind, statusFilter string, limit, offset int) ([]QuarantineItemRow, int64, error) {
	where := " WHERE 1=1"
	args := []any{}
	if k := strings.TrimSpace(kind); k != "" {
		where += " AND kind = ?"
		args = append(args, k)
	}
	if st := strings.TrimSpace(statusFilter); st != "" {
		where += " AND status = ?"
		args = append(args, st)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM quarantine_items`+where, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("统计待归类项失败: %w", err)
	}
	if limit <= 0 {
		limit = 50
	}
	if limit > 200 {
		limit = 200
	}
	if offset < 0 {
		offset = 0
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT `+quarantineCols+` FROM quarantine_items`+where+
			` ORDER BY kind, id LIMIT ? OFFSET ?`, append(args, limit, offset)...)
	if err != nil {
		return nil, 0, fmt.Errorf("列待归类项失败: %w", err)
	}
	defer rows.Close()
	var out []QuarantineItemRow
	for rows.Next() {
		q, err := scanQuarantine(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, q)
	}
	return out, total, rows.Err()
}

func (s *Store) GetQuarantineItem(ctx context.Context, id int64) (QuarantineItemRow, error) {
	q, err := scanQuarantine(s.reader.QueryRowContext(ctx,
		`SELECT `+quarantineCols+` FROM quarantine_items WHERE id = ?`, id))
	if errors.Is(err, sql.ErrNoRows) {
		return QuarantineItemRow{}, status.NotFound("待归类项不存在：%d", id)
	}
	if err != nil {
		return QuarantineItemRow{}, fmt.Errorf("读取待归类项失败: %w", err)
	}
	return q, nil
}

func (s *Store) ListQuarantineCounts(ctx context.Context) ([]QuarantineCount, int64, error) {
	rows, err := s.reader.QueryContext(ctx, `
		SELECT kind, COUNT(*) FROM quarantine_items
		 WHERE status = 'quarantined' GROUP BY kind ORDER BY kind`)
	if err != nil {
		return nil, 0, fmt.Errorf("统计待归类项失败: %w", err)
	}
	defer rows.Close()
	var out []QuarantineCount
	var total int64
	for rows.Next() {
		var c QuarantineCount
		if err := rows.Scan(&c.Kind, &c.Count); err != nil {
			return nil, 0, err
		}
		out = append(out, c)
		total += c.Count
	}
	return out, total, rows.Err()
}

func (s *Store) SetQuarantineDispositionTx(ctx context.Context, tx *sql.Tx,
	id int64, statusValue, disposition, ref string,
) error {
	if statusValue != "quarantined" && statusValue != "assigned" && statusValue != "published" &&
		statusValue != "exported" && statusValue != "deleted" {
		return status.InvalidArgument("未知的待归类处置状态：%s", statusValue)
	}
	res, err := tx.ExecContext(ctx, `
		UPDATE quarantine_items
		   SET status = ?, disposition = ?, disposition_ref = ?, updated_at = ?
		 WHERE id = ? AND status = 'quarantined'`,
		statusValue, disposition, ref, time.Now().UTC().Format(time.RFC3339), id)
	if err != nil {
		return fmt.Errorf("更新待归类处置状态失败: %w", err)
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return status.Conflict("待归类项已处置或不存在：%d", id)
	}
	return nil
}

func quarantinePayload(row QuarantineItemRow) map[string]any {
	out := map[string]any{}
	_ = json.Unmarshal([]byte(row.Payload), &out)
	return out
}

func clipPreview(s string, max int) string {
	runes := []rune(s)
	if len(runes) <= max {
		return s
	}
	return string(runes[:max]) + "…（预览已截断，导出可取得完整内容）"
}

// DescribeQuarantineItem returns only minimal metadata/preview for the explicit
// platform disposal page; it never exposes project business browsing.
func (s *Store) DescribeQuarantineItem(ctx context.Context, q QuarantineItemRow) (title, summary, preview, format, meta string, err error) {
	previewFormat := "text"
	switch q.Kind {
	case "knowledge_doc":
		d, derr := s.KnowledgeDocByIDInternal(ctx, q.LegacyID)
		if derr != nil {
			title = q.LegacyID
			summary = "旧知识文档（正文不可读）"
			if e, ok := derr.(*status.Error); ok && e.Code == status.CodeNotFound {
				return title, summary, "", previewFormat, "", nil
			}
			return "", "", "", "", "", derr
		}
		title = d.Title
		summary = fmt.Sprintf("%s · %d 切片 · 哈希 %s", d.Collection, d.ChunkCount, shortHash(d.ContentHash))
		chunks, cerr := s.GetKnowledgeChunksRaw(ctx, d.ID)
		if cerr != nil {
			return "", "", "", "", "", cerr
		}
		var parts []string
		for _, c := range chunks {
			parts = append(parts, c.Text)
		}
		preview = clipPreview(strings.Join(parts, "\n\n"), 6000)
		meta = d.Meta
	case "knowledge_external_file":
		p := quarantinePayload(q)
		title = fmt.Sprint(p["file_path"])
		summary = "历史项目知识的外置文件（不在项目目录内）"
		preview = clipPreview(q.Reason, 500)
	case "skill":
		var name, desc, category, tool, input string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(description,''), COALESCE(category,''), tool, input_schema FROM skills WHERE id = ?`, q.LegacyID).Scan(&name, &desc, &category, &tool, &input); e == nil {
			title, summary = name, fmt.Sprintf("旧技能 · %s · 工具 %s", category, tool)
			preview = clipPreview(desc, 1000)
		} else {
			title, summary = q.LegacyID, "旧技能（记录不可读）"
		}
	case "agent":
		var name, prompt string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, system_prompt FROM agents WHERE id = ?`, q.LegacyID).Scan(&name, &prompt); e == nil {
			title, summary = name, "旧全局智能体"
			preview = clipPreview(prompt, 1000)
		} else {
			title, summary = q.LegacyID, "旧智能体（记录不可读）"
		}
	case "poc":
		var name, def, typ string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(definition,''), type FROM pocs WHERE id = ?`, q.LegacyID).Scan(&name, &def, &typ); e == nil {
			title, summary = name, "旧 POC · "+typ
			preview = clipPreview(def, 1000)
			previewFormat = "yaml"
		} else {
			title, summary = q.LegacyID, "旧 POC（记录不可读）"
		}
	case "workflow":
		var name, def string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, definition FROM workflows WHERE id = ?`, q.LegacyID).Scan(&name, &def); e == nil {
			title, summary = name, "旧全局工作流"
			previewFormat = "json"
			preview = clipPreview(def, 1200)
		} else {
			title, summary = q.LegacyID, "旧工作流（记录不可读）"
		}
	case "ai_session":
		var t, created string
		var msgs int64
		if e := s.reader.QueryRowContext(ctx, `SELECT COALESCE(title,''), created_at FROM ai_sessions WHERE id = ?`, q.LegacyID).Scan(&t, &created); e == nil {
			title = t
			_ = s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM ai_messages WHERE session_id = ?`, q.LegacyID).Scan(&msgs)
			summary = fmt.Sprintf("旧 AI 会话 · %d 条消息 · %s", msgs, created)
		} else {
			title, summary = q.LegacyID, "旧 AI 会话（记录不可读）"
		}
	case "workflow_run":
		var wid, st string
		if e := s.reader.QueryRowContext(ctx, `SELECT workflow_id, status FROM workflow_runs WHERE id = ?`, q.LegacyID).Scan(&wid, &st); e == nil {
			title, summary = wid, "旧工作流运行 · "+st
		} else {
			title, summary = q.LegacyID, "旧工作流运行（记录不可读）"
		}
	case "ai_capability_execution":
		var capID, op, st string
		if e := s.reader.QueryRowContext(ctx, `SELECT capability_id, operation, status FROM quarantined_ai_capability_executions WHERE idempotency_key = ?`, q.LegacyID).Scan(&capID, &op, &st); e == nil {
			title, summary = capID, "旧能力执行 · "+op+" · "+st
		} else {
			title, summary = q.LegacyID, "旧能力执行（记录不可读）"
		}
	case "vector_collection":
		p := quarantinePayload(q)
		title = fmt.Sprint(p["collection"])
		summary = "旧全局向量集合（已停止查询）"
	case "report", "report_external_path":
		var t, path string
		if e := s.reader.QueryRowContext(ctx, `SELECT COALESCE(title,''), COALESCE(file_path,'') FROM reports WHERE id = ?`, q.LegacyID).Scan(&t, &path); e == nil {
			title = t
			summary = "历史报告 · " + path
		} else {
			title, summary = q.LegacyID, "历史报告（记录不可读）"
		}
	default:
		title, summary = q.LegacyID, q.Kind
	}
	return title, summary, preview, previewFormat, meta, nil
}

// QuarantineAvailableActions lists the disposal actions valid for an item kind.
func QuarantineAvailableActions(kind string) []string {
	switch kind {
	case "knowledge_doc":
		return []string{"assign_project", "publish_platform", "export", "delete"}
	case "skill", "poc", "workflow":
		return []string{"assign_project", "publish_platform", "export", "delete"}
	case "agent":
		return []string{"assign_project", "export", "delete"}
	case "ai_session":
		return []string{"assign_project", "export", "delete"}
	case "workflow_run", "report":
		return []string{"assign_project", "export", "delete"}
	default:
		return []string{"export", "delete"}
	}
}

// QuarantineKindSupports reports whether an action is valid for a kind.
func QuarantineKindSupports(action, kind string) bool {
	for _, a := range QuarantineAvailableActions(kind) {
		if a == action {
			return true
		}
	}
	return false
}

// AssignQuarantineItemTx assigns one isolated object to a single project after
// validating same-project dependencies. It returns the new object reference and
// the legacy external file path (if any) that the caller should copy.
func (s *Store) AssignQuarantineItemTx(ctx context.Context, tx *sql.Tx,
	item QuarantineItemRow, projectID string,
) (resultRef, legacyFilePath, note string, err error) {
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		return "", "", "", status.InvalidArgument("归入项目必须指定 project_id")
	}
	var pstatus string
	if e := tx.QueryRowContext(ctx, `SELECT status FROM projects WHERE id = ?`, projectID).Scan(&pstatus); e != nil {
		if errors.Is(e, sql.ErrNoRows) {
			return "", "", "", status.NotFound("目标项目不存在：%s", projectID)
		}
		return "", "", "", e
	}
	if pstatus == "archived" {
		return "", "", "", status.Conflict("目标项目已归档，不能归入待归类数据")
	}
	now := time.Now().UTC().Format(time.RFC3339)
	switch item.Kind {
	case "knowledge_doc":
		var d KnowledgeDocRow
		err := tx.QueryRowContext(ctx, `SELECT `+knowledgeDocCols+` FROM knowledge_docs WHERE id = ?`, item.LegacyID).
			Scan(&d.ID, &d.OwnerKind, &d.ProjectID, &d.LogicalID, &d.VersionNo, &d.SystemVersion,
				&d.OriginKind, &d.OriginLogicalID, &d.OriginVersionNo, &d.OriginTitle, &d.OriginDocID,
				&d.Collection, &d.SourceType, &d.SourceID, &d.Title, &d.FilePath, &d.ContentHash,
				&d.ChunkCount, &d.Meta, &d.VectorStatus, &d.RetryCount, &d.Error, &d.EmbedModel,
				&d.EmbedDim, &d.TokenizerVersion, &d.UpdatedAt)
		if errors.Is(err, sql.ErrNoRows) {
			return "", "", "", status.NotFound("待归类知识文档原行不存在：%s", item.LegacyID)
		}
		if err != nil {
			return "", "", "", err
		}
		if d.OwnerKind != "unassigned" {
			return "", "", "", status.Conflict("知识文档已不处于待归类状态")
		}
		chunks, cerr := func() ([]string, error) {
			rows, qerr := tx.QueryContext(ctx, `SELECT text FROM knowledge_chunks WHERE doc_id = ? ORDER BY chunk_index`, d.ID)
			if qerr != nil {
				return nil, qerr
			}
			defer rows.Close()
			var out []string
			for rows.Next() {
				var t string
				if serr := rows.Scan(&t); serr != nil {
					return nil, serr
				}
				out = append(out, t)
			}
			return out, rows.Err()
		}()
		if cerr != nil {
			return "", "", "", cerr
		}
		if len(chunks) == 0 {
			return "", "", "", status.Conflict("待归类知识文档没有可迁移的正文切片，不能只改归属")
		}
		collection := d.Collection
		if !ValidKnowledgeCollection(collection) {
			collection = KnowledgeCollectionUserNotes
		}
		doc := NewProjectKnowledgeDoc(projectID, collection, "migrated", "", d.Title)
		doc.ContentHash = d.ContentHash
		doc.Meta = d.Meta
		doc.OriginKind = "quarantine"
		doc.OriginTitle = d.Title
		doc.OriginDocID = d.ID
		doc.UpdatedAt = now
		// Internal disposal creates a NEW project-owned document for the chosen
		// project even though the platform disposal RPC context is platform.
		projectCtx := projectscope.WithContext(ctx, projectscope.Resolved{
			Class: projectscope.ClassProject, ProjectID: projectID,
		})
		if err := s.CreateKnowledgeDocTx(projectCtx, tx, doc, chunks); err != nil {
			return "", "", "", err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, d.ID); err != nil {
			return "", "", "", err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id = ?`, d.ID); err != nil {
			return "", "", "", err
		}
		return doc.ID, d.FilePath, "正文、切片与 FTS 已重建到目标项目；向量状态 pending", nil

	case "skill":
		if _, err := tx.ExecContext(ctx, `
			UPDATE skills SET owner_kind='project', project_id=?, updated_at=?
			 WHERE id=? AND owner_kind='unassigned'`, projectID, now, item.LegacyID); err != nil {
			if isUniqueViolation(err) {
				return "", "", "", status.AlreadyExists("目标项目已有同名技能，不能重复归入")
			}
			return "", "", "", err
		}
		return item.LegacyID, "", "", nil

	case "agent":
		rows, qerr := tx.QueryContext(ctx, `SELECT skill_id FROM agent_skills WHERE agent_id = ?`, item.LegacyID)
		if qerr != nil {
			return "", "", "", qerr
		}
		var skillIDs []string
		for rows.Next() {
			var sid string
			if e := rows.Scan(&sid); e != nil {
				rows.Close()
				return "", "", "", e
			}
			skillIDs = append(skillIDs, sid)
		}
		rows.Close()
		for _, sid := range skillIDs {
			var cnt int
			e := tx.QueryRowContext(ctx, `
				SELECT COUNT(*) FROM skills WHERE id = ? AND (owner_kind='platform'
				 OR (owner_kind='project' AND project_id = ?))`, sid, projectID).Scan(&cnt)
			if e != nil {
				return "", "", "", e
			}
			if cnt == 0 {
				return "", "", "", status.Conflict(
					"智能体绑定的技能 %s 不在目标项目或平台目录中，不能跨项目挂接；请先处置该技能", sid)
			}
		}
		res, e := tx.ExecContext(ctx, `
			UPDATE agents SET owner_kind='project', project_id=?, updated_at=?
			 WHERE id=? AND owner_kind='unassigned'`, projectID, now, item.LegacyID)
		if e != nil {
			if isUniqueViolation(e) {
				return "", "", "", status.AlreadyExists("目标项目已有同名智能体，不能重复归入")
			}
			return "", "", "", e
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return "", "", "", status.Conflict("旧智能体已不处于待归类状态")
		}
		return item.LegacyID, "", "", nil

	case "poc":
		var tpl string
		_ = tx.QueryRowContext(ctx, `SELECT COALESCE(template_path,'') FROM pocs WHERE id = ?`, item.LegacyID).Scan(&tpl)
		if strings.TrimSpace(tpl) != "" {
			return "", "", "", status.Conflict("该 POC 引用外部模板文件 %s，不能直接归入项目；请先导出后重新导入", tpl)
		}
		res, e := tx.ExecContext(ctx, `
			UPDATE pocs SET owner_kind='project', project_id=?, updated_at=?
			 WHERE id=? AND owner_kind='unassigned'`, projectID, now, item.LegacyID)
		if e != nil {
			if isUniqueViolation(e) {
				return "", "", "", status.AlreadyExists("目标项目已有同名 POC")
			}
			return "", "", "", e
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return "", "", "", status.Conflict("旧 POC 已不处于待归类状态")
		}
		return item.LegacyID, "", "", nil

	case "workflow":
		var definition string
		if e := tx.QueryRowContext(ctx, `SELECT definition FROM workflows WHERE id = ? AND owner_kind='unassigned'`, item.LegacyID).Scan(&definition); e != nil {
			if errors.Is(e, sql.ErrNoRows) {
				return "", "", "", status.Conflict("旧工作流已不处于待归类状态")
			}
			return "", "", "", e
		}
		refs := workflowDependencyRefs(definition)
		for _, sid := range refs.SkillIDs {
			var cnt int
			e := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM skills WHERE id=? AND (owner_kind='platform' OR (owner_kind='project' AND project_id=?))`, sid, projectID).Scan(&cnt)
			if e != nil {
				return "", "", "", e
			}
			if cnt == 0 {
				return "", "", "", status.Conflict("工作流引用的技能 %s 不在目标项目或平台目录中，不能跨项目挂接", sid)
			}
		}
		for _, aid := range refs.AgentIDs {
			var cnt int
			e := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM agents WHERE id=? AND owner_kind='project' AND project_id=?`, aid, projectID).Scan(&cnt)
			if e != nil {
				return "", "", "", e
			}
			if cnt == 0 {
				return "", "", "", status.Conflict("工作流引用的智能体 %s 不在目标项目中，不能跨项目挂接", aid)
			}
		}
		res, e := tx.ExecContext(ctx, `
			UPDATE workflows SET owner_kind='project', project_id=?, updated_at=?
			 WHERE id=? AND owner_kind='unassigned'`, projectID, now, item.LegacyID)
		if e != nil {
			if isUniqueViolation(e) {
				return "", "", "", status.AlreadyExists("目标项目已有同名工作流")
			}
			return "", "", "", e
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return "", "", "", status.Conflict("旧工作流已不处于待归类状态")
		}
		return item.LegacyID, "", "", nil

	case "ai_session":
		res, e := tx.ExecContext(ctx, `
			UPDATE ai_sessions
			   SET project_id = ?, legacy_history = 1, legacy_cutover_at = ?, updated_at = ?
			 WHERE id = ? AND (project_id IS NULL OR TRIM(project_id) = ''
			        OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = ai_sessions.project_id))`,
			projectID, now, now, item.LegacyID)
		if e != nil {
			return "", "", "", e
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return "", "", "", status.Conflict("旧会话已不处于待归类状态")
		}
		return item.LegacyID, "", "旧消息标记为隔离改造前历史，不自动进入新模型上下文", nil

	case "workflow_run":
		var projectIDOfRun, workflowID string
		var pid sql.NullString
		if e := tx.QueryRowContext(ctx, `SELECT COALESCE(project_id,''), workflow_id FROM workflow_runs WHERE id = ?`, item.LegacyID).Scan(&pid, &workflowID); e != nil {
			if errors.Is(e, sql.ErrNoRows) {
				return "", "", "", status.NotFound("旧工作流运行不存在")
			}
			return "", "", "", e
		}
		projectIDOfRun = strings.TrimSpace(pid.String)
		if projectIDOfRun != "" {
			return "", "", "", status.Conflict("该工作流运行已有不属于待归类的项目归属")
		}
		ok := false
		var wkind string
		if e := tx.QueryRowContext(ctx, `SELECT owner_kind FROM workflows WHERE id = ?`, workflowID).Scan(&wkind); e == nil {
			if wkind == "platform" {
				ok = true
			}
			if wkind == "project" {
				var wpid string
				if e2 := tx.QueryRowContext(ctx, `SELECT COALESCE(project_id,'') FROM workflows WHERE id = ?`, workflowID).Scan(&wpid); e2 == nil && wpid == projectID {
					ok = true
				}
			}
		}
		if !ok {
			return "", "", "", status.Conflict("工作流运行引用的定义不属于目标项目或平台目录，不能跨项目挂接；只能导出或删除")
		}
		if _, e := tx.ExecContext(ctx, `UPDATE workflow_runs SET project_id = ? WHERE id = ?`, projectID, item.LegacyID); e != nil {
			return "", "", "", e
		}
		return item.LegacyID, "", "", nil

	case "report":
		res, e := tx.ExecContext(ctx, `UPDATE reports SET project_id = ? WHERE id = ?`, projectID, item.LegacyID)
		if e != nil {
			return "", "", "", e
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return "", "", "", status.NotFound("旧报告不存在")
		}
		return item.LegacyID, "", "", nil

	case "ai_capability_execution", "vector_collection", "report_external_path", "knowledge_external_file":
		return "", "", "", status.Conflict("该类型待归类项不支持归入项目，只能发布、导出或删除")
	default:
		return "", "", "", status.InvalidArgument("未知的待归类项类型：%s", item.Kind)
	}
}

type workflowRefs struct {
	SkillIDs []string
	AgentIDs []string
}

// workflowDependencyRefs extracts skill/agent references from workflow JSON.
func workflowDependencyRefs(raw string) workflowRefs {
	var out workflowRefs
	var root any
	if json.Unmarshal([]byte(raw), &root) != nil {
		return out
	}
	seen := map[string]bool{}
	var walk func(any)
	walk = func(v any) {
		switch node := v.(type) {
		case map[string]any:
			for k, child := range node {
				key := strings.ToLower(k)
				if s, ok := child.(string); ok && strings.TrimSpace(s) != "" {
					if key == "skill_id" || key == "skill_ids" {
						if !seen["s:"+s] {
							seen["s:"+s] = true
							out.SkillIDs = append(out.SkillIDs, s)
						}
					}
					if key == "agent_id" || key == "agent_ids" {
						if !seen["a:"+s] {
							seen["a:"+s] = true
							out.AgentIDs = append(out.AgentIDs, s)
						}
					}
				} else if arr, ok := child.([]any); ok && (key == "skill_ids" || key == "agent_ids") {
					for _, item := range arr {
						if s, ok := item.(string); ok && strings.TrimSpace(s) != "" {
							if key == "skill_ids" && !seen["s:"+s] {
								seen["s:"+s] = true
								out.SkillIDs = append(out.SkillIDs, s)
							}
							if key == "agent_ids" && !seen["a:"+s] {
								seen["a:"+s] = true
								out.AgentIDs = append(out.AgentIDs, s)
							}
						}
					}
				}
				walk(child)
			}
		case []any:
			for _, child := range node {
				walk(child)
			}
		}
	}
	walk(root)
	return out
}

// ExportQuarantineItem returns the user-export content and a safe file name.
// Export is an explicit human action; the external copy is not managed by the
// project APIs afterwards.
func (s *Store) ExportQuarantineItem(ctx context.Context, item QuarantineItemRow) (fileName, content string, err error) {
	title, _, _, _, _, derr := s.DescribeQuarantineItem(ctx, item)
	if derr != nil {
		return "", "", derr
	}
	base := sanitizeExportName(title)
	if base == "" {
		base = item.Kind + "-" + item.LegacyID
	}
	switch item.Kind {
	case "knowledge_doc":
		chunks, cerr := s.GetKnowledgeChunksRaw(ctx, item.LegacyID)
		if cerr != nil {
			return "", "", cerr
		}
		var parts []string
		for _, c := range chunks {
			parts = append(parts, c.Text)
		}
		return base + ".md", strings.Join(parts, "\n\n"), nil
	default:
		raw, e := s.rawQuarantineObject(ctx, item)
		if e != nil {
			return "", "", e
		}
		encoded, _ := json.MarshalIndent(map[string]any{
			"kind": item.Kind, "legacy_id": item.LegacyID, "reason": item.Reason,
			"exported_at": time.Now().UTC().Format(time.RFC3339),
			"object": raw,
		}, "", "  ")
		return base + ".json", string(encoded), nil
	}
}

func sanitizeExportName(s string) string {
	s = strings.TrimSpace(s)
	var b strings.Builder
	for _, r := range s {
		switch {
		case r == '/' || r == '\\' || r == ':' || r == '*' || r == '?' || r == '"' ||
			r == '<' || r == '>' || r == '|' || r < 0x20:
			b.WriteRune('_')
		default:
			b.WriteRune(r)
		}
	}
	out := strings.Trim(b.String(), ". ")
	if len([]rune(out)) > 80 {
		out = string([]rune(out)[:80])
	}
	return out
}

func (s *Store) rawQuarantineObject(ctx context.Context, item QuarantineItemRow) (any, error) {
	switch item.Kind {
	case "skill":
		var name, cat, desc, ver, st, tool, schema string
		var timeout, maxc int64
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(category,''), COALESCE(description,''), COALESCE(version,''), COALESCE(status,''), tool, input_schema, COALESCE(timeout_seconds,0), COALESCE(max_concurrency,1) FROM skills WHERE id = ?`, item.LegacyID).
			Scan(&name, &cat, &desc, &ver, &st, &tool, &schema, &timeout, &maxc); e != nil {
			return nil, e
		}
		return map[string]any{"id": item.LegacyID, "name": name, "category": cat, "description": desc,
			"version": ver, "status": st, "tool": tool, "input_schema": schema,
			"timeout_seconds": timeout, "max_concurrency": maxc}, nil
	case "agent":
		var name, desc, prompt string
		var maxIter int64
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(description,''), system_prompt, max_iterations FROM agents WHERE id = ?`, item.LegacyID).
			Scan(&name, &desc, &prompt, &maxIter); e != nil {
			return nil, e
		}
		return map[string]any{"id": item.LegacyID, "name": name, "description": desc,
			"system_prompt": prompt, "max_iterations": maxIter}, nil
	case "poc":
		var name, cve, typ, def, tpl, ports, sev, tags, sha string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(cve,''), type, COALESCE(definition,''), COALESCE(template_path,''), scope_ports, COALESCE(severity,''), tags, sha256 FROM pocs WHERE id = ?`, item.LegacyID).
			Scan(&name, &cve, &typ, &def, &tpl, &ports, &sev, &tags, &sha); e != nil {
			return nil, e
		}
		return map[string]any{"id": item.LegacyID, "name": name, "cve": cve, "type": typ,
			"definition": def, "template_path": tpl, "scope_ports": ports, "severity": sev,
			"tags": tags, "sha256": sha}, nil
	case "workflow":
		var name, desc, trig, def, st string
		var ver int64
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(description,''), trigger_type, definition, version, status FROM workflows WHERE id = ?`, item.LegacyID).
			Scan(&name, &desc, &trig, &def, &ver, &st); e != nil {
			return nil, e
		}
		return map[string]any{"id": item.LegacyID, "name": name, "description": desc,
			"trigger_type": trig, "definition": def, "version": ver, "status": st}, nil
	case "ai_session":
		messages := []map[string]any{}
		rows, e := s.reader.QueryContext(ctx, `SELECT id, role, COALESCE(content,''), COALESCE(tool_calls,''), COALESCE(rag_refs,''), created_at FROM ai_messages WHERE session_id = ? ORDER BY created_at`, item.LegacyID)
		if e == nil {
			for rows.Next() {
				var id, role, content, tools, refs, created string
				if rows.Scan(&id, &role, &content, &tools, &refs, &created) == nil {
					messages = append(messages, map[string]any{"id": id, "role": role, "content": content,
						"tool_calls": tools, "rag_refs": refs, "created_at": created})
				}
			}
			rows.Close()
		}
		var title string
		_ = s.reader.QueryRowContext(ctx, `SELECT COALESCE(title,'') FROM ai_sessions WHERE id = ?`, item.LegacyID).Scan(&title)
		return map[string]any{"id": item.LegacyID, "title": title, "messages": messages}, nil
	case "workflow_run":
		var wid, def, st string
		if e := s.reader.QueryRowContext(ctx, `SELECT workflow_id, workflow_def, status FROM workflow_runs WHERE id = ?`, item.LegacyID).Scan(&wid, &def, &st); e != nil {
			return nil, e
		}
		return map[string]any{"id": item.LegacyID, "workflow_id": wid, "workflow_def": def, "status": st}, nil
	case "ai_capability_execution":
		var payload string
		var argsHash, st, sessionID, capID, op string
		if e := s.reader.QueryRowContext(ctx, `SELECT capability_id, operation, COALESCE(session_id,''), COALESCE(args_hash,''), status, COALESCE(result_json,'') FROM quarantined_ai_capability_executions WHERE idempotency_key = ?`, item.LegacyID).
			Scan(&capID, &op, &sessionID, &argsHash, &st, &payload); e != nil {
			payload = ""
		}
		return map[string]any{"idempotency_key": item.LegacyID, "capability_id": capID,
			"operation": op, "session_id": sessionID, "args_hash": argsHash,
			"status": st, "result": payload}, nil
	default:
		return map[string]any{"id": item.LegacyID, "payload": quarantinePayload(item)}, nil
	}
}

// DeleteQuarantineLegacyTx removes the isolated legacy object (not the audit
// fact, which the caller writes to the audit chain and the quarantine ledger).
func (s *Store) DeleteQuarantineLegacyTx(ctx context.Context, tx *sql.Tx, item QuarantineItemRow) ([]string, error) {
	var files []string
	switch item.Kind {
	case "knowledge_doc":
		var path sql.NullString
		_ = tx.QueryRowContext(ctx, `SELECT file_path FROM knowledge_docs WHERE id = ?`, item.LegacyID).Scan(&path)
		if path.Valid {
			files = append(files, path.String)
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, item.LegacyID); err != nil {
			return files, err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id = ? AND owner_kind = 'unassigned'`, item.LegacyID); err != nil {
			return files, err
		}
	case "skill":
		_, _ = tx.ExecContext(ctx, `DELETE FROM agent_skills WHERE skill_id = ?`, item.LegacyID)
		if _, err := tx.ExecContext(ctx, `DELETE FROM skills WHERE id = ? AND owner_kind = 'unassigned'`, item.LegacyID); err != nil {
			return files, err
		}
	case "agent":
		_, _ = tx.ExecContext(ctx, `DELETE FROM agent_skills WHERE agent_id = ?`, item.LegacyID)
		if _, err := tx.ExecContext(ctx, `DELETE FROM agents WHERE id = ? AND owner_kind = 'unassigned'`, item.LegacyID); err != nil {
			return files, err
		}
	case "poc":
		var tpl sql.NullString
		_ = tx.QueryRowContext(ctx, `SELECT template_path FROM pocs WHERE id = ?`, item.LegacyID).Scan(&tpl)
		if tpl.Valid && strings.TrimSpace(tpl.String) != "" {
			files = append(files, tpl.String)
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM pocs WHERE id = ? AND owner_kind = 'unassigned'`, item.LegacyID); err != nil {
			return files, err
		}
	case "workflow":
		if _, err := tx.ExecContext(ctx, `DELETE FROM workflows WHERE id = ? AND owner_kind = 'unassigned'`, item.LegacyID); err != nil {
			return files, err
		}
	case "ai_session":
		if _, err := tx.ExecContext(ctx, `DELETE FROM ai_messages WHERE session_id = ?`, item.LegacyID); err != nil {
			return files, err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM ai_sessions WHERE id = ? AND (project_id IS NULL OR TRIM(project_id) = '' OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = ai_sessions.project_id))`, item.LegacyID); err != nil {
			return files, err
		}
	case "workflow_run":
		_, _ = tx.ExecContext(ctx, `DELETE FROM workflow_run_steps WHERE run_id = ?`, item.LegacyID)
		if _, err := tx.ExecContext(ctx, `DELETE FROM workflow_runs WHERE id = ? AND (project_id IS NULL OR TRIM(project_id) = '' OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = workflow_runs.project_id))`, item.LegacyID); err != nil {
			return files, err
		}
	case "ai_capability_execution":
		if _, err := tx.ExecContext(ctx, `DELETE FROM quarantined_ai_capability_executions WHERE idempotency_key = ?`, item.LegacyID); err != nil {
			return files, err
		}
	case "report":
		if _, err := tx.ExecContext(ctx, `DELETE FROM reports WHERE id = ? AND NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = reports.project_id)`, item.LegacyID); err != nil {
			return files, err
		}
	case "report_external_path":
		// Only the pointer warning belongs to this item; the report ledger stays.
		p := quarantinePayload(item)
		if s, ok := p["file_path"].(string); ok && strings.TrimSpace(s) != "" {
			files = append(files, s)
		}
	case "knowledge_external_file":
		p := quarantinePayload(item)
		if s, ok := p["file_path"].(string); ok && strings.TrimSpace(s) != "" {
			files = append(files, s)
		}
	case "vector_collection":
		// Old global collection is already unregistered/not queried; only ledger.
	default:
		return files, status.InvalidArgument("未知的待归类项类型：%s", item.Kind)
	}
	return files, nil
}

// PublishQuarantineCopyTx creates an authenticated platform copy of a legacy
// non-knowledge object (read-only platform template). The original stays
// isolated; only the new independent object is platform-owned.
func (s *Store) PublishQuarantineCopyTx(ctx context.Context, tx *sql.Tx,
	item QuarantineItemRow, title, sanitizedText, idemKey string,
) (string, bool, error) {
	if !QuarantineKindSupports("publish_platform", item.Kind) || item.Kind == "knowledge_doc" {
		return "", false, status.InvalidArgument("该待归类项不能发布为平台知识/模板：%s", item.Kind)
	}
	if result, _, found, e := idempotencyLookupTx(ctx, tx, "platform", "quarantine", "publish_copy", idemKey); e != nil {
		return "", false, e
	} else if found {
		return result, true, nil
	}
	now := time.Now().UTC().Format(time.RFC3339)
	newID := uuid.NewString()
	title = strings.TrimSpace(title)
	if title == "" {
		title = item.LegacyID
	}
	switch item.Kind {
	case "skill":
		var name, category, desc, version, st, tool, schema string
		var timeout, maxc int64
		if e := tx.QueryRowContext(ctx, `SELECT name, COALESCE(category,''), COALESCE(description,''), COALESCE(version,''), COALESCE(status,''), tool, input_schema, COALESCE(timeout_seconds,0), COALESCE(max_concurrency,1) FROM skills WHERE id = ?`, item.LegacyID).
			Scan(&name, &category, &desc, &version, &st, &tool, &schema, &timeout, &maxc); e != nil {
			return "", false, e
		}
		if strings.TrimSpace(sanitizedText) != "" {
			desc = sanitizedText
		}
		if _, e := tx.ExecContext(ctx, `
			INSERT INTO skills
			  (id, owner_kind, project_id, name, category, description, version, status,
			   tool, input_schema, timeout_seconds, max_concurrency, created_at, updated_at)
			VALUES (?, 'platform', NULL, ?, ?, ?, ?, 'disabled', ?, ?, ?, ?, ?, ?)`,
			newID, title, category, nullable(desc), version, tool, schema,
			nullableInt(timeout), maxc, now, now); e != nil {
			if isUniqueViolation(e) {
				return "", false, status.AlreadyExists("平台目录已有同名技能：%s", title)
			}
			return "", false, e
		}
	case "poc":
		if sanitizedText == "" {
			return "", false, status.InvalidArgument("POC 发布前需要预览确认脱敏后的定义")
		}
		var cve sql.NullString
		var typ, ports, severity, tags, sha string
		if e := tx.QueryRowContext(ctx, `SELECT COALESCE(cve,''), type, scope_ports, COALESCE(severity,''), tags, sha256 FROM pocs WHERE id = ?`, item.LegacyID).
			Scan(&cve, &typ, &ports, &severity, &tags, &sha); e != nil {
			return "", false, e
		}
		if _, e := tx.ExecContext(ctx, `
			INSERT INTO pocs
			  (id, owner_kind, project_id, name, cve, type, definition, template_path,
			   scope_ports, severity, tags, sha256, created_at, updated_at)
			VALUES (?, 'platform', NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)`,
			newID, title, cve, typ, sanitizedText, ports, severity, tags, sha, now, now); e != nil {
			return "", false, e
		}
	case "workflow":
		if sanitizedText == "" {
			return "", false, status.InvalidArgument("工作流发布前需要预览确认脱敏后的定义")
		}
		if _, e := tx.ExecContext(ctx, `
			INSERT INTO workflows
			  (id, owner_kind, project_id, name, description, trigger_type, definition,
			   version, status, created_at, updated_at)
			VALUES (?, 'platform', NULL, ?, '', 'manual', ?, 1, 'draft', ?, ?)`,
			newID, title, sanitizedText, now, now); e != nil {
			return "", false, e
		}
	default:
		return "", false, status.InvalidArgument("该类型不支持发布为平台模板：%s", item.Kind)
	}
	if err := idempotencyRecordTx(ctx, tx, "platform", "quarantine", "publish_copy", idemKey, newID, item.Kind); err != nil {
		return "", false, err
	}
	return newID, false, nil
}

// QuarantinePublishSource returns the chosen source content/title for building
// a sanitized platform copy preview. Only the single object is read; nothing
// else from the quarantine area is included.
func (s *Store) QuarantinePublishSource(ctx context.Context, item QuarantineItemRow) (title, content, meta string, err error) {
	switch item.Kind {
	case "knowledge_doc":
		d, derr := s.KnowledgeDocByIDInternal(ctx, item.LegacyID)
		if derr != nil {
			return "", "", "", derr
		}
		chunks, cerr := s.GetKnowledgeChunksRaw(ctx, item.LegacyID)
		if cerr != nil {
			return "", "", "", cerr
		}
		var parts []string
		for _, c := range chunks {
			parts = append(parts, c.Text)
		}
		return d.Title, strings.Join(parts, "\n\n"), d.Meta, nil
	case "skill":
		var name, category, desc, version, tool string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(category,''), COALESCE(description,''), COALESCE(version,''), tool FROM skills WHERE id = ?`, item.LegacyID).
			Scan(&name, &category, &desc, &version, &tool); e != nil {
			return "", "", "", e
		}
		m, _ := json.Marshal(map[string]string{"category": category, "version": version, "tool": tool})
		return name, desc, string(m), nil
	case "poc":
		var name, def, typ, severity string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, COALESCE(definition,''), type, COALESCE(severity,'') FROM pocs WHERE id = ?`, item.LegacyID).
			Scan(&name, &def, &typ, &severity); e != nil {
			return "", "", "", e
		}
		m, _ := json.Marshal(map[string]string{"format": "yaml", "type": typ, "severity": severity})
		return name, def, string(m), nil
	case "workflow":
		var name, def string
		if e := s.reader.QueryRowContext(ctx, `SELECT name, definition FROM workflows WHERE id = ?`, item.LegacyID).Scan(&name, &def); e != nil {
			return "", "", "", e
		}
		return name, def, `{"format":"json"}`, nil
	default:
		return "", "", "", status.InvalidArgument("该类型不支持发布为平台知识/模板：%s", item.Kind)
	}
}

func (s *Store) LookupIdempotencyTx(ctx context.Context, tx *sql.Tx,
	scopeKind, scopeID, operation, idemKey string,
) (resultRef, detail string, found bool, err error) {
	return idempotencyLookupTx(ctx, tx, scopeKind, scopeID, operation, idemKey)
}

func (s *Store) RecordIdempotencyTx(ctx context.Context, tx *sql.Tx,
	scopeKind, scopeID, operation, idemKey, resultRef, detail string,
) error {
	return idempotencyRecordTx(ctx, tx, scopeKind, scopeID, operation, idemKey, resultRef, detail)
}
