package storage

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// ---------------------------------------------------------------------------
// P4 knowledge domain types
// ---------------------------------------------------------------------------

type SystemKnowledgeRelease struct {
	Release      string
	ManifestHash string
	UpdatedAt    string
}

type SystemKnowledgeSeed struct {
	ID         string
	LogicalID  string
	Title      string
	Meta       string
	Content    string
	Collection string
}

type PlatformKnowledgeDraftRow struct {
	LogicalID  string
	Collection string
	Title      string
	Content    string
	Meta       string
	UpdatedAt  string
}

type PlatformKnowledgeVersionRow struct {
	LogicalID       string
	VersionNo       int64
	DocID           string
	Title           string
	Collection      string
	ContentHash     string
	Meta            string
	SourceKind      string
	SourceRef       string
	CreatedAt       string
	WithdrawnAt     string
	WithdrawnReason string
	InUse           bool
	Selectable      bool
}

type PlatformKnowledgeEntryRow struct {
	LogicalID  string
	Collection string
	Title      string
	CreatedAt  string
	UpdatedAt  string
	Draft      *PlatformKnowledgeDraftRow
	Versions   []PlatformKnowledgeVersionRow
}

type KnowledgeSelectionRow struct {
	LogicalID       string
	VersionNo       int64
	Title           string
	Collection      string
	ContentHash     string
	SelectedAt      string
	UpdatedAt       string
	WithdrawnAt     string
	WithdrawnReason string
	UpgradeAvailable bool
	LatestVersionNo int64
}

// ---------------------------------------------------------------------------
// System knowledge (version fixed to the installation build)
// ---------------------------------------------------------------------------

func (s *Store) GetSystemKnowledgeRelease(ctx context.Context) (*SystemKnowledgeRelease, error) {
	var r SystemKnowledgeRelease
	err := s.reader.QueryRowContext(ctx,
		`SELECT release, manifest_hash, updated_at FROM knowledge_system_release WHERE id = 1`).
		Scan(&r.Release, &r.ManifestHash, &r.UpdatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("读取系统知识版本失败: %w", err)
	}
	return &r, nil
}

// SeedSystemKnowledgeTx installs the built-in system knowledge for one build.
// Old-release documents stop matching the allowed-set formula immediately and
// are cleaned up after the release marker points at the new build.
func (s *Store) SeedSystemKnowledgeTx(ctx context.Context, tx *sql.Tx,
	release, manifestHash string, docs []SystemKnowledgeSeed,
) (int, error) {
	now := time.Now().UTC().Format(time.RFC3339)
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_system_release (id, release, manifest_hash, updated_at)
		VALUES (1, ?, ?, ?)
		ON CONFLICT(id) DO UPDATE SET
		  release=excluded.release, manifest_hash=excluded.manifest_hash, updated_at=excluded.updated_at`,
		release, manifestHash, now); err != nil {
		return 0, fmt.Errorf("登记系统知识版本失败: %w", err)
	}
	rows, err := tx.QueryContext(ctx,
		`SELECT id FROM knowledge_docs WHERE owner_kind = 'system' AND COALESCE(system_version,'') <> ?`, release)
	if err != nil {
		return 0, err
	}
	var stale []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return 0, err
		}
		stale = append(stale, id)
	}
	rows.Close()
	for _, id := range stale {
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, id); err != nil {
			return 0, err
		}
		if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id = ?`, id); err != nil {
			return 0, err
		}
	}
	inserted := 0
	for _, seed := range docs {
		var exists int
		if err := tx.QueryRowContext(ctx,
			`SELECT COUNT(*) FROM knowledge_docs WHERE owner_kind = 'system' AND id = ? AND system_version = ?`,
			seed.ID, release).Scan(&exists); err != nil {
			return 0, err
		}
		if exists > 0 {
			continue
		}
		collection := seed.Collection
		if collection == "" {
			collection = KnowledgeCollectionSystem
		}
		doc := NewSystemKnowledgeDoc(release, collection, seed.LogicalID, seed.Title)
		doc.ID = seed.ID
		doc.ContentHash = sha256Hex(seed.Content)
		doc.Meta = seed.Meta
		if doc.Meta == "" {
			doc.Meta = `{"format":"md"}`
		}
		doc.UpdatedAt = now
		chunks := ChunkContent(seed.Content)
		if err := s.CreateKnowledgeDocTx(ctx, tx, doc, chunks); err != nil {
			return inserted, err
		}
		inserted++
	}
	return inserted, nil
}

// ---------------------------------------------------------------------------
// Platform shared knowledge: logical entry + editable draft + immutable versions
// ---------------------------------------------------------------------------

const platformVersionCols = `
  v.logical_id, v.version_no, v.doc_id, v.title, v.collection, v.content_hash,
  COALESCE(v.meta,''), v.source_kind, COALESCE(v.source_ref,''), v.created_at,
  COALESCE(v.withdrawn_at,''), COALESCE(v.withdrawn_reason,''),
  EXISTS (SELECT 1 FROM knowledge_project_selections s
           WHERE s.logical_id = v.logical_id AND s.version_no = v.version_no)`

func scanPlatformVersion(row interface{ Scan(...any) error }) (PlatformKnowledgeVersionRow, error) {
	var v PlatformKnowledgeVersionRow
	err := row.Scan(&v.LogicalID, &v.VersionNo, &v.DocID, &v.Title, &v.Collection,
		&v.ContentHash, &v.Meta, &v.SourceKind, &v.SourceRef, &v.CreatedAt,
		&v.WithdrawnAt, &v.WithdrawnReason, &v.InUse)
	v.Selectable = v.WithdrawnAt == ""
	return v, err
}

func (s *Store) GetPlatformKnowledgeVersion(ctx context.Context, logicalID string, versionNo int64) (PlatformKnowledgeVersionRow, error) {
	v, err := scanPlatformVersion(s.reader.QueryRowContext(ctx,
		`SELECT `+platformVersionCols+` FROM knowledge_platform_versions v
		  WHERE v.logical_id = ? AND v.version_no = ?`, strings.TrimSpace(logicalID), versionNo))
	if errors.Is(err, sql.ErrNoRows) {
		return PlatformKnowledgeVersionRow{}, status.NotFound("平台知识版本不存在：%s v%d", logicalID, versionNo)
	}
	if err != nil {
		return PlatformKnowledgeVersionRow{}, fmt.Errorf("读取平台知识版本失败: %w", err)
	}
	return v, nil
}

func (s *Store) ListPlatformKnowledgeVersions(ctx context.Context, logicalID string) ([]PlatformKnowledgeVersionRow, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT `+platformVersionCols+` FROM knowledge_platform_versions v
		  WHERE v.logical_id = ? ORDER BY v.version_no ASC`, strings.TrimSpace(logicalID))
	if err != nil {
		return nil, fmt.Errorf("列平台知识版本失败: %w", err)
	}
	defer rows.Close()
	var out []PlatformKnowledgeVersionRow
	for rows.Next() {
		v, err := scanPlatformVersion(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, rows.Err()
}

func (s *Store) GetPlatformKnowledgeDraft(ctx context.Context, logicalID string) (*PlatformKnowledgeDraftRow, error) {
	var d PlatformKnowledgeDraftRow
	err := s.reader.QueryRowContext(ctx, `
		SELECT d.logical_id, e.collection, d.title, d.content, COALESCE(d.meta,''), d.updated_at
		  FROM knowledge_platform_drafts d
		  JOIN knowledge_platform_entries e ON e.logical_id = d.logical_id
		 WHERE d.logical_id = ?`, logicalID).
		Scan(&d.LogicalID, &d.Collection, &d.Title, &d.Content, &d.Meta, &d.UpdatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("读取平台知识草稿失败: %w", err)
	}
	return &d, nil
}

func (s *Store) ListPlatformKnowledgeEntries(ctx context.Context, keyword string, limit, offset int) ([]PlatformKnowledgeEntryRow, int64, error) {
	where := " WHERE 1=1"
	args := []any{}
	if kw := strings.TrimSpace(keyword); kw != "" {
		where += " AND (e.title LIKE ? ESCAPE '\\' OR e.logical_id LIKE ? ESCAPE '\\')"
		args = append(args, "%"+escapeLike(kw)+"%", "%"+escapeLike(kw)+"%")
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM knowledge_platform_entries e`+where, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("统计平台知识条目失败: %w", err)
	}
	if limit <= 0 {
		limit = 100
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT e.logical_id, e.collection, e.title, e.created_at, e.updated_at
		  FROM knowledge_platform_entries e`+where+`
		 ORDER BY e.updated_at DESC, e.logical_id LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, fmt.Errorf("列平台知识条目失败: %w", err)
	}
	var out []PlatformKnowledgeEntryRow
	for rows.Next() {
		var e PlatformKnowledgeEntryRow
		if err := rows.Scan(&e.LogicalID, &e.Collection, &e.Title, &e.CreatedAt, &e.UpdatedAt); err != nil {
			rows.Close()
			return nil, 0, err
		}
		out = append(out, e)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, 0, err
	}
	rows.Close()
	for i := range out {
		draft, derr := s.GetPlatformKnowledgeDraft(ctx, out[i].LogicalID)
		if derr != nil {
			return nil, 0, derr
		}
		out[i].Draft = draft
		versions, verr := s.ListPlatformKnowledgeVersions(ctx, out[i].LogicalID)
		if verr != nil {
			return nil, 0, verr
		}
		out[i].Versions = versions
	}
	return out, total, nil
}

func (s *Store) CountPlatformCatalogProjectionDocs(ctx context.Context) (int64, error) {
	var n int64
	err := s.reader.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM knowledge_docs
		 WHERE owner_kind = 'platform' AND COALESCE(logical_id,'') = '' AND source_type = 'sync'`).Scan(&n)
	return n, err
}

// ListSelectablePlatformKnowledge lists published platform versions visible in
// the project selection catalog. Withdrawn versions are not offered for new
// selection (existing selections remain listed via ListKnowledgeSelections).
func (s *Store) ListSelectablePlatformKnowledge(ctx context.Context, keyword string, limit, offset int) ([]PlatformKnowledgeVersionRow, int64, error) {
	where := ` WHERE v.withdrawn_at IS NULL`
	args := []any{}
	if kw := strings.TrimSpace(keyword); kw != "" {
		where += ` AND (v.title LIKE ? ESCAPE '\' OR e.title LIKE ? ESCAPE '\')`
		args = append(args, "%"+escapeLike(kw)+"%", "%"+escapeLike(kw)+"%")
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM knowledge_platform_versions v
		  JOIN knowledge_platform_entries e ON e.logical_id = v.logical_id`+where, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("统计可选平台知识失败: %w", err)
	}
	if limit <= 0 {
		limit = 100
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT `+platformVersionCols+`
		  FROM knowledge_platform_versions v
		  JOIN knowledge_platform_entries e ON e.logical_id = v.logical_id`+where+`
		 ORDER BY e.title, v.logical_id, v.version_no DESC LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, fmt.Errorf("列可选平台知识失败: %w", err)
	}
	defer rows.Close()
	var out []PlatformKnowledgeVersionRow
	for rows.Next() {
		v, err := scanPlatformVersion(rows)
		if err != nil {
			return nil, 0, err
		}
		out = append(out, v)
	}
	return out, total, rows.Err()
}

// SavePlatformKnowledgeDraftTx creates or updates the editable platform draft.
// Published versions are never touched.
func (s *Store) SavePlatformKnowledgeDraftTx(ctx context.Context, tx *sql.Tx,
	logicalID, collection, title, content, meta string,
) (PlatformKnowledgeDraftRow, error) {
	logicalID = strings.TrimSpace(logicalID)
	collection = strings.TrimSpace(collection)
	title = strings.TrimSpace(title)
	if collection == "" {
		collection = KnowledgeCollectionUserNotes
	}
	if !ValidKnowledgeCollection(collection) {
		return PlatformKnowledgeDraftRow{}, status.InvalidArgument("知识集合不认识：%s", collection)
	}
	if title == "" {
		return PlatformKnowledgeDraftRow{}, status.InvalidArgument("平台知识草稿标题不能为空")
	}
	if strings.TrimSpace(content) == "" {
		return PlatformKnowledgeDraftRow{}, status.InvalidArgument("平台知识草稿正文不能为空")
	}
	now := time.Now().UTC().Format(time.RFC3339)
	if logicalID == "" {
		logicalID = "kp_" + strings.ReplaceAll(uuid.NewString(), "-", "")
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO knowledge_platform_entries (logical_id, collection, title, created_at, updated_at)
			VALUES (?, ?, ?, ?, ?)`, logicalID, collection, title, now, now); err != nil {
			return PlatformKnowledgeDraftRow{}, fmt.Errorf("创建平台知识条目失败: %w", err)
		}
	} else {
		res, err := tx.ExecContext(ctx, `
			UPDATE knowledge_platform_entries SET collection=?, title=?, updated_at=? WHERE logical_id=?`,
			collection, title, now, logicalID)
		if err != nil {
			return PlatformKnowledgeDraftRow{}, fmt.Errorf("更新平台知识条目失败: %w", err)
		}
		if n, _ := res.RowsAffected(); n == 0 {
			return PlatformKnowledgeDraftRow{}, status.NotFound("平台知识逻辑条目不存在：%s", logicalID)
		}
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_platform_drafts (logical_id, title, content, meta, updated_at)
		VALUES (?, ?, ?, ?, ?)
		ON CONFLICT(logical_id) DO UPDATE SET
		  title=excluded.title, content=excluded.content, meta=excluded.meta, updated_at=excluded.updated_at`,
		logicalID, title, content, nullable(meta), now); err != nil {
		return PlatformKnowledgeDraftRow{}, fmt.Errorf("保存平台知识草稿失败: %w", err)
	}
	return PlatformKnowledgeDraftRow{
		LogicalID: logicalID, Collection: collection, Title: title,
		Content: content, Meta: meta, UpdatedAt: now,
	}, nil
}

func idempotencyLookupTx(ctx context.Context, tx *sql.Tx,
	scopeKind, scopeID, operation, idemKey string,
) (resultRef, detail string, found bool, err error) {
	if strings.TrimSpace(idemKey) == "" {
		return "", "", false, nil
	}
	err = tx.QueryRowContext(ctx, `
		SELECT result_ref, detail FROM knowledge_idempotency
		 WHERE scope_kind = ? AND scope_id = ? AND operation = ? AND idem_key = ?`,
		scopeKind, scopeID, operation, idemKey).Scan(&resultRef, &detail)
	if errors.Is(err, sql.ErrNoRows) {
		return "", "", false, nil
	}
	if err != nil {
		return "", "", false, err
	}
	return resultRef, detail, true, nil
}

func idempotencyRecordTx(ctx context.Context, tx *sql.Tx,
	scopeKind, scopeID, operation, idemKey, resultRef, detail string,
) error {
	if strings.TrimSpace(idemKey) == "" {
		return nil
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_idempotency
		  (scope_kind, scope_id, operation, idem_key, result_ref, detail, created_at)
		VALUES (?, ?, ?, ?, ?, ?, ?)`,
		scopeKind, scopeID, operation, idemKey, resultRef, detail,
		time.Now().UTC().Format(time.RFC3339))
	return err
}

// PublishPlatformKnowledgeTx publishes the current draft as the next immutable
// version. Old versions are never overwritten. idem_key is scoped to platform.
func (s *Store) PublishPlatformKnowledgeTx(ctx context.Context, tx *sql.Tx,
	logicalID, idemKey string,
) (PlatformKnowledgeVersionRow, bool, error) {
	logicalID = strings.TrimSpace(logicalID)
	if logicalID == "" {
		return PlatformKnowledgeVersionRow{}, false, status.InvalidArgument("logical_id 不能为空")
	}
	if result, detail, found, err := idempotencyLookupTx(ctx, tx, "platform", "", "publish", idemKey); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	} else if found {
		if detail != logicalID {
			return PlatformKnowledgeVersionRow{}, false, status.Conflict("同一幂等键已用于发布其他平台逻辑条目")
		}
		parts := strings.SplitN(result, ":", 2)
		version, _ := strconv.ParseInt(parts[len(parts)-1], 10, 64)
		v, verr := s.getPlatformVersionTx(ctx, tx, logicalID, version)
		return v, true, verr
	}
	var collection, title, content, meta string
	err := tx.QueryRowContext(ctx, `
		SELECT e.collection, d.title, d.content, COALESCE(d.meta,'')
		  FROM knowledge_platform_drafts d
		  JOIN knowledge_platform_entries e ON e.logical_id = d.logical_id
		 WHERE d.logical_id = ?`, logicalID).
		Scan(&collection, &title, &content, &meta)
	if errors.Is(err, sql.ErrNoRows) {
		return PlatformKnowledgeVersionRow{}, false, status.NotFound("平台知识草稿不存在：%s", logicalID)
	}
	if err != nil {
		return PlatformKnowledgeVersionRow{}, false, fmt.Errorf("读取平台知识草稿失败: %w", err)
	}
	if strings.TrimSpace(content) == "" || strings.TrimSpace(title) == "" {
		return PlatformKnowledgeVersionRow{}, false, status.InvalidArgument("平台知识草稿为空，不能发布")
	}
	var next int64
	if err := tx.QueryRowContext(ctx,
		`SELECT COALESCE(MAX(version_no),0)+1 FROM knowledge_platform_versions WHERE logical_id = ?`,
		logicalID).Scan(&next); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	now := time.Now().UTC().Format(time.RFC3339)
	doc := NewPlatformVersionDoc(logicalID, next, collection, title)
	doc.ContentHash = sha256Hex(content)
	doc.Meta = meta
	doc.UpdatedAt = now
	chunks := ChunkContent(content)
	if err := s.CreateKnowledgeDocTx(ctx, tx, doc, chunks); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_platform_versions
		  (logical_id, version_no, doc_id, title, collection, content_hash, meta,
		   source_kind, source_ref, created_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, 'manual', '', ?)`,
		logicalID, next, doc.ID, title, collection, doc.ContentHash, nullable(meta), now); err != nil {
		return PlatformKnowledgeVersionRow{}, false, fmt.Errorf("写入平台发布版本失败: %w", err)
	}
	if _, err := tx.ExecContext(ctx,
		`UPDATE knowledge_platform_entries SET title=?, collection=?, updated_at=? WHERE logical_id=?`,
		title, collection, now, logicalID); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	if err := idempotencyRecordTx(ctx, tx, "platform", "", "publish", idemKey,
		fmt.Sprintf("%s:%d", logicalID, next), logicalID); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	v, err := s.getPlatformVersionTx(ctx, tx, logicalID, next)
	return v, false, err
}

func (s *Store) getPlatformVersionTx(ctx context.Context, tx *sql.Tx,
	logicalID string, versionNo int64,
) (PlatformKnowledgeVersionRow, error) {
	v, err := scanPlatformVersion(tx.QueryRowContext(ctx,
		`SELECT `+platformVersionCols+` FROM knowledge_platform_versions v
		  WHERE v.logical_id = ? AND v.version_no = ?`, logicalID, versionNo))
	if errors.Is(err, sql.ErrNoRows) {
		return PlatformKnowledgeVersionRow{}, status.NotFound("平台知识版本不存在：%s v%d", logicalID, versionNo)
	}
	return v, err
}

func (s *Store) WithdrawPlatformKnowledgeVersionTx(ctx context.Context, tx *sql.Tx,
	logicalID string, versionNo int64, reason string,
) (PlatformKnowledgeVersionRow, error) {
	v, err := s.getPlatformVersionTx(ctx, tx, logicalID, versionNo)
	if err != nil {
		return PlatformKnowledgeVersionRow{}, err
	}
	if strings.TrimSpace(v.WithdrawnAt) != "" {
		return v, nil
	}
	reason = strings.TrimSpace(reason)
	if reason == "" {
		reason = "平台下架，停止新选择"
	}
	now := time.Now().UTC().Format(time.RFC3339)
	if _, err := tx.ExecContext(ctx, `
		UPDATE knowledge_platform_versions
		   SET withdrawn_at = ?, withdrawn_reason = ?
		 WHERE logical_id = ? AND version_no = ? AND withdrawn_at IS NULL`,
		now, reason, logicalID, versionNo); err != nil {
		return PlatformKnowledgeVersionRow{}, fmt.Errorf("下架平台知识版本失败: %w", err)
	}
	return s.getPlatformVersionTx(ctx, tx, logicalID, versionNo)
}

// DeletePlatformKnowledgeVersionTx hard-deletes an unreferenced version and its
// immutable carrier document. Referenced versions are protected by both this
// check and the database trigger.
func (s *Store) DeletePlatformKnowledgeVersionTx(ctx context.Context, tx *sql.Tx,
	logicalID string, versionNo int64,
) error {
	v, err := s.getPlatformVersionTx(ctx, tx, logicalID, versionNo)
	if err != nil {
		return err
	}
	if v.InUse {
		return status.Conflict("平台知识版本 %s v%d 仍被项目固定引用，不能硬删除，只能下架", logicalID, versionNo)
	}
	if _, err := tx.ExecContext(ctx, `
		DELETE FROM knowledge_platform_versions WHERE logical_id = ? AND version_no = ?`,
		logicalID, versionNo); err != nil {
		return fmt.Errorf("删除平台知识版本失败: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id = ?`, v.DocID); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id = ?`, v.DocID); err != nil {
		return err
	}
	return nil
}

// CreatePlatformVersionFromContentTx creates a NEW logical entry, draft and v1
// published version in one transaction (used for project publish and quarantine
// publish: the source object never turns into a public object itself).
func (s *Store) CreatePlatformVersionFromContentTx(ctx context.Context, tx *sql.Tx,
	title, collection, content, meta, sourceKind, sourceRef, idemScope, idemKey string,
) (PlatformKnowledgeVersionRow, bool, error) {
	title = strings.TrimSpace(title)
	if title == "" {
		return PlatformKnowledgeVersionRow{}, false, status.InvalidArgument("发布标题不能为空")
	}
	if strings.TrimSpace(content) == "" {
		return PlatformKnowledgeVersionRow{}, false, status.InvalidArgument("发布正文不能为空")
	}
	if collection == "" {
		collection = KnowledgeCollectionUserNotes
	}
	if !ValidKnowledgeCollection(collection) {
		return PlatformKnowledgeVersionRow{}, false, status.InvalidArgument("知识集合不认识：%s", collection)
	}
	requestFingerprint := shortHash(title + "|" + collection + "|" + sha256Hex(content) + "|" + meta)
	if result, detail, found, err := idempotencyLookupTx(ctx, tx, "platform", idemScope, "create_version", idemKey); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	} else if found {
		if detail != "" && detail != requestFingerprint {
			return PlatformKnowledgeVersionRow{}, false, status.Conflict("同一幂等键已用于不同内容的平台发布")
		}
		parts := strings.SplitN(result, ":", 2)
		version, _ := strconv.ParseInt(parts[len(parts)-1], 10, 64)
		v, verr := s.getPlatformVersionTx(ctx, tx, parts[0], version)
		if verr != nil {
			return PlatformKnowledgeVersionRow{}, false, verr
		}
		return v, true, nil
	}
	now := time.Now().UTC().Format(time.RFC3339)
	logicalID := "kp_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_platform_entries (logical_id, collection, title, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?)`, logicalID, collection, title, now, now); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_platform_drafts (logical_id, title, content, meta, updated_at)
		VALUES (?, ?, ?, ?, ?)`, logicalID, title, content, nullable(meta), now); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	doc := NewPlatformVersionDoc(logicalID, 1, collection, title)
	doc.ContentHash = sha256Hex(content)
	doc.Meta = meta
	doc.UpdatedAt = now
	if err := s.CreateKnowledgeDocTx(ctx, tx, doc, ChunkContent(content)); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO knowledge_platform_versions
		  (logical_id, version_no, doc_id, title, collection, content_hash, meta,
		   source_kind, source_ref, created_at)
		VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)`,
		logicalID, doc.ID, title, collection, doc.ContentHash, nullable(meta),
		sourceKind, sourceRef, now); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	if err := idempotencyRecordTx(ctx, tx, "platform", idemScope, "create_version", idemKey,
		fmt.Sprintf("%s:1", logicalID), requestFingerprint); err != nil {
		return PlatformKnowledgeVersionRow{}, false, err
	}
	v, err := s.getPlatformVersionTx(ctx, tx, logicalID, 1)
	return v, false, err
}

// ---------------------------------------------------------------------------
// Project selections
// ---------------------------------------------------------------------------

func (s *Store) GetKnowledgeSelection(ctx context.Context, projectID, logicalID string) (*KnowledgeSelectionRow, error) {
	row, err := scanSelection(s.reader.QueryRowContext(ctx, knowledgeSelectionQuery+`
		 WHERE s.project_id = ? AND s.logical_id = ?`, projectID, logicalID))
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("读取项目知识选择失败: %w", err)
	}
	return &row, nil
}

const knowledgeSelectionQuery = `
	SELECT s.logical_id, s.version_no, e.title, e.collection, v.content_hash,
	       s.selected_at, s.updated_at, COALESCE(v.withdrawn_at,''), COALESCE(v.withdrawn_reason,''),
	       (SELECT COALESCE(MAX(x.version_no), 0) FROM knowledge_platform_versions x
	         WHERE x.logical_id = s.logical_id AND x.withdrawn_at IS NULL)
	  FROM knowledge_project_selections s
	  JOIN knowledge_platform_entries e ON e.logical_id = s.logical_id
	  JOIN knowledge_platform_versions v
	    ON v.logical_id = s.logical_id AND v.version_no = s.version_no`

func scanSelection(row interface{ Scan(...any) error }) (KnowledgeSelectionRow, error) {
	var r KnowledgeSelectionRow
	err := row.Scan(&r.LogicalID, &r.VersionNo, &r.Title, &r.Collection, &r.ContentHash,
		&r.SelectedAt, &r.UpdatedAt, &r.WithdrawnAt, &r.WithdrawnReason, &r.LatestVersionNo)
	r.UpgradeAvailable = r.LatestVersionNo > r.VersionNo
	return r, err
}

func (s *Store) ListKnowledgeSelections(ctx context.Context, projectID string) ([]KnowledgeSelectionRow, error) {
	rows, err := s.reader.QueryContext(ctx, knowledgeSelectionQuery+
		` WHERE s.project_id = ? ORDER BY e.title, s.logical_id`, projectID)
	if err != nil {
		return nil, fmt.Errorf("列项目知识选择失败: %w", err)
	}
	defer rows.Close()
	var out []KnowledgeSelectionRow
	for rows.Next() {
		r, err := scanSelection(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

// SetKnowledgeSelectionTx applies explicit select / upgrade / remove for a
// project. Selecting an already-selected exact version is idempotent; withdrawn
// versions cannot be newly selected or upgraded to.
func (s *Store) SetKnowledgeSelectionTx(ctx context.Context, tx *sql.Tx,
	projectID, logicalID string, versionNo int64, action string,
) (*KnowledgeSelectionRow, error) {
	projectID = strings.TrimSpace(projectID)
	logicalID = strings.TrimSpace(logicalID)
	if projectID == "" || logicalID == "" {
		return nil, status.InvalidArgument("项目知识选择必须指定 project_id 与 logical_id")
	}
	var statusValue string
	if err := tx.QueryRowContext(ctx, `SELECT status FROM projects WHERE id = ?`, projectID).Scan(&statusValue); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, status.NotFound("项目不存在：%s", projectID)
		}
		return nil, err
	}
	if statusValue == "archived" {
		return nil, status.Conflict("项目已归档，不能调整知识选择")
	}
	switch strings.ToLower(strings.TrimSpace(action)) {
	case "remove", "unselect":
		if _, err := tx.ExecContext(ctx, `
			DELETE FROM knowledge_project_selections WHERE project_id = ? AND logical_id = ?`,
			projectID, logicalID); err != nil {
			return nil, fmt.Errorf("移除平台知识选择失败: %w", err)
		}
		return nil, nil
	case "select", "upgrade", "switch":
	default:
		return nil, status.InvalidArgument("未知的知识选择动作：%s", action)
	}
	if versionNo <= 0 {
		return nil, status.InvalidArgument("必须指定精确的平台发布版本号")
	}
	var withdrawnAt sql.NullString
	err := tx.QueryRowContext(ctx, `
		SELECT withdrawn_at FROM knowledge_platform_versions
		 WHERE logical_id = ? AND version_no = ?`, logicalID, versionNo).Scan(&withdrawnAt)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, status.NotFound("平台知识发布版本不存在：%s v%d", logicalID, versionNo)
	}
	if err != nil {
		return nil, err
	}
	if withdrawnAt.Valid && strings.TrimSpace(withdrawnAt.String) != "" {
		return nil, status.Conflict("平台知识版本已下架，不能新选择或升级到该版本")
	}
	now := time.Now().UTC().Format(time.RFC3339)
	var existing int64
	err = tx.QueryRowContext(ctx, `
		SELECT version_no FROM knowledge_project_selections
		 WHERE project_id = ? AND logical_id = ?`, projectID, logicalID).Scan(&existing)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO knowledge_project_selections
			  (project_id, logical_id, version_no, selected_at, updated_at)
			VALUES (?, ?, ?, ?, ?)`, projectID, logicalID, versionNo, now, now); err != nil {
			return nil, fmt.Errorf("保存平台知识选择失败: %w", err)
		}
	case err != nil:
		return nil, err
	case existing != versionNo:
		if _, err := tx.ExecContext(ctx, `
			UPDATE knowledge_project_selections SET version_no = ?, updated_at = ?
			 WHERE project_id = ? AND logical_id = ?`, versionNo, now, projectID, logicalID); err != nil {
			return nil, fmt.Errorf("升级平台知识选择失败: %w", err)
		}
	}
	row, err := scanSelection(tx.QueryRowContext(ctx, knowledgeSelectionQuery+`
		 WHERE s.project_id = ? AND s.logical_id = ?`, projectID, logicalID))
	if err != nil {
		return nil, err
	}
	return &row, nil
}

// ---------------------------------------------------------------------------
// Copy platform version to project
// ---------------------------------------------------------------------------

func (s *Store) CopyPlatformKnowledgeToProjectTx(ctx context.Context, tx *sql.Tx,
	projectID, logicalID string, versionNo int64, title, idemKey string,
) (KnowledgeDocRow, bool, error) {
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		return KnowledgeDocRow{}, false, status.ProjectScopeRequired("复制平台知识必须绑定项目")
	}
	var projectStatus string
	if err := tx.QueryRowContext(ctx, `SELECT status FROM projects WHERE id = ?`, projectID).Scan(&projectStatus); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return KnowledgeDocRow{}, false, status.NotFound("项目不存在：%s", projectID)
		}
		return KnowledgeDocRow{}, false, err
	}
	if projectStatus == "archived" {
		return KnowledgeDocRow{}, false, status.Conflict("项目已归档，不能复制知识")
	}
	if result, detail, found, err := idempotencyLookupTx(ctx, tx, "project", projectID, "copy_platform", idemKey); err != nil {
		return KnowledgeDocRow{}, false, err
	} else if found {
		var d KnowledgeDocRow
		err := tx.QueryRowContext(ctx, `SELECT `+knowledgeDocCols+` FROM knowledge_docs WHERE id = ?`, result).Scan(
			&d.ID, &d.OwnerKind, &d.ProjectID, &d.LogicalID, &d.VersionNo, &d.SystemVersion,
			&d.OriginKind, &d.OriginLogicalID, &d.OriginVersionNo, &d.OriginTitle, &d.OriginDocID,
			&d.Collection, &d.SourceType, &d.SourceID, &d.Title, &d.FilePath, &d.ContentHash,
			&d.ChunkCount, &d.Meta, &d.VectorStatus, &d.RetryCount, &d.Error, &d.EmbedModel,
			&d.EmbedDim, &d.TokenizerVersion, &d.UpdatedAt)
		if err != nil {
			return KnowledgeDocRow{}, false, err
		}
		_ = detail
		return d, true, nil
	}
	var sel int
	if err := tx.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM knowledge_project_selections
		 WHERE project_id = ? AND logical_id = ? AND version_no = ?`,
		projectID, logicalID, versionNo).Scan(&sel); err != nil {
		return KnowledgeDocRow{}, false, err
	}
	if sel == 0 {
		return KnowledgeDocRow{}, false, status.NotFound("当前项目未选择该平台知识发布版本，不能复制")
	}
	v, err := s.getPlatformVersionTx(ctx, tx, logicalID, versionNo)
	if err != nil {
		return KnowledgeDocRow{}, false, err
	}
	rows, err := tx.QueryContext(ctx, `
		SELECT text FROM knowledge_chunks WHERE doc_id = ? ORDER BY chunk_index`, v.DocID)
	if err != nil {
		return KnowledgeDocRow{}, false, err
	}
	var chunks []string
	for rows.Next() {
		var text string
		if err := rows.Scan(&text); err != nil {
			rows.Close()
			return KnowledgeDocRow{}, false, err
		}
		chunks = append(chunks, text)
	}
	rows.Close()
	if len(chunks) == 0 {
		return KnowledgeDocRow{}, false, status.Internal("平台知识版本没有切片，不能复制")
	}
	newTitle := strings.TrimSpace(title)
	if newTitle == "" {
		newTitle = v.Title + "（项目副本）"
	}
	doc := NewProjectKnowledgeDoc(projectID, v.Collection, "copy", "", newTitle)
	doc.ContentHash = v.ContentHash
	doc.Meta = v.Meta
	doc.OriginKind = "platform"
	doc.OriginLogicalID = logicalID
	doc.OriginVersionNo = versionNo
	doc.OriginTitle = v.Title
	doc.OriginDocID = v.DocID
	doc.UpdatedAt = time.Now().UTC().Format(time.RFC3339)
	if err := s.CreateKnowledgeDocTx(ctx, tx, doc, chunks); err != nil {
		return KnowledgeDocRow{}, false, err
	}
	if err := idempotencyRecordTx(ctx, tx, "project", projectID, "copy_platform", idemKey,
		doc.ID, fmt.Sprintf("%s:%d", logicalID, versionNo)); err != nil {
		return KnowledgeDocRow{}, false, err
	}
	return doc, false, nil
}

// ---------------------------------------------------------------------------
// Scope summary + vector scope naming
// ---------------------------------------------------------------------------

func KnowledgeVectorCollectionForSystem(release string) string {
	return "kb_system_" + shortHash(release)
}

func KnowledgeVectorCollectionForPlatform(logicalID string, versionNo int64) string {
	return "kb_platform_" + shortHash(strings.TrimSpace(logicalID)) + "_v" + strconv.FormatInt(versionNo, 10)
}

func KnowledgeVectorCollectionForProject(projectID string) string {
	return "kb_project_" + shortHash(strings.TrimSpace(projectID))
}

func KnowledgeVectorCollectionForCatalog() string { return "kb_platform_catalog" }

func shortHash(v string) string {
	sum := sha256.Sum256([]byte(v))
	return hex.EncodeToString(sum[:])[:16]
}

// KnowledgeVectorCollectionForDoc returns the scope-partitioned vector
// collection for a document row. Legacy unscoped collection names are never
// returned.
func KnowledgeVectorCollectionForDoc(doc KnowledgeDocRow) string {
	switch doc.OwnerKind {
	case "system":
		return KnowledgeVectorCollectionForSystem(doc.SystemVersion)
	case "platform":
		if strings.TrimSpace(doc.LogicalID) != "" && doc.VersionNo > 0 {
			return KnowledgeVectorCollectionForPlatform(doc.LogicalID, doc.VersionNo)
		}
		return KnowledgeVectorCollectionForCatalog()
	case "project":
		return KnowledgeVectorCollectionForProject(doc.ProjectID)
	default:
		return ""
	}
}

type KnowledgeScopeSummary struct {
	SystemRelease          string
	SystemManifestHash     string
	SystemDocs             int64
	SelectedPlatformDocs   int64
	ProjectDocs            int64
	SelectedVersions       []PlatformKnowledgeVersionRow
}

func (s *Store) GetKnowledgeScopeSummary(ctx context.Context, projectID string) (KnowledgeScopeSummary, error) {
	var out KnowledgeScopeSummary
	release, err := s.GetSystemKnowledgeRelease(ctx)
	if err != nil {
		return out, err
	}
	if release != nil {
		out.SystemRelease = release.Release
		out.SystemManifestHash = release.ManifestHash
	}
	cond, args := knowledgeAllowedProjectFilter("", projectID)
	rows, err := s.reader.QueryContext(ctx, `
		SELECT owner_kind, COUNT(*) FROM knowledge_docs WHERE 1=1`+cond+` GROUP BY owner_kind`, args...)
	if err != nil {
		return out, fmt.Errorf("统计知识范围失败: %w", err)
	}
	for rows.Next() {
		var kind string
		var n int64
		if err := rows.Scan(&kind, &n); err != nil {
			rows.Close()
			return out, err
		}
		switch kind {
		case "system":
			out.SystemDocs += n
		case "platform":
			out.SelectedPlatformDocs += n
		case "project":
			out.ProjectDocs += n
		}
	}
	rows.Close()
	selections, err := s.ListKnowledgeSelections(ctx, projectID)
	if err != nil {
		return out, err
	}
	for _, sel := range selections {
		v, verr := s.GetPlatformKnowledgeVersion(ctx, sel.LogicalID, sel.VersionNo)
		if verr != nil {
			continue
		}
		out.SelectedVersions = append(out.SelectedVersions, v)
	}
	return out, nil
}

// PlatformVersionWithdrawn reports whether a published version was withdrawn.
func (s *Store) PlatformVersionWithdrawn(ctx context.Context, logicalID string, versionNo int64) (bool, error) {
	var withdrawn sql.NullString
	err := s.reader.QueryRowContext(ctx, `
		SELECT withdrawn_at FROM knowledge_platform_versions
		 WHERE logical_id = ? AND version_no = ?`, strings.TrimSpace(logicalID), versionNo).Scan(&withdrawn)
	if errors.Is(err, sql.ErrNoRows) {
		return true, nil
	}
	if err != nil {
		return true, err
	}
	return withdrawn.Valid && strings.TrimSpace(withdrawn.String) != "", nil
}

// UpdateProjectKnowledgeFilePath links a project document to its canonical
// project-directory copy after a controlled migration/assign action.
func (s *Store) UpdateProjectKnowledgeFilePath(ctx context.Context, docID, projectID, filePath string) error {
	res, err := s.writer.ExecContext(ctx, `
		UPDATE knowledge_docs SET file_path = ?
		 WHERE id = ? AND owner_kind = 'project' AND project_id = ?`,
		nullable(strings.TrimSpace(filePath)), docID, projectID)
	if err != nil {
		return fmt.Errorf("更新项目知识文件路径失败: %w", err)
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return status.NotFound("当前项目内不存在该知识文档")
	}
	return nil
}


type KnowledgeDeleteTombstone struct {
	DocID      string
	Title      string
	ChunkCount int64
	DeletedAt  string
}

// RecordKnowledgeDeleteTombstoneTx keeps a minimal fact so repeating the same
// project delete is idempotent without revealing other projects' objects.
func (s *Store) RecordKnowledgeDeleteTombstoneTx(ctx context.Context, tx *sql.Tx,
	scopeKind, scopeID, docID, title string, chunkCount int64,
) error {
	_, err := tx.ExecContext(ctx, `
		INSERT OR REPLACE INTO knowledge_delete_tombstones
		  (scope_kind, scope_id, doc_id, title, chunk_count, deleted_at)
		VALUES (?, ?, ?, ?, ?, ?)`, scopeKind, scopeID, docID, title, chunkCount,
		time.Now().UTC().Format(time.RFC3339))
	return err
}

func (s *Store) GetKnowledgeDeleteTombstone(ctx context.Context,
	scopeKind, scopeID, docID string,
) (*KnowledgeDeleteTombstone, error) {
	var t KnowledgeDeleteTombstone
	err := s.reader.QueryRowContext(ctx, `
		SELECT doc_id, title, chunk_count, deleted_at FROM knowledge_delete_tombstones
		 WHERE scope_kind = ? AND scope_id = ? AND doc_id = ?`,
		scopeKind, scopeID, docID).Scan(&t.DocID, &t.Title, &t.ChunkCount, &t.DeletedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &t, nil
}
