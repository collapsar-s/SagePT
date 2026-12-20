package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// GetKnowledgeChunksRaw reads chunks without an access filter. It is only for
// core-internal maintenance (vector index building after the scope has been
// resolved by the caller); business reads must go through GetKnowledgeChunks.
func (s *Store) GetKnowledgeChunksRaw(ctx context.Context, docID string) ([]KnowledgeChunkRow, error) {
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

// GetKnowledgeChunkCandidateForProject validates a vector candidate chunk ID
// against the project's allowed knowledge set and returns the canonical row.
// The returned text always comes from SQLite, never from the vector layer.
func (s *Store) GetKnowledgeChunkCandidateForProject(ctx context.Context, chunkID, projectID string) (KnowledgeHit, bool, error) {
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		return KnowledgeHit{}, false, nil
	}
	cond, args := knowledgeAllowedProjectFilter("d.", projectID)
	q := `SELECT c.id, c.doc_id, d.title, d.collection, d.source_type,
	             COALESCE(d.source_id,''), COALESCE(d.meta,''), c.chunk_index, c.text,
	             d.owner_kind, COALESCE(d.logical_id,''), COALESCE(d.version_no,0),
	             COALESCE(d.system_version,''), d.content_hash
	        FROM knowledge_chunks c
	        JOIN knowledge_docs d ON d.id = c.doc_id
	       WHERE c.id = ?` + cond
	var h KnowledgeHit
	err := s.reader.QueryRowContext(ctx, q, append([]any{chunkID}, args...)...).Scan(
		&h.ChunkID, &h.DocID, &h.DocTitle, &h.Collection, &h.SourceType, &h.SourceID,
		&h.Meta, &h.ChunkIndex, &h.Text, &h.OwnerKind, &h.LogicalID, &h.VersionNo,
		&h.SystemVersion, &h.ContentHash)
	if errors.Is(err, sql.ErrNoRows) {
		return KnowledgeHit{}, false, nil
	}
	if err != nil {
		return KnowledgeHit{}, false, fmt.Errorf("校验向量候选失败: %w", err)
	}
	return h, true, nil
}

// VectorChunkForProject returns the canonical chunk row for an allowed doc id.
func (s *Store) VectorChunkForProject(ctx context.Context, chunkID, projectID string) (KnowledgeHit, bool, error) {
	return s.GetKnowledgeChunkCandidateForProject(ctx, chunkID, projectID)
}

// ---------------------------------------------------------------------------
// Scope-partitioned vector registry
// ---------------------------------------------------------------------------

func (s *Store) UpsertScopedVectorCollectionInfo(ctx context.Context,
	collection, scopeKind, scopeID, logicalID string, versionNo int64,
	modelID string, dim, docCount, chunkCount int64,
) error {
	if strings.TrimSpace(collection) == "" || strings.TrimSpace(modelID) == "" || dim <= 0 {
		return status.InvalidArgument("向量集合登记缺模型指纹（collection / model_id / dim）")
	}
	if scopeKind == "" {
		scopeKind = "legacy"
	}
	var existingModel string
	err := s.reader.QueryRowContext(ctx,
		`SELECT embed_model FROM vector_collections WHERE collection = ?`, collection).
		Scan(&existingModel)
	switch {
	case err == nil && existingModel != modelID:
		return status.Conflict(
			"向量集合「%s」已登记模型 %s，与上报的 %s 不一致 —— 换模型必须强制全量重建，不许直接切换",
			collection, existingModel, modelID)
	case errors.Is(err, sql.ErrNoRows):
	case err != nil:
		return fmt.Errorf("读向量集合登记失败: %w", err)
	}
	_, err = s.writer.ExecContext(ctx, `
		INSERT INTO vector_collections
		  (collection, embed_model, embed_dim, doc_count, chunk_count, updated_at,
		   scope_kind, scope_id, logical_id, version_no)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(collection) DO UPDATE SET
		  embed_model=excluded.embed_model, embed_dim=excluded.embed_dim,
		  doc_count=excluded.doc_count, chunk_count=excluded.chunk_count,
		  updated_at=excluded.updated_at, scope_kind=excluded.scope_kind,
		  scope_id=excluded.scope_id, logical_id=excluded.logical_id,
		  version_no=excluded.version_no`,
		collection, modelID, dim, docCount, chunkCount,
		time.Now().UTC().Format(time.RFC3339), scopeKind, scopeID,
		nullable(logicalID), nullableInt(versionNo))
	if err != nil {
		return fmt.Errorf("登记向量集合失败: %w", err)
	}
	return nil
}

func (s *Store) ListVectorCollectionInfos(ctx context.Context) ([]VectorCollectionRow, error) {
	rows, err := s.reader.QueryContext(ctx, `
		SELECT collection, embed_model, embed_dim, doc_count, chunk_count, updated_at,
		       COALESCE(scope_kind,'legacy'), COALESCE(scope_id,''),
		       COALESCE(logical_id,''), COALESCE(version_no,0)
		  FROM vector_collections ORDER BY collection`)
	if err != nil {
		return nil, fmt.Errorf("列向量集合登记失败: %w", err)
	}
	defer rows.Close()
	var out []VectorCollectionRow
	for rows.Next() {
		var r VectorCollectionRow
		if err := rows.Scan(&r.Collection, &r.EmbedModel, &r.EmbedDim, &r.DocCount,
			&r.ChunkCount, &r.UpdatedAt, &r.ScopeKind, &r.ScopeID, &r.LogicalID, &r.VersionNo); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}

func (s *Store) DeleteVectorCollectionRowsForScope(ctx context.Context, scopeKind, scopeID string) (int64, error) {
	res, err := s.writer.ExecContext(ctx,
		`DELETE FROM vector_collections WHERE scope_kind = ? AND scope_id = ?`, scopeKind, scopeID)
	if err != nil {
		return 0, err
	}
	n, _ := res.RowsAffected()
	return n, nil
}

func (s *Store) ClearVectorCollectionInfos(ctx context.Context) error {
	_, err := s.writer.ExecContext(ctx, `DELETE FROM vector_collections`)
	return err
}

// ---------------------------------------------------------------------------
// Scoped vector rebuild/reconcile inputs
// ---------------------------------------------------------------------------

func (s *Store) listPendingDocsWhere(ctx context.Context, where string, args ...any) ([]KnowledgeDocRow, error) {
	rows, err := s.reader.QueryContext(ctx, `SELECT `+knowledgeDocCols+` FROM knowledge_docs
		WHERE vector_status IN (?, ?) AND `+where+` ORDER BY updated_at ASC`,
		append([]any{VectorStatusPending, VectorStatusInProgress}, args...)...)
	if err != nil {
		return nil, fmt.Errorf("列待向量化文档失败: %w", err)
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

func (s *Store) ListProjectDocsPendingVector(ctx context.Context, projectID string) ([]KnowledgeDocRow, error) {
	return s.listPendingDocsWhere(ctx, `owner_kind = 'project' AND project_id = ?`, projectID)
}

func (s *Store) ListProjectOwnedDocs(ctx context.Context, projectID string) ([]KnowledgeDocRow, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT `+knowledgeDocCols+` FROM knowledge_docs
		  WHERE owner_kind = 'project' AND project_id = ? ORDER BY updated_at ASC`, projectID)
	if err != nil {
		return nil, err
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

func (s *Store) ListPlatformDocsPendingVector(ctx context.Context) ([]KnowledgeDocRow, error) {
	return s.listPendingDocsWhere(ctx, `(
		owner_kind = 'platform'
		OR (owner_kind = 'system' AND COALESCE(system_version,'') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1),''))
	)`)
}

func (s *Store) ListPlatformMaintenanceDocs(ctx context.Context) ([]KnowledgeDocRow, error) {
	rows, err := s.reader.QueryContext(ctx, `SELECT `+knowledgeDocCols+` FROM knowledge_docs WHERE
		owner_kind = 'platform'
		OR (owner_kind = 'system' AND COALESCE(system_version,'') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1),''))
		ORDER BY updated_at ASC`)
	if err != nil {
		return nil, err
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

func (s *Store) ResetProjectVectorStates(ctx context.Context, projectID string) (int64, error) {
	res, err := s.writer.ExecContext(ctx, `
		UPDATE knowledge_docs
		   SET vector_status='pending', error=NULL, embed_model=NULL, embed_dim=NULL
		 WHERE owner_kind='project' AND project_id=? AND vector_status <> ?`,
		projectID, VectorStatusPending)
	if err != nil {
		return 0, fmt.Errorf("重置项目向量状态失败: %w", err)
	}
	n, _ := res.RowsAffected()
	_, _ = s.writer.ExecContext(ctx,
		`DELETE FROM vector_collections WHERE scope_kind='project' AND scope_id=?`, projectID)
	return n, nil
}

func (s *Store) ResetPlatformVectorStates(ctx context.Context) (int64, error) {
	res, err := s.writer.ExecContext(ctx, `
		UPDATE knowledge_docs
		   SET vector_status='pending', error=NULL, embed_model=NULL, embed_dim=NULL
		 WHERE owner_kind = 'platform'
		    OR (owner_kind = 'system' AND COALESCE(system_version,'') = COALESCE((SELECT release FROM knowledge_system_release WHERE id = 1),''))`)
	if err != nil {
		return 0, fmt.Errorf("重置平台向量状态失败: %w", err)
	}
	n, _ := res.RowsAffected()
	if _, err := s.writer.ExecContext(ctx, `DELETE FROM vector_collections`); err != nil {
		return n, err
	}
	return n, nil
}

// ResetAllVectorStatesMaintenance resets every owned document's vector status
// and clears all scoped collection registrations. It is called only by the
// platform semantic-model deletion path after the model files are removed.
func (s *Store) ResetAllVectorStatesMaintenance(ctx context.Context) (int64, error) {
	res, err := s.writer.ExecContext(ctx, `
		UPDATE knowledge_docs
		   SET vector_status='pending', error=NULL, embed_model=NULL, embed_dim=NULL
		 WHERE owner_kind <> 'unassigned' AND vector_status <> ?`, VectorStatusPending)
	if err != nil {
		return 0, fmt.Errorf("重置全部作用域向量状态失败: %w", err)
	}
	n, _ := res.RowsAffected()
	if err := s.ClearVectorCollectionInfos(ctx); err != nil {
		return n, fmt.Errorf("清空作用域向量集合登记失败: %w", err)
	}
	return n, nil
}

// CountKnowledgeDocsByVectorStatusForScope counts only docs inside the current
// project's allowed set. It is the sole project-visible index statistic source.
func (s *Store) CountKnowledgeDocsByVectorStatusForScope(ctx context.Context, projectID string) (map[string]int64, error) {
	return s.CountKnowledgeDocsByVectorStatusScoped(ctx, projectID)
}

// KnowledgeDocByIDInternal is an internal maintenance lookup without scope
// filtering. Callers must already have resolved the scope and verified the id.
func (s *Store) KnowledgeDocByIDInternal(ctx context.Context, id string) (KnowledgeDocRow, error) {
	d, err := scanKnowledgeDoc(s.reader.QueryRowContext(ctx,
		`SELECT `+knowledgeDocCols+` FROM knowledge_docs WHERE id = ?`, id))
	if errors.Is(err, sql.ErrNoRows) {
		return KnowledgeDocRow{}, status.NotFound("知识文档不存在：%s", id)
	}
	return d, err
}
