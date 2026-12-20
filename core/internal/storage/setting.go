package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// Setting 对应 settings 表（设计方案 §7.3 的 settings 表）。
type Setting struct {
	Key       string
	Value     string
	Encrypted bool // true = Value 是钥匙串引用 keyring://...
	Version   int64
	UpdatedAt string
}

// GetSetting 读取一个配置项。
func (s *Store) GetSetting(ctx context.Context, key string) (Setting, *status.Error) {
	var (
		out       Setting
		encrypted int
	)
	err := s.reader.QueryRowContext(ctx,
		`SELECT key, value, encrypted, version, updated_at FROM settings WHERE key = ?`, key).
		Scan(&out.Key, &out.Value, &encrypted, &out.Version, &out.UpdatedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return Setting{}, status.NotFound("配置项不存在：%s", key)
	}
	if err != nil {
		return Setting{}, status.Internal("读取配置失败: %v", err)
	}
	out.Encrypted = encrypted == 1
	return out, nil
}

// GetSettingWithDefault 读不到就返回默认值（不报错）。
// 配置读取大量使用这个形态：缺省不等于错误。
func (s *Store) GetSettingWithDefault(ctx context.Context, key, def string) string {
	v, err := s.GetSetting(ctx, key)
	if err != nil {
		return def
	}
	return v.Value
}

// SetSettingTx 在事务里写入配置项，带乐观锁。
//
// 乐观锁的用途（§12.6 的 Phase 1 前置门禁之一「配置乐观锁」）：
// 两个入口同时改同一个配置时，后写的必须发现自己基于旧版本，从而报冲突而不是静默覆盖。
// expectedVersion = 0 表示不校验（新增场景）。
func (s *Store) SetSettingTx(ctx context.Context, tx *sql.Tx, key, value string, expectedVersion int64) error {
	now := time.Now().UTC().Format(time.RFC3339)

	var curVersion int64
	err := tx.QueryRowContext(ctx, `SELECT version FROM settings WHERE key = ?`, key).Scan(&curVersion)
	switch {
	case errors.Is(err, sql.ErrNoRows):
		if expectedVersion > 0 {
			return status.Conflict("配置项 %s 不存在，无法按版本 %d 更新", key, expectedVersion)
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO settings (key, value, encrypted, version, updated_at)
			VALUES (?, ?, 0, 1, ?)`, key, value, now); err != nil {
			return fmt.Errorf("写入配置失败: %w", err)
		}
		return nil
	case err != nil:
		return fmt.Errorf("读取配置版本失败: %w", err)
	}

	if expectedVersion > 0 && expectedVersion != curVersion {
		return status.Conflict("配置项 %s 已被其它入口修改（期望版本 %d，实际 %d），请刷新后重试",
			key, expectedVersion, curVersion)
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE settings SET value = ?, version = version + 1, updated_at = ?
		WHERE key = ?`, value, now, key); err != nil {
		return fmt.Errorf("更新配置失败: %w", err)
	}
	return nil
}

// SettingVersion 读取配置项的当前版本号（0 = 不存在）。
func (s *Store) SettingVersion(ctx context.Context, key string) (int64, *status.Error) {
	var v int64
	err := s.reader.QueryRowContext(ctx, `SELECT version FROM settings WHERE key = ?`, key).Scan(&v)
	if errors.Is(err, sql.ErrNoRows) {
		return 0, nil
	}
	if err != nil {
		return 0, status.Internal("读取配置版本失败: %v", err)
	}
	return v, nil
}

// DeleteSettingsTx 在事务里删除配置项，返回**实际删掉**的键。
//
// 用途：「恢复出厂默认」= 把键从 settings 表里删掉、回到「没设过 → 跟随出厂默认」。
// 不做"写回默认值"——那会留下一行值恰好等于默认值的记录，界面从此把它显示成
// 「已自定义」，而且将来默认值变了这行会把旧值钉死。
//
// 键不存在不算错（删除是幂等的），只是不进返回列表 —— 调用方据此如实告知
// "哪些键真的动了"。
func (s *Store) DeleteSettingsTx(ctx context.Context, tx *sql.Tx, keys []string) ([]string, error) {
	deleted := make([]string, 0, len(keys))
	for _, k := range keys {
		res, err := tx.ExecContext(ctx, `DELETE FROM settings WHERE key = ?`, k)
		if err != nil {
			return nil, fmt.Errorf("删除配置失败: %w", err)
		}
		if n, err := res.RowsAffected(); err == nil && n > 0 {
			deleted = append(deleted, k)
		}
	}
	return deleted, nil
}
