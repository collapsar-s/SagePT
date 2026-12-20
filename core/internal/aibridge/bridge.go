package aibridge

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/logging"
)

// Options 是 Bridge 的可调项（回调全部可选）。
type Options struct {
	// Notify 收到对端**通知帧**时回调（没有挂起调用认领的通知落到这里）。
	// 在读循环 goroutine 里调用：必须快，或只做"塞进 channel"这种事。
	Notify func(method string, params json.RawMessage)

	// Dispatch 处理"对端发来的请求"（Python → Go 方向）。
	// ⚠️ 白名单闸门在 DispatchPeerRequest（whitelist.go）—— 接线时必须经过它，
	//    不允许把 Dispatch 直接指到业务实现上（那等于闸门形同虚设）。
	Dispatch func(method string, params json.RawMessage) (any, *RPCError)
	// DispatchContext 与 Dispatch 同义，但把本次对端请求的生命周期传给实现。
	// 非 nil 时优先使用。Python 在父对话取消时发 `cancel {req_id}`，Bridge
	// 会取消对应上下文，避免父请求已经无人等待、Core 能力仍在后台继续执行。
	DispatchContext func(ctx context.Context, method string, params json.RawMessage) (any, *RPCError)

	// OnExit 子进程退出时回调一次（无论正常退出还是崩溃）。
	OnExit func(err error)

	// StderrLog 是 AI 子进程 stderr 的落点（`data/logs/ai/` 独立出口）。
	//
	// 为什么是**另一个出口**而不是核心自己的日志（2026-10-23）：设计 §7.1 硬规则 2
	// 要求 `logs/ai/` 与 `logs/core/` 分端隔离、**禁止两个进程写同一个日志文件**；
	// 改造前 AI 的行全部混进 `core.log`，正是这条要修的形态。
	// 为 nil 时退回"原样打到核心 stderr"（测试与未初始化场景）。
	StderrLog *logging.Logger
}

// pendingCall 一次挂起的调用：等响应的 channel + 认领"本请求"通知帧的回调。
type pendingCall struct {
	ch       chan *Message
	onNotify func(method string, params json.RawMessage)
}

// Bridge 是一条已经构造好、**尚未启动**的专线。方向：Go 为主叫方。
//
// 并发模型：读循环一个 goroutine；Call 可并发（靠 id 关联响应）；
// 写帧用互斥锁串行（两个 goroutine 同时写管道会撕碎帧）。
type Bridge struct {
	cmd  *exec.Cmd
	opts Options

	writeMu sync.Mutex // 管道写者唯一化

	mu      sync.Mutex
	pending map[int64]*pendingCall
	nextID  int64

	inboundMu  sync.Mutex
	inboundCtx map[int64]context.CancelFunc

	done       chan struct{}
	finishOnce sync.Once
	exitErr    error
	waitOnce   sync.Once
	stdin      io.WriteCloser
	stdout     io.ReadCloser
	stderrDone chan struct{}
}

// New 构造 Bridge。cmd 由调用方准备（supervisor 造正式的；测试造假对端的）。
func New(cmd *exec.Cmd, opts Options) *Bridge {
	if opts.Notify == nil {
		opts.Notify = func(string, json.RawMessage) {}
	}
	return &Bridge{
		cmd:        cmd,
		opts:       opts,
		pending:    make(map[int64]*pendingCall),
		inboundCtx: make(map[int64]context.CancelFunc),
		done:       make(chan struct{}),
		stderrDone: make(chan struct{}),
	}
}

// Start 启动子进程并开始读循环。
//
// 管道用 os.Pipe 手工接（而不是 cmd.StdoutPipe）：StdoutPipe 的管道会在
// cmd.Wait 时被关闭，而 Wait 什么时候调、谁调是这里的内部事务 ——
// 自己开管道就没有这层隐式耦合。
func (b *Bridge) Start() error {
	stdinR, stdinW, err := os.Pipe()
	if err != nil {
		return fmt.Errorf("建 stdin 管道失败: %w", err)
	}
	stdoutR, stdoutW, err := os.Pipe()
	if err != nil {
		return fmt.Errorf("建 stdout 管道失败: %w", err)
	}
	stderrR, stderrW, err := os.Pipe()
	if err != nil {
		return fmt.Errorf("建 stderr 管道失败: %w", err)
	}
	b.cmd.Stdin = stdinR
	b.cmd.Stdout = stdoutW
	b.cmd.Stderr = stderrW

	if err := b.cmd.Start(); err != nil {
		return fmt.Errorf("启动 AI 进程失败: %w", err)
	}
	// 子进程端在这些管道上的引用已经交给它了，父进程这边关掉自己的那份 ——
	// 不关的话子进程退出后 stdout 永远读不到 EOF（父进程还攥着写端）。
	_ = stdinR.Close()
	_ = stdoutW.Close()
	_ = stderrW.Close()

	b.stdin = stdinW
	b.stdout = stdoutR

	go b.pumpStderr(stderrR)
	go b.readLoop(stdoutR)
	return nil
}

// PID 返回子进程号（未启动返回 0）。
func (b *Bridge) PID() int {
	if b.cmd.Process == nil {
		return 0
	}
	return b.cmd.Process.Pid
}

// Done 在子进程退出且所有挂起调用都被拒收后关闭。
func (b *Bridge) Done() <-chan struct{} { return b.done }

// ExitError 返回子进程退出原因（Done 关闭后才有意义）。
func (b *Bridge) ExitError() error { return b.exitErr }

// Call 发一个请求并等它的响应（按 id 关联，并发安全）。
//
// 三条出路都**有时限**：响应到达 / ctx 取消超时 / 进程死亡。
// 绝不无限等 —— "专线对端死了"必须表现为一个诚实的错误，而不是一个永远转圈。
func (b *Bridge) Call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	return b.CallStreaming(ctx, method, params, nil)
}

// CallStreaming 同 Call，另外把**本请求**期间对端推的流式通知送到 onNotify
// （按 params.req_id 认领 —— 一个 id 对应一次完整请求，增量不会串台；
// 没有挂起调用认领的通知落全局 opts.Notify）。onNotify 为 nil 时等价 Call。
//
// 这是"打字机效果"的通道：llm.chat 期间对端逐帧推 llm.chunk 通知，
// 最终结果仍走带 id 的 response 严格配对（merge 方案 §3.2.3 的流式语义）。
func (b *Bridge) CallStreaming(
	ctx context.Context, method string, params any,
	onNotify func(method string, params json.RawMessage),
) (json.RawMessage, error) {
	select {
	case <-b.done:
		return nil, fmt.Errorf("AI 进程已退出，无法调用「%s」：%v", method, b.exitErr)
	default:
	}

	var rawParams json.RawMessage
	if params != nil {
		encoded, err := json.Marshal(params)
		if err != nil {
			return nil, fmt.Errorf("序列化「%s」的参数失败: %w", method, err)
		}
		rawParams = encoded
	}

	b.mu.Lock()
	b.nextID++
	id := b.nextID
	entry := &pendingCall{ch: make(chan *Message, 1), onNotify: onNotify}
	b.pending[id] = entry
	b.mu.Unlock()

	msg := Message{JSONRPC: "2.0", ID: &id, Method: method, Params: rawParams}
	payload, _ := json.Marshal(msg)
	if err := b.writeFrame(payload); err != nil {
		b.unregister(id)
		return nil, fmt.Errorf("向 AI 进程发送「%s」失败（进程可能已退出）: %w", method, err)
	}

	select {
	case resp := <-entry.ch:
		if resp.Error != nil {
			return nil, fmt.Errorf("AI 进程拒绝「%s」：%s", method, resp.Error.Message)
		}
		return resp.Result, nil
	case <-ctx.Done():
		b.unregister(id)
		// 取消帧（10-27 bug 审查 #7）：**放弃等待 ≠ 对面停手** —— 不发这条，
		// AI 进程里的 handler 会继续烧 token、继续经 tool.invoke 真建任务。
		// JSON-RPC 通知（无 id，不等回执）；发不出去就算了（线多半也断了，
		// AI 侧读到 EOF 自己会收摊）。手拼 JSON：Message 的 ID 是 *int64，
		// nil 会序列化成 "id":null，而通知的契约是"没有 id 字段"。
		cancelFrame := fmt.Sprintf(`{"jsonrpc":"2.0","method":"cancel","params":{"req_id":%d}}`, id)
		_ = b.writeFrame([]byte(cancelFrame))
		return nil, fmt.Errorf("等待 AI 进程响应「%s」超时或被取消: %w", method, ctx.Err())
	case <-b.done:
		return nil, fmt.Errorf("AI 进程在等待「%s」的响应期间退出：%v", method, b.exitErr)
	}
}

// Ping 探一次健康（health.ping）。它验的是**整条链**：进程活着、管道通、协议对。
func (b *Bridge) Ping(ctx context.Context) (PingResult, error) {
	raw, err := b.Call(ctx, "health.ping", map[string]any{})
	if err != nil {
		return PingResult{}, err
	}
	var out PingResult
	if err := json.Unmarshal(raw, &out); err != nil {
		return PingResult{}, fmt.Errorf("health.ping 的响应不是约定的形状: %w", err)
	}
	return out, nil
}

// Stop 优雅停专线：先礼貌关 stdin（Python 看到退出），2 秒不退再杀。
func (b *Bridge) Stop() {
	if b.stdin != nil {
		_ = b.stdin.Close()
	}
	select {
	case <-b.done:
	case <-time.After(2 * time.Second):
		if b.cmd.Process != nil {
			_ = b.cmd.Process.Kill()
		}
	}
}

// ------------------------------------------------------------------ 内部

func (b *Bridge) writeFrame(payload []byte) error {
	b.writeMu.Lock()
	defer b.writeMu.Unlock()
	return WriteFrame(b.stdin, payload)
}

func (b *Bridge) unregister(id int64) {
	b.mu.Lock()
	delete(b.pending, id)
	b.mu.Unlock()
}

// readLoop 是唯一的读取者：解帧 → 分类 → 分发。
//
// 读到任何协议层异常（EOF / 坏帧 / 坏 JSON）都**整条线作废**：
// 专线两端的对话是有状态的，"跳过坏帧继续跑"会让后续 id 全部对不上 ——
// 断线重连（supervisor 的职责）才是正确姿势。
func (b *Bridge) readLoop(r io.Reader) {
	buf := bufio.NewReaderSize(r, 64<<10)
	for {
		payload, err := ReadFrame(buf)
		if err != nil {
			b.finish(err)
			return
		}
		var msg Message
		if jerr := json.Unmarshal(payload, &msg); jerr != nil {
			b.finish(fmt.Errorf("对端发来一帧不是合法 JSON-RPC: %w", jerr))
			return
		}
		if msg.JSONRPC != "2.0" {
			b.finish(fmt.Errorf("对端发来的消息 jsonrpc 字段为 %q（应为 2.0）", msg.JSONRPC))
			return
		}
		switch {
		case msg.Method != "" && msg.ID != nil: // 对端发来的请求
			// 先在读循环里登记取消上下文，再交给工作 goroutine。否则紧跟在
			// 请求后的 cancel 帧可能先到，而 worker 还没来得及登记，取消会被丢掉。
			ctx, cancel := context.WithCancel(context.Background())
			b.inboundMu.Lock()
			b.inboundCtx[*msg.ID] = cancel
			b.inboundMu.Unlock()
			go b.answerPeer(ctx, cancel, msg)
		case msg.Method != "" && msg.ID == nil: // 通知帧：先让挂起的调用认领（流式增量）
			if msg.Method == "cancel" && b.cancelInbound(msg.Params) {
				continue
			}
			if !b.routeNotification(msg.Method, msg.Params) {
				b.opts.Notify(msg.Method, msg.Params)
			}
		case msg.Method == "" && msg.ID != nil: // 响应
			b.mu.Lock()
			entry, ok := b.pending[*msg.ID]
			if ok {
				delete(b.pending, *msg.ID)
			}
			b.mu.Unlock()
			if ok {
				entry.ch <- &msg
			}
		default:
			b.finish(fmt.Errorf("对端发来无法分类的消息（method=%q id=%v）", msg.Method, msg.ID))
			return
		}
	}
}

// routeNotification 按 params.req_id 找挂起调用；认领成功返回 true。
//
// 通知帧没有自己的 id，靠载荷里的 req_id 关联到"它是哪次请求的增量"——
// 严格配对是防串台的全部依据（merge 方案 §3.2.3）。
func (b *Bridge) routeNotification(method string, params json.RawMessage) bool {
	var p struct {
		ReqID int64 `json:"req_id"`
	}
	_ = json.Unmarshal(params, &p)
	if p.ReqID == 0 {
		return false
	}
	b.mu.Lock()
	entry, ok := b.pending[p.ReqID]
	b.mu.Unlock()
	if !ok {
		return false // 没有挂起调用认领 → 全局兜底
	}
	if entry.onNotify != nil {
		entry.onNotify(method, params)
	}
	return true // 已归属某次调用：无论它要不要通知，都不再进全局
}

// cancelInbound 处理 Python 对"它发给 Core 的请求"发出的取消帧。
// 只认当前登记中的对端请求编号；迟到或对不上号的取消忽略。
func (b *Bridge) cancelInbound(params json.RawMessage) bool {
	var p struct {
		ReqID int64 `json:"req_id"`
	}
	if json.Unmarshal(params, &p) != nil || p.ReqID == 0 {
		return false
	}
	b.inboundMu.Lock()
	cancel := b.inboundCtx[p.ReqID]
	b.inboundMu.Unlock()
	if cancel == nil {
		return false
	}
	cancel()
	return true
}

// answerPeer 处理 Python 发来的请求：闸门（Dispatch）→ 写回响应。
func (b *Bridge) answerPeer(ctx context.Context, cancel context.CancelFunc, msg Message) {
	defer func() {
		if msg.ID != nil {
			b.inboundMu.Lock()
			delete(b.inboundCtx, *msg.ID)
			b.inboundMu.Unlock()
		}
		cancel()
	}()

	var result any
	var rerr *RPCError
	if b.opts.DispatchContext != nil {
		result, rerr = b.opts.DispatchContext(ctx, msg.Method, msg.Params)
	} else if b.opts.Dispatch == nil {
		rerr = &RPCError{Code: CodeMethodNotFound,
			Message: fmt.Sprintf("核心侧没有实现任何可供 Python 调用的方法（收到「%s」）", msg.Method)}
	} else {
		result, rerr = b.opts.Dispatch(msg.Method, msg.Params)
	}
	resp := Message{JSONRPC: "2.0", ID: msg.ID}
	if rerr != nil {
		resp.Error = rerr
	} else {
		encoded, err := json.Marshal(result)
		if err != nil {
			resp.Error = &RPCError{Code: CodeInternalError,
				Message: fmt.Sprintf("核心侧序列化「%s」的结果失败: %v", msg.Method, err)}
		} else {
			resp.Result = encoded
		}
	}
	payload, _ := json.Marshal(resp)
	if err := b.writeFrame(payload); err != nil {
		b.finish(fmt.Errorf("回写对端请求「%s」的响应失败: %w", msg.Method, err))
	}
}

// finish 收线：所有挂起调用立刻收到诚实的错误，done 关闭，回调 OnExit。
//
// 无论从哪条路进来（读循环出错 / 回写失败），只执行一次。
func (b *Bridge) finish(err error) {
	b.finishOnce.Do(func() {
		b.mu.Lock()
		for id, entry := range b.pending {
			// ch 缓冲为 1 且每个 id 只送这一次 —— 不会阻塞
			entry.ch <- &Message{JSONRPC: "2.0", ID: &id, Error: &RPCError{
				Code: CodeInternalError, Message: "AI 进程已退出"}}
			delete(b.pending, id)
		}
		b.mu.Unlock()

		b.inboundMu.Lock()
		for id, cancel := range b.inboundCtx {
			cancel()
			delete(b.inboundCtx, id)
		}
		b.inboundMu.Unlock()

		b.exitErr = err
		close(b.done)
		_ = b.stdin.Close()
		_ = b.stdout.Close()
		b.reap()
		if b.opts.OnExit != nil {
			b.opts.OnExit(err)
		}
	})
}

// reap 等子进程真正退出（防僵尸）。finish 与 Stop 都可能触发，sync.Once 保证只等一次。
func (b *Bridge) reap() {
	b.waitOnce.Do(func() { _ = b.cmd.Wait() })
}

// pumpStderr 把 AI 进程的 stderr 搬进日志（带 `[ai] ` 前缀）。
//
// 为什么 stderr 只搬不处理：AI 层的日志约定就是"走 stderr"（merge 方案 §3.2.4），
// stdout 是专线独占的 —— 那根管子上一个多余的字节都会毁掉帧边界。
//
// ★ 2026-10-23 落点改了：**搬进 `data/logs/ai/`，不再混进核心自己的日志**
// （设计 §7.1：三个进程各写各自目录，禁止写同一个日志文件）。
// 终端行为不变 —— `opts.StderrLog` 是带 `toStderr` 的出口，这些行照旧打到 stderr。
func (b *Bridge) pumpStderr(r io.Reader) {
	defer close(b.stderrDone)
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64<<10), 1<<20)
	for sc.Scan() {
		if b.opts.StderrLog != nil {
			b.opts.StderrLog.Info("[ai] %s\n", sc.Text())
			continue
		}
		// 没注入落点（单测 / 日志未启用）：原样打核心的 stderr，行为与改造前一致。
		fmt.Fprintf(os.Stderr, "[ai] %s\n", sc.Text())
	}
}
