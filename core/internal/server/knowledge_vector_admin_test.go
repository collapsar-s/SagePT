package server

// knowledge_vector_admin.go（2026-10-03 向量批批次⑤）：核心侧行为 ——
//
//   - AI 进程不在时 **fail-closed**：不重置状态表（重置了没人重算 = 把库停在
//     "全是 pending"的半截态），如实回 started=false + 人话原因；
//   - 健康度按**状态表 + 登记表**如实汇总，缺什么说什么（不冒充 0、不冒充"正常"）。
//
// 真正的重建 / 对账 / 放置模型全链路（核心 → AI 专线 → 向量库 / 模型目录）在
// 真机冒烟与 Python 侧单测覆盖 —— 向量库与模型目录由 Python 进程独占。

import (
	"context"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

func TestGetVectorIndexStatusReportsTruthfullyWithoutAIBridge(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	seedHybridDoc(t, h, "健康度样本")

	resp, err := cli.GetVectorIndexStatus(context.Background(),
		&pb.GetVectorIndexStatusRequest{})
	if err != nil {
		t.Fatalf("GetVectorIndexStatus RPC 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("健康度查询不该报错: %s", resp.GetStatus().GetMessage())
	}
	if resp.GetRegistered() {
		t.Fatalf("没建过索引时 registered 必须为 false（不许冒充）")
	}
	if resp.GetModelAvailable() {
		t.Fatalf("AI 进程不在时 model_available 必须为 false（「不知道」≠「正常」）")
	}
	if resp.GetModelState() == "" || resp.GetModelNote() == "" {
		t.Fatalf("模型不可用必须带状态与人话原因")
	}
	if resp.GetConsistent() {
		t.Fatalf("登记与本地都没有 → 不能算一致")
	}
	if resp.GetDocsTotal() != 1 || resp.GetDocsPending() != 1 {
		t.Fatalf("文档状态分布不对：total=%d pending=%d",
			resp.GetDocsTotal(), resp.GetDocsPending())
	}
}

func TestGetVectorIndexStatusShowsRegistration(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	ctx := context.Background()

	if err := h.store.UpsertVectorCollectionInfo(ctx,
		storage.KnowledgeVectorCollection, "bge-m3-int8", 1024, 3, 42); err != nil {
		t.Fatalf("登记向量集合失败: %v", err)
	}
	resp, err := cli.GetVectorIndexStatus(ctx, &pb.GetVectorIndexStatusRequest{})
	if err != nil {
		t.Fatalf("GetVectorIndexStatus RPC 失败: %v", err)
	}
	if !resp.GetRegistered() || resp.GetRegisteredModel() != "bge-m3-int8" ||
		resp.GetRegisteredDim() != 1024 || resp.GetRegisteredDocs() != 3 ||
		resp.GetRegisteredChunks() != 42 {
		t.Fatalf("登记面搬运不对：%+v", resp)
	}
	if resp.GetConsistent() {
		t.Fatalf("只有登记、本地模型不可用 → 仍不一致（D-27 第④道）")
	}
}

func TestRebuildVectorIndexFailsClosedWithoutAIBridge(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	ctx := context.Background()

	doc := seedHybridDoc(t, h, "fail-closed 样本")
	if err := h.store.SetKnowledgeDocVectorStatus(ctx, doc.ID,
		storage.VectorStatusDone, "bge-m3-int8", 1024, ""); err != nil {
		t.Fatalf("推进向量状态失败: %v", err)
	}

	resp, err := cli.RebuildVectorIndex(ctx, &pb.RebuildVectorIndexRequest{Fresh: true})
	if err != nil {
		t.Fatalf("RebuildVectorIndex RPC 失败: %v", err)
	}
	if resp.GetStarted() {
		t.Fatalf("AI 进程不在时不该 started=true")
	}
	if resp.GetDetail() == "" {
		t.Fatalf("拒绝必须带人话原因")
	}
	// fail-closed 的关键：AI 不在 → **不许重置**（重置了没人重算 = 半截态）。
	dist, err := h.store.CountKnowledgeDocsByVectorStatus(ctx)
	if err != nil {
		t.Fatalf("统计向量状态失败: %v", err)
	}
	if dist[storage.VectorStatusDone] != 1 {
		t.Fatalf("AI 不在时 fresh 重建不许重置状态表：%+v", dist)
	}
}

func TestRebuildVectorIndexSaysNothingToDoInsteadOfPretending(t *testing.T) {
	// 2026-10-05（所有者截图查实）：库里全 done 时点「重建索引」（fresh=false）
	// 以前会回一句"后台建索引已启动"，然后**什么都不发生** —— 点了像没反应。
	// 现在当场说清，而且**一份文档都不动**。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	ctx := context.Background()

	doc := seedHybridDoc(t, h, "无事可做样本")
	if err := h.store.SetKnowledgeDocVectorStatus(ctx, doc.ID,
		storage.VectorStatusDone, "bge-m3-int8", 1024, ""); err != nil {
		t.Fatalf("推进向量状态失败: %v", err)
	}

	resp, err := cli.RebuildVectorIndex(ctx, &pb.RebuildVectorIndexRequest{Fresh: false})
	if err != nil {
		t.Fatalf("RebuildVectorIndex RPC 失败: %v", err)
	}
	if resp.GetStarted() {
		t.Fatalf("没有待处理的文档时不该回 started=true（点了像没反应）")
	}
	if !strings.Contains(resp.GetDetail(), "没有待处理") {
		t.Fatalf("必须说清是「没有待处理的文档」，实际：%q", resp.GetDetail())
	}
	// 空转 = 什么都没做：状态表原样（不许顺手重置成 pending）。
	dist, err := h.store.CountKnowledgeDocsByVectorStatus(ctx)
	if err != nil {
		t.Fatalf("统计向量状态失败: %v", err)
	}
	if dist[storage.VectorStatusDone] != 1 {
		t.Fatalf("空转不许动状态表：%+v", dist)
	}
}

func TestRebuildVectorIndexStillReportsAIUnavailableWhenThereIsWork(t *testing.T) {
	// 反向腿：有活可干时，空转判据不许把「AI 不可用」这条真话吞掉 ——
	// 两种情况都回 started=false，但原因必须各说各的。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	seedHybridDoc(t, h, "有活样本") // 新文档默认 pending

	resp, err := cli.RebuildVectorIndex(context.Background(),
		&pb.RebuildVectorIndexRequest{Fresh: false})
	if err != nil {
		t.Fatalf("RebuildVectorIndex RPC 失败: %v", err)
	}
	if resp.GetStarted() {
		t.Fatalf("AI 进程不在时不该 started=true")
	}
	if !strings.Contains(resp.GetDetail(), "AI 进程") {
		t.Fatalf("有活时该报「AI 不可用」而不是「没有待处理的文档」：%q", resp.GetDetail())
	}
}

func TestReconcileAndPlaceFailClosedWithoutAIBridge(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	ctx := context.Background()

	rec, err := cli.ReconcileVectorIndex(ctx, &pb.ReconcileVectorIndexRequest{})
	if err != nil {
		t.Fatalf("ReconcileVectorIndex RPC 失败: %v", err)
	}
	if rec.GetRemoved() != 0 || rec.GetDetail() == "" {
		t.Fatalf("AI 不在时对账必须如实说没做：removed=%d detail=%q",
			rec.GetRemoved(), rec.GetDetail())
	}

	// 空源目录 = 参数错误（核心自己拦，不把空路径转给 AI）。
	bad, err := cli.PlaceVectorModel(ctx, &pb.PlaceVectorModelRequest{SourceDir: "   "})
	if err != nil {
		t.Fatalf("PlaceVectorModel RPC 失败: %v", err)
	}
	if bad.GetStatus().GetCode() == "" || bad.GetOk() {
		t.Fatalf("空源目录必须被核心拒：%+v", bad.GetStatus())
	}
}

func TestDownloadVectorModelFailsClosedWithoutAIBridge(t *testing.T) {
	// 2026-10-04 改自动为手动：下载只从这条 RPC（弹窗/设置页按钮）发起。
	// AI 进程不在 = fail-closed 如实说（"没下载"是合法状态，不冒充成功）。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)

	resp, err := cli.DownloadVectorModel(context.Background(),
		&pb.DownloadVectorModelRequest{})
	if err != nil {
		t.Fatalf("DownloadVectorModel RPC 失败: %v", err)
	}
	if resp.GetStarted() {
		t.Fatalf("AI 进程不在时不该 started=true")
	}
	if resp.GetDetail() == "" {
		t.Fatalf("拒绝必须带人话原因")
	}
}

func TestDeleteVectorModelFailsClosedWithoutAIBridge(t *testing.T) {
	// 破坏性动作的双保险之一：AI 进程不在 = 什么都不动（不重置状态表、
	// 不撤销登记），如实回原因。反向半边（AI 拒绝在飞删除）在 AI 侧单测。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewKnowledgeServiceClient(conn)
	ctx := context.Background()

	doc := seedHybridDoc(t, h, "删除 fail-closed 样本")
	if err := h.store.SetKnowledgeDocVectorStatus(ctx, doc.ID,
		storage.VectorStatusDone, "bge-m3-int8", 1024, ""); err != nil {
		t.Fatalf("推进向量状态失败: %v", err)
	}
	if err := h.store.UpsertVectorCollectionInfo(ctx,
		storage.KnowledgeVectorCollection, "bge-m3-int8", 1024, 1, 3); err != nil {
		t.Fatalf("登记向量集合失败: %v", err)
	}

	resp, err := cli.DeleteVectorModel(ctx, &pb.DeleteVectorModelRequest{})
	if err != nil {
		t.Fatalf("DeleteVectorModel RPC 失败: %v", err)
	}
	if resp.GetDeleted() {
		t.Fatalf("AI 进程不在时不该 deleted=true")
	}
	if resp.GetDetail() == "" {
		t.Fatalf("拒绝必须带人话原因")
	}
	// fail-closed 的关键：文件没人删 → 状态表和登记也**不许动**（半截态禁止）。
	dist, err := h.store.CountKnowledgeDocsByVectorStatus(ctx)
	if err != nil {
		t.Fatalf("统计向量状态失败: %v", err)
	}
	if dist[storage.VectorStatusDone] != 1 {
		t.Fatalf("AI 不在时删除不许重置状态表：%+v", dist)
	}
	if row, err := h.store.GetVectorCollectionInfo(ctx,
		storage.KnowledgeVectorCollection); err != nil || row == nil {
		t.Fatalf("AI 不在时删除不许撤销登记：row=%v err=%v", row, err)
	}
}
