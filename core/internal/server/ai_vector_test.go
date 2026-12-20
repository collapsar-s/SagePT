package server

// 向量批批次③（2026-10-03）：knowledge.chunks / knowledge.vector_report 两条
// 专线方法的竖切验证 —— 白名单放行、取数只读、状态推进落库、指纹登记带 D-27 闸。

import (
	"context"
	"database/sql"
	"encoding/json"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/aibridge"
	"github.com/sagept/sagept/core/internal/storage"
)

func seedVectorDoc(t *testing.T, h *harness, title string) storage.KnowledgeDocRow {
	t.Helper()
	ctx := context.Background()
	doc := storage.NewKnowledgeDoc(storage.KnowledgeCollectionUserNotes,
		storage.KnowledgeSourceFile, "", title)
	doc.ContentHash = "hash-" + title
	text := "# " + title + "\n\n常见手法包括哈希传递。\n\n```bash\nmimikatz # sekurlsa::logonpasswords\n```\n"
	chunks := storage.ChunkContent(text)
	if len(chunks) == 0 {
		t.Fatalf("切片数不能为 0")
	}
	if err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.CreateKnowledgeDocTx(ctx, tx, doc, chunks)
	}); err != nil {
		t.Fatalf("建文档失败: %v", err)
	}
	return doc
}

func mustDispatch(t *testing.T, dispatch func(string, json.RawMessage) (any, *aibridge.RPCError),
	method string, params any) map[string]any {
	t.Helper()
	raw, _ := json.Marshal(params)
	out, rerr := dispatch(method, raw)
	if rerr != nil {
		t.Fatalf("%s 被拒: [%d] %s", method, rerr.Code, rerr.Message)
	}
	obj, ok := out.(map[string]any)
	if !ok {
		t.Fatalf("%s result 应为对象，实际 %T", method, out)
	}
	return obj
}

func TestAIKnowledgeChunksReturnsDocAndChunks(t *testing.T) {
	h := newHarness(t)
	doc := seedVectorDoc(t, h, "内网横向笔记")
	dispatch := AIDispatcher(h.deps)

	out := mustDispatch(t, dispatch, "knowledge.chunks", map[string]any{"doc_id": doc.ID})
	docOut, _ := out["doc"].(map[string]any)
	if docOut["id"] != doc.ID || docOut["title"] != "内网横向笔记" {
		t.Fatalf("doc 元数据不对: %v", docOut)
	}
	chunks, _ := out["chunks"].([]map[string]any)
	if len(chunks) == 0 {
		t.Fatalf("切片不能为空")
	}
	first := chunks[0]
	if _, ok := first["text"].(string); !ok || !strings.Contains(first["chunk_id"].(string), doc.ID) {
		t.Fatalf("切片形状不对: %v", first)
	}

	// 不存在的文档：显式报错（不许返回"看起来像空"的假成功）
	raw, _ := json.Marshal(map[string]any{"doc_id": "no-such-doc"})
	if _, rerr := dispatch("knowledge.chunks", raw); rerr == nil {
		t.Fatalf("不存在的文档必须报错")
	}
}

func TestAIKnowledgeVectorReportStateFlow(t *testing.T) {
	h := newHarness(t)
	doc := seedVectorDoc(t, h, "待索引文档")
	dispatch := AIDispatcher(h.deps)
	ctx := context.Background()

	// ① pending：排队中的文档必须回来，并带全量 id（向量侧对账依据）
	out := mustDispatch(t, dispatch, "knowledge.vector_report", map[string]any{"event": "pending"})
	docs, _ := out["docs"].([]map[string]any)
	found := false
	for _, d := range docs {
		if d["id"] == doc.ID {
			found = true
		}
	}
	if !found {
		t.Fatalf("pending 清单应包含待处理文档: %v", out)
	}
	ids, _ := out["all_doc_ids"].([]string)
	if len(ids) == 0 {
		t.Fatalf("all_doc_ids 不能为空（对账依据）")
	}

	// ② in_progress → done（带指纹）
	mustDispatch(t, dispatch, "knowledge.vector_report",
		map[string]any{"event": "doc_in_progress", "doc_id": doc.ID})
	got, err := h.store.GetKnowledgeDoc(ctx, doc.ID)
	if err != nil || got.VectorStatus != storage.VectorStatusInProgress {
		t.Fatalf("in_progress 应落库: %v %v", got, err)
	}
	mustDispatch(t, dispatch, "knowledge.vector_report",
		map[string]any{"event": "doc_done", "doc_id": doc.ID,
			"model_id": "bge-m3-int8", "dim": 1024, "chunk_count": 2})
	got, err = h.store.GetKnowledgeDoc(ctx, doc.ID)
	if err != nil || got.VectorStatus != storage.VectorStatusDone ||
		got.EmbedModel != "bge-m3-int8" || got.EmbedDim != 1024 {
		t.Fatalf("done 应带指纹落库: %v %v", got, err)
	}

	// ③ done 不再回到 pending 清单（幂等）
	out = mustDispatch(t, dispatch, "knowledge.vector_report", map[string]any{"event": "pending"})
	for _, d := range out["docs"].([]map[string]any) {
		if d["id"] == doc.ID {
			t.Fatalf("done 的文档不该再出现在 pending 清单")
		}
	}

	// ④ finished：写 vector_collections 第一行（模型指纹）
	mustDispatch(t, dispatch, "knowledge.vector_report",
		map[string]any{"event": "finished", "model_id": "bge-m3-int8", "dim": 1024,
			"doc_count": 1, "chunk_count": 2, "failed_count": 0})

	// ⑤ 换模型再报 finished：D-27 第①道必须拒绝（强制全量重建的闸）
	raw, _ := json.Marshal(map[string]any{"event": "finished",
		"model_id": "some-other-model", "dim": 768})
	if _, rerr := dispatch("knowledge.vector_report", raw); rerr == nil {
		t.Fatalf("换模型直接登记必须被拒绝")
	}
}

func TestAIKnowledgeVectorReportRejectsUnknownEvent(t *testing.T) {
	h := newHarness(t)
	dispatch := AIDispatcher(h.deps)
	raw, _ := json.Marshal(map[string]any{"event": "clear_everything"})
	if _, rerr := dispatch("knowledge.vector_report", raw); rerr == nil {
		t.Fatalf("不认识的事件必须被拒绝")
	}
}
