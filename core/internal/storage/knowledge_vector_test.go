package storage

// 向量状态（2026-10-03 向量批批次③）的存储层口径：
// 状态推进是唯一写入口、崩溃遗留要被接手、模型指纹是登记的咽喉项。

import (
	"context"
	"database/sql"
	"testing"
)

func TestSetKnowledgeDocVectorStatusTransitions(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	doc := seedKnowledgeDoc(t, s, "向量状态推进")

	// pending → in_progress → done（带模型指纹）
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusInProgress, "", 0, ""); err != nil {
		t.Fatalf("推进 in_progress 失败: %v", err)
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusDone, "bge-m3-int8", 1024, ""); err != nil {
		t.Fatalf("推进 done 失败: %v", err)
	}
	got, err := s.GetKnowledgeDoc(ctx, doc.ID)
	if err != nil {
		t.Fatalf("回读失败: %v", err)
	}
	if got.VectorStatus != VectorStatusDone || got.EmbedModel != "bge-m3-int8" || got.EmbedDim != 1024 {
		t.Fatalf("done 应带模型指纹，实际 %+v", got)
	}

	// done → pending（重写场景）：旧指纹必须清掉 —— 内容变了，旧模型的记录不再属实
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusPending, "", 0, ""); err != nil {
		t.Fatalf("打回 pending 失败: %v", err)
	}
	got, _ = s.GetKnowledgeDoc(ctx, doc.ID)
	if got.VectorStatus != VectorStatusPending || got.EmbedModel != "" || got.EmbedDim != 0 {
		t.Fatalf("pending 应清模型指纹，实际 %+v", got)
	}

	// → failed：记原因 + retry_count+1（先归零基线再断言增量）
	if got.RetryCount != 0 {
		t.Fatalf("前置：retry_count 应为 0，实际 %d", got.RetryCount)
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusFailed, "", 0, "专线抖动"); err != nil {
		t.Fatalf("标 failed 失败: %v", err)
	}
	got, _ = s.GetKnowledgeDoc(ctx, doc.ID)
	if got.VectorStatus != VectorStatusFailed || got.Error != "专线抖动" || got.RetryCount != 1 {
		t.Fatalf("failed 应记原因并累计 retry，实际 %+v", got)
	}

	// 非法状态 / 缺指纹 / 不存在的文档：一律显式拒绝，不静默
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, "half_done", "", 0, ""); err == nil {
		t.Fatalf("非法状态必须被拒绝")
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusDone, "", 0, ""); err == nil {
		t.Fatalf("done 缺模型指纹必须被拒绝（D-27）")
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, "no-such-doc", VectorStatusInProgress, "", 0, ""); err == nil {
		t.Fatalf("不存在的文档必须报错，不许静默")
	}
}

func TestListKnowledgeDocsPendingVectorIncludesCrashLeftovers(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	pendingDoc := seedKnowledgeDoc(t, s, "排队中")
	leftoverDoc := seedKnowledgeDoc(t, s, "崩溃遗留")
	doneDoc := seedKnowledgeDoc(t, s, "已完成")

	if err := s.SetKnowledgeDocVectorStatus(ctx, leftoverDoc.ID, VectorStatusInProgress, "", 0, ""); err != nil {
		t.Fatal(err)
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, doneDoc.ID, VectorStatusInProgress, "", 0, ""); err != nil {
		t.Fatal(err)
	}
	if err := s.SetKnowledgeDocVectorStatus(ctx, doneDoc.ID, VectorStatusDone, "bge-m3-int8", 1024, ""); err != nil {
		t.Fatal(err)
	}

	docs, err := s.ListKnowledgeDocsPendingVector(ctx)
	if err != nil {
		t.Fatalf("列待处理失败: %v", err)
	}
	got := map[string]bool{}
	for _, d := range docs {
		got[d.ID] = true
	}
	if !got[pendingDoc.ID] || !got[leftoverDoc.ID] {
		t.Fatalf("pending 与崩溃遗留的 in_progress 都必须回来（幂等重跑依据），实际 %v", docs)
	}
	if got[doneDoc.ID] {
		t.Fatalf("done 的不该回来")
	}
}

func TestUpsertVectorCollectionInfoGuardsModelSwitch(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// 首行登记（向量批要写的"第一行"）
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "bge-m3-int8", 1024, 42, 342); err != nil {
		t.Fatalf("首行登记失败: %v", err)
	}
	// 同模型重报（幂等收工上报）：允许，计数刷新
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "bge-m3-int8", 1024, 43, 350); err != nil {
		t.Fatalf("同模型重报失败: %v", err)
	}
	// ⚠️ D-27 第①道：换模型 = 换坐标系 —— 必须拒绝，绝不静默覆盖
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "other-model", 768, 1, 1); err == nil {
		t.Fatalf("换模型直接切换必须被拒绝（强制全量重建那条路还没接）")
	}
	// 参数缺指纹：显式拒绝
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "", 1024, 1, 1); err == nil {
		t.Fatalf("缺 model_id 必须被拒绝")
	}
}

func TestResetVectorStatesAndCollectionInfo(t *testing.T) {
	// D-17「换模型强制全量重建」的重置半边：全库打回 pending + 撤指纹登记。
	// 顺序契约：先重置，再重跑 —— 旧指纹留着会被 D-27 第①道拒绝（这正是闸的作用）。
	s := openTestStore(t)
	ctx := context.Background()
	doc := seedKnowledgeDoc(t, s, "要重置的文档")

	if err := s.SetKnowledgeDocVectorStatus(ctx, doc.ID, VectorStatusDone, "old-model", 768, ""); err != nil {
		t.Fatal(err)
	}
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "old-model", 768, 1, 1); err != nil {
		t.Fatal(err)
	}

	// 换模型直接登记：被 D-27 第①道拒绝
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "new-model", 1024, 0, 0); err == nil {
		t.Fatalf("旧登记还在时换模型必须被拒绝")
	}

	// 重置：文档状态归 pending（清指纹），登记行撤销
	n, err := s.ResetVectorStates(ctx)
	if err != nil || n != 1 {
		t.Fatalf("重置应影响 1 行: %d %v", n, err)
	}
	got, _ := s.GetKnowledgeDoc(ctx, doc.ID)
	if got.VectorStatus != VectorStatusPending || got.EmbedModel != "" || got.EmbedDim != 0 {
		t.Fatalf("重置后应回到 pending 且无指纹: %+v", got)
	}
	if err := s.DeleteVectorCollectionInfo(ctx, KnowledgeVectorCollection); err != nil {
		t.Fatal(err)
	}
	// 之后再登记新模型：畅通（重建流程成立）
	if err := s.UpsertVectorCollectionInfo(ctx, KnowledgeVectorCollection, "new-model", 1024, 0, 0); err != nil {
		t.Fatalf("重置后应允许登记新模型: %v", err)
	}
}

func TestListKnowledgeDocIDs(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	a := seedKnowledgeDoc(t, s, "甲")
	b := seedKnowledgeDoc(t, s, "乙")
	ids, err := s.ListKnowledgeDocIDs(ctx)
	if err != nil {
		t.Fatalf("列 id 失败: %v", err)
	}
	got := map[string]bool{}
	for _, id := range ids {
		got[id] = true
	}
	if !got[a.ID] || !got[b.ID] {
		t.Fatalf("全量 id 应包含两份文档，实际 %v", ids)
	}
}

// seedKnowledgeDoc 造一份已入库的测试文档（切片数 ≥1，走真实切片器）。
func seedKnowledgeDoc(t *testing.T, s *Store, title string) KnowledgeDocRow {
	t.Helper()
	ctx := context.Background()
	doc := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", title)
	doc.ContentHash = "hash-" + title
	text := "# " + title + "\n\n第一段内容，用于生成至少一个切片。\n\n```bash\nnmap -sT 127.0.0.1\n```\n"
	chunks := ChunkContent(text)
	if len(chunks) == 0 {
		t.Fatalf("切片数不能为 0")
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateKnowledgeDocTx(ctx, tx, doc, chunks)
	}); err != nil {
		t.Fatalf("建文档失败: %v", err)
	}
	return doc
}
