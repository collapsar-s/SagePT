package server

// 定时维护（★ 2026-10-25「定时维护」批）。
//
// 核心侧的定时任务骨架：启动首轮 + 每 24 小时一轮（与速查台投影对账
// StartPayloadProjectionReconcile 同一形态）。当前两件活：
//
//  1. **自动定时备份** —— 开关 `backup.auto.enabled`（默认开）。
//     与「立即备份」同一 createBackup 路径（同产物、同保留 10 份策略）；
//     `backup.auto.last_run` 记上次运行时间，24 小时内不重复 ——
//     所以"每天最多一次"，频繁重启应用也不会连环备份。
//     审计记 `backup_auto`（Actor=system；与手动「立即备份」的
//     backup_created 区分：谁干的活记谁名下）。
//
//  2. **运行时临时产物清理** —— 开关 `cleanup.runtime.enabled`（默认开）。
//     备份与恢复校验的临时目录（runtime/backup-*、runtime/restore-verify-*）
//     在崩溃 / 断电时会残留，超过 24 小时的清掉。runtime/ 下的**文件**
//     （endpoint.json / 审计密钥等）一律不碰，只删符合名字前缀的**目录**。
//
// ⚠️ 生效时机：开关在**每轮运行时现读**设置表 —— 改完**下一轮生效**，
// 不需要重启核心（与扫描参数"启动装配时读一次"是两种契约，界面文案已分别写明）。
// ⚠️ 数据保留（任务历史 / 证据 / 报告的清理）**刻意不在其中**：删它们牵涉
// 关联数据与合规边界，单独立项（见 specs RETENTION_GROUPS 的说明）。

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/logging"
)

// 定时维护的设置键。⚠️ 与 Python `app/core/core_settings.py` 的同名常量
// 逐字一致（test_core_settings_contract.py 交叉核对）。
const (
	// SettingKeyBackupAutoEnabled 自动定时备份开关（"1" 开 / "0" 关，默认开）。
	SettingKeyBackupAutoEnabled = "backup.auto.enabled"
	// SettingKeyBackupAutoLastRun 上次自动备份时间（RFC 3339 UTC；运行账目，
	// **不是**界面可配置项 —— 不进恢复默认的白名单）。
	SettingKeyBackupAutoLastRun = "backup.auto.last_run"
	// SettingKeyCleanupRuntimeEnabled 运行时临时产物清理开关（默认开）。
	SettingKeyCleanupRuntimeEnabled = "cleanup.runtime.enabled"
)

const (
	maintenanceInterval  = 24 * time.Hour
	backupAutoMinGap     = 24 * time.Hour
	runtimeTempMaxAge    = 24 * time.Hour
	maintenanceFirstWait = 30 * time.Second // 启动首轮稍等：让端口监听与健康检查先就位
)

// StartMaintenance 启动定时维护：启动首轮（延迟 30s，goroutine，不拦监听）
// + 每 24 小时一轮。返回停止函数（main 优雅退出时调）。
func StartMaintenance(ctx context.Context, deps Deps) func() {
	done := make(chan struct{})
	run := func(reason string) {
		runMaintenanceOnce(ctx, deps, reason)
	}
	go func() {
		select {
		case <-time.After(maintenanceFirstWait):
			run("启动首轮")
		case <-done:
			return
		}
	}()
	go func() {
		ticker := time.NewTicker(maintenanceInterval)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				run("每日")
			case <-done:
				return
			}
		}
	}()
	return func() { close(done) }
}

// runMaintenanceOnce 跑一轮全部维护活。单项失败各自记日志，**不互相牵连**
// （备份失败不耽误清临时目录，反之亦然）。
func runMaintenanceOnce(ctx context.Context, deps Deps, reason string) {
	if deps.Store == nil || deps.Audit == nil {
		return
	}
	srv := &systemServer{deps: deps}
	maintenanceAutoBackup(ctx, srv, reason)
	maintenanceCleanupRuntime(ctx, deps, reason)
	// 态势快照（★ 2026-10-26，0033）：每天一行、当天覆盖 —— 没有开关：
	// 它不是出网/破坏性动作，是一行统计记账（与备份/清理的"可关"不同性质）。
	// 失败只记日志：缺一天会在下次 GetDashboardTrend 的自愈里补上。
	if err := deps.Store.RecordDashboardTrend(ctx); err != nil {
		logging.Warn("[maintenance] ⚠️ 态势快照没记上：%v\n", err)
	}
}

// maintenanceAutoBackup 自动定时备份：开关开 + 距上次 ≥24h 才跑。
func maintenanceAutoBackup(ctx context.Context, s *systemServer, reason string) {
	if s.deps.Store.GetSettingWithDefault(ctx, SettingKeyBackupAutoEnabled, "1") != "1" {
		return
	}
	if last := s.deps.Store.GetSettingWithDefault(ctx, SettingKeyBackupAutoLastRun, ""); last != "" {
		if t, err := time.Parse(time.RFC3339, last); err == nil && time.Since(t) < backupAutoMinGap {
			return // 24 小时内备过 —— 频繁重启不连环备份
		}
	}
	name, size, err := s.createBackup(ctx, nil)
	if err != nil {
		logging.Warn("[core] ⚠️ 自动备份（%s）失败：%v\n", reason, err)
		_, _ = s.deps.Audit.Append(ctx, audit.Record{
			EventType: "backup_failed", Actor: "system", Source: "core",
			Detail: fmt.Sprintf("自动定时备份（%s）失败：%v", reason, err),
		})
		return
	}
	setBackupAutoLastRun(ctx, s.deps, time.Now().UTC())
	_, _ = s.deps.Audit.Append(ctx, audit.Record{
		EventType: "backup_auto", Actor: "system", Source: "core",
		Detail: fmt.Sprintf("自动定时备份（%s）：%s（%d 字节）", reason, name, size),
	})
	logging.Info("[core] 自动备份（%s）：%s\n", reason, name)
}

// setBackupAutoLastRun 落上次自动备份时间（运行账目；写失败只记日志 ——
// 账目丢了最多多备一次，不该让备份本身算失败）。
func setBackupAutoLastRun(ctx context.Context, deps Deps, t time.Time) {
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return deps.Store.SetSettingTx(ctx, tx, SettingKeyBackupAutoLastRun,
			t.Format(time.RFC3339), 0)
	})
	if werr != nil {
		logging.Warn("[core] ⚠️ 记录自动备份时间失败：%v\n", werr)
	}
}

// maintenanceCleanupRuntime 清理 runtime/ 下残留的临时目录（MkdirTemp 的
// backup-* / restore-verify-*：崩溃时来不及清的那批）。超过 24 小时才删 ——
// 正在跑的备份 / 恢复（目录是新的）绝不动。
func maintenanceCleanupRuntime(ctx context.Context, deps Deps, reason string) {
	if deps.Store.GetSettingWithDefault(ctx, SettingKeyCleanupRuntimeEnabled, "1") != "1" {
		return
	}
	entries, err := os.ReadDir(filepath.Join(deps.Cfg.DataRoot, "runtime"))
	if err != nil {
		return // runtime/ 还没建（首次启动）—— 没有可清的，不算错
	}
	removed := 0
	for _, entry := range entries {
		if !entry.IsDir() {
			continue // 文件（endpoint.json / audit.key…）一律不碰
		}
		name := entry.Name()
		if !strings.HasPrefix(name, "backup-") && !strings.HasPrefix(name, "restore-verify-") {
			continue
		}
		info, err := entry.Info()
		if err != nil || time.Since(info.ModTime()) < runtimeTempMaxAge {
			continue
		}
		if err := os.RemoveAll(filepath.Join(deps.Cfg.DataRoot, "runtime", name)); err != nil {
			logging.Warn("[core] ⚠️ 清理临时目录 %s 失败：%v\n", name, err)
			continue
		}
		removed++
	}
	if removed > 0 {
		logging.Info("[core] 临时产物清理（%s）：清掉 %d 个残留目录\n", reason, removed)
	}
}
