// Package storage 实现设计方案 V6.2 §7.1「三库一目录」的两条硬规则：
//
//  1. 单写者 —— 每个库只有一个进程写。跨端读数据一律走接口。
//  2. logs/ 分端隔离 —— 不在本包职责内，见 internal/process。
//
// 本包是**业务库（sagept.db）的唯一出入口**。界面层（app/）与智能层（ai/）
// 不得直连数据库 —— 这是 §8.2 三条铁律的第 1 条：「Python 层不得直接访问 SQLite，
// 否则审计链会出现未记录的操作」。
//
// 单写者的落地方式：写连接池固定为 1 条连接（SetMaxOpenConns(1)），
// 所有写操作在 Go 侧天然串行；读走另一个只读连接池，所以
// 「审计队列满时已运行任务与只读查询保持可用」（§5.4.6）能成立。
package storage

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	_ "modernc.org/sqlite" // 纯 Go 驱动，不需要 C 编译器
)

const driverName = "sqlite"

// Options 打开一个库时的可调项。
type Options struct {
	// Readers 只读连接池大小。写池恒为 1，不开放调整 —— 那是单写者的定义。
	Readers int
	// BusyTimeoutMs 遇到写锁时的等待上限。SQLite 是文件锁，
	// 等待过短会误报 SQLITE_BUSY，过长会把 gRPC 线程拖住。
	BusyTimeoutMs int
}

func (o Options) withDefaults() Options {
	if o.Readers <= 0 {
		o.Readers = 4
	}
	if o.BusyTimeoutMs <= 0 {
		o.BusyTimeoutMs = 5000
	}
	return o
}

// Store 是一个库的句柄。读走 reader，写走 writer，两者不共用连接。
type Store struct {
	path   string
	writer *sql.DB
	reader *sql.DB
	opts   Options
}

// Open 打开（必要时创建）一个 SQLite 库。
func Open(path string, opts Options) (*Store, error) {
	opts = opts.withDefaults()
	if err := ensureDir(path); err != nil {
		return nil, err
	}

	writer, err := sql.Open(driverName, dsn(path, opts, false))
	if err != nil {
		return nil, fmt.Errorf("打开写连接失败: %w", err)
	}
	// 单写者：写池只要 1 条连接。
	// 不这么做的话，并发写会撞 SQLITE_BUSY，而重试逻辑会掩盖真正的串行需求。
	writer.SetMaxOpenConns(1)
	writer.SetMaxIdleConns(1)
	writer.SetConnMaxLifetime(0)

	reader, err := sql.Open(driverName, dsn(path, opts, true))
	if err != nil {
		writer.Close()
		return nil, fmt.Errorf("打开读连接失败: %w", err)
	}
	reader.SetMaxOpenConns(opts.Readers)
	reader.SetMaxIdleConns(opts.Readers)

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := writer.PingContext(ctx); err != nil {
		writer.Close()
		reader.Close()
		return nil, fmt.Errorf("写连接不可用: %w", err)
	}
	if err := reader.PingContext(ctx); err != nil {
		writer.Close()
		reader.Close()
		return nil, fmt.Errorf("读连接不可用: %w", err)
	}

	return &Store{path: path, writer: writer, reader: reader, opts: opts}, nil
}

// Path 返回库文件路径。
func (s *Store) Path() string { return s.path }

// Close 关闭两个连接池。
func (s *Store) Close() error {
	var firstErr error
	for _, db := range []*sql.DB{s.writer, s.reader} {
		if db == nil {
			continue
		}
		if err := db.Close(); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	return firstErr
}

// Writer 暴露写连接池。**调用方必须清楚自己在写，且写入必须可被审计覆盖。**
func (s *Store) Writer() *sql.DB { return s.writer }

// Reader 暴露只读连接池。
func (s *Store) Reader() *sql.DB { return s.reader }

// Query 走只读连接执行查询。
func (s *Store) Query(ctx context.Context, q string, args ...any) (*sql.Rows, error) {
	return s.reader.QueryContext(ctx, q, args...)
}

// QueryRow 走只读连接执行单行查询。
func (s *Store) QueryRow(ctx context.Context, q string, args ...any) *sql.Row {
	return s.reader.QueryRowContext(ctx, q, args...)
}

// WithWriteTx 在一个写事务里执行 fn。
//
// 分批提交（§15.1 第 4 条）：写事务必须分片（默认 1000 行/事务），批间释放写锁；
// 禁止「一次扫描结果 = 一个长事务」。BatchSize 常量就是那个默认分片大小，
// 需要大批量写入时按它循环调用本函数，而不要把所有行塞进一个事务。
func (s *Store) WithWriteTx(ctx context.Context, fn func(tx *sql.Tx) error) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("开启写事务失败: %w", err)
	}
	if err := fn(tx); err != nil {
		_ = tx.Rollback()
		return err
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("提交写事务失败: %w", err)
	}
	return nil
}

// BatchSize 是写事务的默认分片大小（§15.1 第 4 条：默认 1000 行/事务）。
const BatchSize = 1000

// WriteBatchInChunks 把 n 行按 BatchSize 分片，逐片提交，批间释放写锁。
//
// fn 收到「本片起始行号 + 本片行数」，在自己的事务里写这一片。
// 返回值是成功提交的片数 —— 这个数字要落进 tasks.committed_batches，
// 让界面能如实显示「部分结果（X/Y 批）」（风险 R18）。
func (s *Store) WriteBatchInChunks(ctx context.Context, total int, fn func(tx *sql.Tx, offset, count int) error) (int, error) {
	if total <= 0 {
		return 0, nil
	}
	committed := 0
	for offset := 0; offset < total; offset += BatchSize {
		count := BatchSize
		if offset+count > total {
			count = total - offset
		}
		err := s.WithWriteTx(ctx, func(tx *sql.Tx) error { return fn(tx, offset, count) })
		if err != nil {
			return committed, err
		}
		committed++
	}
	return committed, nil
}

// ------------------------------------------------------------------ 内部

func dsn(path string, opts Options, readOnly bool) string {
	params := []string{
		"_pragma=busy_timeout(" + fmt.Sprint(opts.BusyTimeoutMs) + ")",
		// WAL 让读不阻塞写（反之亦然），是"审计队列满时只读仍可用"的前提之一。
		"_pragma=journal_mode(WAL)",
		"_pragma=foreign_keys(1)",
		// NORMAL 在 WAL 下足够安全（掉电最多丢最后一个事务），换掉逐事务 fsync 的巨大开销。
		"_pragma=synchronous(NORMAL)",
		// 先不自动回收，减少 WAL 反复增长；由上层在合适时机 wal_checkpoint。
		"_pragma=wal_autocheckpoint(1000)",
	}
	if readOnly {
		params = append(params, "_pragma=query_only(true)")
	}
	return "file:" + filepath.ToSlash(path) + "?" + strings.Join(params, "&")
}

func ensureDir(path string) error {
	dir := filepath.Dir(path)
	if dir == "" || dir == "." {
		return nil
	}
	return os.MkdirAll(dir, 0o750)
}
