package server

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
)

func p4ChunkIDs(t *testing.T, h *harness, docID string) []string {
	t.Helper()
	rows, err := h.store.Reader().QueryContext(context.Background(),
		`SELECT id FROM knowledge_chunks WHERE doc_id = ? ORDER BY chunk_index`, docID)
	if err != nil {
		t.Fatalf("读切片 id 失败: %v", err)
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			t.Fatal(err)
		}
		out = append(out, id)
	}
	if len(out) == 0 {
		t.Fatalf("文档 %s 没有切片", docID)
	}
	return out
}

func TestP4HybridSearchRejectsForgedVectorHit(t *testing.T) {
	cfgPath := filepath.Join(t.TempDir(), "vector.json")
	if err := os.WriteFile(cfgPath, []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	h := newHarnessOpt(t, "p4-vector:"+cfgPath)
	p3WaitAIBridgeReady(t, h)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P4 混合 A")
	projectB := newProject(t, conn, "P4 混合 B")
	scopeA := openTestScope(t, conn, projectA, "p4-ha")
	scopeB := openTestScope(t, conn, projectB, "p4-hb")
	ctxA := scopedContext(scopeA, "p4-ha")
	ctxB := scopedContext(scopeB, "p4-hb")
	cli := pb.NewKnowledgeServiceClient(conn)
	docA := p4Upsert(t, cli, ctxA, "A 向量资料", "# A\n\nHYSENTINEL_A 仅 A 可检索的语义正文")
	docB := p4Upsert(t, cli, ctxB, "B 向量资料", "# B\n\nHYSENTINEL_B 仅 B 可检索的语义正文")
	chunksA := p4ChunkIDs(t, h, docA.GetId())
	chunksB := p4ChunkIDs(t, h, docB.GetId())
	cfg, _ := json.Marshal(map[string]string{
		"real_chunk": chunksA[0], "real_doc": docA.GetId(),
		"forged_chunk": chunksB[0], "forged_doc": docB.GetId(),
	})
	if err := os.WriteFile(cfgPath, cfg, 0o600); err != nil {
		t.Fatal(err)
	}
	resp, err := cli.HybridSearchKnowledge(ctxA, &pb.HybridSearchRequest{Query: "HYSENTINEL_A", TopK: 5})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("混合检索失败: %v %+v", err, resp)
	}
	if !resp.GetSemanticUsed() {
		t.Fatalf("真实向量命中应使语义路参与: %+v", resp)
	}
	foundA := false
	for _, hit := range resp.GetHits() {
		if hit.GetDocId() == docB.GetId() || strings.Contains(hit.GetText(), "HYSENTINEL_B") {
			t.Fatalf("越界/伪造向量命中不得进入结果: %+v", hit)
		}
		if hit.GetChunkId() == chunksA[0] && hit.GetDocId() == docA.GetId() &&
			strings.Contains(hit.GetText(), "HYSENTINEL_A") {
			foundA = true
			if hit.GetOwnerKind() != "project" || hit.GetContentHash() == "" {
				t.Fatalf("命中应有来源标识与内容哈希: %+v", hit)
			}
		}
	}
	if !foundA {
		t.Fatalf("已校验的真实语义命中应融合进结果: %+v", resp.GetHits())
	}
	if !strings.Contains(resp.GetSemanticNote(), "丢弃 1") && !strings.Contains(resp.GetSemanticNote(), "拒绝") {
		t.Fatalf("拒绝越界候选应如实说明: %q", resp.GetSemanticNote())
	}
	recs, total, qerr := h.auditLg.QueryRecords(context.Background(), audit.QueryFilter{
		EventType: "knowledge_vector_hit_rejected", Limit: 10,
	})
	if qerr != nil || total == 0 {
		t.Fatalf("应记录向量命中拒绝审计: total=%d err=%v", total, qerr)
	}
	joined, _ := json.Marshal(recs)
	if strings.Contains(string(joined), "HYSENTINEL_B") || strings.Contains(string(joined), "HYSENTINEL_A") {
		t.Fatalf("拒绝审计不得包含正文: %s", joined)
	}
	if !strings.Contains(string(joined), chunksB[0]) {
		t.Fatalf("拒绝审计应保留被拒候选标识: %s", joined)
	}

	// B 的检索同样只在自己的允许集合内：伪造的 A 命中不会因 B 的查询而出现。
	cfg2, _ := json.Marshal(map[string]string{
		"forged_chunk": chunksA[0], "forged_doc": docA.GetId(),
	})
	_ = os.WriteFile(cfgPath, cfg2, 0o600)
	respB, err := cli.HybridSearchKnowledge(ctxB, &pb.HybridSearchRequest{Query: "HYSENTINEL_B", TopK: 5})
	if err != nil || respB.GetStatus().GetCode() != "" {
		t.Fatalf("B 混合检索失败: %v %+v", err, respB)
	}
	for _, hit := range respB.GetHits() {
		if hit.GetDocId() == docA.GetId() {
			t.Fatalf("B 不得看到 A 的伪造候选: %+v", hit)
		}
	}
}

func TestP4HybridSearchFallsBackToScopedKeywordWithoutVectorService(t *testing.T) {
	h := newHarness(t) // 无 AIBridge：语义路不可用
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P4 降级 A")
	projectB := newProject(t, conn, "P4 降级 B")
	ctxA := scopedContext(openTestScope(t, conn, projectA, "p4-fa"), "p4-fa")
	ctxB := scopedContext(openTestScope(t, conn, projectB, "p4-fb"), "p4-fb")
	cli := pb.NewKnowledgeServiceClient(conn)
	p4Upsert(t, cli, ctxA, "A 文档", "# A\n\nFALLBACK_SENTINEL A 的关键词资料")
	p4Upsert(t, cli, ctxB, "B 文档", "# B\n\nFALLBACK_SENTINEL B 的关键词资料")
	resp, err := cli.HybridSearchKnowledge(ctxA, &pb.HybridSearchRequest{Query: "FALLBACK_SENTINEL", TopK: 5})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("降级混合检索失败: %v %+v", err, resp)
	}
	if resp.GetSemanticUsed() || resp.GetSemanticNote() == "" {
		t.Fatalf("向量服务不可用应如实降级并说明: %+v", resp)
	}
	if len(resp.GetHits()) != 1 || !strings.Contains(resp.GetHits()[0].GetText(), "仅 A") &&
		!strings.Contains(resp.GetHits()[0].GetText(), "A 的关键词资料") {
		t.Fatalf("降级关键词检索必须限定当前项目允许集合: %+v", resp.GetHits())
	}
	// 无 AI 时重建不得把状态伪造成 done。
	rb, _ := cli.RebuildVectorIndex(ctxA, &pb.RebuildVectorIndexRequest{})
	if rb.GetStarted() {
		t.Fatalf("AI 不可用时重建不应声称已开始: %+v", rb)
	}
	status, _ := cli.GetVectorIndexStatus(ctxA, &pb.GetVectorIndexStatusRequest{})
	if status.GetDocsDone() != 0 || status.GetRegistered() {
		t.Fatalf("未完成的索引不得显示为已登记/已完成: %+v", status)
	}
}

func TestP4AINeutralCapabilitiesAndCitationsStayProjectScoped(t *testing.T) {
	h := newHarnessOpt(t, "p4-knowledge-chat")
	p3WaitAIBridgeReady(t, h)
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P4 引用 A")
	projectB := newProject(t, conn, "P4 引用 B")
	scopeA := openTestScope(t, conn, projectA, "p4-ca")
	scopeB := openTestScope(t, conn, projectB, "p4-cb")
	ctxA := scopedContext(scopeA, "p4-ca")
	ctxB := scopedContext(scopeB, "p4-cb")
	k := pb.NewKnowledgeServiceClient(conn)
	docA := p4Upsert(t, k, ctxA, "A 引用资料", "# A\n\nALPHA_SENTINEL A 的资料")
	docB := p4Upsert(t, k, ctxB, "B 引用资料", "# B\n\nALPHA_SENTINEL B 的资料")
	ai := pb.NewAIServiceClient(conn)
	created, err := ai.CreateAISession(ctxA, &pb.CreateAISessionRequest{Title: "P4 引用会话"})
	if err != nil || created.GetStatus().GetCode() != "" {
		t.Fatalf("创建会话失败: %v %+v", err, created)
	}
	sessionID := created.GetSession().GetId()
	// 能力上下文已恢复知识能力且都要求项目。
	capCtx, err := ai.GetAICapabilityContext(ctxA, &pb.GetAICapabilityContextRequest{SessionId: sessionID})
	if err != nil || capCtx.GetStatus().GetCode() != "" {
		t.Fatalf("读取能力上下文失败: %v %+v", err, capCtx)
	}
	seenKnowledge := false
	for _, c := range capCtx.GetContext().GetCapabilities() {
		if strings.HasPrefix(c.GetCapabilityId(), "knowledge.") {
			seenKnowledge = true
			if !c.GetRequiresProject() {
				t.Fatalf("知识能力必须要求项目作用域: %+v", c)
			}
		}
	}
	if !seenKnowledge {
		t.Fatal("P4 全链路开启后能力清单必须包含知识能力")
	}
	// 对话中模型调用 knowledge.search：核心只返回 A 允许集合；引用落账。
	stream, err := ai.Chat(ctxA, &pb.ChatRequest{SessionId: sessionID, Content: "查 ALPHA_SENTINEL"})
	if err != nil {
		t.Fatalf("发起对话失败: %v", err)
	}
	var done *pb.ChatDone
	for {
		ev, rerr := stream.Recv()
		if rerr != nil {
			break
		}
		if ev.GetDone() != nil {
			done = ev.GetDone()
			break
		}
	}
	if done == nil {
		t.Fatal("对话未收到 done 事件")
	}
	if len(done.GetCitations()) == 0 {
		t.Fatal("回答生成时必须记录知识引用")
	}
	for _, c := range done.GetCitations() {
		if c.GetDocId() != docA.GetId() || c.GetKind() != "project" ||
			c.GetChunkId() == "" || c.GetContentHash() == "" {
			t.Fatalf("引用必须是当前项目精确来源: %+v", c)
		}
		if c.GetAvailability() != "available" {
			t.Fatalf("新生成引用应可用: %+v", c)
		}
	}
	// 账本保存 rag_refs，读取 A 会话时返回同一引用。
	msgs, err := ai.ListAIMessages(ctxA, &pb.ListAIMessagesRequest{SessionId: sessionID})
	if err != nil || msgs.GetStatus().GetCode() != "" {
		t.Fatalf("读取消息失败: %v %+v", err, msgs)
	}
	var assistant *pb.AIMessage
	for _, m := range msgs.GetMessages() {
		if m.GetRole() == "assistant" {
			assistant = m
		}
	}
	if assistant == nil || !strings.Contains(assistant.GetRagRefs(), docA.GetId()) || len(assistant.GetCitations()) == 0 {
		t.Fatalf("回复消息应保存并解析引用: %+v", assistant)
	}
	// 切到 B：不能继续 A 会话、不能读取 A 引用。
	streamB, errB := ai.Chat(ctxB, &pb.ChatRequest{SessionId: sessionID, Content: "继续"})
	if errB == nil {
		if ev, rerr := streamB.Recv(); rerr == nil {
			t.Fatalf("B 不得继续 A 会话，却收到事件: %+v", ev)
		}
	}
	if msgB, _ := ai.ListAIMessages(ctxB, &pb.ListAIMessagesRequest{SessionId: sessionID}); msgB.GetStatus().GetCode() == "" && len(msgB.GetMessages()) > 0 {
		t.Fatalf("B 不得读取 A 会话消息: %+v", msgB)
	}
	// 删除 A 项目文档后：已记录引用保留来源标识并标为不可用，不复制全文。
	if del, _ := k.DeleteKnowledgeDoc(ctxA, &pb.DeleteKnowledgeDocRequest{Id: docA.GetId()}); del.GetStatus().GetCode() != "" {
		t.Fatalf("删除项目文档失败: %+v", del)
	}
	msgsAfter, _ := ai.ListAIMessages(ctxA, &pb.ListAIMessagesRequest{SessionId: sessionID})
	for _, m := range msgsAfter.GetMessages() {
		for _, c := range m.GetCitations() {
			if c.GetDocId() == docA.GetId() {
				if c.GetAvailability() != "unavailable" {
					t.Fatalf("来源删除后引用应显示不可用: %+v", c)
				}
				if c.GetTitle() == "" || c.GetChunkId() == "" || c.GetContentHash() == "" {
					t.Fatalf("不可用引用仍须保留来源标识: %+v", c)
				}
			}
		}
	}
	_ = docB
}
