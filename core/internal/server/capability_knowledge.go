package server

// capability_knowledge.go —— P4 AI 知识能力：统一使用项目允许知识集合
// （当前系统版本 ∪ 项目明确选择的平台发布版本 ∪ 本项目知识）。
// 模型不能传 project_id/scope_id/索引名；项目来自执行授权解析出的会话。

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

type capabilityKnowledgeDocsArgs struct {
	Keyword  string `json:"keyword"`
	FileType string `json:"file_type"`
	Limit    int    `json:"limit"`
	Offset   int    `json:"offset"`
}

type capabilityKnowledgeDocArgs struct {
	DocID      string `json:"doc_id"`
	ChunkLimit int    `json:"chunk_limit"`
}

type capabilityKnowledgeHybridArgs struct {
	Query string `json:"query"`
	TopK  int    `json:"top_k"`
}

func capabilityKnowledgeScope(projectID string) string {
	if strings.TrimSpace(projectID) == "" {
		return "unscoped"
	}
	return "project_allowed_set"
}

func capabilityKnowledgeCollectionList(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	rows, err := deps.Store.ListKnowledgeCollectionsScoped(scoped, projectID)
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	items := make([]map[string]any, 0, len(rows))
	var docs, chunks int64
	for _, row := range rows {
		docs += row.DocCount
		chunks += row.ChunkCount
		items = append(items, map[string]any{
			"collection": row.Collection, "doc_count": row.DocCount, "chunk_count": row.ChunkCount,
		})
	}
	return capabilityResult{
		Status: "succeeded",
		Summary: fmt.Sprintf("当前项目允许知识范围包含 %d 个集合、%d 份文档、%d 个切片",
			len(items), docs, chunks),
		Data: map[string]any{
			"scope": capabilityKnowledgeScope(projectID), "project_id": projectID,
			"items": items, "total_docs": docs, "total_chunks": chunks,
		},
	}, nil
}

func capabilityKnowledgeDocsList(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityKnowledgeDocsArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument("knowledge.docs.list 的参数不是约定形状: %v", err)
	}
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 20
	}
	if limit > 100 {
		limit = 100
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	rows, total, err := deps.Store.ListKnowledgeDocsScoped(scoped, projectID,
		strings.TrimSpace(args.Keyword), strings.TrimSpace(args.FileType), int64(limit), int64(args.Offset))
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	items := make([]map[string]any, 0, len(rows))
	for _, doc := range rows {
		items = append(items, map[string]any{
			"doc_id": doc.ID, "title": doc.Title, "collection": doc.Collection,
			"source_type": doc.SourceType, "owner_kind": doc.OwnerKind,
			"logical_id": doc.LogicalID, "version_no": doc.VersionNo,
			"system_version": doc.SystemVersion, "content_hash": doc.ContentHash,
			"chunk_count": doc.ChunkCount, "vector_status": doc.VectorStatus,
			"origin_kind": doc.OriginKind, "origin_logical_id": doc.OriginLogicalID,
			"origin_version_no": doc.OriginVersionNo, "origin_title": doc.OriginTitle,
			"updated_at": doc.UpdatedAt,
		})
	}
	return capabilityResult{
		Status: "succeeded",
		Summary: fmt.Sprintf("当前项目允许知识范围共 %d 份文档，本次返回 %d 份", total, len(items)),
		Data: map[string]any{
			"scope": capabilityKnowledgeScope(projectID), "items": items,
			"total": total, "returned": len(items),
		},
	}, nil
}

func capabilityKnowledgeDocGet(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityKnowledgeDocArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument("knowledge.doc.get 的参数不是约定形状: %v", err)
	}
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	id := strings.TrimSpace(args.DocID)
	if id == "" {
		return capabilityResult{}, status.InvalidArgument("knowledge.doc.get 缺 doc_id")
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	doc, err := deps.Store.GetKnowledgeDoc(scoped, id)
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	chunks, err := deps.Store.GetKnowledgeChunks(scoped, id)
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	limit := args.ChunkLimit
	if limit <= 0 {
		limit = 20
	}
	if limit > len(chunks) {
		limit = len(chunks)
	}
	items := make([]map[string]any, 0, limit)
	for _, chunk := range chunks[:limit] {
		items = append(items, map[string]any{
			"chunk_id": chunk.ID, "chunk_index": chunk.ChunkIndex,
			"text": clipText(chunk.Text, 6000), "token_count": chunk.TokenCount,
			"doc_id": doc.ID, "doc_title": doc.Title, "content_hash": doc.ContentHash,
		})
	}
	return capabilityResult{
		Status: "succeeded",
		Summary: fmt.Sprintf("已读取知识文档「%s」（共 %d 个切片，本次返回 %d 个）",
			doc.Title, len(chunks), len(items)),
		BusinessRef: doc.ID,
		Data: map[string]any{
			"scope": capabilityKnowledgeScope(projectID), "doc_id": doc.ID,
			"title": doc.Title, "collection": doc.Collection, "source_type": doc.SourceType,
			"owner_kind": doc.OwnerKind, "logical_id": doc.LogicalID,
			"version_no": doc.VersionNo, "system_version": doc.SystemVersion,
			"content_hash": doc.ContentHash, "origin_kind": doc.OriginKind,
			"origin_logical_id": doc.OriginLogicalID, "origin_version_no": doc.OriginVersionNo,
			"origin_title": doc.OriginTitle, "chunk_count": doc.ChunkCount,
			"vector_status": doc.VectorStatus, "meta": doc.Meta, "updated_at": doc.UpdatedAt,
			"chunks": items, "returned": len(items),
		},
	}, nil
}

func capabilityKnowledgeHitMap(h storage.KnowledgeHit) map[string]any {
	return map[string]any{
		"chunk_id": h.ChunkID, "doc_id": h.DocID, "doc_title": h.DocTitle,
		"collection": h.Collection, "chunk_index": h.ChunkIndex, "text": h.Text,
		"rank": h.Rank, "source_type": h.SourceType, "source_id": h.SourceID,
		"meta": h.Meta, "owner_kind": h.OwnerKind, "logical_id": h.LogicalID,
		"version_no": h.VersionNo, "system_version": h.SystemVersion,
		"content_hash": h.ContentHash,
	}
}

func capabilityKnowledgeHybridSearch(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityKnowledgeHybridArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument("knowledge.hybrid_search 的参数不是约定形状: %v", err)
	}
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	query := strings.TrimSpace(args.Query)
	if query == "" {
		return capabilityResult{}, status.InvalidArgument("knowledge.hybrid_search 缺 query")
	}
	topK := args.TopK
	if topK <= 0 {
		topK = 5
	}
	if topK > 50 {
		topK = 50
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	srv := &knowledgeServer{deps: deps}
	resp, rerr := srv.HybridSearchKnowledge(scoped, &pb.HybridSearchRequest{
		Query: query, TopK: int32(topK),
	})
	if rerr != nil {
		return capabilityResult{}, status.As(rerr)
	}
	if resp.GetStatus().GetCode() != "" {
		return capabilityResult{}, &status.Error{Code: resp.Status.Code, Message: resp.Status.Message}
	}
	items := make([]map[string]any, 0, len(resp.GetHits()))
	for _, h := range resp.GetHits() {
		items = append(items, map[string]any{
			"chunk_id": h.ChunkId, "doc_id": h.DocId, "doc_title": h.DocTitle,
			"collection": h.Collection, "chunk_index": h.ChunkIndex, "text": h.Text,
			"rank": h.Rank, "source_type": h.SourceType, "source_id": h.SourceId,
			"meta": h.Meta, "owner_kind": h.OwnerKind, "logical_id": h.LogicalId,
			"version_no": h.VersionNo, "system_version": h.SystemVersion,
			"content_hash": h.ContentHash,
		})
	}
	return capabilityResult{
		Status: "succeeded",
		Summary: fmt.Sprintf("混合检索完成：当前项目允许知识范围命中 %d 条资料", len(items)),
		Data: map[string]any{
			"scope": capabilityKnowledgeScope(projectID), "hits": items,
			"count": len(items), "total_hits": resp.GetTotalHits(),
			"semantic_used": resp.GetSemanticUsed(), "semantic_note": resp.GetSemanticNote(),
		},
	}, nil
}

func capabilityAnyString(v any) string {
	if v == nil {
		return ""
	}
	return fmt.Sprint(v)
}

func capabilityKnowledgeIndexStatus(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	projectID := strings.TrimSpace(inv.Session.ProjectID)
	if projectID == "" {
		return capabilityResult{}, status.ProjectScopeRequired("知识能力必须绑定项目")
	}
	scoped := knowledgeProjectContext(ctx, projectID)
	srv := &knowledgeServer{deps: deps}
	resp, rerr := srv.GetVectorIndexStatus(scoped, &pb.GetVectorIndexStatusRequest{})
	if rerr != nil {
		return capabilityResult{}, status.As(rerr)
	}
	if resp.GetStatus().GetCode() != "" {
		return capabilityResult{}, &status.Error{Code: resp.Status.Code, Message: resp.Status.Message}
	}
	counts := map[string]int64{
		storage.VectorStatusPending: resp.GetDocsPending(),
		storage.VectorStatusInProgress: resp.GetDocsInProgress(),
		storage.VectorStatusDone: resp.GetDocsDone(),
		storage.VectorStatusFailed: resp.GetDocsFailed(),
	}
	var registry map[string]any
	if resp.GetRegistered() {
		registry = map[string]any{
			"embed_model": resp.GetRegisteredModel(), "embed_dim": resp.GetRegisteredDim(),
			"updated_at": resp.GetRegisteredAt(),
		}
	}
	return capabilityResult{
		Status: "succeeded",
		Summary: fmt.Sprintf("当前项目允许知识范围共 %d 份文档；语义索引完成 %d 份",
			resp.GetDocsTotal(), resp.GetDocsDone()),
		Data: map[string]any{
			"scope": capabilityKnowledgeScope(projectID),
			"document_status_counts": counts, "total_docs": resp.GetDocsTotal(),
			"vector_collection": registry,
		},
	}, nil
}
