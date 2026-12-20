package storage

import "context"

// BackupInto 用 SQLite 的在线备份把当前库快照到 dest（VACUUM INTO）。
//
// ★ 2026-10-25「备份与恢复」：备份是系统设置·数据管理页的取数来源之一，
// 必须经由本包（驱动与 DSN 的唯一出处），不许在 server 层另开连接绕过
// 单写者纪律。VACUUM INTO 拿到的是执行那一刻的**一致性快照**，不需要停写；
// dest 必须不存在 —— SQLite 拒绝覆盖已存在的目标文件，正好当一道防呆
// （重名由调用方先用临时目录隔离）。
func (s *Store) BackupInto(ctx context.Context, dest string) error {
	_, err := s.writer.ExecContext(ctx, `VACUUM INTO ?`, dest)
	return err
}
