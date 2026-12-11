package audit

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"time"

	_ "modernc.org/sqlite"

	"github.com/sagept/sagept/core/internal/migrate"
	"github.com/sagept/sagept/core/internal/status"
)

// 记录状态（§5.4.3）。intent / committed / aborted 三态。
const (
	StatusIntent    = "intent"
	StatusCommitted = "committed"
	StatusAborted   = "aborted"
)

// 二级链事件类型：status 的变化本身另记一条新审计记录（§5.4.3）。
const (
	EventCommitted = "audit_committed"
	EventAborted   = "audit_aborted"
	EventClockSkew = "clock_skew_detected"
)

// Options 打开审计链的可调项。
type Options struct {
	Path               string        // audit.db 路径
	Key                []byte        // 32 字节 HMAC 密钥
	MigrationsDir      string        // 审计库的迁移目录；非空则在读链头之前先迁移
	CheckpointPath     string        // 链头检查点文件；空 = 不写检查点
	QueueSize          int           // 无缓冲或过小会让"阻塞业务"变成常态
	CheckpointEvery    int           // 默认 1000 条
	CheckpointInterval time.Duration // 默认 5 分钟
}

func (o Options) withDefaults() Options {
	if o.QueueSize <= 0 {
		o.QueueSize = 1024
	}
	if o.CheckpointEvery <= 0 {
		o.CheckpointEvery = 1000
	}
	if o.CheckpointInterval <= 0 {
		o.CheckpointInterval = 5 * time.Minute
	}
	return o
}

// Log 是审计链的唯一写入者。
type Log struct {
	opt   Options
	db    *sql.DB
	keyFP string

	reqs chan request
	wg   sync.WaitGroup

	// 以下三个字段只允许写入协程访问，读用 headMu。
	lastSeq  int64
	lastHash string
	lastTS   time.Time
	sinceCP  int

	headMu sync.RWMutex

	degraded   atomic.Bool
	degradeWhy atomic.Value // string

	skewNotified bool // 只允许写入协程访问

	closeOnce sync.Once
}

type request struct {
	name string
	fn   func(ctx context.Context, tx *sql.Tx) error
	done chan error
}

// Open 打开（必要时创建）审计库，并把链头从库里恢复出来。
func Open(ctx context.Context, opt Options) (*Log, error) {
	opt = opt.withDefaults()
	if len(opt.Key) != keySize {
		return nil, fmt.Errorf("审计密钥长度必须是 %d 字节", keySize)
	}
	// 首次启动时 data/audit/ 还不存在。这一步不能省 ——
	// 否则 SQLite 会报 "unable to open database file"，而报错信息完全指不到"目录没建"。
	if dir := filepath.Dir(opt.Path); dir != "" && dir != "." {
		if err := os.MkdirAll(dir, 0o750); err != nil {
			return nil, fmt.Errorf("创建审计库目录失败: %w", err)
		}
	}
	db, err := sql.Open("sqlite", dsn(opt.Path))
	if err != nil {
		return nil, fmt.Errorf("打开审计库失败: %w", err)
	}
	// 审计写入必须严格串行（§5.4.6）：单连接是这条要求最直接的实现方式。
	db.SetMaxOpenConns(1)
	db.SetMaxIdleConns(1)

	if err := db.PingContext(ctx); err != nil {
		db.Close()
		return nil, fmt.Errorf("审计库不可用: %w", err)
	}

	// 迁移必须在读链头**之前**跑 —— 否则首次启动会因为读不到 audit_log 表直接失败。
	// 只取 `*_audit.sql`：审计库不该出现 projects 这类业务表。
	// 迁移源在 migrations/sqlite/0002_audit.sql。
	if opt.MigrationsDir != "" {
		if _, err := migrate.Run(ctx, db, opt.MigrationsDir, migrate.ForSuffix("_audit.sql")); err != nil {
			db.Close()
			return nil, fmt.Errorf("执行审计库迁移失败: %w", err)
		}
	}

	l := &Log{opt: opt, db: db, keyFP: Fingerprint(opt.Key), reqs: make(chan request, opt.QueueSize)}
	l.lastHash = GenesisHash

	row := db.QueryRowContext(ctx,
		`SELECT seq, record_hash, ts_utc FROM audit_log ORDER BY seq DESC LIMIT 1`)
	var (
		seq  int64
		hash string
		ts   string
	)
	switch err := row.Scan(&seq, &hash, &ts); {
	case errors.Is(err, sql.ErrNoRows):
		l.lastSeq, l.lastHash = 0, GenesisHash
	case err != nil:
		db.Close()
		return nil, fmt.Errorf("读取审计链头失败: %w", err)
	default:
		l.lastSeq, l.lastHash = seq, hash
		if t, perr := time.Parse(time.RFC3339, ts); perr == nil {
			l.lastTS = t
		}
	}

	l.wg.Add(1)
	go l.loop()
	return l, nil
}

// loop 是唯一写入协程。所有 Append / Begin / Commit / Abort 都在这里串行执行，
// 因此 seq 与 prev_hash 必然严格有序（§5.4.6）。
func (l *Log) loop() {
	defer l.wg.Done()
	for req := range l.reqs {
		ctx := context.Background()
		err := l.runInTx(ctx, req.fn)
		if err != nil && req.name != "append" {
			// 业务写入失败不等于审计链损坏；只有审计自身写失败才算降级。
			l.markDegraded(err)
		}
		// done 带 1 格缓冲：本协程发完就继续取下一条，不会被调用方的调度拖住。
		req.done <- err
	}
}

func (l *Log) runInTx(ctx context.Context, fn func(context.Context, *sql.Tx) error) error {
	tx, err := l.db.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("开启审计事务失败: %w", err)
	}
	if err := fn(ctx, tx); err != nil {
		_ = tx.Rollback()
		return err
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("提交审计事务失败: %w", err)
	}
	return nil
}

func (l *Log) markDegraded(err error) {
	l.degraded.Store(true)
	l.degradeWhy.Store(err.Error())
}

// Degraded 返回是否已进入降级态，以及原因。
func (l *Log) Degraded() (bool, string) {
	if !l.degraded.Load() {
		return false, ""
	}
	why, _ := l.degradeWhy.Load().(string)
	return true, why
}

// AdmissionLevel 是 §5.4.6 的队列水位三档。
type AdmissionLevel int

const (
	AdmissionNormal    AdmissionLevel = iota // < 80%：正常
	AdmissionSlowDown                        // ≥ 80%：暂停接收新任务，提示"系统繁忙"
	AdmissionRejectNew                       // = 100%：拒绝新任务，但已运行任务与只读查询保持可用
)

func (a AdmissionLevel) String() string {
	switch a {
	case AdmissionSlowDown:
		return "slow_down"
	case AdmissionRejectNew:
		return "reject_new"
	default:
		return "normal"
	}
}

// QueueUsage 返回审计队列水位（0.0 ~ 1.0）。
func (l *Log) QueueUsage() float64 {
	capN := cap(l.reqs)
	if capN == 0 {
		return 0
	}
	return float64(len(l.reqs)) / float64(capN)
}

// Admission 按水位给出准入档位。
//
// 为什么"队满"不等于"整个平台挂掉"：审计一出问题不能让平台报废。
// 满水位下只拒绝**新**任务，已运行任务与只读查询照常 —— 它们的审计记录早已预写。
func (l *Log) Admission() AdmissionLevel {
	u := l.QueueUsage()
	switch {
	case u >= 1.0:
		return AdmissionRejectNew
	case u >= 0.80:
		return AdmissionSlowDown
	default:
		return AdmissionNormal
	}
}

// submit 把一个请求交给写入协程。**队列满时阻塞**，不丢弃（§5.4.6）。
func (l *Log) submit(ctx context.Context, name string, fn func(context.Context, *sql.Tx) error) error {
	req := request{name: name, fn: fn, done: make(chan error, 1)}
	select {
	case l.reqs <- req:
	case <-ctx.Done():
		return ctx.Err()
	}
	select {
	case err := <-req.done:
		return err
	case <-ctx.Done():
		return ctx.Err()
	}
}

// Append 直接追加一条已完成的记录（没有前置业务写入的事件，例如
// scope_check_failed / approval_requested）。返回分配的 seq。
func (l *Log) Append(ctx context.Context, rec Record) (int64, error) {
	var seq int64
	err := l.submit(ctx, "append", func(ctx context.Context, tx *sql.Tx) error {
		s, err := l.appendInTx(ctx, tx, rec, StatusCommitted, "")
		seq = s
		return err
	})
	return seq, err
}

// Begin 预写 intent（**必须发生在业务写入之前**，§5.4.4 第 ① 步）。
//
// 承诺的准确表述：**预写 intent 失败即拒绝业务**。
// 调用方拿到 error 时，绝不能继续执行业务写入。
func (l *Log) Begin(ctx context.Context, rec Record) (int64, *status.Error) {
	seq, err := l.appendLocked(ctx, rec, StatusIntent, "")
	if err != nil {
		return 0, status.AuditDegraded("预写审计 intent 失败: " + err.Error())
	}
	return seq, nil
}

// Commit 把 intent 标记为已提交，并追加一条 audit_committed 事件形成二级链。
func (l *Log) Commit(ctx context.Context, intentSeq int64, businessRef string) error {
	return l.transition(ctx, intentSeq, StatusCommitted, EventCommitted, businessRef, "")
}

// Abort 把 intent 标记为已中止（业务写入没有发生）。
func (l *Log) Abort(ctx context.Context, intentSeq int64, reason string) error {
	return l.transition(ctx, intentSeq, StatusAborted, EventAborted, "", reason)
}

func (l *Log) transition(ctx context.Context, intentSeq int64, newStatus, eventType, businessRef, reason string) error {
	return l.submit(ctx, "transition", func(ctx context.Context, tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx,
			`UPDATE audit_log SET status = ?, business_ref = ? WHERE seq = ? AND status = ?`,
			newStatus, nullable(businessRef), intentSeq, StatusIntent)
		if err != nil {
			return fmt.Errorf("更新审计状态失败: %w", err)
		}
		n, err := res.RowsAffected()
		if err != nil {
			return fmt.Errorf("确认审计状态更新失败: %w", err)
		}
		if n == 0 {
			// 记录不存在，或已经不是 intent（重复提交 / 已被自愈处理）。
			return fmt.Errorf("审计记录 %d 不在 intent 态，无法转为 %s", intentSeq, newStatus)
		}
		detail := fmt.Sprintf(`{"intent_seq":%d,"business_ref":%q,"reason":%q}`,
			intentSeq, businessRef, reason)
		_, err = l.appendInTx(ctx, tx, Record{
			EventType: eventType,
			Actor:     "system",
			Source:    "core",
			Detail:    detail,
		}, StatusCommitted, businessRef)
		return err
	})
}

func (l *Log) appendLocked(ctx context.Context, rec Record, st, businessRef string) (int64, error) {
	var seq int64
	err := l.submit(ctx, "append", func(ctx context.Context, tx *sql.Tx) error {
		s, err := l.appendInTx(ctx, tx, rec, st, businessRef)
		seq = s
		return err
	})
	return seq, err
}

// appendInTx 是唯一的落库点。必须在写入协程内调用。
func (l *Log) appendInTx(ctx context.Context, tx *sql.Tx, rec Record, st, businessRef string) (int64, error) {
	now := time.Now().UTC()

	// 时钟跳变检测（§5.4.5）：系统时钟被调过会让时间线无法解释。
	// 用单调 seq 定链序，时间戳只用于显示 —— 所以这里只"记一笔"，不阻断写入。
	if !l.skewNotified && !l.lastTS.IsZero() {
		if diff := now.Sub(l.lastTS); diff > 5*time.Minute || diff < -5*time.Minute {
			l.skewNotified = true
			detail := fmt.Sprintf(`{"last_ts":%q,"now_ts":%q,"delta_seconds":%d}`,
				l.lastTS.Format(time.RFC3339), now.Format(time.RFC3339), int64(diff.Seconds()))
			if _, err := l.appendInTx(ctx, tx, Record{
				EventType: EventClockSkew,
				Actor:     "system",
				Source:    "core",
				Detail:    detail,
			}, StatusCommitted, ""); err != nil {
				return 0, err
			}
		}
	}

	seq := l.lastSeq + 1
	prev := l.lastHash
	if l.lastSeq == 0 {
		prev = GenesisHash
	}

	ts := rec.TSUtc
	if ts == "" {
		ts = now.Format(time.RFC3339)
	}
	full := Record{
		Seq:       seq,
		PrevHash:  prev,
		EventType: rec.EventType,
		Actor:     rec.Actor,
		Source:    rec.Source,
		ProjectID: rec.ProjectID,
		Target:    rec.Target,
		Detail:    rec.Detail,
		TSUtc:     ts,
	}
	hash := ComputeHash(l.opt.Key, full)

	if _, err := tx.ExecContext(ctx, `
		INSERT INTO audit_log
		  (seq, prev_hash, event_type, actor, source, project_id, target, detail,
		   ts_utc, record_hash, status, business_ref)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		full.Seq, full.PrevHash, full.EventType, full.Actor, full.Source,
		nullable(full.ProjectID), nullable(full.Target), nullable(full.Detail),
		full.TSUtc, hash, st, nullable(businessRef)); err != nil {
		return 0, fmt.Errorf("写入审计记录失败: %w", err)
	}

	l.lastSeq, l.lastHash, l.lastTS = seq, hash, now

	l.headMu.Lock()
	l.sinceCP++
	needCP := l.sinceCP >= l.opt.CheckpointEvery
	if needCP {
		l.sinceCP = 0
	}
	l.headMu.Unlock()
	if needCP {
		if err := l.writeCheckpoint(); err != nil {
			// 检查点写失败不阻断审计写入 —— 它只是"链外的一份旁证"。
			l.markDegraded(err)
		}
	}
	return seq, nil
}

// Head 返回当前链头（seq + record_hash）。
func (l *Log) Head() (int64, string) {
	l.headMu.RLock()
	defer l.headMu.RUnlock()
	return l.lastSeq, l.lastHash
}

// DB 暴露底层连接。**仅供本包测试与运维核查使用**，业务代码不得用它绕过本包的写入串行化。
func (l *Log) DB() *sql.DB { return l.db }

// Count 返回主表记录数。
func (l *Log) Count(ctx context.Context) (int64, error) {
	var n int64
	err := l.db.QueryRowContext(ctx, `SELECT COUNT(*) FROM audit_log`).Scan(&n)
	return n, err
}

// Close 停止写入协程并落一个收尾检查点。
func (l *Log) Close() error {
	l.closeOnce.Do(func() {
		close(l.reqs)
		l.wg.Wait()
		if l.opt.CheckpointPath != "" {
			_ = l.writeCheckpoint()
		}
	})
	return l.db.Close()
}

func nullable(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func dsn(path string) string {
	return "file:" + path +
		"?_pragma=busy_timeout(5000)" +
		"&_pragma=journal_mode(WAL)" +
		"&_pragma=synchronous(FULL)" + // 审计库用 FULL：宁可慢，不可丢
		"&_pragma=foreign_keys(1)"
}
