package server

// 定时维护的单元测试（★ 2026-10-25「定时维护」批）。
//
// 钉四件事：①自动备份**跑一次落一次账**（zip 真产出、last_run 真落库、
// 审计真记 backup_auto）；②**节流**（24h 内第二轮不跑）与**开关**（关了不跑）；
// ③runtime 临时目录清理的**对象与界限**（只删超龄的前缀目录，新目录与
// endpoint.json 等文件绝不碰）；④两个开关键在恢复默认白名单里、
// last_run 运行账目**不在**（不许被恢复默认删）。

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
)

func countAudit(t *testing.T, h *harness, event string) int {
	t.Helper()
	recs, _, err := h.deps.Audit.QueryRecords(context.Background(),
		audit.QueryFilter{EventType: event, Limit: 100})
	if err != nil {
		t.Fatalf("查审计失败: %v", err)
	}
	return len(recs)
}

func TestMaintenanceAutoBackupRunsOnceThenThrottles(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	maintenanceAutoBackup(ctx, s, "测试首轮")
	maintenanceAutoBackup(ctx, s, "测试第二轮") // last_run 刚落 → 必须节流

	if n := countAudit(t, h, "backup_auto"); n != 1 {
		t.Fatalf("首轮跑一次、第二轮被节流：backup_auto 应恰好 1 条，得到 %d", n)
	}
	if last := h.deps.Store.GetSettingWithDefault(ctx, SettingKeyBackupAutoLastRun, ""); last == "" {
		t.Fatal("backup.auto.last_run 应已落库（GetConfig 可读 —— e2e 据此断言）")
	}
	entries, _ := os.ReadDir(filepath.Join(h.deps.Cfg.DataRoot, "backups"))
	if len(entries) == 0 {
		t.Fatal("自动备份应产出 zip")
	}
}

func TestMaintenanceAutoBackupHonorsSwitch(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.SetSettingTx(ctx, tx, SettingKeyBackupAutoEnabled, "0", 0)
	})
	if werr != nil {
		t.Fatalf("写开关失败: %v", werr)
	}

	maintenanceAutoBackup(ctx, s, "测试")

	if n := countAudit(t, h, "backup_auto"); n != 0 {
		t.Fatalf("开关关闭时不应备份，得到 %d 条", n)
	}
	if last := h.deps.Store.GetSettingWithDefault(ctx, SettingKeyBackupAutoLastRun, ""); last != "" {
		t.Fatal("关闭时不应落 last_run")
	}
}

func TestMaintenanceCleanupRuntime(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	runtimeDir := filepath.Join(h.deps.Cfg.DataRoot, "runtime")
	if err := os.MkdirAll(runtimeDir, 0o700); err != nil {
		t.Fatal(err)
	}

	// 超龄残留目录（备份 / 恢复校验各一）+ 新鲜目录 + 不相干的文件
	stale := filepath.Join(runtimeDir, "backup-20200101T000000Z")
	fresh := filepath.Join(runtimeDir, "restore-verify-fresh")
	for _, d := range []string{stale, fresh} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	old := time.Now().Add(-48 * time.Hour)
	if err := os.Chtimes(stale, old, old); err != nil {
		t.Fatal(err)
	}
	keepFile := filepath.Join(runtimeDir, "endpoint.json")
	if err := os.WriteFile(keepFile, []byte("{}"), 0o600); err != nil {
		t.Fatal(err)
	}

	maintenanceCleanupRuntime(ctx, h.deps, "测试")

	if _, err := os.Stat(stale); !os.IsNotExist(err) {
		t.Fatalf("超龄 backup-* 目录应被清掉，err=%v", err)
	}
	if _, err := os.Stat(fresh); err != nil {
		t.Fatalf("新鲜目录（可能是在跑的恢复）不许动：%v", err)
	}
	if _, err := os.Stat(keepFile); err != nil {
		t.Fatalf("runtime 下的文件不许碰：%v", err)
	}
}

func TestMaintenanceKeysInDeleteAllowlist(t *testing.T) {
	for _, key := range []string{SettingKeyBackupAutoEnabled, SettingKeyCleanupRuntimeEnabled} {
		if _, ok := deletableConfigKeys[key]; !ok {
			t.Fatalf("开关键 %s 应在恢复默认白名单里", key)
		}
	}
	if _, ok := deletableConfigKeys[SettingKeyBackupAutoLastRun]; ok {
		t.Fatal("backup.auto.last_run 是运行账目，不许进恢复默认白名单")
	}
}
