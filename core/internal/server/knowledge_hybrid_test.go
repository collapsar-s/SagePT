package server

// HybridSearchKnowledge（2026-10-03 向量批批次④）：核心侧行为 ——
// AI 进程不在时如实降级纯关键词（D-27 第②道），语义路结果原样映射。
// 语义路真实参与的全链路在真机冒烟与 Python 侧单测覆盖（向量库 Python 独占）。

import (
	"context"
	"database/sql"
	"fmt"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

func seedHybridDoc(t *testing.T, h *harness, title string) storage.KnowledgeDocRow {
	t.Helper()
	ctx := context.Background()
	doc := storage.NewKnowledgeDoc(storage.KnowledgeCollectionUserNotes,
		storage.KnowledgeSourceFile, "", title)
	doc.ContentHash = "hash-" + title
	text := "# " + title + "\n\nWAF 绕过的常见思路包括编码变形与分块传输。\n\n```bash\nsqlmap --tamper=space2comment\n```\n"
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

func TestHybridSearchDegradesHonestlyWithoutAIBridge(t *testing.T) {
	// 默认 harness 没有 AIBridge（测试/未接线场景）→ 语义路不可用：
	// 必须返回关键词结果 + semantic_used=false + 人话原因，绝不静默装作融合过。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	doc := seedHybridDoc(t, h, "WAF 绕过笔记")
	_ = doc

	resp, err := cli.HybridSearchKnowledge(context.Background(),
		&pb.HybridSearchRequest{Query: "WAF 绕过", TopK: 5})
	if err != nil {
		t.Fatalf("HybridSearchKnowledge RPC 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("检索不应报错: %s", resp.GetStatus().GetMessage())
	}
	if resp.GetSemanticUsed() {
		t.Fatalf("AI 进程不在时 semantic_used 必须为 false")
	}
	if resp.GetSemanticNote() == "" {
		t.Fatalf("降级必须带人话原因（semantic_note）")
	}
	if len(resp.GetHits()) == 0 {
		t.Fatalf("降级后关键词结果不该为空")
	}
	if resp.GetHits()[0].GetDocTitle() != "WAF 绕过笔记" {
		t.Fatalf("降级结果应是关键词命中，实际 %+v", resp.GetHits()[0])
	}
}

func TestHybridSearchRejectsEmptyQuery(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)

	resp, err := cli.HybridSearchKnowledge(context.Background(),
		&pb.HybridSearchRequest{Query: "   "})
	if err != nil {
		t.Fatalf("RPC 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatalf("空查询必须被拒绝")
	}
}

// TestHybridSearchDegradedPagination 钉分页批（2026-10-04）的降级路行为：
// top_k=每页条数、offset=页偏移、total_hits=命中总数（不是本页条数）；
// 两页窗口不重不漏（bm25 平局用 rowid 裁决，跨页边界才确定）。
func TestHybridSearchDegradedPagination(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	for i := 1; i <= 5; i++ {
		seedHybridDoc(t, h, fmt.Sprintf("WAF 绕过笔记 %d", i))
	}

	page := func(topK int32, offset int64) *pb.HybridSearchResponse {
		t.Helper()
		resp, err := cli.HybridSearchKnowledge(context.Background(),
			&pb.HybridSearchRequest{Query: "WAF 绕过", TopK: topK, Offset: offset})
		if err != nil {
			t.Fatalf("RPC 失败: %v", err)
		}
		if code := resp.GetStatus().GetCode(); code != "" {
			t.Fatalf("检索不应报错: %s", resp.GetStatus().GetMessage())
		}
		return resp
	}

	full := page(50, 0)
	if len(full.GetHits()) < 5 {
		t.Fatalf("5 份文档的命中应 ≥5，实际 %d", len(full.GetHits()))
	}
	if full.GetTotalHits() != int64(len(full.GetHits())) {
		t.Fatalf("整页检索时 total_hits 应等于取回数：%d vs %d",
			full.GetTotalHits(), len(full.GetHits()))
	}

	p1 := page(2, 0)
	p2 := page(2, 2)
	if len(p1.GetHits()) != 2 || len(p2.GetHits()) != 2 {
		t.Fatalf("每页条数应被遵守：p1=%d p2=%d", len(p1.GetHits()), len(p2.GetHits()))
	}
	if p1.GetHits()[0].GetChunkId() != full.GetHits()[0].GetChunkId() ||
		p1.GetHits()[1].GetChunkId() != full.GetHits()[1].GetChunkId() {
		t.Fatalf("第一页窗口错位：p1=%+v full=%+v", p1.GetHits(), full.GetHits())
	}
	if p2.GetHits()[0].GetChunkId() != full.GetHits()[2].GetChunkId() {
		t.Fatalf("第二页应从第 3 条开始：p2=%s full=%s",
			p2.GetHits()[0].GetChunkId(), full.GetHits()[2].GetChunkId())
	}
	if p2.GetTotalHits() != full.GetTotalHits() {
		t.Fatalf("总数跨页应一致：%d vs %d", p2.GetTotalHits(), full.GetTotalHits())
	}
	seen := map[string]bool{}
	for _, h := range append(p1.GetHits(), p2.GetHits()...) {
		if seen[h.GetChunkId()] {
			t.Fatalf("两页之间出现重复命中：%s", h.GetChunkId())
		}
		seen[h.GetChunkId()] = true
	}
}
