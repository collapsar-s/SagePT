package audit

import "context"

// BackupInto 用 SQLite 的在线备份把审计库快照到 dest（VACUUM INTO）。
//
// ★ 2026-10-25「备份与恢复」：审计库文件的打开方式（DSN / 驱动）只归本包管，
// server 层要备份必须走这里，不许拿 DB() 自己另开连接 —— DB() 的检验用途
// 注释写得明白，备份不是检验。
// VACUUM INTO 拿到的是执行那一刻的**一致性快照**（WAL 下照常在线读）；
// dest 必须不存在（SQLite 拒绝覆盖），调用方用临时目录隔离重名。
func (l *Log) BackupInto(ctx context.Context, dest string) error {
	_, err := l.db.ExecContext(ctx, `VACUUM INTO ?`, dest)
	return err
}
