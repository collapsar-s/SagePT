package server

// knowledge_hybrid.go —— P4 作用域化混合检索：关键词基线 + 语义候选。
//
// 安全边界：
//  1. 核心按当前项目构造允许集合（系统当前版本 ∪ 精确选择的平台版本 ∪ 本项目文档）。
//  2. 向量层只收到允许的集合名/文档 ID，且只返回候选 chunk_id / doc_id / distance；
//     它不决定正文、标题或上下文。
//  3. 核心对每个语义候选再次查询允许集合内的 canonical 切片行（正文来自 SQLite），
//     伪造/越界候选丢弃并写审计与事件，不进入 UI 或 AI。
//  4. 语义不可用时按同一允许集合降级纯关键词并如实标记 semantic_used=false。

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

const aiRagSearchTimeout = 5 * time.Second

const (
	hybridKeywordPool  = 120
	hybridSemanticPool = 60
)

type semanticCandidate struct {
	ChunkID  string  `json:"chunk_id"`
	DocID    string  `json:"doc_id"`
	Distance float64 `json:"distance"`
}

func (s *knowledgeServer) HybridSearchKnowledge(ctx context.Context,
	req *pb.HybridSearchRequest,
) (*pb.HybridSearchResponse, error) {
	query := trimEmpty(req.GetQuery())
	if query == "" {
		return &pb.HybridSearchResponse{Status: ToPB(status.InvalidArgument("查询串不能为空"))}, nil
	}
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.HybridSearchResponse{Status: ToPB(pserr)}, nil
	}
	limit := int(req.GetTopK())
	if limit <= 0 {
		limit = 5
	}
	if limit > 50 {
		limit = 50
	}
	offset := req.GetOffset()
	if offset < 0 {
		offset = 0
	}

	fallback := func(note string) *pb.HybridSearchResponse {
		hits, total, err := s.deps.Store.SearchKnowledgePagedScoped(ctx, projectID, query, limit, int(offset))
		if err != nil {
			return &pb.HybridSearchResponse{Status: ToPB(status.As(err))}
		}
		out := &pb.HybridSearchResponse{Status: OK(), SemanticUsed: false,
			SemanticNote: note, TotalHits: int64(total)}
		for _, h := range hits {
			out.Hits = append(out.Hits, toPBKnowledgeHit(h))
		}
		return out
	}

	if s.deps.AIBridge == nil || !aiBridgeReady(s.deps) {
		return fallback("AI 进程不可用，本次仅关键词检索（限定当前项目允许知识集合）"), nil
	}

	docs, derr := s.deps.Store.AllowedKnowledgeDocs(ctx, projectID)
	if derr != nil {
		return &pb.HybridSearchResponse{Status: ToPB(status.As(derr))}, nil
	}
	allowedDocs := make(map[string]bool, len(docs))
	collectionSet := map[string]bool{}
	for _, d := range docs {
		allowedDocs[d.ID] = true
		if name := storage.KnowledgeVectorCollectionForDoc(d); name != "" {
			collectionSet[name] = true
		}
	}
	collections := make([]string, 0, len(collectionSet))
	for name := range collectionSet {
		collections = append(collections, name)
	}
	sort.Strings(collections)
	allowedIDs := make([]string, 0, len(allowedDocs))
	for id := range allowedDocs {
		allowedIDs = append(allowedIDs, id)
	}
	sort.Strings(allowedIDs)
	if len(collections) == 0 {
		return fallback("当前知识范围为空，本次仅关键词检索"), nil
	}

	// 关键词候选池（用于融合）；失败时的降级路仍按页查询。
	bm25, _, kerr := s.deps.Store.SearchKnowledgePagedScoped(ctx, projectID, query, hybridKeywordPool, 0)
	if kerr != nil {
		return &pb.HybridSearchResponse{Status: ToPB(status.As(kerr))}, nil
	}

	reqCtx, cancel := context.WithTimeout(ctx, aiRagSearchTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "vector.scope_search", map[string]any{
		"query": query, "top_k": hybridSemanticPool,
		"allowed_doc_ids": allowedIDs, "collections": collections,
		"scope": map[string]any{"kind": "project", "project_id": projectID},
	})
	if rerr != nil {
		return fallback("混合检索请求失败，本次仅关键词检索"), nil
	}
	var sem struct {
		SemanticUsed bool                `json:"semantic_used"`
		SemanticNote string              `json:"semantic_note"`
		Candidates   []semanticCandidate `json:"candidates"`
	}
	if err := json.Unmarshal(raw, &sem); err != nil {
		return fallback("混合检索响应解析失败，已退回关键词检索"), nil
	}
	if !sem.SemanticUsed {
		note := sem.SemanticNote
		if note == "" {
			note = "语义检索当前不可用，本次仅关键词检索"
		}
		return fallback(note), nil
	}

	validated := make([]storage.KnowledgeHit, 0, len(sem.Candidates))
	seenSemantic := map[string]bool{}
	rejected := 0
	for _, cand := range sem.Candidates {
		chunkID := strings.TrimSpace(cand.ChunkID)
		docID := strings.TrimSpace(cand.DocID)
		if chunkID == "" || docID == "" {
			rejected++
			s.recordVectorHitRejection(ctx, projectID, chunkID, docID, "malformed_candidate")
			continue
		}
		hit, ok, verr := s.deps.Store.GetKnowledgeChunkCandidateForProject(ctx, chunkID, projectID)
		if verr != nil {
			return &pb.HybridSearchResponse{Status: ToPB(status.As(verr))}, nil
		}
		if !ok || hit.DocID != docID || !allowedDocs[hit.DocID] {
			rejected++
			s.recordVectorHitRejection(ctx, projectID, chunkID, docID, "not_in_allowed_set")
			continue
		}
		if seenSemantic[chunkID] {
			continue
		}
		seenSemantic[chunkID] = true
		validated = append(validated, hit)
	}
	if len(sem.Candidates) > 0 && len(validated) == 0 {
		return fallback(fmt.Sprintf("语义候选全部未通过允许集合校验（已拒绝 %d 条），本次仅关键词检索", rejected)), nil
	}

	// 核心侧 RRF 融合：关键词排名 + 已校验语义候选排名。正文全部来自 SQLite。
	kwW, semW := 1.0, 1.0
	if utf8.RuneCountInString(query) >= 8 || strings.Contains(query, " ") {
		semW = 1.15
		kwW = 0.85
	}
	type fusedEntry struct {
		hit   storage.KnowledgeHit
		score float64
	}
	byChunk := map[string]*fusedEntry{}
	add := func(h storage.KnowledgeHit, weight float64, rank int) {
		if _, ok := byChunk[h.ChunkID]; !ok {
			byChunk[h.ChunkID] = &fusedEntry{hit: h}
		}
		byChunk[h.ChunkID].score += weight / float64(60+rank)
		if byChunk[h.ChunkID].hit.Text == "" {
			byChunk[h.ChunkID].hit = h
		}
	}
	for idx, h := range bm25 {
		if !allowedDocs[h.DocID] {
			continue
		}
		add(h, kwW, idx+1)
	}
	for idx, h := range validated {
		add(h, semW, idx+1)
	}
	fused := make([]fusedEntry, 0, len(byChunk))
	for _, e := range byChunk {
		e.hit.Rank = e.score
		fused = append(fused, *e)
	}
	sort.SliceStable(fused, func(i, j int) bool {
		if fused[i].score != fused[j].score {
			return fused[i].score > fused[j].score
		}
		return fused[i].hit.ChunkID < fused[j].hit.ChunkID
	})
	total := len(fused)
	start := int(offset)
	if start > total {
		start = total
	}
	end := start + limit
	if end > total {
		end = total
	}
	out := &pb.HybridSearchResponse{Status: OK(), SemanticUsed: true,
		TotalHits: int64(total), SemanticNote: sem.SemanticNote}
	if rejected > 0 {
		out.SemanticNote = fmt.Sprintf("已丢弃 %d 条越界/伪造向量候选", rejected)
	}
	for _, e := range fused[start:end] {
		out.Hits = append(out.Hits, toPBKnowledgeHit(e.hit))
	}
	return out, nil
}

func (s *knowledgeServer) recordVectorHitRejection(ctx context.Context,
	projectID, chunkID, docID, reason string,
) {
	detail, _ := json.Marshal(map[string]any{
		"project_id": projectID, "chunk_id": clipText(chunkID, 200),
		"doc_id": clipText(docID, 200), "reason": reason,
	})
	if s.deps.Audit != nil {
		_, _ = s.deps.Audit.Append(contextWithoutCancel(ctx), audit.Record{
			EventType: "knowledge_vector_hit_rejected", Actor: audit.ActorSystem, Source: "core",
			ProjectID: projectID, Target: clipText(docID, 120), Detail: string(detail),
		})
	}
	if s.deps.Bus != nil {
		s.deps.Bus.Publish(event.New(event.Event{
			Type: "knowledge_vector_hit_rejected", Source: "core", Actor: audit.ActorSystem,
			ProjectID: projectID, Payload: string(detail),
		}))
	}
}
