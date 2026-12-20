package storage

import (
	"context"
	"path/filepath"
	"testing"
	"time"
)

func TestP4MigrationClassifiesKnowledgeAndResetsLegacyVectorIndex(t *testing.T) {
	ctx := context.Background()
	store, err := Open(filepath.Join(t.TempDir(), "sagept.db"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if _, err := Migrate(ctx, store, migrationsThrough(t, "0041")); err != nil {
		t.Fatalf("迁移到旧基线失败: %v", err)
	}
	projectA, serr := NewProject("P4 迁移项目 A", "", "standard")
	if serr != nil {
		t.Fatal(serr)
	}
	if err := store.CreateProject(ctx, projectA); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC().Format(time.RFC3339)
	mustExec(t, store, `
		INSERT INTO payload_items (id, external_id, title, category, content, origin, sync_status, created_at, updated_at)
		VALUES ('payload-1', 'ext-1', '载荷一', 'web', '命令正文', 'import', 'pending', ?, ?)`, now, now)
	// 可追溯到平台同步来源的投影。
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, content_hash, updated_at)
		VALUES ('sync-verified', NULL, 'technique_knowledge', 'sync', 'payload-1', '可证实投影', 'h1', ?)`, now)
	// 无法证实的同步投影 -> 待归类。
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, content_hash, updated_at)
		VALUES ('sync-unknown', NULL, 'technique_knowledge', 'sync', 'missing-source', '不可证实投影', 'h2', ?)`, now)
	// 项目文档：绝对路径外置文件不合规；项目目录内相对路径合规。
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, file_path, content_hash, chunk_count, updated_at)
		VALUES ('doc-outside', ?, 'user_notes', 'file', NULL, '外部路径文档', '/tmp/old-secret.md', 'h3', 1, ?)`, projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, file_path, content_hash, chunk_count, updated_at)
		VALUES ('doc-inside', ?, 'user_notes', 'file', NULL, '合规路径文档', ?, 'h4', 1, ?)`,
		projectA.ID, "projects/"+projectA.ID+"/knowledge/ok.md", now)
	for _, id := range []string{"doc-outside", "doc-inside", "sync-verified"} {
		mustExec(t, store, `
			INSERT INTO knowledge_chunks (id, doc_id, chunk_index, text, token_count)
			VALUES (?, ?, 0, ?, 5)`, "user_notes:"+id+":0", id, "正文-"+id)
	}
	mustExec(t, store, `
		INSERT INTO vector_collections (collection, embed_model, embed_dim, doc_count, chunk_count, updated_at)
		VALUES ('kb_chunks', 'old-model', 768, 3, 3, ?)`, now)
	// 让旧文档带 done 状态，验证迁移会打回 pending。
	mustExec(t, store, `
		UPDATE knowledge_docs SET vector_status='done', embed_model='old-model', embed_dim=768
		 WHERE id IN ('sync-verified','doc-inside')`)

	if _, err := Migrate(ctx, store, testMigrationsDir); err != nil {
		t.Fatalf("执行 P4 迁移失败: %v", err)
	}
	if countRows(t, store, "knowledge_docs", "id='sync-verified' AND owner_kind='platform' AND project_id IS NULL") != 1 {
		t.Fatal("能追溯到平台同步来源的投影应保留 platform")
	}
	if countRows(t, store, "quarantine_items", "kind='knowledge_doc' AND legacy_id='sync-verified' AND status='published'") != 1 {
		t.Fatal("可证实平台投影的待归类项应自动标记为 platform 迁移完成")
	}
	if countRows(t, store, "knowledge_docs", "id='sync-unknown' AND owner_kind='unassigned'") != 1 ||
		countRows(t, store, "quarantine_items", "kind='knowledge_doc' AND legacy_id='sync-unknown' AND status='quarantined'") != 1 {
		t.Fatal("不可证实的旧同步投影必须留在待归类区")
	}
	if countRows(t, store, "knowledge_docs", "id='doc-outside' AND owner_kind='project' AND project_id=? AND file_path IS NULL", projectA.ID) != 1 {
		t.Fatal("路径不合规的项目知识应保留项目归属但清除不可信 file_path")
	}
	if countRows(t, store, "quarantine_items", "kind='knowledge_external_file' AND legacy_id='doc-outside' AND status='quarantined'") != 1 {
		t.Fatal("项目外置文件路径应登记待归类外部文件项")
	}
	if countRows(t, store, "knowledge_docs", "id='doc-inside' AND file_path=? AND owner_kind='project'", "projects/"+projectA.ID+"/knowledge/ok.md") != 1 {
		t.Fatal("项目目录内的合规路径应保留")
	}
	if countRows(t, store, "quarantine_items", "kind='knowledge_external_file' AND legacy_id='doc-inside'") != 0 {
		t.Fatal("合规项目路径不应进入待归类")
	}
	if countRows(t, store, "vector_collections", "") != 0 {
		t.Fatal("旧全局向量集合登记必须清空")
	}
	if countRows(t, store, "knowledge_docs", "owner_kind <> 'unassigned' AND vector_status <> 'pending'") != 0 {
		t.Fatal("迁移后非隔离文档向量状态必须打回 pending，等待按作用域重建")
	}
	if countRows(t, store, "quarantine_items", "kind='vector_collection' AND legacy_id='kb_chunks' AND status='quarantined'") != 1 {
		t.Fatal("旧全局向量集合应留待归类处置事实")
	}
	state, serr2 := store.GetIsolationState(ctx)
	if serr2 != nil || state.State != "pending" {
		t.Fatalf("仍存在待归类项时闸门必须 pending: %+v", state)
	}
	// 重复执行迁移幂等。
	done, err := Migrate(ctx, store, testMigrationsDir)
	if err != nil || len(done) != 0 {
		t.Fatalf("P4 迁移重复执行必须幂等: done=%v err=%v", done, err)
	}
}
