package storage

import (
	"context"
	"database/sql"
	"strings"
	"testing"
)

// 同步链路（B3）存储层竖切：单一入口投影（G-2/G-3）→ 幂等（G-4）→
// 修改即重写（G-6）→ 删除连带（G-5）→ 失败回滚（§4.3）→ 孤儿查（§4.4）。

// syncTestPayload 造一条带执行步骤/语法解析/防御说明的载荷（真实形状的缩影）。
func syncTestPayload(title string) PayloadItemRow {
	p := NewPayloadItem("ext-"+title, title, "SQL注入")
	p.Content = "探测\n' UNION SELECT NULL--"
	p.Extra = `{
	  "subcategory":"联合查询",
	  "execution":[
	    {"title":"探测","command":"' UNION SELECT NULL--","breakdown":[
	      {"part":"UNION SELECT","explanation":"联合查询拼接列"}]},
	    {"title":"取数据","command":"' UNION SELECT user()--","breakdown":[]}
	  ],
	  "tutorial":{"mitigation":"使用参数化查询。"},
	  "source":"Payloader","license":"AGPL-3.0",
	  "upstream_url":"https://github.com/3516634930/Payloader"
	}`
	p.Tags = `["sqli"]`
	p.Platform = "all"
	return p
}

func upsertAndSyncPayload(t *testing.T, s *Store, ctx context.Context, p PayloadItemRow) {
	t.Helper()
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, _, err := s.UpsertPayloadItemTx(ctx, tx, p, false); err != nil {
			return err
		}
		return s.SyncPayloadItemToKnowledgeTx(ctx, tx, p)
	}); err != nil {
		t.Fatalf("写入并同步载荷失败: %v", err)
	}
}

func TestSyncPayloadProjectionLifecycle(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	p := syncTestPayload("MySQL 联合查询验证")
	upsertAndSyncPayload(t, s, ctx, p)

	// 投影落位：集合 / 来源 / 主表回写三头都对。
	doc, found, err := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, p.ID)
	if err != nil || !found {
		t.Fatalf("投影文档应存在: found=%v err=%v", found, err)
	}
	if doc.Collection != KnowledgeCollectionTechnique || doc.ChunkCount <= 0 {
		t.Fatalf("投影集合/切片数不对: %s / %d", doc.Collection, doc.ChunkCount)
	}
	got, err := s.GetPayloadItem(ctx, p.ID)
	if err != nil || got.KBDocID != doc.ID || got.SyncStatus != SyncStatusSynced {
		t.Fatalf("主表应回写 kb_doc_id+synced: %+v err=%v", got, err)
	}

	// 命令与防御说明进得了正文，且检索搜得到（FTS 触发器跟着切片走）。
	chunks, err := s.GetKnowledgeChunks(ctx, doc.ID)
	if err != nil || len(chunks) == 0 {
		t.Fatalf("应能读到投影切片: %v", err)
	}
	joined := ""
	for _, c := range chunks {
		joined += c.Text
	}
	for _, want := range []string{"UNION SELECT NULL", "参数化查询", "语法解析"} {
		if !strings.Contains(joined, want) {
			t.Errorf("投影正文缺「%s」", want)
		}
	}
	if hits, err := s.SearchKnowledge(ctx, "UNION SELECT NULL", 5); err != nil || len(hits) == 0 {
		t.Errorf("投影命令应能被检索命中: n=%d err=%v", len(hits), err)
	}

	// G-4 幂等：重复同步不翻倍、文档 id 不变。
	upsertAndSyncPayload(t, s, ctx, p)
	doc2, _, err := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, p.ID)
	if err != nil || doc2.ID != doc.ID || doc2.ChunkCount != doc.ChunkCount {
		t.Fatalf("重复同步应幂等: id %s→%s, chunks %d→%d, err=%v",
			doc.ID, doc2.ID, doc.ChunkCount, doc2.ChunkCount, err)
	}
	var nDocs, nChunks int
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM knowledge_docs WHERE source_type='sync'`).Scan(&nDocs); err != nil {
		t.Fatal(err)
	}
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id = ?`, doc.ID).Scan(&nChunks); err != nil {
		t.Fatal(err)
	}
	if nDocs != 1 || nChunks != int(doc.ChunkCount) {
		t.Fatalf("重复同步产生翻倍: docs=%d chunks=%d", nDocs, nChunks)
	}

	// G-6 修改即重写：换命令 → 同一文档、旧文本消失、新文本能搜到。
	pNew := p
	pNew.Content = "探测\n' UNION SELECT version()--"
	pNew.Extra = strings.Replace(p.Extra, "UNION SELECT NULL--", "UNION SELECT version()--", 1)
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, _, err := s.UpsertPayloadItemTx(ctx, tx, pNew, true); err != nil {
			return err
		}
		return s.SyncPayloadItemToKnowledgeTx(ctx, tx, pNew)
	}); err != nil {
		t.Fatalf("覆盖并重同步失败: %v", err)
	}
	doc3, _, _ := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, p.ID)
	if doc3.ID != doc.ID {
		t.Fatalf("重写应复用文档 id: %s → %s", doc.ID, doc3.ID)
	}
	rewrote := ""
	for _, c := range mustChunks(t, s, ctx, doc.ID) {
		rewrote += c
	}
	if strings.Contains(rewrote, "UNION SELECT NULL--") {
		t.Error("旧命令切片应已被重写清掉")
	}
	if !strings.Contains(rewrote, "version()") {
		t.Error("新命令应已进投影")
	}
	if hits, _ := s.SearchKnowledge(ctx, "UNION SELECT version()", 5); len(hits) == 0 {
		t.Error("重写后的新命令应能被检索命中")
	}

	// G-5 删除连带：删主表 → 投影文档 + 切片同事务消失。
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.DeletePayloadItemTx(ctx, tx, p.ID)
	}); err != nil {
		t.Fatalf("删除载荷失败: %v", err)
	}
	if _, err := s.GetPayloadItem(ctx, p.ID); err == nil {
		t.Error("主表行应已删除")
	}
	if _, found, _ := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, p.ID); found {
		t.Error("投影文档应已连带删除")
	}
	if _, err := s.GetKnowledgeDoc(ctx, doc.ID); err == nil {
		t.Error("按文档 id 也应查不到（已删）")
	}
}

// mustChunks 读一份文档的全部切片文本（测试辅助）。
func mustChunks(t *testing.T, s *Store, ctx context.Context, docID string) []string {
	t.Helper()
	chunks, err := s.GetKnowledgeChunks(ctx, docID)
	if err != nil {
		t.Fatalf("读切片失败: %v", err)
	}
	out := make([]string, 0, len(chunks))
	for _, c := range chunks {
		out = append(out, c.Text)
	}
	return out
}

func TestSyncToolProjection(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	tl := NewToolCommand("ext-nmap", "Nmap 端口扫描", "信息收集")
	tl.Platform = "all"
	tl.Install = "apt install nmap"
	tl.Commands = `[{"title":"TCP 全连接","command":"nmap -sT {{目标}}","breakdown":[
	  {"part":"-sT","explanation":"TCP 全连接扫描"}]}]`
	tl.Extra = `{"description":"端口扫描器","source":"Payloader","license":"AGPL-3.0",
	  "upstream_url":"https://github.com/3516634930/Payloader"}`

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, _, err := s.UpsertToolCommandTx(ctx, tx, tl, false); err != nil {
			return err
		}
		return s.SyncToolCommandToKnowledgeTx(ctx, tx, tl)
	}); err != nil {
		t.Fatalf("写入并同步工具失败: %v", err)
	}
	doc, found, err := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, tl.ID)
	if err != nil || !found {
		t.Fatalf("工具投影应存在: %v", err)
	}
	if doc.Collection != KnowledgeCollectionToolManual {
		t.Fatalf("工具应投影进 tool_manual，实际 %s", doc.Collection)
	}
	body := strings.Join(mustChunks(t, s, ctx, doc.ID), "\n")
	for _, want := range []string{"Nmap 端口扫描", "安装", "apt install nmap", "用法示例", "nmap -sT", "语法解析"} {
		if !strings.Contains(body, want) {
			t.Errorf("工具投影正文缺「%s」", want)
		}
	}
	if hits, _ := s.SearchKnowledge(ctx, "apt install nmap", 5); len(hits) == 0 {
		t.Error("工具安装命令应能被检索命中")
	}

	// 深链数据面：检索命中带 source_type=sync 与 source_id（UI 跳回速查台用）。
	hits, err := s.SearchKnowledge(ctx, "apt install nmap", 5)
	if err != nil || len(hits) == 0 {
		t.Fatalf("检索应命中: %v", err)
	}
	h := hits[0]
	if h.SourceType != KnowledgeSourceSync || h.SourceID != tl.ID || h.Collection != KnowledgeCollectionToolManual {
		t.Fatalf("命中应带投影溯源字段: %+v", h)
	}
	if !strings.Contains(h.Meta, "AGPL-3.0") {
		t.Errorf("命中 meta 应带出处（R-3）: %s", h.Meta)
	}
}

func TestSyncFailureRollsBackMainRow(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// 没有命令正文的载荷：同步必然失败 —— 同一事务里主表也不许落库（§4.3）。
	p := NewPayloadItem("ext-broken", "坏数据条目", "SQL注入")
	p.Content = ""
	werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, _, err := s.UpsertPayloadItemTx(ctx, tx, p, false); err != nil {
			return err
		}
		return s.SyncPayloadItemToKnowledgeTx(ctx, tx, p)
	})
	if werr == nil {
		t.Fatal("空正文的同步应当失败")
	}
	if _, err := s.GetPayloadItem(ctx, p.ID); err == nil {
		t.Fatal("同步失败后主表行不许存在（整体回滚，不留半截）")
	}
	if _, found, _ := s.GetKnowledgeDocBySource(ctx, KnowledgeSourceSync, p.ID); found {
		t.Fatal("失败路径不许留下投影")
	}
}

func TestOrphanProjectionListing(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// 造一个孤儿：投影文档在、主表行不在（模拟"绕过删除连带"的残局）。
	orphan := NewKnowledgeDoc(KnowledgeCollectionTechnique, KnowledgeSourceSync, "no-such-item", "孤儿投影")
	orphan.ContentHash = "deadbeef"
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, orphan, []string{"孤儿切片正文"})
	}); err != nil {
		t.Fatalf("造孤儿失败: %v", err)
	}
	// 对照组：正常投影不该被误判。
	p := syncTestPayload("正常条目")
	upsertAndSyncPayload(t, s, ctx, p)

	orphans, err := s.ListOrphanProjectionDocs(ctx)
	if err != nil {
		t.Fatalf("查孤儿失败: %v", err)
	}
	if len(orphans) != 1 || orphans[0].ID != orphan.ID {
		t.Fatalf("应恰好查出那一个孤儿: %+v", orphans)
	}

	// 对账的清法 = 同一删除入口。
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.DeleteKnowledgeDocTx(ctx, tx, orphan.ID)
		return err
	}); err != nil {
		t.Fatalf("删孤儿失败: %v", err)
	}
	if left, _ := s.ListOrphanProjectionDocs(ctx); len(left) != 0 {
		t.Fatalf("清完不应再有孤儿: %+v", left)
	}
}

func TestDeleteQuickRefRowWithoutProjection(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// 没同步过的条目也能删（投影不在 = 幂等容忍，不是错误）。
	p := NewPayloadItem("ext-bare", "未同步条目", "信息收集")
	p.Content = "nmap -sT {{目标}}"
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, err := s.UpsertPayloadItemTx(ctx, tx, p, false)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.DeletePayloadItemTx(ctx, tx, p.ID)
	}); err != nil {
		t.Fatalf("删未同步条目不该报错: %v", err)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.DeletePayloadItemTx(ctx, tx, "no-such-row")
	}); err == nil {
		t.Fatal("删不存在的条目应报 NOT_FOUND")
	}
}
