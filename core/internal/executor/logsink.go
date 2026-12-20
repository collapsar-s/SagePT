package executor

// 执行日志的**流式追加**（★ 2026-10-26「实时输出」批）。
//
// ## 改造前是什么样
//
// 全平台**只有一处**往 `task_logs` 写数据的调用点 —— `finalizeWithResult` 收尾时
// 一次性写入。于是「跑 nmap / 扫 65535 个端口」的整段过程在界面上是**完全静默**的：
// 任务详情写着"日志将在执行完成后显示"，人只能干等几分钟。
//
// ## 现在是什么结构
//
//   - 每个任务在 `run()` 开头开一个 `logSink`（按任务 id 存在 `Executor.sinks` 里，
//     不挂在 Executor 字段上 —— 同一个 Executor 会并发跑多个任务）；
//   - 执行器想把"现在发生什么"说出来时调 `e.logLine(t, "…")`，只进内存缓冲；
//   - **缓冲到 200 行或距上次落库 200 毫秒**才真的写一次库（一批一个事务）——
//     一行一个事务会把写连接打爆（全端口扫描 = 65535 次提交）；
//   - 写完发一条 `task_log_appended` 事件，界面据此**增量取**（`after_seq`）并追加；
//   - 收尾时 `finalizeWithResult` 用 `Take()` 把还没落库的行**并进收尾那个事务**
//     —— 与结果 / 资产 / 终态同一事务，不留"日志比状态多一截"的空窗。
//
// ## 为什么界面不直接从事件里拿正文
//
// 事件总线有 1.5 秒合并窗、且正文可能上千行 —— 塞进事件等于让总线搬运日志。
// 事件只说"有新的了"，正文一律走 `GetTaskLogs(after_seq)` 增量取（与
// `events.py` 的既有规矩一致：桥只报"有变化"，不报内容）。

import (
	"bytes"
	"context"
	"database/sql"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/storage"
)

const (
	// logFlushLines 攒够这么多行就落库一次。
	//
	// 取 200：外挂工具（nmap -v 之类）通常每秒几十行，200 行约等于 2~4 秒；
	// 端口扫描的进度行更稀（见 `progressStep`）。再小会让写事务变密，
	// 再大会让人等"半天不出字"。
	logFlushLines = 200
	// logFlushInterval 是**距上次落库**的时间上限：行数没攒够也要在这么久后落一次，
	// 否则"输出很慢的工具"会一直不出字（nmap 扫一个大网段，头几分钟只有几行）。
	logFlushInterval = 200 * time.Millisecond
	// logSinkMaxLines 是**单个任务最多流式落库多少行**（收尾那次不受此限）。
	//
	// 为什么要有：外挂工具可以往 stdout 刷几十万行，全落库会把业务库撑大、
	// 也会把界面的跟随刷死。到顶之后只落一行"后续省略"，完整输出仍在
	// 任务产出里（`result_json` / 输出结果页），不丢证据。
	logSinkMaxLines = 5000
)

// logSink 是一个任务执行期间的日志缓冲与分批落库器。**并发安全**。
type logSink struct {
	store     *storage.Store
	bus       *event.Bus
	taskID    string
	projectID string

	mu        sync.Mutex
	pending   []string // 还没落库的行（按写入顺序）
	nextSeq   int      // 下一行该用的 seq（从 1 起；已有日志则接着往后）
	lastFlush time.Time
	written   int  // 已经流式落库的行数（不含收尾那次）
	cappedOut bool // 已到上限，后续只报一次"省略"
}

// newLogSink 开一个日志缓冲。
//
// `nextSeq` 从库里已有的最大 seq 续上 —— 正常路径（新任务）就是 1；
// 但"执行器内部错误 → 进程重启 → 同一条任务再次执行"这种历史数据可能
// 已经有行了，从 1 重来会让日志顺序错乱且覆盖不了（表上没有唯一约束，
// 只会在界面上出现两段 seq=1 的日志）。
func newLogSink(store *storage.Store, bus *event.Bus, taskID, projectID string) *logSink {
	s := &logSink{
		store: store, bus: bus,
		taskID: taskID, projectID: projectID,
		nextSeq:   1,
		lastFlush: time.Now(),
	}
	if store != nil {
		var maxSeq int
		// 查不到就是 0（新任务）。这里**不因查询失败而中断执行** ——
		// 日志是增强件，查不到最多 seq 从 1 起，不该让任务跑不起来。
		if err := store.Reader().QueryRowContext(context.Background(),
			`SELECT COALESCE(MAX(seq), 0) FROM task_logs WHERE task_id = ?`, taskID).
			Scan(&maxSeq); err == nil {
			s.nextSeq = maxSeq + 1
		}
	}
	return s
}

// Add 追加一行，必要时落库。**不返回错误**：日志落库失败不该让扫描停下来
// （它是增强件，不是业务前置）——失败时这行留在缓冲里，下次一起重试；
// 收尾那次会兜底写进收尾事务。
func (s *logSink) Add(line string) {
	if s == nil || line == "" {
		return
	}
	s.mu.Lock()
	if s.written >= logSinkMaxLines {
		if s.cappedOut {
			s.mu.Unlock()
			return
		}
		s.cappedOut = true
		s.pending = append(s.pending,
			fmt.Sprintf("（流式输出已到 %d 行上限，后续输出不再实时显示；完整输出见「输出结果」）",
				logSinkMaxLines))
		s.mu.Unlock()
		s.flush()
		return
	}
	s.pending = append(s.pending, line)
	due := len(s.pending) >= logFlushLines || time.Since(s.lastFlush) >= logFlushInterval
	s.mu.Unlock()
	if due {
		s.flush()
	}
}

// AddAll 批量追加（同一批输出一次算完，避免逐行判定的开销）。
func (s *logSink) AddAll(lines []string) {
	for _, l := range lines {
		s.Add(l)
	}
}

// flush 把缓冲里的行写进库并发事件。并发安全：拿不到锁说明别人正在写，直接返回
// （下一行还会触发）。
func (s *logSink) flush() error {
	if s == nil || s.store == nil {
		return nil
	}
	s.mu.Lock()
	if len(s.pending) == 0 {
		s.mu.Unlock()
		return nil
	}
	lines := s.pending
	seqStart := s.nextSeq
	s.pending = nil
	s.nextSeq += len(lines)
	s.lastFlush = time.Now()
	s.mu.Unlock()

	if err := s.store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.store.AppendTaskLogsTx(context.Background(), tx, s.taskID, seqStart, lines)
	}); err != nil {
		// 写失败：把这批塞回缓冲头部（顺序不能乱），下次重试 / 收尾兜底。
		s.mu.Lock()
		s.pending = append(lines, s.pending...)
		s.nextSeq = seqStart
		s.mu.Unlock()
		return err
	}

	s.mu.Lock()
	s.written += len(lines)
	s.mu.Unlock()

	s.publish(seqStart + len(lines) - 1)
	return nil
}

// publish 发一条"日志追加了"事件。
//
// ⚠️ 事件只在**落库成功后**发 —— 先发后写会让界面去取一段还不存在的行。
func (s *logSink) publish(seqTo int) {
	if s.bus == nil {
		return
	}
	s.bus.Publish(event.Event{
		Type:      event.TaskLogAppended,
		Source:    "core",
		Actor:     "system",
		ProjectID: s.projectID,
		Payload:   fmt.Sprintf(`{"task_id":%q,"seq_to":%d}`, s.taskID, seqTo),
	})
}

// Take 把还没落库的行**交出去**（收尾事务用），返回 (起始 seq, 行)。
//
// 收尾时不能自己再开一个事务写日志：那条链要求"日志 / 结果 / 资产 / 终态"
// 同一事务，分两次写会留下"日志已落、状态还没翻"的中间态。
func (s *logSink) Take() (int, []string) {
	if s == nil {
		return 1, nil
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	lines := s.pending
	start := s.nextSeq
	s.pending = nil
	s.nextSeq += len(lines)
	return start, lines
}

// Close 收尾：把剩下的行落库（收尾事务没用上的兜底路径，例如收尾前 panic）。
func (s *logSink) Close() {
	_ = s.flush()
}

// logTee 把子进程的输出**边收边按行**喂给日志缓冲，同时照常被 `io.MultiWriter`
// 写进解析用的 buffer（解析要全量原文，显示要逐行）。
//
// 为什么不是"收尾时再把整段切成行":那正是改造前的做法，也是"跑 nmap 三分钟
// 什麼都看不到"的根因。按行切、写完一行立刻交给 sink，才有"往下滚"的效果。
//
// ⚠️ 单行长度上限 200 字符、只喂完整行（换行结尾）—— 与 `externalLogLines`
// 的老口径逐字一致，界面上不会出现"改造后格式变了"的困惑。
type logTee struct {
	sink   *logSink
	prefix string
	mu     sync.Mutex
	rest   []byte
}

func newLogTee(sink *logSink) *logTee {
	return &logTee{sink: sink, prefix: "输出｜"}
}

func (w *logTee) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.rest = append(w.rest, p...)
	for {
		i := bytes.IndexByte(w.rest, '\n')
		if i < 0 {
			break
		}
		w.emit(string(w.rest[:i]))
		w.rest = w.rest[i+1:]
	}
	// 防御：偶有工具往 stdout 刷一整行无换行的大对象（JSON 一行几十 MB）。
	// 不设上限的话这段缓冲会一直涨，而它只是个显示通道。
	if len(w.rest) > 64*1024 {
		w.emit(string(w.rest))
		w.rest = nil
	}
	return len(p), nil
}

// Flush 吐出最后一段没有换行结尾的输出（进程结束时很常见）。
func (w *logTee) Flush() {
	w.mu.Lock()
	defer w.mu.Unlock()
	if len(w.rest) > 0 {
		w.emit(string(w.rest))
		w.rest = nil
	}
}

func (w *logTee) emit(raw string) {
	if w.sink == nil {
		return
	}
	text := strings.TrimRight(raw, "\r\n")
	if strings.TrimSpace(text) == "" {
		return
	}
	if r := []rune(text); len(r) > 200 {
		text = string(r[:200]) + "…"
	}
	w.sink.Add(w.prefix + text)
}
