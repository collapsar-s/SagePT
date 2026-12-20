package server

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

const aiVectorScopeTimeout = 120 * time.Second

type scopeIndexChunk struct {
	ChunkID    string `json:"chunk_id"`
	ChunkIndex int64  `json:"chunk_index"`
	Text       string `json:"text"`
}

type scopeIndexDoc struct {
	DocID         string            `json:"doc_id"`
	CollectionName string           `json:"collection_name"`
	Collection    string            `json:"collection"`
	ScopeKind     string            `json:"scope_kind"`
	ScopeID       string            `json:"scope_id"`
	LogicalID     string            `json:"logical_id,omitempty"`
	VersionNo     int64             `json:"version_no,omitempty"`
	Chunks        []scopeIndexChunk `json:"chunks"`
}

func vectorRegistryScope(doc storage.KnowledgeDocRow) (kind, scopeID, logicalID string, versionNo int64) {
	switch doc.OwnerKind {
	case "system":
		return "system", doc.SystemVersion, "", 0
	case "platform":
		if strings.TrimSpace(doc.LogicalID) != "" && doc.VersionNo > 0 {
			return "platform_version", doc.LogicalID, doc.LogicalID, doc.VersionNo
		}
		return "platform_catalog", "platform", "", 0
	case "project":
		return "project", doc.ProjectID, "", 0
	default:
		return "", "", "", 0
	}
}

// rebuildScopedDocs sends ONLY the already-scoped pending docs (and their
// explicit scope collection names) to the vector layer, then records the real
// per-document outcome. The vector layer never sees other projects' documents.
func (s *knowledgeServer) rebuildScopedDocs(ctx context.Context,
	docs []storage.KnowledgeDocRow,
) (bool, string) {
	if len(docs) == 0 {
		return false, "当前作用域没有待处理的文档，索引已是最新"
	}
	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return false, "AI 进程当前不可用，未执行向量建索引（关键词检索仍可用）"
	}
	payload := make([]scopeIndexDoc, 0, len(docs))
	byID := make(map[string]storage.KnowledgeDocRow, len(docs))
	for _, doc := range docs {
		name := storage.KnowledgeVectorCollectionForDoc(doc)
		if name == "" {
			continue
		}
		chunks, err := s.deps.Store.GetKnowledgeChunksRaw(ctx, doc.ID)
		if err != nil {
			return false, "读取待索引文档切片失败：" + err.Error()
		}
		outChunks := make([]scopeIndexChunk, 0, len(chunks))
		for _, c := range chunks {
			outChunks = append(outChunks, scopeIndexChunk{
				ChunkID: c.ID, ChunkIndex: c.ChunkIndex, Text: c.Text,
			})
		}
		kind, scopeID, logicalID, versionNo := vectorRegistryScope(doc)
		payload = append(payload, scopeIndexDoc{
			DocID: doc.ID, CollectionName: name, Collection: doc.Collection,
			ScopeKind: kind, ScopeID: scopeID, LogicalID: logicalID, VersionNo: versionNo,
			Chunks: outChunks,
		})
		byID[doc.ID] = doc
	}
	if len(payload) == 0 {
		return false, "当前作用域没有可索引的文档"
	}
	reqCtx, cancel := context.WithTimeout(ctx, aiVectorScopeTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.scope_index", map[string]any{"docs": payload})
	if rerr != nil {
		return false, "向量服务不可用，未写入任何索引结果：" + rerr.Error()
	}
	var resp struct {
		OK      bool   `json:"ok"`
		ModelID string `json:"model_id"`
		Dim     int64  `json:"dim"`
		Reason  string `json:"reason"`
		Results []struct {
			DocID      string `json:"doc_id"`
			ChunkCount int64  `json:"chunk_count"`
		} `json:"results"`
		Failed []struct {
			DocID string `json:"doc_id"`
			Error string `json:"error"`
		} `json:"failed"`
	}
	if err := json.Unmarshal(raw, &resp); err != nil {
		return false, "向量服务回执解析失败：" + err.Error()
	}
	if !resp.OK {
		reason := resp.Reason
		if reason == "" {
			reason = "模型不可用"
		}
		return false, "语义索引未启用（关键词检索与引用照常）：" + reason
	}
	type groupKey struct{ name, kind, scopeID, logicalID string; versionNo int64 }
	groups := map[groupKey]struct{ docs, chunks int64 }{}
	for _, r := range resp.Results {
		doc, ok := byID[r.DocID]
		if !ok {
			continue
		}
		if err := s.deps.Store.SetKnowledgeDocVectorStatus(ctx, doc.ID,
			storage.VectorStatusDone, resp.ModelID, resp.Dim, ""); err != nil {
			return false, "写入向量完成状态失败：" + err.Error()
		}
		kind, scopeID, logicalID, versionNo := vectorRegistryScope(doc)
		k := groupKey{storage.KnowledgeVectorCollectionForDoc(doc), kind, scopeID, logicalID, versionNo}
		g := groups[k]
		g.docs++
		g.chunks += r.ChunkCount
		groups[k] = g
	}
	for _, f := range resp.Failed {
		if _, ok := byID[f.DocID]; !ok {
			continue
		}
		_ = s.deps.Store.SetKnowledgeDocVectorStatus(ctx, f.DocID, storage.VectorStatusFailed, "", 0, f.Error)
	}
	for k, g := range groups {
		if err := s.deps.Store.UpsertScopedVectorCollectionInfo(ctx, k.name, k.kind, k.scopeID,
			k.logicalID, k.versionNo, resp.ModelID, resp.Dim, g.docs, g.chunks); err != nil {
			return true, fmt.Sprintf("索引已写入但登记失败：%s", status.As(err).Message)
		}
	}
	detail := fmt.Sprintf("已完成 %d 份文档的向量索引，失败 %d 份；只写入当前作用域的独立集合",
		len(resp.Results), len(resp.Failed))
	return true, detail
}

func (s *knowledgeServer) reconcileProjectVectors(ctx context.Context, projectID string) (int64, string) {
	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return 0, "AI 进程当前不可用，未对账（关键词检索仍可用）"
	}
	docs, err := s.deps.Store.ListProjectOwnedDocs(ctx, projectID)
	if err != nil {
		return 0, "列项目文档失败：" + err.Error()
	}
	live := make([]string, 0, len(docs))
	for _, d := range docs {
		live = append(live, d.ID)
	}
	collections := []map[string]any{{
		"name": storage.KnowledgeVectorCollectionForProject(projectID),
		"live_doc_ids": live,
	}}
	reqCtx, cancel := context.WithTimeout(ctx, aiVectorReconcileTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.scope_reconcile", map[string]any{"collections": collections})
	if rerr != nil {
		return 0, "AI 进程当前不可用，未对账：" + rerr.Error()
	}
	var out struct {
		Removed int64  `json:"removed"`
		Detail  string `json:"detail"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return 0, "对账回执解析失败：" + err.Error()
	}
	detail := out.Detail
	if detail == "" {
		detail = fmt.Sprintf("对账完成，清理孤儿向量 %d 条", out.Removed)
	}
	return out.Removed, detail
}

func (s *knowledgeServer) reconcilePlatformVectors(ctx context.Context) (int64, string) {
	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return 0, "AI 进程当前不可用，未对账（关键词检索仍可用）"
	}
	docs, err := s.deps.Store.ListPlatformMaintenanceDocs(ctx)
	if err != nil {
		return 0, "列平台文档失败：" + err.Error()
	}
	byCollection := map[string][]string{}
	for _, d := range docs {
		name := storage.KnowledgeVectorCollectionForDoc(d)
		if name != "" {
			byCollection[name] = append(byCollection[name], d.ID)
		}
	}
	names := make([]string, 0, len(byCollection))
	for n := range byCollection {
		names = append(names, n)
	}
	sort.Strings(names)
	collections := make([]map[string]any, 0, len(names))
	for _, n := range names {
		collections = append(collections, map[string]any{"name": n, "live_doc_ids": byCollection[n]})
	}
	if len(collections) == 0 {
		return 0, "平台目录当前没有知识文档，无需对账"
	}
	reqCtx, cancel := context.WithTimeout(ctx, aiVectorReconcileTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.scope_reconcile", map[string]any{"collections": collections})
	if rerr != nil {
		return 0, "AI 进程当前不可用，未对账：" + rerr.Error()
	}
	var out struct {
		Removed int64  `json:"removed"`
		Detail  string `json:"detail"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return 0, "对账回执解析失败：" + err.Error()
	}
	return out.Removed, out.Detail
}

func (s *knowledgeServer) rebuildPlatformVectors(ctx context.Context, fresh bool) (bool, string) {
	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return false, "AI 进程当前不可用，未执行平台向量建索引（关键词检索仍可用）"
	}
	if fresh {
		if _, err := s.deps.Store.ResetPlatformVectorStates(ctx); err != nil {
			return false, "重置平台向量状态失败：" + err.Error()
		}
	}
	docs, err := s.deps.Store.ListPlatformDocsPendingVector(ctx)
	if err != nil {
		return false, "列平台待索引文档失败：" + err.Error()
	}
	return s.rebuildScopedDocs(ctx, docs)
}
