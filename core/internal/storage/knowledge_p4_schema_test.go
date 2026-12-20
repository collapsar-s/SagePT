package storage

import (
	"context"
	"database/sql"
	"testing"
)

func TestP4SchemaGuardsPlatformImmutabilitySelectionsAndSystemKnowledge(t *testing.T) {
	store := openTestStore(t)
	ctx := context.Background()
	projectA := mustProject(t, store, "P4 约束 A")
	projectB := mustProject(t, store, "P4 约束 B")
	// 平台草稿与两个发布版本。
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := store.SavePlatformKnowledgeDraftTx(ctx, tx, "", "user_notes", "受保护资料", "第一版正文", `{"format":"md"}`); err != nil {
			return err
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	entries, _, err := store.ListPlatformKnowledgeEntries(ctx, "", 10, 0)
	if err != nil || len(entries) != 1 {
		t.Fatalf("平台条目创建失败: %v %+v", err, entries)
	}
	logical := entries[0].LogicalID
	var v1, v2 PlatformKnowledgeVersionRow
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		v1, _, e = store.PublishPlatformKnowledgeTx(ctx, tx, logical, "k1")
		return e
	}); err != nil {
		t.Fatal(err)
	}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := store.SavePlatformKnowledgeDraftTx(ctx, tx, logical, "user_notes", "受保护资料", "第二版正文", `{"format":"md"}`); err != nil {
			return err
		}
		var e error
		v2, _, e = store.PublishPlatformKnowledgeTx(ctx, tx, logical, "k2")
		return e
	}); err != nil {
		t.Fatal(err)
	}
	if v1.VersionNo != 1 || v2.VersionNo != 2 || v1.DocID == v2.DocID {
		t.Fatalf("发布应生成递增不可变版本且各自独立文档: v1=%+v v2=%+v", v1, v2)
	}
	// v1 正文应保持第一版，不被 v2 草稿覆盖。
	chunks, err := store.GetKnowledgeChunksRaw(ctx, v1.DocID)
	if err != nil || len(chunks) == 0 || chunks[0].Text != "第一版正文" {
		t.Fatalf("旧版本正文被覆盖: %v %+v", err, chunks)
	}
	// 已发布版本的版本行/文档/切片不可原地修改。
	for _, tc := range []struct{ q, arg string }{
		{`UPDATE knowledge_platform_versions SET content_hash='tampered' WHERE logical_id=? AND version_no=1`, logical},
		{`UPDATE knowledge_docs SET title='tampered' WHERE id=?`, v1.DocID},
		{`UPDATE knowledge_chunks SET text='tampered' WHERE doc_id=?`, v1.DocID},
	} {
		if _, err := store.Writer().ExecContext(ctx, tc.q, tc.arg); err == nil {
			t.Fatalf("已发布平台版本不允许修改: %s", tc.q)
		}
	}
	// 未引用版本可以清理；被选择引用的版本不能硬删。
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := store.SetKnowledgeSelectionTx(ctx, tx, projectA.ID, logical, 1, "select")
		return e
	}); err != nil {
		t.Fatalf("项目选择 v1 失败: %v", err)
	}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return store.DeletePlatformKnowledgeVersionTx(ctx, tx, logical, 1)
	}); err == nil {
		t.Fatal("被项目引用的平台版本不能硬删")
	}
	// 选择不得跨项目改写。
	if _, err := store.Writer().ExecContext(ctx,
		`UPDATE knowledge_project_selections SET project_id=? WHERE project_id=? AND logical_id=?`,
		projectB, projectA, logical); err == nil {
		t.Fatal("项目知识选择不得跨项目移动")
	}
	// 下架后不能新增选择，但已有选择保留。
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := store.WithdrawPlatformKnowledgeVersionTx(ctx, tx, logical, 1, "下架")
		return e
	}); err != nil {
		t.Fatalf("下架失败: %v", err)
	}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := store.SetKnowledgeSelectionTx(ctx, tx, projectB.ID, logical, 1, "select")
		return e
	}); err == nil {
		t.Fatal("下架版本不能被新项目选择")
	}
	selA, selErr := store.GetKnowledgeSelection(ctx, projectA.ID, logical)
	if selErr != nil || selA == nil || selA.VersionNo != 1 {
		t.Fatalf("下架后已选项目应保留原选择: %v %+v", selErr, selA)
	}
	// 移除选择后允许清理无引用的 v1（即使下架）。
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, e := store.SetKnowledgeSelectionTx(ctx, tx, projectA.ID, logical, 1, "remove"); e != nil {
			return e
		}
		return store.DeletePlatformKnowledgeVersionTx(ctx, tx, logical, 1)
	}); err != nil {
		t.Fatalf("移除引用后的下架版本应可清理: %v", err)
	}
	// 系统知识：按构建种子写入；当前版本只读、不可删。
	docs := []SystemKnowledgeSeed{{
		ID: "system:schema:1", LogicalID: "sys.schema.1", Title: "系统基线",
		Meta: `{"format":"md"}`, Content: "# 系统基线\n\n只读。", Collection: KnowledgeCollectionSystem,
	}}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := store.SeedSystemKnowledgeTx(ctx, tx, "build-a", "manifest-a", docs)
		return e
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := store.Writer().ExecContext(ctx, `UPDATE knowledge_docs SET title='tampered' WHERE id='system:schema:1'`); err == nil {
		t.Fatal("系统知识不可修改")
	}
	if _, err := store.Writer().ExecContext(ctx, `DELETE FROM knowledge_docs WHERE id='system:schema:1'`); err == nil {
		t.Fatal("当前安装版本的系统知识不可删除")
	}
	if _, err := store.Writer().ExecContext(ctx, `DELETE FROM knowledge_chunks WHERE doc_id='system:schema:1'`); err == nil {
		t.Fatal("当前安装版本的系统知识切片不可删除")
	}
	// 升级构建版本后旧系统知识被清理，新版本可读。
	docs2 := []SystemKnowledgeSeed{{
		ID: "system:schema:2", LogicalID: "sys.schema.1", Title: "系统基线 2",
		Meta: `{"format":"md"}`, Content: "# 系统基线 2\n\n只读。", Collection: KnowledgeCollectionSystem,
	}}
	if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := store.SeedSystemKnowledgeTx(ctx, tx, "build-b", "manifest-b", docs2)
		return e
	}); err != nil {
		t.Fatal(err)
	}
	if n := countRows(t, store, "knowledge_docs", "owner_kind='system' AND system_version='build-a'"); n != 0 {
		t.Fatalf("旧构建的系统知识应被清理: %d", n)
	}
	// 项目允许集合只包含当前系统版本 + 已选平台版本 + 本项目知识。
	accepted, err := store.AllowedKnowledgeDocs(ctx, projectA.ID)
	if err != nil {
		t.Fatal(err)
	}
	for _, d := range accepted {
		if d.OwnerKind == "system" && d.SystemVersion != "build-b" {
			t.Fatalf("项目允许集合包含旧系统版本: %+v", d)
		}
		if d.OwnerKind == "platform" {
			t.Fatalf("项目 A 未选择平台版本却出现平台文档: %+v", d)
		}
	}
	_ = v2
}
