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

func p4Upsert(t *testing.T, cli pb.KnowledgeServiceClient, ctx context.Context, title, content string) *pb.KnowledgeDoc {
	t.Helper()
	resp, err := cli.UpsertKnowledgeDoc(ctx, &pb.UpsertKnowledgeDocRequest{
		Title: title, FileType: "md", Content: content,
	})
	if err != nil {
		t.Fatalf("上传文档 RPC 失败: %v", err)
	}
	if resp.GetStatus().GetCode() != "" {
		t.Fatalf("上传文档失败 [%s] %s", resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	return resp.GetDoc()
}

func p4SearchDocs(cli pb.KnowledgeServiceClient, ctx context.Context, kw string) []*pb.KnowledgeHit {
	// helper only; callers handle RPC error
	return nil
}

func TestP4KnowledgeDomainVersioningRetrievalAndIsolation(t *testing.T) {
	cfgPath := filepath.Join(t.TempDir(), "vector.json")
	if err := os.WriteFile(cfgPath, []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	h := newHarnessOpt(t, "p4-vector:"+cfgPath)
	p3WaitAIBridgeReady(t, h)
	ctx := context.Background()
	if _, serr := SeedSystemKnowledge(ctx, h.deps, "0.4.0-test"); serr != nil {
		t.Fatalf("seed system knowledge: %+v", serr)
	}
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P4 项目 A")
	projectB := newProject(t, conn, "P4 项目 B")
	scopeA := openTestScope(t, conn, projectA, "p4-a")
	scopeB := openTestScope(t, conn, projectB, "p4-b")
	ctxA := scopedContext(scopeA, "p4-a")
	ctxB := scopedContext(scopeB, "p4-b")
	kA := pb.NewKnowledgeServiceClient(conn)
	kB := pb.NewKnowledgeServiceClient(conn)
	_ = kB

	// 1) 系统知识只读且出现在 A/B 允许集合；项目不能删除系统知识。
	listA, err := kA.ListKnowledgeDocs(ctxA, &pb.ListKnowledgeDocsRequest{Page: &pb.PageRequest{PageSize: 100}})
	if err != nil || listA.GetStatus().GetCode() != "" {
		t.Fatalf("A 列知识失败: %v %+v", err, listA)
	}
	systemIDs := []string{}
	for _, d := range listA.GetDocs() {
		if d.GetOwnerKind() == "system" {
			systemIDs = append(systemIDs, d.GetId())
			if !strings.Contains(d.GetSystemVersion(), "0.4.0-test#") {
				t.Fatalf("系统知识版本应绑定构建: %+v", d)
			}
		}
	}
	if len(systemIDs) == 0 {
		t.Fatal("A 应自动获得当前系统知识")
	}
	if del, _ := kA.DeleteKnowledgeDoc(ctxA, &pb.DeleteKnowledgeDocRequest{Id: systemIDs[0]}); del.GetStatus().GetCode() == "" {
		t.Fatal("项目作用域不得删除系统知识")
	}

	// 2) 项目 A/B 各自上传并检索，同内容哈希不跨项目泄露。
	sentinelA := "ALPHA_SENTINEL 只在 A 项目知识中出现的片段"
	sentinelB := "BETA_SENTINEL 只在 B 项目知识中出现的片段"
	docA := p4Upsert(t, kA, ctxA, "A 项目笔记", "# A\n\n"+sentinelA)
	docB1 := p4Upsert(t, kA, ctxB, "B 项目笔记", "# B\n\n"+sentinelB)
	_ = docB1
	// B 用同一个内容哈希再上传一份（不同项目允许相同哈希）。
	docBsame := p4Upsert(t, kA, ctxB, "B 同哈希副本", "# A\n\n"+sentinelA)
	_ = docBsame

	searchA, err := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "ALPHA_SENTINEL", TopK: 10})
	if err != nil || searchA.GetStatus().GetCode() != "" {
		t.Fatalf("A 检索失败: %v %+v", err, searchA)
	}
	for _, hit := range searchA.GetHits() {
		if hit.GetDocId() == docB1.GetId() || hit.GetDocId() == docBsame.GetId() {
			t.Fatalf("A 检索出现了 B 文档: %+v", hit)
		}
	}
	// B 用 A 作用域的文档 ID 读取/删除必须按不存在处理且无副作用。
	if got, _ := kA.GetKnowledgeDoc(ctxB, &pb.GetKnowledgeDocRequest{Id: docA.GetId()}); got.GetStatus().GetCode() != "PROJECT_OBJECT_NOT_FOUND" || got.GetDoc() != nil {
		t.Fatalf("B 读 A 项目文档应 PROJECT_OBJECT_NOT_FOUND: %+v", got)
	}
	if del, _ := kA.DeleteKnowledgeDoc(ctxB, &pb.DeleteKnowledgeDocRequest{Id: docA.GetId()}); del.GetStatus().GetCode() != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("B 删 A 项目文档应 PROJECT_OBJECT_NOT_FOUND: %+v", del)
	}
	stillA, _ := kA.GetKnowledgeDoc(ctxA, &pb.GetKnowledgeDocRequest{Id: docA.GetId()})
	if stillA.GetDoc() == nil {
		t.Fatal("B 的越界删除不得影响 A 文档")
	}

	// 3) 平台共享：草稿 -> v1 发布 -> 项目显式选择精确版本。
	saved, err := kA.SavePlatformKnowledgeDraft(ctx, &pb.SavePlatformKnowledgeDraftRequest{
		Collection: "user_notes", Title: "共享案例", Content: "# 共享案例\n\nSHARED_V1_MARKER 平台共享第一版",
	})
	if err != nil || saved.GetStatus().GetCode() != "" {
		t.Fatalf("保存平台草稿失败: %v %+v", err, saved)
	}
	logical := saved.GetDraft().GetLogicalId()
	pub1, err := kA.PublishPlatformKnowledge(ctx, &pb.PublishPlatformKnowledgeRequest{LogicalId: logical, IdemKey: "pub-v1"})
	if err != nil || pub1.GetStatus().GetCode() != "" || pub1.GetVersion().GetVersionNo() != 1 {
		t.Fatalf("发布平台 v1 失败: %v %+v", err, pub1)
	}
	// 幂等重放同一 idem_key 不产生 v2。
	pub1Replay, _ := kA.PublishPlatformKnowledge(ctx, &pb.PublishPlatformKnowledgeRequest{LogicalId: logical, IdemKey: "pub-v1"})
	if pub1Replay.GetVersion().GetVersionNo() != 1 {
		t.Fatalf("发布幂等键重放应返回 v1: %+v", pub1Replay)
	}
	// 未选择前，项目检索和文档列表都不包含平台 v1。
	if got, _ := kA.GetKnowledgeDoc(ctxA, &pb.GetKnowledgeDocRequest{Id: pub1.GetVersion().GetDocId()}); got.GetDoc() != nil {
		t.Fatal("未选择的平台版本不得被项目读取")
	}
	hitBefore, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5})
	if len(hitBefore.GetHits()) != 0 {
		t.Fatalf("未选择的平台版本不得出现在项目检索: %+v", hitBefore.GetHits())
	}
	// A 显式选择 v1。
	selA, err := kA.SetKnowledgeSelection(ctxA, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, VersionNo: 1, Action: "select"})
	if err != nil || selA.GetStatus().GetCode() != "" || selA.GetSelection().GetVersionNo() != 1 {
		t.Fatalf("A 选择 v1 失败: %v %+v", err, selA)
	}
	hitA1, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5})
	if len(hitA1.GetHits()) == 0 || hitA1.GetHits()[0].GetOwnerKind() != "platform" || hitA1.GetHits()[0].GetVersionNo() != 1 {
		t.Fatalf("A 选择 v1 后应可检索到带版本来源的命中: %+v", hitA1.GetHits())
	}
	// B 尚未选择，仍看不到 v1。
	if hitBBefore, _ := kA.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5}); len(hitBBefore.GetHits()) != 0 {
		t.Fatal("A 的选择不得让 B 看到平台 v1")
	}

	// 4) 平台编辑草稿并发布 v2：旧 v1 内容不变，A 仍按 v1 检索，不被静默升级。
	saved2, err := kA.SavePlatformKnowledgeDraft(ctx, &pb.SavePlatformKnowledgeDraftRequest{
		LogicalId: logical, Collection: "user_notes", Title: "共享案例",
		Content: "# 共享案例\n\nSHARED_V2_MARKER 平台共享第二版",
	})
	if err != nil || saved2.GetStatus().GetCode() != "" {
		t.Fatalf("更新草稿失败: %v %+v", err, saved2)
	}
	pub2, err := kA.PublishPlatformKnowledge(ctx, &pb.PublishPlatformKnowledgeRequest{LogicalId: logical, IdemKey: "pub-v2"})
	if err != nil || pub2.GetStatus().GetCode() != "" || pub2.GetVersion().GetVersionNo() != 2 {
		t.Fatalf("发布 v2 失败: %v %+v", err, pub2)
	}
	hitA1After, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V2_MARKER", TopK: 5})
	if len(hitA1After.GetHits()) != 0 {
		t.Fatalf("平台发布 v2 不得静默改变 A 的 v1 依据: %+v", hitA1After.GetHits())
	}
	hitA1Still, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5})
	if len(hitA1Still.GetHits()) == 0 {
		t.Fatal("A 的 v1 依据在平台发布 v2 后应保持可用")
	}
	// B 选择 v2：B 只看到 v2，不看到 v1。
	if selB, _ := kA.SetKnowledgeSelection(ctxB, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, VersionNo: 2, Action: "select"}); selB.GetStatus().GetCode() != "" {
		t.Fatalf("B 选择 v2 失败: %+v", selB)
	}
	hitB1, _ := kA.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5})
	hitB2, _ := kA.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V2_MARKER", TopK: 5})
	if len(hitB1.GetHits()) != 0 || len(hitB2.GetHits()) == 0 {
		t.Fatalf("B 选择 v2 后只能看到 v2: v1=%d v2=%d", len(hitB1.GetHits()), len(hitB2.GetHits()))
	}
	// A 显式升级到 v2 后才切换。
	if up, _ := kA.SetKnowledgeSelection(ctxA, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, VersionNo: 2, Action: "upgrade"}); up.GetSelection().GetVersionNo() != 2 {
		t.Fatalf("A 显式升级失败: %+v", up)
	}
	if oldA, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5}); len(oldA.GetHits()) != 0 {
		t.Fatal("A 显式升级后不应再检出 v1")
	}

	// 5) 复制平台版本到项目：独立文档，不跟随平台更新；删除副本不影响平台/B。
	copyResp, err := kA.CopyPlatformKnowledge(ctxA, &pb.CopyPlatformKnowledgeRequest{
		LogicalId: logical, VersionNo: 2, IdemKey: "copy-a-v2", Title: "A 的共享副本",
	})
	if err != nil || copyResp.GetStatus().GetCode() != "" || copyResp.GetDoc().GetOwnerKind() != "project" {
		t.Fatalf("复制平台知识失败: %v %+v", err, copyResp)
	}
	copyDoc := copyResp.GetDoc()
	if copyDoc.GetOriginKind() != "platform" || copyDoc.GetOriginVersionNo() != 2 || copyDoc.GetOriginTitle() != "共享案例" {
		t.Fatalf("副本应保留来源说明: %+v", copyDoc)
	}
	copyReplay, _ := kA.CopyPlatformKnowledge(ctxA, &pb.CopyPlatformKnowledgeRequest{
		LogicalId: logical, VersionNo: 2, IdemKey: "copy-a-v2", Title: "A 的共享副本",
	})
	if copyReplay.GetDoc().GetId() != copyDoc.GetId() {
		t.Fatalf("复制幂等键重放应返回同一文档: %s vs %s", copyReplay.GetDoc().GetId(), copyDoc.GetId())
	}
	delCopy, _ := kA.DeleteKnowledgeDoc(ctxA, &pb.DeleteKnowledgeDocRequest{Id: copyDoc.GetId()})
	if delCopy.GetStatus().GetCode() != "" {
		t.Fatalf("删除项目副本失败: %+v", delCopy)
	}
	// 同一项目重复删除幂等（返回删除前快照）；另一项目删除同一 ID 仍按不存在。
	if again, _ := kA.DeleteKnowledgeDoc(ctxA, &pb.DeleteKnowledgeDocRequest{Id: copyDoc.GetId()}); again.GetStatus().GetCode() != "" || again.GetTitle() != delCopy.GetTitle() {
		t.Fatalf("项目内重复删除应幂等: %+v", again)
	}
	if crossDel, _ := kA.DeleteKnowledgeDoc(ctxB, &pb.DeleteKnowledgeDocRequest{Id: copyDoc.GetId()}); crossDel.GetStatus().GetCode() != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("另一项目不得通过删除墓碑获知对象存在: %+v", crossDel)
	}
	if hitPlatform, _ := kA.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V2_MARKER", TopK: 5}); len(hitPlatform.GetHits()) == 0 {
		t.Fatal("删除 A 的副本不得影响平台版本或 B")
	}

	// 6) 从 A 发布到平台：预览脱敏 -> 确认独立副本；不泄露项目 ID/内部路径/证据。
	projectIDPlain := projectA
	leakDoc := p4Upsert(t, kA, ctxA, "A 待发布案例",
		"# A 待发布案例\n\nPUBLISH_SENTINEL 可复用经验\nproject_id: "+projectIDPlain+
			"\nsession_id: secret-session-1\nfile_path: /Users/secret/A/evidence.txt\npassword: hunter2\n"+
			"evidence: dump.raw\n保留段落：正常技术内容\n")
	preview, err := kA.PublishProjectKnowledge(ctxA, &pb.PublishProjectKnowledgeRequest{
		DocId: leakDoc.GetId(), Preview: true,
	})
	if err != nil || preview.GetStatus().GetCode() != "" || !preview.GetPreview() || preview.GetLogicalId() != "" {
		t.Fatalf("发布预览失败: %v %+v", err, preview)
	}
	for _, forbidden := range []string{projectIDPlain, "secret-session-1", "/Users/secret", "hunter2", "dump.raw"} {
		if strings.Contains(preview.GetSanitizedContent(), forbidden) {
			t.Fatalf("脱敏预览泄露 %q: %s", forbidden, preview.GetSanitizedContent())
		}
	}
	if !strings.Contains(preview.GetSanitizedContent(), "PUBLISH_SENTINEL") || !strings.Contains(preview.GetSanitizedContent(), "保留段落") {
		t.Fatalf("脱敏预览丢失了被选择的正文: %s", preview.GetSanitizedContent())
	}
	published, err := kA.PublishProjectKnowledge(ctxA, &pb.PublishProjectKnowledgeRequest{
		DocId: leakDoc.GetId(), Preview: false, Title: "A 发布的平台案例", IdemKey: "publish-a-1",
	})
	if err != nil || published.GetStatus().GetCode() != "" || published.GetLogicalId() == "" || published.GetVersionNo() != 1 {
		t.Fatalf("确认发布失败: %v %+v", err, published)
	}
	// 原项目文档保持不变；B 不能读取原项目文档；平台新版本不含项目元数据。
	if orig, _ := kA.GetKnowledgeDoc(ctxA, &pb.GetKnowledgeDocRequest{Id: leakDoc.GetId()}); orig.GetDoc() == nil {
		t.Fatal("项目发布不得改变原项目文档")
	}
	if cross, _ := kA.GetKnowledgeDoc(ctxB, &pb.GetKnowledgeDocRequest{Id: leakDoc.GetId()}); cross.GetDoc() != nil {
		t.Fatal("发布后 B 仍不得读取 A 原文档")
	}
	versionResp, err := kA.GetPlatformKnowledgeVersion(ctx, &pb.GetPlatformKnowledgeVersionRequest{
		LogicalId: published.GetLogicalId(), VersionNo: 1,
	})
	if err != nil || versionResp.GetStatus().GetCode() != "" {
		t.Fatalf("读取平台版本失败: %v %+v", err, versionResp)
	}
	for _, forbidden := range []string{projectIDPlain, "secret-session-1", "/Users/secret", "hunter2", "dump.raw"} {
		if strings.Contains(versionResp.GetContent(), forbidden) || strings.Contains(versionResp.GetVersion().GetMeta(), forbidden) {
			t.Fatalf("平台版本泄露 %q", forbidden)
		}
	}

	// 7) 下架/删除：被 A 引用的 v1/v2 版本不能硬删；下架不改变 A 的既有选择，只阻止新选择。
	// 先让 A 回到 v1（仍被引用）再尝试删 v1。
	if rr, _ := kA.SetKnowledgeSelection(ctxA, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, VersionNo: 1, Action: "upgrade"}); rr.GetStatus().GetCode() != "" {
		t.Fatalf("A 切回 v1 失败: %+v", rr)
	}
	if delV1, _ := kA.DeletePlatformKnowledgeVersion(ctx, &pb.DeletePlatformKnowledgeVersionRequest{LogicalId: logical, VersionNo: 1}); delV1.GetStatus().GetCode() != "CONFLICT" {
		t.Fatalf("有引用的平台版本硬删应被拒绝: %+v", delV1)
	}
	if wd, _ := kA.WithdrawPlatformKnowledgeVersion(ctx, &pb.WithdrawPlatformKnowledgeVersionRequest{LogicalId: logical, VersionNo: 1, Reason: "旧版下架"}); wd.GetVersion().GetWithdrawnAt() == "" {
		t.Fatalf("下架失败: %+v", wd)
	}
	// 已选项目 A 仍按 v1 使用。
	if still, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5}); len(still.GetHits()) == 0 {
		t.Fatal("下架后已选项目在显式升级/移除前仍应可用 v1")
	}
	// 新项目不能 Select 已下架版本。
	projectC := newProject(t, conn, "P4 项目 C")
	scopeC := openTestScope(t, conn, projectC, "p4-c")
	ctxC := scopedContext(scopeC, "p4-c")
	if selC, _ := kA.SetKnowledgeSelection(ctxC, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, VersionNo: 1, Action: "select"}); selC.GetStatus().GetCode() != "CONFLICT" {
		t.Fatalf("下架版本不得被新项目选择: %+v", selC)
	}
	// 移除 A 对 v1 的选择后，v1 不再被引用，允许硬删。
	if rm, _ := kA.SetKnowledgeSelection(ctxA, &pb.SetKnowledgeSelectionRequest{LogicalId: logical, Action: "remove"}); rm.GetStatus().GetCode() != "" {
		t.Fatalf("移除选择失败: %+v", rm)
	}
	if still, _ := kA.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V1_MARKER", TopK: 5}); len(still.GetHits()) != 0 {
		t.Fatal("移除选择后 A 不应再检索到平台 v1")
	}
	if delOK, _ := kA.DeletePlatformKnowledgeVersion(ctx, &pb.DeletePlatformKnowledgeVersionRequest{LogicalId: logical, VersionNo: 1}); delOK.GetStatus().GetCode() != "" || !delOK.GetDeleted() {
		t.Fatalf("无引用的下架版本应允许清理: %+v", delOK)
	}
	// B 仍固定 v2，未受影响。
	if b2, _ := kA.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "SHARED_V2_MARKER", TopK: 5}); len(b2.GetHits()) == 0 {
		t.Fatal("删除 v1 不得影响仍选择 v2 的 B")
	}

	// 8) 索引状态与重建严格按作用域：A/B 各自文档数独立，登记集合不含旧全局 kb_chunks。
	statusA, err := kA.GetVectorIndexStatus(ctxA, &pb.GetVectorIndexStatusRequest{})
	if err != nil || statusA.GetStatus().GetCode() != "" {
		t.Fatalf("A 索引状态失败: %v %+v", err, statusA)
	}
	statusB, _ := kA.GetVectorIndexStatus(ctxB, &pb.GetVectorIndexStatusRequest{})
	if statusA.GetDocsTotal() == statusB.GetDocsTotal() {
		t.Fatalf("A/B 允许集合文档数应各自计算（A 有更多项目文档）: A=%d B=%d",
			statusA.GetDocsTotal(), statusB.GetDocsTotal())
	}
	if statusA.GetDocsTotal() != statusB.GetDocsTotal() && statusB.GetDocsTotal() < 2 {
		t.Fatalf("B 至少应计入系统知识与项目文档: %+v", statusB)
	}
	rebuild, err := kA.RebuildVectorIndex(ctxA, &pb.RebuildVectorIndexRequest{})
	if err != nil || rebuild.GetStatus().GetCode() != "" {
		t.Fatalf("A 重建索引失败: %v %+v", err, rebuild)
	}
	if !rebuild.GetStarted() {
		t.Fatalf("A 有项目文档时重建应开始: %+v", rebuild)
	}
	var collName, scopeKind, scopeID string
	if err := h.store.Reader().QueryRowContext(ctx, `
		SELECT collection, scope_kind, scope_id FROM vector_collections
		 WHERE scope_kind='project' AND scope_id=?`, projectA).Scan(&collName, &scopeKind, &scopeID); err != nil {
		t.Fatalf("项目向量集合应按项目作用域登记: %v", err)
	}
	if collName == "kb_chunks" || !strings.HasPrefix(collName, "kb_project_") {
		t.Fatalf("不得写入旧的全局 kb_chunks 集合: %s", collName)
	}
	// B 的向量索引状态不受 A 重建影响（B 的文档仍 pending）。
	statusBAfter, _ := kA.GetVectorIndexStatus(ctxB, &pb.GetVectorIndexStatusRequest{})
	if statusBAfter.GetDocsDone() != 0 {
		t.Fatalf("A 重建不应改变 B 文档的索引状态: %+v", statusBAfter)
	}
	_ = json.Valid
	_ = audit.ActorUser
}
