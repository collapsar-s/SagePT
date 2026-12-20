package server

import (
	"context"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
)

// 知识库第一批的竖切最短路（服务层）：上传 → 列 → 搜（trigram + 短查询兜底）
// → 溯源详情 → 删连带 → 再搜为空，并核审计链。
//
// 验的是**接线**（服务注册、Status 填没填、切片数回没回、出处带没带）——
// 这些出错的表现都是"界面上一片空白"，包内单测抓不到。
func TestKnowledgeLifecycleOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewKnowledgeServiceClient(conn)

	// ① 上传：标题/格式/内容齐全，切片与索引同事务落库。
	created, err := cli.UpsertKnowledgeDoc(ctx, &pb.UpsertKnowledgeDocRequest{
		Title:    "内网横向笔记",
		FileType: "md",
		Content:  "# 内网横向\n\n哈希传递是横向移动的常见手法。\n\n```bash\nmimikatz # sekurlsa::logonpasswords\n```\n\n凭据要离线分析。",
	})
	if err != nil {
		t.Fatalf("UpsertKnowledgeDoc 的 RPC 本身失败: %v", err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("上传文档返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	doc := created.GetDoc()
	if doc.GetId() == "" || doc.GetChunkCount() == 0 {
		t.Fatalf("回读文档缺 id 或切片数: %+v", doc)
	}
	if doc.GetCollection() != "user_notes" || doc.GetSourceType() != "file" {
		t.Fatalf("第一批 collection 恒为 user_notes / source_type 恒为 file: %+v", doc)
	}
	if doc.GetVectorStatus() != "pending" {
		t.Fatalf("第一批向量状态应如实为 pending: %q", doc.GetVectorStatus())
	}
	if !strings.Contains(doc.GetMeta(), `"format":"md"`) {
		t.Fatalf("meta.format 应由核心写入: %q", doc.GetMeta())
	}

	// ② 列：keyword 过滤生效。
	list, err := cli.ListKnowledgeDocs(ctx, &pb.ListKnowledgeDocsRequest{
		Keyword: "横向", Page: &pb.PageRequest{PageSize: 50},
	})
	if err != nil {
		t.Fatalf("ListKnowledgeDocs RPC 失败: %v", err)
	}
	if code := list.GetStatus().GetCode(); code != "" {
		t.Fatalf("列文档返回错误 [%s] %s", code, list.GetStatus().GetMessage())
	}
	if list.GetPage().GetTotal() != 1 || len(list.GetDocs()) != 1 {
		t.Fatalf("列文档应命中 1 条: total=%d", list.GetPage().GetTotal())
	}

	// ③ 搜（trigram 路）：命中带出处（§5.9 溯源）。
	searched, err := cli.SearchKnowledge(ctx, &pb.SearchKnowledgeRequest{Keyword: "哈希传递", TopK: 5})
	if err != nil {
		t.Fatalf("SearchKnowledge RPC 失败: %v", err)
	}
	if len(searched.GetHits()) == 0 {
		t.Fatal("trigram 检索应命中切片")
	}
	hit := searched.GetHits()[0]
	if hit.GetDocId() != doc.GetId() || hit.GetDocTitle() != "内网横向笔记" ||
		hit.GetChunkId() == "" {
		t.Fatalf("命中缺溯源字段: %+v", hit)
	}
	if !strings.Contains(hit.GetText(), "哈希传递") {
		t.Fatalf("命中的切片原文不符: %q", hit.GetText())
	}

	// ④ 搜（短查询兜底路）：2 字查询走 LIKE，不该空手而归。
	short, err := cli.SearchKnowledge(ctx, &pb.SearchKnowledgeRequest{Keyword: "哈希", TopK: 5})
	if err != nil {
		t.Fatalf("短查询 RPC 失败: %v", err)
	}
	if len(short.GetHits()) == 0 {
		t.Fatal("2 字短查询应经 LIKE 兜底命中")
	}

	// ⑤ 溯源详情：文档 + 全部切片按序。
	detail, err := cli.GetKnowledgeDoc(ctx, &pb.GetKnowledgeDocRequest{Id: doc.GetId()})
	if err != nil {
		t.Fatalf("GetKnowledgeDoc RPC 失败: %v", err)
	}
	if len(detail.GetChunks()) != int(doc.GetChunkCount()) {
		t.Fatalf("详情切片数与文档声明不一致: %d vs %d",
			len(detail.GetChunks()), doc.GetChunkCount())
	}
	for i, c := range detail.GetChunks() {
		if c.GetChunkIndex() != int64(i) {
			t.Fatalf("切片 %d 序号错乱: %d", i, c.GetChunkIndex())
		}
	}

	// ⑥ 删连带：响应带删除前快照；再搜为空（切片与 FTS 一起消失）。
	deleted, err := cli.DeleteKnowledgeDoc(ctx, &pb.DeleteKnowledgeDocRequest{Id: doc.GetId()})
	if err != nil {
		t.Fatalf("DeleteKnowledgeDoc RPC 失败: %v", err)
	}
	if deleted.GetTitle() != "内网横向笔记" || deleted.GetChunkCount() == 0 {
		t.Fatalf("删除响应应带删除前快照: %+v", deleted)
	}
	after, err := cli.SearchKnowledge(ctx, &pb.SearchKnowledgeRequest{Keyword: "哈希传递", TopK: 5})
	if err != nil {
		t.Fatalf("删除后再搜 RPC 失败: %v", err)
	}
	if len(after.GetHits()) != 0 {
		t.Fatalf("删除后仍能搜到切片（G-5 被破坏）: %d 条", len(after.GetHits()))
	}
	gone, err := cli.GetKnowledgeDoc(ctx, &pb.GetKnowledgeDocRequest{Id: doc.GetId()})
	if gone.GetStatus().GetCode() != "NOT_FOUND" {
		t.Fatalf("删除后读详情应 NOT_FOUND，实际 %q", gone.GetStatus().GetCode())
	}

	// ⑦ 审计链：两条写路径各一组 intent，链仍有效。
	for _, et := range []string{"knowledge_doc_created_intent", "knowledge_doc_deleted_intent"} {
		recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: et, Limit: 10})
		if qerr != nil {
			t.Fatalf("查审计记录失败: %v", qerr)
		}
		if total < 1 || len(recs) == 0 {
			t.Fatalf("审计链里应有 %s 记录，实际 %d 条", et, total)
		}
	}
	verify, verr := h.auditLg.VerifyChain(ctx, 1)
	if verr != nil {
		t.Fatalf("校验审计链失败: %v", verr)
	}
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应保持完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 入口校验：空标题 / 不认识的格式 / 空内容，当场拒（写不进去的才是拦得住的）。
func TestKnowledgeRejectsBadUploads(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewKnowledgeServiceClient(conn)

	cases := []struct {
		name string
		req  *pb.UpsertKnowledgeDocRequest
		want string // 期望错误信息包含的片段
	}{
		{"空标题", &pb.UpsertKnowledgeDocRequest{Title: "  ", FileType: "md", Content: "x"}, "标题不能为空"},
		{"坏格式", &pb.UpsertKnowledgeDocRequest{Title: "t", FileType: "pdf", Content: "x"}, "格式暂不支持"},
		{"空内容", &pb.UpsertKnowledgeDocRequest{Title: "t", FileType: "md", Content: ""}, "内容不能为空"},
	}
	for _, c := range cases {
		resp, err := cli.UpsertKnowledgeDoc(ctx, c.req)
		if err != nil {
			t.Fatalf("%s: RPC 本身失败: %v", c.name, err)
		}
		if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" ||
			!strings.Contains(resp.GetStatus().GetMessage(), c.want) {
			t.Fatalf("%s 应拒（%s），实际 [%s] %s",
				c.name, c.want, resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
		}
	}

	// 空关键词检索同样当场拒。
	if resp, err := cli.SearchKnowledge(ctx, &pb.SearchKnowledgeRequest{Keyword: "  "}); err != nil ||
		resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("空关键词应拒: %v %+v", err, resp.GetStatus())
	}
}
