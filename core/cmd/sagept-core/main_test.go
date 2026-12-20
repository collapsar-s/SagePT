package main

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/sagept/sagept/core/internal/storage"
)

func copyBusinessMigrationsThrough(t *testing.T, cutoff string) string {
	t.Helper()
	source := filepath.Join("..", "..", "..", "migrations", "sqlite")
	dir := t.TempDir()
	entries, err := os.ReadDir(source)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		name := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(name, "_business.sql") || name > cutoff {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(source, name))
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, name), raw, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

func TestBackupBeforeProjectIsolation(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	store, err := storage.Open(
		filepath.Join(root, "database", "sagept.db"), storage.Options{},
	)
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()

	// 空库不需要备份。
	if path, err := backupBeforeProjectIsolation(ctx, store, root); err != nil || path != "" {
		t.Fatalf("新库不应生成隔离迁移备份: path=%q err=%v", path, err)
	}

	if _, err := storage.Migrate(ctx, store, copyBusinessMigrationsThrough(t, "0041")); err != nil {
		t.Fatal(err)
	}
	project, serr := storage.NewProject("升级前项目", "", "standard")
	if serr != nil {
		t.Fatal(serr)
	}
	if err := store.CreateProject(ctx, project); err != nil {
		t.Fatal(err)
	}

	path, err := backupBeforeProjectIsolation(ctx, store, root)
	if err != nil || path == "" {
		t.Fatalf("旧库升级前应生成备份: path=%q err=%v", path, err)
	}
	info, err := os.Stat(path)
	if err != nil || info.Size() == 0 {
		t.Fatalf("迁移前备份文件不可用: %v %+v", err, info)
	}

	fullMigrations := filepath.Join("..", "..", "..", "migrations", "sqlite")
	if _, err := storage.Migrate(ctx, store, fullMigrations); err != nil {
		t.Fatal(err)
	}
	if again, err := backupBeforeProjectIsolation(ctx, store, root); err != nil || again != "" {
		t.Fatalf("隔离迁移已执行后不应重复备份: path=%q err=%v", again, err)
	}
}

func TestProjectIsolationMigrationReconfirmsAfterRestore(t *testing.T) {
	ctx := context.Background()
	root := t.TempDir()
	dbPath := filepath.Join(root, "database", "sagept.db")
	store, err := storage.Open(dbPath, storage.Options{})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := storage.Migrate(ctx, store, copyBusinessMigrationsThrough(t, "0041")); err != nil {
		t.Fatalf("迁移到旧基线失败: %v", err)
	}
	project, serr := storage.NewProject("恢复前项目", "", "standard")
	if serr != nil {
		t.Fatal(serr)
	}
	if err := store.CreateProject(ctx, project); err != nil {
		t.Fatal(err)
	}
	now := "2026-12-18T00:00:00Z"
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO skills
		  (id, name, category, version, status, tool, input_schema,
		   max_concurrency, created_at, updated_at)
		VALUES ('legacy-skill', '旧全局技能', 'recon', '1.0.0', 'enabled',
		        'portscan', '{"type":"object"}', 1, ?, ?)`, now, now); err != nil {
		t.Fatal(err)
	}
	snapshot, err := backupBeforeProjectIsolation(ctx, store, root)
	if err != nil || snapshot == "" {
		t.Fatalf("恢复前备份失败: %q %v", snapshot, err)
	}
	if err := store.Close(); err != nil {
		t.Fatal(err)
	}
	// 模拟备份恢复：用隔离前快照整体替换数据库文件（含清理旁路 WAL/SHM）。
	raw, err := os.ReadFile(snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(dbPath, raw, 0o600); err != nil {
		t.Fatal(err)
	}
	for _, suffix := range []string{"-wal", "-shm"} {
		_ = os.Remove(dbPath + suffix)
	}
	restored, err := storage.Open(dbPath, storage.Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer restored.Close()
	fullMigrations := filepath.Join("..", "..", "..", "migrations", "sqlite")
	if _, err := storage.Migrate(ctx, restored, fullMigrations); err != nil {
		t.Fatalf("恢复后重新执行隔离迁移失败: %v", err)
	}
	state, serr := restored.GetIsolationState(ctx)
	if serr != nil || state.State != "pending" || state.LegacyItems == 0 {
		t.Fatalf("恢复旧备份后必须重新进入隔离待归类维护态: %+v %v", state, serr)
	}
	required, serr := restored.IsolationRequired(ctx)
	if serr != nil || !required {
		t.Fatalf("恢复旧备份后项目业务接口必须保持关闭: required=%t err=%v", required, serr)
	}
	// 即使备份里的状态行被写成 complete，只要待归类台账仍有隔离项，重新确认
	// 也必须把它压回 pending。
	if _, err := restored.Writer().ExecContext(ctx,
		`UPDATE isolation_migration SET state = 'complete' WHERE id = 1`); err != nil {
		t.Fatal(err)
	}
	rechecked, serr := restored.ReconcileIsolationState(ctx)
	if serr != nil || rechecked.State != "pending" || rechecked.LegacyItems == 0 {
		t.Fatalf("备份恢复后必须依据待归类台账重新确认维护态: %+v %v", rechecked, serr)
	}
}
