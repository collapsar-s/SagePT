// Package event 实现设计方案 V6.2 §5.12.2「统一事件模型」。
//
// 用途：GUI 实时更新、Task 状态、Agent 轨迹、Workflow 状态、系统状态。
//
// 本包最要紧的一条不是"能推事件"，而是**关键事件不许被合并拖慢**：
// 200ms 的合并窗口如果套在失败/降级事件上，就等于让用户多等一个刷新周期。
package event

import (
	"context"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
)

// 关键事件：不参与合并，立即推送（设计方案 §5.12.2 原文列举，一条不多一条不少）。
var criticalTypes = map[string]bool{
	"task_failed":       true,
	"audit_degraded":    true,
	"mcp_call_rejected": true,
}

// CoalesceWindow 是进度类事件的合并窗口（§5.12.2）。
const CoalesceWindow = 200 * time.Millisecond

// recentCap 是断线补拉的保留条数。
const recentCap = 2000

// Event 对应 proto 的 core.v1.Event。
type Event struct {
	EventID      string
	Type         string
	Source       string // core / ai / tool / workflow / agent
	Actor        string // user / ai-agent / system / mcp-client
	ProjectID    string
	TaskID       string
	TimestampUTC string // RFC 3339 UTC
	Payload      string // JSON
	Critical     bool
}

// New 构造一条事件并自动补齐 event_id / 时间戳 / Critical 标记。
func New(e Event) Event {
	if e.EventID == "" {
		e.EventID = uuid.NewString()
	}
	if e.TimestampUTC == "" {
		e.TimestampUTC = time.Now().UTC().Format(time.RFC3339)
	}
	if criticalTypes[e.Type] {
		e.Critical = true
	}
	return e
}

type subscriber struct {
	id        int
	types     map[string]bool // 空 = 全部
	projectID string          // 必填：项目订阅只接收该项目的业务事件
	ch        chan Event
}

// Bus 是进程内事件总线。
//
// 刻意不做持久化：事件是"通知"，真相在各业务表里。
// 断线补拉靠 recent 环形缓冲，不靠事件表 —— 事件表会成为一个新的单写者瓶颈。
type Bus struct {
	mu      sync.RWMutex
	nextID  int
	subs    map[int]*subscriber
	recent  []Event
	pending map[string]Event // 待合并的进度类事件，键 = type|project|task

	stopOnce sync.Once
	stopCh   chan struct{}
	started  bool
}

// NewBus 构造总线。
func NewBus() *Bus {
	return &Bus{
		subs:    map[int]*subscriber{},
		pending: map[string]Event{},
		stopCh:  make(chan struct{}),
	}
}

// Start 起合并刷新的定时协程。
func (b *Bus) Start() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.started {
		return
	}
	b.started = true
	go b.flushLoop()
}

// Stop 停止合并协程。
func (b *Bus) Stop() {
	b.stopOnce.Do(func() { close(b.stopCh) })
}

func (b *Bus) flushLoop() {
	t := time.NewTicker(CoalesceWindow)
	defer t.Stop()
	for {
		select {
		case <-t.C:
			b.flushPending()
		case <-b.stopCh:
			return
		}
	}
}

// flushPending 把窗口内累积的进度类事件合并成一批推出去。
// 同一 (type, project, task) 只推最后一条 —— 用户要的是"现在到哪了"，不是全部中间态。
func (b *Bus) flushPending() {
	b.mu.Lock()
	if len(b.pending) == 0 {
		b.mu.Unlock()
		return
	}
	batch := make([]Event, 0, len(b.pending))
	for k, e := range b.pending {
		batch = append(batch, e)
		delete(b.pending, k)
	}
	subs := b.snapshotSubsLocked()
	b.mu.Unlock()
	b.fanout(subs, batch)
}

// Publish 发布一条事件。
func (b *Bus) Publish(e Event) {
	e = New(e)

	b.mu.Lock()
	b.recent = append(b.recent, e)
	if len(b.recent) > recentCap {
		b.recent = b.recent[len(b.recent)-recentCap:]
	}
	if !e.Critical {
		// 进度类：进合并窗口，同键覆盖
		b.pending[coalesceKey(e)] = e
		b.mu.Unlock()
		return
	}
	subs := b.snapshotSubsLocked()
	b.mu.Unlock()

	// 关键事件：立即推送，不进窗口
	b.fanout(subs, []Event{e})
}

func (b *Bus) snapshotSubsLocked() []*subscriber {
	out := make([]*subscriber, 0, len(b.subs))
	for _, s := range b.subs {
		out = append(out, s)
	}
	return out
}

func (b *Bus) fanout(subs []*subscriber, events []Event) {
	for _, e := range events {
		for _, s := range subs {
			if s.projectID != "" && s.projectID != e.ProjectID {
				continue
			}
			if len(s.types) > 0 && !s.types[e.Type] {
				continue
			}
			select {
			case s.ch <- e:
			default:
				// 慢订阅者不阻塞总线：丢这一条而不是把整个进程拖住。
				// 关键事件丢不起，所以给关键事件留一次阻塞式投递的机会。
				if e.Critical {
					go func(s *subscriber, e Event) {
						select {
						case s.ch <- e:
						case <-time.After(2 * time.Second):
						case <-b.stopCh:
						}
					}(s, e)
				}
			}
		}
	}
}

// Subscribe 订阅事件。返回只读通道与取消函数。
// 取消函数把订阅从总线上摘除（调 ctx 取消时也会自动取消，避免订阅者泄漏）。
//
// ⚠️ 通道**刻意不关闭**：fanout 在总线锁外向通道发送（快照之后才发），
// "关闭"与"发送"之间没有同步点，谁先谁后纯看调度 —— 通道一关，
// 锁外的 select 发送当场就是 "send on closed channel" panic（关键事件的
// 2s 慢投递兜底协程把窗口拉大到整整两秒），而全 core 无 recover，
// 一条就是整进程崩溃（10-27 bug 审查 #3）。不关闭则该竞态**在结构上
// 不存在**：摘除后不再有新事件投给这个订阅者，通道随最后一个引用交给
// GC。消费方用 ctx 结束接收循环（两处 grpc 流都 select 在
// stream.Context().Done() 上），不依赖关闭语义。
func (b *Bus) Subscribe(ctx context.Context, types []string, projectID string) (<-chan Event, func()) {
	projectID = strings.TrimSpace(projectID)
	if projectID == "" {
		// 不提供“不携带项目 = 订阅全部项目业务事件”的入口。
		closed := make(chan Event)
		close(closed)
		return closed, func() {}
	}
	b.mu.Lock()
	b.nextID++
	id := b.nextID
	set := map[string]bool{}
	for _, t := range types {
		if t != "" {
			set[t] = true
		}
	}
	s := &subscriber{
		id:        id,
		types:     set,
		projectID: projectID,
		ch:        make(chan Event, 64),
	}
	b.subs[id] = s
	b.mu.Unlock()

	var once sync.Once
	cancel := func() {
		once.Do(func() {
			b.mu.Lock()
			delete(b.subs, id)
			b.mu.Unlock()
			// 不 close(s.ch) —— 见函数头 ⚠️：锁外发送与关闭的竞态会 panic。
		})
	}
	if ctx != nil {
		go func() {
			<-ctx.Done()
			cancel()
		}()
	}
	return s.ch, cancel
}

// Recent 返回断线期间可能漏掉的事件（按时间升序）。
// sinceUTC 为空时返回最近 limit 条。
func (b *Bus) Recent(sinceUTC string, limit int) []Event {
	if limit <= 0 || limit > recentCap {
		limit = 100
	}
	b.mu.RLock()
	defer b.mu.RUnlock()

	out := make([]Event, 0, limit)
	if sinceUTC == "" {
		start := len(b.recent) - limit
		if start < 0 {
			start = 0
		}
		out = append(out, b.recent[start:]...)
		return out
	}
	for _, e := range b.recent {
		if e.TimestampUTC >= sinceUTC {
			out = append(out, e)
			if len(out) >= limit {
				break
			}
		}
	}
	return out
}

// RecentForProject returns only events bound to projectID. Platform events
// (empty ProjectID) and events from other projects never enter the result.
func (b *Bus) RecentForProject(sinceUTC string, limit int, projectID string) []Event {
	if projectID == "" {
		return nil
	}
	if limit <= 0 || limit > recentCap {
		limit = 100
	}
	b.mu.RLock()
	defer b.mu.RUnlock()

	out := make([]Event, 0, limit)
	for index := len(b.recent) - 1; index >= 0 && len(out) < limit; index-- {
		event := b.recent[index]
		if event.ProjectID != projectID {
			continue
		}
		if sinceUTC != "" && event.TimestampUTC <= sinceUTC {
			continue
		}
		out = append(out, event)
	}
	for left, right := 0, len(out)-1; left < right; left, right = left+1, right-1 {
		out[left], out[right] = out[right], out[left]
	}
	return out
}

// SubscriberCount 返回当前订阅者数量（供健康检查）。
func (b *Bus) SubscriberCount() int {
	b.mu.RLock()
	defer b.mu.RUnlock()
	return len(b.subs)
}

// Kinds 返回已知的事件类型清单，供界面展示筛选选项。
func (b *Bus) Kinds() []string {
	b.mu.RLock()
	defer b.mu.RUnlock()
	set := map[string]bool{}
	for _, e := range b.recent {
		set[e.Type] = true
	}
	out := make([]string, 0, len(set))
	for k := range set {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

func coalesceKey(e Event) string {
	return e.Type + "|" + e.ProjectID + "|" + e.TaskID
}
