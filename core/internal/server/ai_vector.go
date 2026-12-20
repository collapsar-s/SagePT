package server

// 知识库向量批批次③（2026-10-03）：AI 侧建索引状态机的两条专线方法。
//
//   - knowledge.chunks（只读）：AI 取一份文档的全部切片原文 —— 建索引的取数路。
//     切片器在核心（storage.ChunkContent，切片落库时就切好了），AI 层**不切**，
//     两个进程只共享一种切片口径。
//   - knowledge.vector_report（状态表写入）：AI 把建索引进度如实报给核心落库 ——
//     向量写入进不了 SQLite 事务，设计的既定降级就是「状态表 + 对账」（V6.2 §6.3.2），
//     这条方法就是状态表那半边的写入口。⚠️ 它写的是**向量状态**（vector_status /
//     vector_collections），不是知识库**内容** —— 文档与切片的正文写入口仍在
//     storage 单一写者手里，AI 对知识库内容只读的裁定不变（见 whitelist.go）。

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
)

// aiVectorTimeout 与 knowledge.search 同一量级：全是本地 SQLite 操作，毫秒级，
// 给足余量只为防库被长时间占用。
const aiVectorTimeout = 10 * time.Second

// aiKnowledgeChunks 实现 knowledge.chunks。
type aiKnowledgeChunksParams struct {
	DocID string `json:"doc_id"`
}

func aiKnowledgeChunks(deps Deps, raw json.RawMessage) (any, *aibridge.RPCError) {
	var p aiKnowledgeChunksParams
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "knowledge.chunks 的参数不是约定形状（需要 doc_id）: " + err.Error()}
	}
	id := strings.TrimSpace(p.DocID)
	if id == "" {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "knowledge.chunks 缺 doc_id —— 不知道要取哪份文档"}
	}

	ctx, cancel := context.WithTimeout(context.Background(), aiVectorTimeout)
	defer cancel()
	doc, err := deps.Store.GetKnowledgeDoc(ctx, id)
	if err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError,
			Message: "读知识文档失败：" + err.Error()}
	}
	chunks, err := deps.Store.GetKnowledgeChunks(ctx, id)
	if err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInternalError,
			Message: "读知识切片失败：" + err.Error()}
	}
	out := make([]map[string]any, 0, len(chunks))
	for _, c := range chunks {
		out = append(out, map[string]any{
			"chunk_id":    c.ID,
			"chunk_index": c.ChunkIndex,
			"text":        c.Text,
		})
	}
	return map[string]any{
		"doc": map[string]any{
			"id":           doc.ID,
			"collection":   doc.Collection,
			"title":        doc.Title,
			"content_hash": doc.ContentHash,
			"chunk_count":  doc.ChunkCount,
			// 溯源面（批次④：rag 融合富化语义命中时把这几项填回命中项 ——
			// 界面据此显示出处徽标与「跳到速查台」深链）。
			"source_type": doc.SourceType,
			"source_id":   doc.SourceID,
			"meta":        doc.Meta,
		},
		"chunks": out,
	}, nil
}

// aiKnowledgeVectorReport 实现 knowledge.vector_report —— 状态机的状态上报。
//
// 事件（一次一个）：
//
//	pending        → 问核心要活：回待处理文档清单（pending + 崩溃遗留的
//	                   in_progress）+ 全量文档 id（向量侧对账的依据）
//	doc_in_progress → 某份文档开始向量化
//	doc_done        → 某份文档写入向量库完成（带切片数）
//	doc_failed      → 某份文档失败（带原因，状态表如实记录）
//	finished        → 本轮结束：写 vector_collections（模型指纹）+ 落一条审计
type aiVectorReportParams struct {
	Event       string `json:"event"`
	DocID       string `json:"doc_id"`
	ModelID     string `json:"model_id"`
	Dim         int64  `json:"dim"`
	ChunkCount  int64  `json:"chunk_count"`
	DocCount    int64  `json:"doc_count"`
	FailedCount int64  `json:"failed_count"`
	Error       string `json:"error"`
}

func aiKnowledgeVectorReport(deps Deps, raw json.RawMessage) (any, *aibridge.RPCError) {
	var p aiVectorReportParams
	if err := json.Unmarshal(raw, &p); err != nil {
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "knowledge.vector_report 的参数不是约定 JSON: " + err.Error()}
	}

	ctx, cancel := context.WithTimeout(context.Background(), aiVectorTimeout)
	defer cancel()

	switch p.Event {
	case "pending":
		docs, err := deps.Store.ListKnowledgeDocsPendingVector(ctx)
		if err != nil {
			return nil, vectorInternalErr("问待向量化文档失败：%v", err)
		}
		ids, err := deps.Store.ListKnowledgeDocIDs(ctx)
		if err != nil {
			return nil, vectorInternalErr("列全量文档 id 失败：%v", err)
		}
		total, err := deps.Store.CountKnowledgeDocs(ctx)
		if err != nil {
			return nil, vectorInternalErr("统计文档总数失败：%v", err)
		}
		out := make([]map[string]any, 0, len(docs))
		for _, d := range docs {
			out = append(out, map[string]any{
				"id": d.ID, "collection": d.Collection, "title": d.Title,
				"content_hash":  d.ContentHash,
				"vector_status": d.VectorStatus,
			})
		}
		return map[string]any{
			"docs": out, "total_docs": total, "all_doc_ids": ids,
		}, nil

	case "doc_in_progress", "doc_done", "doc_failed":
		id := strings.TrimSpace(p.DocID)
		if id == "" {
			return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
				Message: "事件 " + p.Event + " 缺 doc_id"}
		}
		st := storage.VectorStatusPending
		var modelID string
		var dim int64
		switch p.Event {
		case "doc_in_progress":
			st = storage.VectorStatusInProgress
		case "doc_done":
			st = storage.VectorStatusDone
			modelID, dim = p.ModelID, p.Dim
		case "doc_failed":
			st = storage.VectorStatusFailed
		}
		if err := deps.Store.SetKnowledgeDocVectorStatus(ctx, id, st, modelID, dim, p.Error); err != nil {
			return nil, vectorInternalErr("推进向量状态失败：%v", err)
		}
		return map[string]any{"ok": true, "doc_id": id, "vector_status": st}, nil

	case "finished":
		modelID := strings.TrimSpace(p.ModelID)
		if modelID == "" || p.Dim <= 0 {
			return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
				Message: "finished 必须带模型指纹（model_id / dim）—— 没有指纹的登记是第二个坐标系的开端"}
		}
		if err := deps.Store.UpsertVectorCollectionInfo(ctx,
			storage.KnowledgeVectorCollection, modelID, p.Dim, p.DocCount, p.ChunkCount); err != nil {
			// D-27 第①道：已登记别的模型 → 这里会拒绝（换模型必须强制全量重建）
			return nil, vectorInternalErr("登记向量集合失败：%v", err)
		}
		if deps.Audit != nil {
			seq, aerr := deps.Audit.Begin(ctx, audit.Record{
				EventType: "knowledge_vector_indexed",
				Actor:     audit.ActorSystem, Source: "ai",
				Target: storage.KnowledgeVectorCollection,
				Detail: fmt.Sprintf(`{"model":%q,"dim":%d,"doc_count":%d,"chunk_count":%d,"failed":%d}`,
					modelID, p.Dim, p.DocCount, p.ChunkCount, p.FailedCount),
			})
			if aerr == nil {
				_ = deps.Audit.Commit(contextWithoutCancel(ctx), seq, "vector_index")
			}
		}
		return map[string]any{"ok": true, "model_id": modelID, "dim": p.Dim}, nil

	default:
		return nil, &aibridge.RPCError{Code: aibridge.CodeInvalidParams,
			Message: "vector_report 不认识事件「" + p.Event + "」（只认 pending/doc_in_progress/doc_done/doc_failed/finished）"}
	}
}

// vectorInternalErr 把 Go 侧错误包成专线 RPCError（原文带回去，让对端能如实记录）。
func vectorInternalErr(format string, args ...any) *aibridge.RPCError {
	return &aibridge.RPCError{Code: aibridge.CodeInternalError,
		Message: fmt.Sprintf(format, args...)}
}
