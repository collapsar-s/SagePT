package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	appstatus "github.com/sagept/sagept/core/internal/status"
)

func p4InsertLegacyKnowledge(t *testing.T, h *harness, id, title, content, filePath string) int64 {
	t.Helper()
	now := time.Now().UTC().Format(time.RFC3339)
	ctx := context.Background()
	err := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO knowledge_docs
			  (id, owner_kind, collection, source_type, title, file_path, content_hash,
			   chunk_count, vector_status, updated_at)
			VALUES (?, 'unassigned', 'user_notes', 'file', ?, ?, ?, 1, 'pending', ?)`,
			id, title, nullableString(filePath), "hash-"+id, now); err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO knowledge_chunks (id, doc_id, chunk_index, text, token_count)
			VALUES (?, ?, 0, ?, 20)`, "user_notes:"+id+":0", id, content); err != nil {
			return err
		}
		res, err := tx.ExecContext(ctx, `
			INSERT INTO quarantine_items (kind, legacy_id, reason, created_at, updated_at)
			VALUES ('knowledge_doc', ?, '旧无项目知识', ?, ?)`, id, now, now)
		if err != nil {
			return err
		}
		_, _ = res.RowsAffected()
		return nil
	})
	if err != nil {
		t.Fatalf("插入待归类知识失败: %v", err)
	}
	var itemID int64
	if err := h.store.Reader().QueryRowContext(ctx,
		`SELECT id FROM quarantine_items WHERE kind='knowledge_doc' AND legacy_id=?`, id).Scan(&itemID); err != nil {
		t.Fatalf("读取待归类项 id 失败: %v", err)
	}
	return itemID
}

func nullableString(v string) any {
	if strings.TrimSpace(v) == "" {
		return nil
	}
	return v
}

func TestP4QuarantineDisposalGateAndIdempotency(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	// Test fixture: legacy rows predate 0042's insert guards; drop the insert
	// triggers in this temporary database so we can simulate migrated rows.
	for _, trig := range []string{"trg_knowledge_ownership_insert", "trg_workflows_ownership_insert"} {
		if _, err := h.store.Writer().ExecContext(ctx, "DROP TRIGGER IF EXISTS "+trig); err != nil {
			t.Fatal(err)
		}
	}
	conn := dialWithTokenRaw(t, h.addr)
	projectA := newProject(t, conn, "P4 待归类 A")
	projectB := newProject(t, conn, "P4 待归类 B")
	scopeA := openTestScope(t, conn, projectA, "p4-qa")
	scopeB := openTestScope(t, conn, projectB, "p4-qb")
	ctxA := scopedContext(scopeA, "p4-qa")
	ctxB := scopedContext(scopeB, "p4-qb")
	k := pb.NewKnowledgeServiceClient(conn)

	// ── 1) 待归类知识：项目/AI/平台普通页不可见，闸门真实生效 ──────────────
	item1 := p4InsertLegacyKnowledge(t, h, "legacy-k1", "旧全局笔记",
		"LEGACY_SENTINEL 隔离区里的旧知识正文", "")
	if st, _ := h.store.ReconcileIsolationState(ctx); st.State != "pending" {
		t.Fatalf("有待归类数据时闸门必须 pending: %+v", st)
	}
	// 项目接口（含知识）统一被迁移闸门拒绝。
	_, err := k.ListKnowledgeDocs(ctxA, &pb.ListKnowledgeDocsRequest{})
	requireGRPCReason(t, err, appstatus.CodeIsolationMigrationRequired)
	// 平台待归类页可用且不加载全部正文（列表只给最小摘要）。
	listResp, err := k.ListQuarantineItems(ctx, &pb.ListQuarantineItemsRequest{
		Page: &pb.PageRequest{PageSize: 10},
	})
	if err != nil || listResp.GetStatus().GetCode() != "" || len(listResp.GetItems()) == 0 {
		t.Fatalf("平台待归类列表应可用: %v %+v", err, listResp)
	}
	if strings.Contains(listResp.GetItems()[0].GetSummary(), "LEGACY_SENTINEL") {
		t.Fatalf("待归类列表不应回传正文: %+v", listResp.GetItems()[0])
	}
	detail, err := k.GetQuarantineItem(ctx, &pb.GetQuarantineItemRequest{Id: item1})
	if err != nil || detail.GetStatus().GetCode() != "" || !strings.Contains(detail.GetPreview(), "LEGACY_SENTINEL") {
		t.Fatalf("待归类详情预览失败: %v %+v", err, detail)
	}
	for _, action := range []string{"assign_project", "publish_platform", "export", "delete"} {
		found := false
		for _, a := range detail.GetAvailableActions() {
			if a == action {
				found = true
			}
		}
		if !found {
			t.Fatalf("知识文档待归类项应支持 %s: %+v", action, detail.GetAvailableActions())
		}
	}
	// 归入需要显式确认。
	if noConfirm, _ := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item1, Action: "assign_project", ProjectId: projectA, Confirm: false,
	}); noConfirm.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("未经确认的归入应被拒绝: %+v", noConfirm)
	}
	assign, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item1, Action: "assign_project", ProjectId: projectA, Confirm: true, IdemKey: "assign-k1",
	})
	if err != nil || assign.GetStatus().GetCode() != "" || assign.GetResultRef() == "" {
		t.Fatalf("归入项目 A 失败: %v %+v", err, assign)
	}
	newDocID := assign.GetResultRef()
	// 数据库：新项目文档 + 新切片 + FTS 可检索 + 向量 pending + 旧行删除。
	var ownerKind, projectID, originKind, vectorStatus string
	var chunkCount int
	if err := h.store.Reader().QueryRowContext(ctx, `
		SELECT owner_kind, COALESCE(project_id,''), origin_kind, vector_status, chunk_count
		  FROM knowledge_docs WHERE id = ?`, newDocID).
		Scan(&ownerKind, &projectID, &originKind, &vectorStatus, &chunkCount); err != nil {
		t.Fatalf("归入后的项目文档不存在: %v", err)
	}
	if ownerKind != "project" || projectID != projectA || originKind != "quarantine" ||
		vectorStatus != "pending" || chunkCount != 1 {
		t.Fatalf("归入后的文档归属/切片/向量状态不合法: %s %s %s %s %d",
			ownerKind, projectID, originKind, vectorStatus, chunkCount)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_docs WHERE id='legacy-k1'`); n != 0 {
		t.Fatal("归入后隔离区旧文档行应移除，不能只改 project_id")
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id=?`, newDocID); n != 1 {
		t.Fatalf("新文档切片数应为 1，实际 %d", n)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM kb_fts f JOIN knowledge_chunks c ON c.rowid=f.rowid WHERE c.doc_id=?`, newDocID); n != 1 {
		t.Fatalf("FTS 索引应随新切片重建，实际 %d", n)
	}
	if st, _ := h.store.ReconcileIsolationState(ctx); st.State != "complete" {
		t.Fatalf("全部待归类处置后闸门应恢复 complete: %+v", st)
	}
	// A 可检索到归入的资料；B 统一按不存在处理；切回 B 也不泄露。
	hitA, err := k.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "LEGACY_SENTINEL", TopK: 5})
	if err != nil || hitA.GetStatus().GetCode() != "" || len(hitA.GetHits()) != 1 ||
		hitA.GetHits()[0].GetOwnerKind() != "project" || hitA.GetHits()[0].GetDocId() != newDocID {
		t.Fatalf("A 应可检索归入后的资料: %v %+v", err, hitA)
	}
	if cross, _ := k.GetKnowledgeDoc(ctxB, &pb.GetKnowledgeDocRequest{Id: newDocID}); cross.GetDoc() != nil ||
		cross.GetStatus().GetCode() != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("B 不得读取 A 归入的文档: %+v", cross)
	}
	// 幂等重放同一动作返回既有结果，不产生第二份文档。
	replay, _ := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item1, Action: "assign_project", ProjectId: projectA, Confirm: true, IdemKey: "assign-k1",
	})
	if replay.GetStatus().GetCode() != "" || replay.GetResultRef() != newDocID {
		t.Fatalf("待归类归入应幂等: %+v", replay)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_docs WHERE title='旧全局笔记' AND owner_kind='project'`); n != 1 {
		t.Fatalf("幂等重放不应产生重复文档，实际 %d", n)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM quarantine_items WHERE id=? AND status='assigned' AND disposition_ref=?`, item1, newDocID); n != 1 {
		t.Fatal("待归类处置结果应落账")
	}
	if recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: "quarantine_dispose_intent", Limit: 20}); qerr != nil || total == 0 {
		t.Fatalf("待归类处置必须留审计: total=%d err=%v", total, qerr)
	} else {
		joined, _ := p4JSON(recs)
		if !strings.Contains(string(joined), "legacy-k1") {
			t.Fatalf("审计应保留来源标识: %s", joined)
		}
	}

	// ── 2) 发布为平台共享知识：预览不写；确认生成独立平台副本 ───────────────
	item2 := p4InsertLegacyKnowledge(t, h, "legacy-k2", "旧共享候选",
		"PUBQ_SENTINEL 可复用资料\nproject_id: should-not-leak\nfile_path: /Users/secret/x", "")
	prev, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item2, Action: "publish_platform", Preview: true, Title: "隔离发布知识",
	})
	if err != nil || prev.GetStatus().GetCode() != "" || !prev.GetPreview() ||
		!strings.Contains(prev.GetPreviewContent(), "PUBQ_SENTINEL") {
		t.Fatalf("发布预览失败: %v %+v", err, prev)
	}
	if strings.Contains(prev.GetPreviewContent(), "should-not-leak") || strings.Contains(prev.GetPreviewContent(), "/Users/secret") {
		t.Fatalf("发布预览必须脱敏: %s", prev.GetPreviewContent())
	}
	if entries, _ := k.ListPlatformKnowledge(ctx, &pb.ListPlatformKnowledgeRequest{}); len(entries.GetEntries()) != 0 {
		t.Fatalf("预览不得写入平台目录: %+v", entries)
	}
	pub, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item2, Action: "publish_platform", Confirm: true, Title: "隔离发布知识", IdemKey: "pub-k2",
	})
	if err != nil || pub.GetStatus().GetCode() != "" || !strings.Contains(pub.GetResultRef(), ":v1") {
		t.Fatalf("确认发布平台副本失败: %v %+v | action=%q ref=%q msg=%q preview=%v nil=%v", err, pub, pub.GetAction(), pub.GetResultRef(), pub.GetMessage(), pub.GetPreview(), pub == nil)
	}
	entries, _ := k.ListPlatformKnowledge(ctx, &pb.ListPlatformKnowledgeRequest{})
	if len(entries.GetEntries()) != 1 || len(entries.GetEntries()[0].GetVersions()) != 1 {
		t.Fatalf("平台应生成独立逻辑条目 v1: %+v", entries)
	}
	entry := entries.GetEntries()[0]
	v1 := entry.GetVersions()[0]
	if v1.GetSourceKind() != "quarantine_publish" || v1.GetVersionNo() != 1 {
		t.Fatalf("平台版本来源/版本号不符: %+v", v1)
	}
	// 原隔离对象不自动变成公共对象：旧行仍在隔离区但业务路径不可见。
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_docs WHERE id='legacy-k2' AND owner_kind='unassigned'`); n != 1 {
		t.Fatal("发布后原隔离对象不得被改成平台对象")
	}
	// 未选择前 A 不因发布就自动获得；显式 select 后才可用，B 仍未选择。
	if before, _ := k.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "PUBQ_SENTINEL", TopK: 5}); len(before.GetHits()) != 0 {
		t.Fatal("平台新版本不得被未选择项目自动检索")
	}
	if sel, _ := k.SetKnowledgeSelection(ctxA, &pb.SetKnowledgeSelectionRequest{
		LogicalId: entry.GetLogicalId(), VersionNo: 1, Action: "select",
	}); sel.GetStatus().GetCode() != "" {
		t.Fatalf("A 选择新平台版本失败: %+v", sel)
	}
	if after, _ := k.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "PUBQ_SENTINEL", TopK: 5}); len(after.GetHits()) != 1 {
		t.Fatalf("A 选择后应可检索平台新版本: %+v", after.GetHits())
	}
	if beforeB, _ := k.SearchKnowledge(ctxB, &pb.SearchKnowledgeRequest{Keyword: "PUBQ_SENTINEL", TopK: 5}); len(beforeB.GetHits()) != 0 {
		t.Fatal("B 未选择平台版本不应检索到")
	}

	// ── 3) 归入时文件复制到项目目录 ───────────────────────────────────────
	quarantineDir := filepath.Join(h.deps.Cfg.DataRoot, "quarantine")
	if err := os.MkdirAll(quarantineDir, 0o750); err != nil {
		t.Fatal(err)
	}
	legacyFile := filepath.Join(quarantineDir, "legacy3.md")
	if err := os.WriteFile(legacyFile, []byte("LEGACY_FILE_BYTES 原始文件"), 0o600); err != nil {
		t.Fatal(err)
	}
	item3 := p4InsertLegacyKnowledge(t, h, "legacy-k3", "带外置文件的旧知识",
		"LEGACY_FILE_BYTES 带文件正文", "quarantine/legacy3.md")
	assign3, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item3, Action: "assign_project", ProjectId: projectA, Confirm: true, IdemKey: "assign-k3",
	})
	if err != nil || assign3.GetStatus().GetCode() != "" {
		t.Fatalf("带文件待归类知识归入失败: %v %+v", err, assign3)
	}
	projectKnowledgeDir := filepath.Join(h.deps.Cfg.DataRoot, "projects", projectA, "knowledge")
	matches, _ := filepath.Glob(filepath.Join(projectKnowledgeDir, "legacy-*legacy3.md"))
	if len(matches) != 1 {
		t.Fatalf("隔离文件应复制到项目目录: %s matches=%v", projectKnowledgeDir, matches)
	}
	if data, _ := os.ReadFile(matches[0]); !strings.Contains(string(data), "LEGACY_FILE_BYTES") {
		t.Fatal("复制的项目文件内容不符")
	}

	// ── 4) 导出到用户明确目录：外部副本 + 审计 + 幂等 ──────────────────────
	item4 := p4InsertLegacyKnowledge(t, h, "legacy-k4", "待导出旧知识",
		"EXPORT_SENTINEL 导出正文", "")
	destDir := t.TempDir()
	exp, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item4, Action: "export", DestDir: destDir, Confirm: true, IdemKey: "exp-k4",
	})
	if err != nil || exp.GetStatus().GetCode() != "" {
		t.Fatalf("导出待归类知识失败: %v %+v", err, exp)
	}
	expPath := exp.GetResultRef()
	if !strings.HasPrefix(expPath, destDir) {
		t.Fatalf("导出结果应位于用户目录: %s", expPath)
	}
	if data, rerr := os.ReadFile(expPath); rerr != nil || !strings.Contains(string(data), "EXPORT_SENTINEL") {
		t.Fatalf("导出文件内容不符: %v %q", rerr, data)
	}
	expReplay, _ := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item4, Action: "export", DestDir: destDir, Confirm: true, IdemKey: "exp-k4",
	})
	if expReplay.GetStatus().GetCode() != "" || expReplay.GetResultRef() != expPath {
		t.Fatalf("导出应幂等: %+v", expReplay)
	}
	files, _ := os.ReadDir(destDir)
	if len(files) != 1 {
		t.Fatalf("幂等重放不应生成第二份导出文件: %v", files)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM quarantine_items WHERE id=? AND status='exported' AND disposition_ref=?`, item4, expPath); n != 1 {
		t.Fatal("导出处置状态未落账")
	}

	// ── 5) 删除：隔离对象 + 隔离文件移除；审计事实保留；幂等 ───────────────
	legacyFile5 := filepath.Join(quarantineDir, "legacy5.md")
	if err := os.WriteFile(legacyFile5, []byte("DELETE_ME"), 0o600); err != nil {
		t.Fatal(err)
	}
	item5 := p4InsertLegacyKnowledge(t, h, "legacy-k5", "待删除隔离知识",
		"DELETE_SENTINEL 待删除正文", "quarantine/legacy5.md")
	del, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item5, Action: "delete", Confirm: true, IdemKey: "del-k5",
	})
	if err != nil || del.GetStatus().GetCode() != "" {
		t.Fatalf("删除待归类项失败: %v %+v", err, del)
	}
	if _, serr := os.Stat(legacyFile5); !os.IsNotExist(serr) {
		t.Fatalf("隔离文件应被删除: %v", serr)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_docs WHERE id='legacy-k5'`); n != 0 {
		t.Fatal("隔离对象行应被删除")
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM knowledge_chunks WHERE doc_id='legacy-k5'`); n != 0 {
		t.Fatal("隔离对象切片应被删除")
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM quarantine_items WHERE id=? AND status='deleted'`, item5); n != 1 {
		t.Fatal("删除事实应保留在待归类账本")
	}
	delReplay, _ := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item5, Action: "delete", Confirm: true, IdemKey: "del-k5",
	})
	if delReplay.GetStatus().GetCode() != "" || delReplay.GetResultRef() == "" {
		t.Fatalf("删除应幂等: %+v", delReplay)
	}

	// ── 6) 依赖不满足必须拒绝、不能跨项目挂接；闸门不能手工跳过 ──────────────
	now := time.Now().UTC().Format(time.RFC3339)
	if _, err := h.store.Writer().ExecContext(ctx, `
		INSERT INTO workflows
		  (id, owner_kind, project_id, name, description, trigger_type, definition,
		   version, status, created_at, updated_at)
		VALUES ('workflow-old', 'unassigned', NULL, '旧全局工作流', '', 'manual',
		        '{"nodes":[{"agent_id":"missing-agent"}]}', 1, 'enabled', ?, ?)`, now, now); err != nil {
		t.Fatalf("插入旧工作流失败: %v", err)
	}
	if _, err := h.store.Writer().ExecContext(ctx, `
		INSERT INTO quarantine_items (kind, legacy_id, reason, created_at, updated_at)
		VALUES ('workflow', 'workflow-old', '旧全局工作流', ?, ?)`, now, now); err != nil {
		t.Fatal(err)
	}
	var item6 int64
	_ = h.store.Reader().QueryRowContext(ctx,
		`SELECT id FROM quarantine_items WHERE kind='workflow' AND legacy_id='workflow-old'`).Scan(&item6)
	reject, err := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item6, Action: "assign_project", ProjectId: projectA, Confirm: true, IdemKey: "assign-wf",
	})
	if err != nil || reject.GetStatus().GetCode() != "CONFLICT" {
		t.Fatalf("引用了不存在智能体的旧工作流不得跨项目挂接: %v %+v", err, reject)
	}
	if n := p4Count(t, h, `SELECT COUNT(*) FROM quarantine_items WHERE id=? AND status='quarantined'`, item6); n != 1 {
		t.Fatal("失败处置不得把待归类项标成完成")
	}
	// 手工把状态行改成 complete 也必须被实际待归类状态纠正回来。
	if _, err := h.store.Writer().ExecContext(ctx,
		`UPDATE isolation_migration SET state='complete', legacy_items=0 WHERE id=1`); err != nil {
		t.Fatal(err)
	}
	iso, err := k.GetIsolationStatus(ctx, &pb.GetIsolationStatusRequest{})
	if err != nil || iso.GetStatus().GetCode() != "" || iso.GetState() != "pending" || iso.GetQuarantinedItems() != 1 {
		t.Fatalf("闸门必须按待归类实际状态重新核对: %v %+v", err, iso)
	}
	_, err = k.SearchKnowledge(ctxA, &pb.SearchKnowledgeRequest{Keyword: "LEGACY_SENTINEL", TopK: 5})
	requireGRPCReason(t, err, appstatus.CodeIsolationMigrationRequired)
	// 删除遗留工作流后闸门恢复。
	if done, _ := k.DisposeQuarantineItem(ctx, &pb.DisposeQuarantineItemRequest{
		Id: item6, Action: "delete", Confirm: true, IdemKey: "del-wf",
	}); done.GetStatus().GetCode() != "" {
		t.Fatalf("删除遗留工作流失败: %+v", done)
	}
	if iso2, _ := k.GetIsolationStatus(ctx, &pb.GetIsolationStatusRequest{}); iso2.GetState() != "complete" {
		t.Fatalf("清理完待归类项后闸门应恢复 complete: %+v", iso2)
	}
}

func p4Count(t *testing.T, h *harness, query string, args ...any) int64 {
	t.Helper()
	var n int64
	if err := h.store.Reader().QueryRowContext(context.Background(), query, args...).Scan(&n); err != nil {
		t.Fatalf("计数失败: %v\n%s", err, query)
	}
	return n
}

func p4JSON(v any) ([]byte, error) { return json.Marshal(v) }
