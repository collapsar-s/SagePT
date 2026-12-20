package server

// HybridSearchKnowledge（2026-10-03 向量批批次④，所有者拍板「默认融合」）。
//
// 架构（已定口径的落地形状）：向量库 ChromaDB 由 Python 进程独占，Go 不碰 ——
// 所以语义路必须经专线问 AI 进程（`rag.search` handler）。本 handler 的分工：
//
//	① 关键词路（BM25/trigram）在这里跑（storage.SearchKnowledge）—— 它是
//	   **永远可用的基线**：AI 不在 / 模型没就绪 / 专线超时，都退回它，
//	   并在响应里如实标记 semantic_used=false + 原因（D-27 第②道）。
//	② 语义路 + RRF 融合 + 富化在 Python（ai/rag/，设计裁决"RAG 引擎轻量自研"）：
//	   核心把 query 与 top_k 发过去，拿回**已富化、已排序**的命中清单直接映射。
//
// 融合的同一性键 = chunk_id（两路的 id 都来自 knowledge_chunks.id，同一个空间）。

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// aiRagSearchTimeout 是一次混合检索给 AI 进程的预算：本地向量查询毫秒级，
// 加上查询编码（~10ms 实测）与取数富化，5s 已是很宽的余量 —— 超时即降级。
const aiRagSearchTimeout = 5 * time.Second

func (s *knowledgeServer) HybridSearchKnowledge(ctx context.Context,
	req *pb.HybridSearchRequest) (*pb.HybridSearchResponse, error) {
	query := trimEmpty(req.GetQuery())
	if query == "" {
		return &pb.HybridSearchResponse{Status: ToPB(status.InvalidArgument("查询串不能为空"))}, nil
	}

	// ① 基线：关键词路（永远跑 —— 降级时的全部，融合时的输入之一）。
	//    分页口径（2026-10-04 检索分页批）：top_k = 每页条数（≤50），offset = 页偏移；
	//    total_hits 一并返回 —— 界面拿它算页数，"共 X 条"是真实总数（降级路 =
	//    关键词命中总数；融合路 = 两路候选去重后的全量条数）。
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
	bm25, total, err := s.deps.Store.SearchKnowledgePaged(ctx, query, limit, int(offset))
	if err != nil {
		return &pb.HybridSearchResponse{Status: ToPB(status.As(err))}, nil
	}
	fallback := func(note string) *pb.HybridSearchResponse {
		out := &pb.HybridSearchResponse{Status: OK(), SemanticUsed: false, SemanticNote: note,
			TotalHits: int64(total)}
		for _, h := range bm25 {
			out.Hits = append(out.Hits, hitToPB(h))
		}
		return out
	}

	// ② 语义路：AI 进程不在（测试/未接线）→ 如实降级
	if s.deps.AIBridge == nil {
		return fallback("AI 进程不可用，本次仅关键词检索"), nil
	}
	reqCtx, cancel := context.WithTimeout(ctx, aiRagSearchTimeout)
	defer cancel()
	raw, rerr := s.deps.AIBridge.Request(reqCtx, "rag.search", map[string]any{
		"query": query, "top_k": limit, "offset": offset,
	})
	if rerr != nil {
		return fallback("AI 进程当前不可用，本次仅关键词检索"), nil
	}
	var fused struct {
		SemanticUsed bool             `json:"semantic_used"`
		SemanticNote string           `json:"semantic_note"`
		TotalHits    int64            `json:"total_hits"`
		Hits         []map[string]any `json:"hits"`
	}
	if err := json.Unmarshal(raw, &fused); err != nil {
		return fallback(fmt.Sprintf("混合检索响应解析失败，已退回关键词检索: %v", err)), nil
	}
	if !fused.SemanticUsed {
		// AI 侧明确降级（模型未就绪 / 指纹不符）：用它的理由，结果同关键词路。
		// 总数以**核心自己数出来的**为准 —— AI 降级路的候选池是截断窗口，
		// 两个真相源里只留核心这个。
		return fallback(fused.SemanticNote), nil
	}
	out := &pb.HybridSearchResponse{Status: OK(), SemanticUsed: true,
		TotalHits: fused.TotalHits}
	for _, h := range fused.Hits {
		out.Hits = append(out.Hits, fusedHitToPB(h))
	}
	return out, nil
}

// hitToPB 把 storage 检索命中映射成 proto（与 SearchKnowledge 同一形状）。
func hitToPB(h storage.KnowledgeHit) *pb.KnowledgeHit {
	return &pb.KnowledgeHit{
		ChunkId:    h.ChunkID,
		DocId:      h.DocID,
		DocTitle:   h.DocTitle,
		Collection: h.Collection,
		ChunkIndex: fmt.Sprint(h.ChunkIndex),
		Text:       h.Text,
		Rank:       h.Rank,
		SourceType: h.SourceType,
		SourceId:   h.SourceID,
		Meta:       h.Meta,
	}
}

// fusedHitToPB 把 AI 侧融合富化后的命中映射成 proto。缺字段不补默认值 ——
// 富化在 AI 侧完成是契约，核心只做形状搬运（补默认值就是第二个真相源）。
// ⚠️ JSON 反序列化把数字都变成 float64 —— chunk_index 在 AI 侧是 int，
// 这里必须按类型搬运（专挑 string 会把它丢成空串，真机冒烟抓过）。
func fusedHitToPB(h map[string]any) *pb.KnowledgeHit {
	toString := func(v any) string {
		switch n := v.(type) {
		case string:
			return n
		case float64:
			return fmt.Sprint(int64(n))
		case int64:
			return fmt.Sprint(n)
		case int:
			return fmt.Sprint(n)
		default:
			return ""
		}
	}
	return &pb.KnowledgeHit{
		ChunkId:    toString(h["chunk_id"]),
		DocId:      toString(h["doc_id"]),
		DocTitle:   toString(h["doc_title"]),
		Collection: toString(h["collection"]),
		ChunkIndex: toString(h["chunk_index"]),
		Text:       toString(h["text"]),
		Rank:       toFloat(h["rank"]),
		SourceType: toString(h["source_type"]),
		SourceId:   toString(h["source_id"]),
		Meta:       toString(h["meta"]),
	}
}

func toFloat(v any) float64 {
	switch n := v.(type) {
	case float64:
		return n
	case int:
		return float64(n)
	case int64:
		return float64(n)
	default:
		return 0
	}
}
