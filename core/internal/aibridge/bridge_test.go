package aibridge

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"strings"
	"sync"
	"testing"
	"time"
)

// 假对端：用**测试二进制重执行自身**的方式造一个会说同一套帧协议的对端进程。
//
// 为什么不用真 Python：Go 单测必须独立可跑（不依赖 .venv）；
// 真机 Go↔Python 的握手验收在 scripts/dev 与 supervisor 层做 —— 两层各验各的，
// 出问题时知道是协议层坏了还是真 Python 侧坏了。
//
// 触发方式：子进程带 AI_BRIDGE_FAKE_PEER 环境变量重跑测试二进制，
// TestMain 拦截后进入 fakePeerMain，永远不跑到真正的测试。
func TestMain(m *testing.M) {
	if mode := os.Getenv("AI_BRIDGE_FAKE_PEER"); mode != "" {
		os.Exit(fakePeerMain(mode))
	}
	os.Exit(m.Run())
}

// TestFakePeerPlaceholder 是重执行的目标（子进程里永远真正执行不到它）。
func TestFakePeerPlaceholder(t *testing.T) {}

func fakePeerMain(mode string) int {
	switch mode {
	case "ping":
		for {
			payload, err := ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var msg Message
			if json.Unmarshal(payload, &msg) != nil {
				return 1
			}
			if msg.Method == "" || msg.ID == nil {
				continue
			}
			resp := Message{JSONRPC: "2.0", ID: msg.ID}
			if msg.Method == "health.ping" {
				result, _ := json.Marshal(PingResult{
					OK: true, ConfigOK: true, Channels: 2,
					DefaultChannel: "fake", Model: "fake-model",
				})
				resp.Result = result
			} else {
				resp.Error = &RPCError{Code: CodeMethodNotFound,
					Message: "假对端没有实现「" + msg.Method + "」"}
			}
			out, _ := json.Marshal(resp)
			if WriteFrame(os.Stdout, out) != nil {
				return 1
			}
		}
	case "chunks":
		// 读一个请求 → 推两帧通知（流式增量）→ 正常收尾。
		// 验证点：通知按序到达、req_id 与请求 id 对得上、response 的 id 严格配对。
		payload, err := ReadFrame(os.Stdin)
		if err != nil {
			return 1
		}
		var msg Message
		if json.Unmarshal(payload, &msg) != nil || msg.ID == nil {
			return 1
		}
		for _, delta := range []string{"第一段", "第二段"} {
			params, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": delta})
			notice, _ := json.Marshal(Message{JSONRPC: "2.0", Method: "llm.chunk", Params: params})
			if WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
		}
		resp := Message{JSONRPC: "2.0", ID: msg.ID,
			Result: json.RawMessage(`{"finish_reason":"stop"}`)}
		out, _ := json.Marshal(resp)
		if WriteFrame(os.Stdout, out) != nil {
			return 1
		}
		return 0 // 干净退出 → 对端读到 EOF
	case "ping-die":
		// 应答一次 health.ping 然后退出 —— supervisor 测试用它观察"崩溃后重启"。
		for {
			payload, err := ReadFrame(os.Stdin)
			if err != nil {
				return 0
			}
			var msg Message
			if json.Unmarshal(payload, &msg) != nil {
				return 1
			}
			if msg.Method != "health.ping" || msg.ID == nil {
				continue
			}
			result, _ := json.Marshal(PingResult{OK: true, ConfigOK: true,
				DefaultChannel: "fake", Model: "fake-model"})
			out, _ := json.Marshal(Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if WriteFrame(os.Stdout, out) != nil {
				return 1
			}
			return 0 // 活一轮就死
		}
	case "chat-simple":
		// 演练 llm.chat 的 Python 侧行为：收请求 → 推两帧 llm.chunk（req_id 关联）
		// → 正常收尾带用量。Chat 编排的全链验收（事件路由 / 落账 / 审计）靠它。
		payload, err := ReadFrame(os.Stdin)
		if err != nil {
			return 1
		}
		var msg Message
		if json.Unmarshal(payload, &msg) != nil || msg.ID == nil {
			return 1
		}
		for _, delta := range []string{"当前项目", "共有 3 个资产。"} {
			params, _ := json.Marshal(map[string]any{"req_id": *msg.ID, "delta": delta})
			notice, _ := json.Marshal(Message{JSONRPC: "2.0", Method: "llm.chunk", Params: params})
			if WriteFrame(os.Stdout, notice) != nil {
				return 1
			}
		}
		result, _ := json.Marshal(map[string]any{
			"text": "当前项目共有 3 个资产。", "finish_reason": "stop", "iterations": 1,
			"untrusted":  false,
			"usage":      map[string]any{"prompt_tokens": 100, "completion_tokens": 20, "estimated": false},
			"tool_calls": []any{},
		})
		out, _ := json.Marshal(Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
		if WriteFrame(os.Stdout, out) != nil {
			return 1
		}
		return 0
	case "die-immediately":
		return 3 // 一帧不发直接死
	case "cancel-frame":
		// 取消帧演练（10-27 bug 审查 #7）：收下第一个请求但**不回**，
		// 等桥接层放弃等待发来的 cancel 通知（req_id 必须对上被放弃请求的
		// id），再对下一个**请求**应答、把"是否亲眼见过取消帧"塞进 result
		// 带回 —— 测试据此断言取消帧真的发出来了、req_id 真的对得上。
		first, err := ReadFrame(os.Stdin)
		if err != nil {
			return 1
		}
		var req Message
		if json.Unmarshal(first, &req) != nil || req.ID == nil {
			return 1
		}
		sawCancel := false
		for {
			in, err := ReadFrame(os.Stdin)
			if err != nil {
				return 1
			}
			var msg Message
			if json.Unmarshal(in, &msg) != nil {
				continue
			}
			if msg.ID == nil {
				// 通知帧：只认 cancel，req_id 必须等于被放弃的那个请求
				if msg.Method == "cancel" {
					var p struct {
						ReqID int64 `json:"req_id"`
					}
					if json.Unmarshal(msg.Params, &p) == nil && p.ReqID == *req.ID {
						sawCancel = true
					}
				}
				continue
			}
			result, _ := json.Marshal(map[string]bool{"got_cancel": sawCancel})
			reply, _ := json.Marshal(Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if WriteFrame(os.Stdout, reply) != nil {
				return 1
			}
			return 0
		}
	case "die-after-read":
		_, _ = ReadFrame(os.Stdin)
		return 4 // 读到请求但不应答就死 —— 挂起的 Call 必须立刻收到诚实错误
	case "garbage":
		_, _ = os.Stdout.WriteString("这不是帧协议的输出，直接毁掉帧边界")
		time.Sleep(100 * time.Millisecond) // 给写缓冲一点时间到达对端
		return 5
	case "call-core":
		// 反向用例：假对端（扮演 Python）向 Go 发一个**不在白名单里**的请求，
		// 把 Go 的应答原文塞进自己对最初请求的 result 里 —— 测试据此断言
		// 白名单闸门的行为。（method 用 project.delete：写入类，永远不该放行。）
		payload, err := ReadFrame(os.Stdin)
		if err != nil {
			return 1
		}
		var msg Message
		if json.Unmarshal(payload, &msg) != nil || msg.ID == nil {
			return 1
		}
		outbound, _ := json.Marshal(Message{JSONRPC: "2.0",
			ID: int64ptr(100), Method: "project.delete",
			Params: json.RawMessage(`{"id":"p1"}`)})
		if WriteFrame(os.Stdout, outbound) != nil {
			return 1
		}
		for {
			in, err := ReadFrame(os.Stdin)
			if err != nil {
				return 1
			}
			var resp Message
			if json.Unmarshal(in, &resp) != nil || resp.ID == nil || *resp.ID != 100 {
				continue
			}
			coreSaid := "（对端没有任何应答）"
			if resp.Error != nil {
				coreSaid = resp.Error.Message
			} else if resp.Result != nil {
				coreSaid = string(resp.Result)
			}
			result, _ := json.Marshal(map[string]string{"core_said": coreSaid})
			reply, _ := json.Marshal(Message{JSONRPC: "2.0", ID: msg.ID, Result: result})
			if WriteFrame(os.Stdout, reply) != nil {
				return 1
			}
			return 0
		}
	case "inbound-cancel":
		// 扮演 Python：向 Core 发一个长请求，随后用该出站请求的编号发 cancel
		// 通知。测试里的 DispatchContext 必须在 ctx.Done() 上被唤醒。
		reqID := int64(700)
		req := Message{JSONRPC: "2.0", ID: &reqID, Method: "capability.invoke",
			Params: json.RawMessage(`{"capability_id":"workflow.draft.create"}`)}
		payload, _ := json.Marshal(req)
		if WriteFrame(os.Stdout, payload) != nil {
			return 1
		}
		params, _ := json.Marshal(map[string]any{"req_id": reqID})
		notice, _ := json.Marshal(Message{JSONRPC: "2.0", Method: "cancel", Params: params})
		if WriteFrame(os.Stdout, notice) != nil {
			return 1
		}
		for {
			if _, err := ReadFrame(os.Stdin); err != nil {
				return 0
			}
		}
	}
	return 2
}

func int64ptr(v int64) *int64 { return &v }

// newTestBridge 用指定模式造一个假对端 Bridge（含 Stop 清理）。
func newTestBridge(t *testing.T, mode string, opts Options) *Bridge {
	t.Helper()
	cmd := exec.Command(os.Args[0], "-test.run", `^TestFakePeerPlaceholder$`)
	cmd.Env = append(os.Environ(), "AI_BRIDGE_FAKE_PEER="+mode)
	br := New(cmd, opts)
	if err := br.Start(); err != nil {
		t.Fatalf("启动假对端失败: %v", err)
	}
	t.Cleanup(br.Stop)
	return br
}

// 竖切最短路：Call 发出 → 假对端应答 → 按 id 对上 → 结果解得回来。
func TestPingRoundTrip(t *testing.T) {
	br := newTestBridge(t, "ping", Options{})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	ping, err := br.Ping(ctx)
	if err != nil {
		t.Fatalf("Ping 失败: %v", err)
	}
	if !ping.OK || ping.Model != "fake-model" || ping.DefaultChannel != "fake" {
		t.Fatalf("Ping 回读不一致: %+v", ping)
	}
	if br.PID() <= 0 {
		t.Fatalf("子进程 PID 应该拿得到（健康组件要显示它）")
	}
}

// 流式语义（merge 方案 §3.2.3）：通知帧先于收尾 response 到达、按序、req_id 对得上。
//
// 对端实现换语言、帧格式换载体，这条约定都不许变 —— 它是对话"打字机效果"的地基。
// （req_id 归属语义：带 req_id 的通知只进所属调用的 onNotify，不进全局。）
func TestNotificationsBeforeResponse(t *testing.T) {
	type notice struct {
		method string
		reqID  int64
		delta  string
	}
	var (
		mu        sync.Mutex
		gotOrder  []notice
		globalGot []string
	)
	br := newTestBridge(t, "chunks", Options{
		Notify: func(method string, params json.RawMessage) {
			mu.Lock()
			globalGot = append(globalGot, method)
			mu.Unlock()
		},
	})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	raw, err := br.CallStreaming(ctx, "llm.chat", map[string]string{"prompt": "hi"},
		func(method string, params json.RawMessage) {
			var p struct {
				ReqID int64  `json:"req_id"`
				Delta string `json:"delta"`
			}
			_ = json.Unmarshal(params, &p)
			mu.Lock()
			gotOrder = append(gotOrder, notice{method, p.ReqID, p.Delta})
			mu.Unlock()
		})
	if err != nil {
		t.Fatalf("Call 失败: %v", err)
	}
	var result struct {
		FinishReason string `json:"finish_reason"`
	}
	if json.Unmarshal(raw, &result) != nil || result.FinishReason != "stop" {
		t.Fatalf("收尾 result 不对: %s", raw)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(gotOrder) != 2 {
		t.Fatalf("应收到 2 帧通知，实际 %d", len(gotOrder))
	}
	if gotOrder[0].method != "llm.chunk" || gotOrder[0].delta != "第一段" ||
		gotOrder[1].delta != "第二段" {
		t.Fatalf("通知应按序到达: %+v", gotOrder)
	}
	if gotOrder[0].reqID != gotOrder[1].reqID {
		t.Fatalf("同一请求的通知 req_id 应一致: %+v", gotOrder)
	}
	if len(globalGot) != 0 {
		t.Fatalf("带 req_id 的通知不该落全局回调: %v", globalGot)
	}
}

// 取消帧（10-27 bug 审查 #7）：核心放弃等待（ctx 取消）必须给 AI 进程发
// cancel 通知 —— 否则对面的 handler 继续烧 token、继续经 tool.invoke 真建
// 任务。判据：假对端收下请求不回 → Call 被 ctx 打断 → 假对端必须**亲眼**
// 收到 req_id 对得上的取消帧（probe 应答带回）。
func TestCallCancelSendsCancelFrame(t *testing.T) {
	br := newTestBridge(t, "cancel-frame", Options{})

	ctx, cancel := context.WithCancel(context.Background())
	go func() {
		time.Sleep(100 * time.Millisecond)
		cancel()
	}()
	if _, err := br.Call(ctx, "slow", map[string]any{}); err == nil {
		t.Fatal("ctx 已取消，Call 必须失败")
	}
	raw, err := br.Call(context.Background(), "probe", map[string]any{})
	if err != nil {
		t.Fatalf("probe 应答收不回来：%v", err)
	}
	var got struct {
		GotCancel bool `json:"got_cancel"`
	}
	if json.Unmarshal(raw, &got) != nil || !got.GotCancel {
		t.Fatalf("对端应收到 req_id 对得上的取消帧，实际 %s", raw)
	}
}

func TestPeerCancelNotificationCancelsInboundDispatchContext(t *testing.T) {
	ctxDone := make(chan string, 1)
	br := newTestBridge(t, "inbound-cancel", Options{
		DispatchContext: func(ctx context.Context, method string, _ json.RawMessage) (any, *RPCError) {
			<-ctx.Done()
			ctxDone <- method
			return nil, &RPCError{Code: CodeInternalError, Message: "已按取消帧停手"}
		},
	})

	select {
	case method := <-ctxDone:
		if method != "capability.invoke" {
			t.Fatalf("取消的应是对端能力请求，实际 %q", method)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("收到对端 cancel 通知后，DispatchContext 的上下文没有被取消")
	}
	select {
	case <-br.Done():
		t.Fatal("取消单次请求不应关闭整条专线")
	default:
	}
}

// 验收红线（merge 方案阶段⑤）：对端死了，挂起的调用要**立刻**收到诚实错误，
// 绝不能永远转圈 —— "看起来卡死"是最容易被当成软件坏了的表现。
func TestPeerDeathFailsCallImmediately(t *testing.T) {
	br := newTestBridge(t, "die-immediately", Options{})

	<-br.Done() // 进程已退（模式决定它秒退）

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	start := time.Now()
	_, err := br.Ping(ctx)
	elapsed := time.Since(start)
	if err == nil {
		t.Fatalf("对端已死，Ping 必须失败")
	}
	if !strings.Contains(err.Error(), "退出") {
		t.Fatalf("错误要如实说进程退出了，实际: %v", err)
	}
	if elapsed > time.Second {
		t.Fatalf("对端已死还等了 %v —— 卡死正是要消灭的表现", elapsed)
	}
}

// 读到请求但不应答就死：挂起中的 Call 同样要被收线（finish 会给所有 pending 发诚实错误）。
func TestPeerDeathMidCallFails(t *testing.T) {
	br := newTestBridge(t, "die-after-read", Options{})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := br.Call(ctx, "llm.chat", nil); err == nil {
		t.Fatalf("对端不应答就死，Call 必须失败")
	}
	select {
	case <-br.Done():
	default:
		t.Fatalf("对端死后 Done 应当关闭（所有 pending 都要被收线）")
	}
}

// 对端说出格的话（不是帧协议的字节）：整条线作废，而不是硬着头皮猜。
func TestGarbageBreaksLine(t *testing.T) {
	br := newTestBridge(t, "garbage", Options{})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if _, err := br.Ping(ctx); err == nil {
		t.Fatalf("对端输出毁坏帧边界，Ping 必须失败")
	}
	select {
	case <-br.Done():
	case <-time.After(5 * time.Second):
		t.Fatalf("协议故障后 Done 应当关闭（断线重连是 supervisor 的职责）")
	}
}

// 反向用例 + 白名单闸门：Python 调 tool.invoke（当前不在白名单）→
// Go 的拒绝原文能原样回到对端 —— fail-closed 要**说人话**，不是静默。
func TestWhitelistRejectsPeerWriteMethods(t *testing.T) {
	br := newTestBridge(t, "call-core", Options{Dispatch: DispatchPeerRequest})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	raw, err := br.Call(ctx, "health.ping", nil)
	if err != nil {
		t.Fatalf("Call 失败: %v", err)
	}
	var result struct {
		CoreSaid string `json:"core_said"`
	}
	if json.Unmarshal(raw, &result) != nil {
		t.Fatalf("result 形状不对: %s", raw)
	}
	for _, want := range []string{"project.delete", "白名单", "fail-closed"} {
		if !strings.Contains(result.CoreSaid, want) {
			t.Fatalf("拒绝理由应包含 %q，实际: %s", want, result.CoreSaid)
		}
	}
}

// ------------------------------------------------------------------ Supervisor

// 假对端路径：supervisor 测试不依赖 Python —— cmdFactory 直接造假对端进程。
func TestSupervisorReadyAndReport(t *testing.T) {
	s := NewSupervisor(Config{PythonBin: "unused"})
	s.cmdFactory = func() *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run", `^TestFakePeerPlaceholder$`)
		cmd.Env = append(os.Environ(), "AI_BRIDGE_FAKE_PEER=ping")
		return cmd
	}
	s.Start()
	t.Cleanup(s.Stop)

	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		if st := s.Status(); st.State == StateReady {
			if st.Model != "fake-model" || st.PID <= 0 {
				t.Fatalf("ready 状态应带模型名与 PID: %+v", st)
			}
			// 运行期探活也走一遍（健康组件的口径与它一致）
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			ping, err := s.Ping(ctx)
			if err != nil || !ping.OK {
				t.Fatalf("ready 状态下 Ping 应成功: %v", err)
			}
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("10 秒内没进 ready 状态: %+v", s.Status())
}

// 验收红线：进程崩了要退避重启；连续失败封顶进 degraded（AI 降级），
// 且降级**不是错误**——核心本体照常，健康组件如实说。
func TestSupervisorRestartsThenDegrades(t *testing.T) {
	s := NewSupervisor(Config{PythonBin: "unused", Backoff: 30 * time.Millisecond})
	s.cmdFactory = func() *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run", `^TestFakePeerPlaceholder$`)
		cmd.Env = append(os.Environ(), "AI_BRIDGE_FAKE_PEER=die-immediately")
		return cmd
	}
	s.Start()
	t.Cleanup(s.Stop)

	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		if st := s.Status(); st.State == StateDegraded {
			if !strings.Contains(st.LastError, "连续") {
				t.Fatalf("降级原因要说清连续失败: %s", st.LastError)
			}
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("15 秒内没进 degraded: %+v", s.Status())
}

// 崩溃后能自己爬起来：ping-then-die 对端每活一轮就死，监督者应反复拉起（PID 会变）。
func TestSupervisorRestartsAfterCrash(t *testing.T) {
	s := NewSupervisor(Config{PythonBin: "unused", Backoff: 20 * time.Millisecond})
	s.cmdFactory = func() *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run", `^TestFakePeerPlaceholder$`)
		cmd.Env = append(os.Environ(), "AI_BRIDGE_FAKE_PEER=ping-die")
		return cmd
	}
	s.Start()
	t.Cleanup(s.Stop)

	firstPID := 0
	restarts := 0
	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		st := s.Status()
		if st.State == StateReady {
			if firstPID == 0 {
				firstPID = st.PID
				continue
			}
			if st.PID != firstPID {
				restarts++
				if restarts >= 1 {
					return // 换了进程 = 重启真的发生了
				}
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("15 秒内没观察到崩溃重启（firstPID=%d）", firstPID)
}

// 未配置 Python：进 not_configured，不报错不拦启动（AI 是增强件不是前置条件）。
func TestSupervisorNotConfigured(t *testing.T) {
	s := NewSupervisor(Config{PythonBin: ""})
	s.Start()
	t.Cleanup(s.Stop)

	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if st := s.Status(); st.State == StateNotConfigured {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("应进 not_configured 状态: %+v", s.Status())
}

// 状态沿回调（★ 2026-10-26 通知接真）：监视循环的每次真状态变化都要报给
// OnStateChange（from ≠ to 才报、锁外调）。ping-die 对端每活一轮就死，
// 应观察到「ready→restarting（进程退出）」与「restarting→ready（恢复）」两类沿；
// 「启动失败」类沿（starting→restarting）也会出现，但由接线处取舍 —— 这里只钉
// 监督者**如实报沿**这件事本身。
func TestSupervisorStateEdgesNotify(t *testing.T) {
	var (
		mu    sync.Mutex
		edges [][2]State
	)
	s := NewSupervisor(Config{
		PythonBin: "unused",
		Backoff:   20 * time.Millisecond,
		OnStateChange: func(from, to State, st Status) {
			mu.Lock()
			edges = append(edges, [2]State{from, to})
			mu.Unlock()
		},
	})
	s.cmdFactory = func() *exec.Cmd {
		cmd := exec.Command(os.Args[0], "-test.run", `^TestFakePeerPlaceholder$`)
		cmd.Env = append(os.Environ(), "AI_BRIDGE_FAKE_PEER=ping-die")
		return cmd
	}
	s.Start()
	t.Cleanup(s.Stop)

	sawExit, sawRestore := false, false
	deadline := time.Now().Add(15 * time.Second)
	for time.Now().Before(deadline) {
		mu.Lock()
		for _, e := range edges {
			if e == [2]State{StateReady, StateRestarting} {
				sawExit = true
			}
			if e == [2]State{StateRestarting, StateReady} {
				sawRestore = true
			}
		}
		mu.Unlock()
		if sawExit && sawRestore {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("15 秒内没观察齐两类状态沿（退出=%v 恢复=%v，已见 %v）",
		sawExit, sawRestore, edges)
}

// 流式路由：CallStreaming 的通知按 req_id 认领 —— 增量不会串台
// （merge 方案 §3.2.3 的"严格配对"）。chat-simple 对端推两帧增量后收尾。
func TestCallStreamingRoutesByReqID(t *testing.T) {
	br := newTestBridge(t, "chat-simple", Options{})

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	var (
		mu        sync.Mutex
		gotDeltas []string
	)
	raw, err := br.CallStreaming(ctx, "llm.chat", map[string]string{"q": "hi"},
		func(method string, params json.RawMessage) {
			var p struct {
				Delta string `json:"delta"`
			}
			_ = json.Unmarshal(params, &p)
			mu.Lock()
			gotDeltas = append(gotDeltas, p.Delta)
			mu.Unlock()
		})
	if err != nil {
		t.Fatalf("CallStreaming 失败: %v", err)
	}
	if !strings.Contains(string(raw), "当前项目共有 3 个资产。") {
		t.Fatalf("最终结果应含完整文本: %s", raw)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(gotDeltas) != 2 || gotDeltas[0] != "当前项目" {
		t.Fatalf("本调用的增量应按序认领: %v", gotDeltas)
	}
}
