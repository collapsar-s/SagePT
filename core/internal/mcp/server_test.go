package mcp

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"
	"testing"
	"time"
)

// freePort 找一个当前空闲的端口。
//
// 为什么不用 0（系统分配）：方案 §8 明确端口范围 1024–65535，**0 不是合法配置**。
// 测试若靠 0 通过，就等于在测一条生产上不存在的路径。
// 拿到端口后立刻释放，理论上存在被抢的窗口 —— 所以调用方都允许重试。
func freePort(t *testing.T) int {
	t.Helper()
	for i := 0; i < 20; i++ {
		l, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			continue
		}
		port := l.Addr().(*net.TCPAddr).Port
		_ = l.Close()
		if port >= MinPort {
			return port
		}
	}
	t.Fatal("找不到空闲端口")
	return 0
}

func newTestService(t *testing.T, port int) *Service {
	t.Helper()
	return New(Config{DataRoot: t.TempDir(), Port: port, Version: "test"})
}

func startService(t *testing.T, s *Service) {
	t.Helper()
	if err := s.Start(context.Background()); err != nil {
		t.Fatalf("启动失败: %v", err)
	}
	t.Cleanup(func() { _ = s.Stop(context.Background()) })
}

// dialable 判断端口上有没有人在听（用真实拨号，不看状态字段）。
func dialable(port int) bool {
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(ListenHost, strconv.Itoa(port)), 300*time.Millisecond)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

func postJSON(t *testing.T, port int, body, token string) (int, string) {
	t.Helper()
	url := Endpoint(port)
	req, err := http.NewRequest(http.MethodPost, url, strings.NewReader(body))
	if err != nil {
		t.Fatalf("构造请求失败: %v", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	client := &http.Client{Timeout: 5 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatalf("请求失败: %v", err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(b)
}

const initializeBody = `{"jsonrpc":"2.0","id":1,"method":"initialize",` +
	`"params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"probe","version":"1.0"}}}`

// 核心启动一律 stopped：**不监听任何端口**是最硬的"不暴露"（方案 §6 / D-7）。
func TestNewServiceStartsStopped(t *testing.T) {
	port := freePort(t)
	s := newTestService(t, port)
	st := s.Status()
	if st.State != StateStopped {
		t.Fatalf("初始状态应为 stopped，实际 %s", st.State)
	}
	if st.Listening {
		t.Fatal("未启动时不该处于监听状态")
	}
	if dialable(port) {
		t.Fatal("未启动时端口上不该有人在听")
	}
	// 端点仍然给出来（派生自端口），使用者可以先把客户端配置抄好。
	if st.Endpoint != Endpoint(port) {
		t.Fatalf("端点应由端口派生，实际 %q", st.Endpoint)
	}
	if st.Token != "" {
		t.Fatal("未运行不该给令牌明文")
	}
}

// 起得来、停得掉，且**真的是 MCP**（不是随便回个 200）。
func TestStartServesMCPAndStopClosesPort(t *testing.T) {
	port := freePort(t)
	s := newTestService(t, port)
	startService(t, s)

	if st := s.Status(); st.State != StateRunning || !st.Listening {
		t.Fatalf("启动后应为 running，实际 %+v", st)
	}
	tok := s.Status().Token
	if len(tok) != 64 {
		t.Fatalf("运行中应给出 64 位令牌，实际 %d 位", len(tok))
	}

	code, body := postJSON(t, port, initializeBody, tok)
	if code != http.StatusOK {
		t.Fatalf("initialize 应 200，实际 %d（%s）", code, body)
	}
	if !strings.Contains(body, `"sagept"`) {
		t.Fatalf("initialize 响应里应有 serverInfo.name=sagept，实际 %s", body)
	}

	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("停止失败: %v", err)
	}
	if st := s.Status(); st.State != StateStopped {
		t.Fatalf("停止后应为 stopped，实际 %s", st.State)
	}
	if dialable(port) {
		t.Fatal("停止后端口应关闭")
	}
	if s.Status().Token != "" {
		t.Fatal("停止后不该再给令牌明文")
	}
}

// A-9：只绑 127.0.0.1。断言落在**真实 listener 的地址**上，不看配置字段。
func TestListenAddressIsLoopbackOnly(t *testing.T) {
	s := newTestService(t, freePort(t))
	startService(t, s)

	s.mu.RLock()
	lis := s.lis
	s.mu.RUnlock()
	if lis == nil {
		t.Fatal("运行中应持有 listener")
	}
	addr, ok := lis.Addr().(*net.TCPAddr)
	if !ok {
		t.Fatalf("监听地址类型异常：%T", lis.Addr())
	}
	if !addr.IP.IsLoopback() || addr.IP.String() != ListenHost {
		t.Fatalf("只许监听 %s，实际 %s", ListenHost, addr.IP)
	}
}

// 没带令牌的 initialize 必须 401（真实端口上验一次，防止"单测里过了、接线时漏了"）。
func TestEndpointRejectsRequestWithoutToken(t *testing.T) {
	port := freePort(t)
	s := newTestService(t, port)
	startService(t, s)

	if code, _ := postJSON(t, port, initializeBody, ""); code != http.StatusUnauthorized {
		t.Fatalf("无令牌应 401，实际 %d", code)
	}
	if code, _ := postJSON(t, port, initializeBody, strings.Repeat("0", 64)); code != http.StatusUnauthorized {
		t.Fatalf("错令牌应 401，实际 %d", code)
	}
}

// 端口被占用时**只降级**：状态 failed + 说清是哪个端口，进程不受影响。
func TestStartReportsOccupiedPort(t *testing.T) {
	port := freePort(t)
	blocker, err := net.Listen("tcp", net.JoinHostPort(ListenHost, strconv.Itoa(port)))
	if err != nil {
		t.Skipf("占位监听失败，跳过：%v", err)
	}
	defer blocker.Close()

	s := newTestService(t, port)
	err = s.Start(context.Background())
	if err == nil {
		t.Fatal("端口被占用时启动应报错")
	}
	st := s.Status()
	if st.State != StateFailed {
		t.Fatalf("应为 failed，实际 %s", st.State)
	}
	if !strings.Contains(st.Error, strconv.Itoa(port)) {
		t.Fatalf("错误里应点名端口 %d，实际 %q", port, st.Error)
	}
	if st.Listening {
		t.Fatal("failed 状态不该报告在监听")
	}
}

// 没在跑时改端口：只记下来，下次开启生效（方案 §8）。
func TestSetPortWhileStoppedOnlyRecords(t *testing.T) {
	old := freePort(t)
	next := freePort(t)
	if old == next {
		t.Skip("两次取到同一端口，跳过")
	}
	s := newTestService(t, old)
	if err := s.SetPort(context.Background(), next); err != nil {
		t.Fatalf("改端口失败: %v", err)
	}
	st := s.Status()
	if st.Port != next {
		t.Fatalf("端口应记为 %d，实际 %d", next, st.Port)
	}
	if st.Endpoint != Endpoint(next) {
		t.Fatalf("端点应跟着端口变，实际 %q", st.Endpoint)
	}
	if st.State != StateStopped || st.Listening {
		t.Fatalf("没在跑时改端口不该启动服务，实际 %+v", st)
	}
	if dialable(next) {
		t.Fatal("改端口不该顺手把服务拉起来")
	}
}

// 运行中改端口：新端口接管、旧端口关闭，**令牌不跟着换**（换了就得重配客户端）。
func TestSetPortWhileRunningMovesListener(t *testing.T) {
	old := freePort(t)
	next := freePort(t)
	if old == next {
		t.Skip("两次取到同一端口，跳过")
	}
	s := newTestService(t, old)
	startService(t, s)
	tok := s.Status().Token

	if err := s.SetPort(context.Background(), next); err != nil {
		t.Fatalf("改端口失败: %v", err)
	}
	st := s.Status()
	if st.Port != next || st.State != StateRunning {
		t.Fatalf("应在新端口上运行，实际 %+v", st)
	}
	if !dialable(next) {
		t.Fatal("新端口应在监听")
	}
	if dialable(old) {
		t.Fatal("旧端口应已关闭")
	}
	if st.Token != tok {
		t.Fatal("改端口不该轮换令牌（否则用户每次改端口都要重配客户端）")
	}
	// 新端口上的门卫必须认新端口：用真实请求验一次（A-11 的接线级证据）。
	if code, _ := postJSON(t, next, initializeBody, tok); code != http.StatusOK {
		t.Fatalf("新端口应放行，实际 %d", code)
	}
}

// §8.1 第一种：新端口起不来、旧端口还能用 → 退回旧端口，状态 running + 提示。
func TestSetPortRollsBackWhenNewPortBusy(t *testing.T) {
	old := freePort(t)
	busy := freePort(t)
	if old == busy {
		t.Skip("两次取到同一端口，跳过")
	}
	blocker, err := net.Listen("tcp", net.JoinHostPort(ListenHost, strconv.Itoa(busy)))
	if err != nil {
		t.Skipf("占位监听失败，跳过：%v", err)
	}
	defer blocker.Close()

	s := newTestService(t, old)
	startService(t, s)

	if err := s.SetPort(context.Background(), busy); err == nil {
		t.Fatal("新端口被占用时应报错")
	}
	st := s.Status()
	if st.State != StateRunning || st.Port != old {
		t.Fatalf("应退回旧端口并保持运行，实际 %+v", st)
	}
	if !strings.Contains(st.Notice, "已退回") {
		t.Fatalf("应给出「已退回」提示，实际 %q", st.Notice)
	}
	if st.Error != "" {
		t.Fatalf("退回旧端口不是致命错误，Error 应为空，实际 %q", st.Error)
	}
	if !dialable(old) {
		t.Fatal("退回后旧端口应仍在监听")
	}
}

// §8.1 第二种：新端口起不来、旧端口**也**起不来 → failed 并说清"两个都不可用"。
// 这一条靠测试接缝制造"刚放开旧端口就被人抢走"的窗口。
func TestSetPortBothPortsBusyFailsLoudly(t *testing.T) {
	old := freePort(t)
	busy := freePort(t)
	if old == busy {
		t.Skip("两次取到同一端口，跳过")
	}
	blocker, err := net.Listen("tcp", net.JoinHostPort(ListenHost, strconv.Itoa(busy)))
	if err != nil {
		t.Skipf("占位监听失败，跳过：%v", err)
	}
	defer blocker.Close()

	s := newTestService(t, old)
	startService(t, s)

	// 从这一刻起，旧端口再绑一次就会失败 —— 模拟"回滚窗口被抢"。
	oldAddr := net.JoinHostPort(ListenHost, strconv.Itoa(old))
	s.bind = func(addr string) (net.Listener, error) {
		if addr == oldAddr {
			return nil, errors.New("address already in use")
		}
		return net.Listen("tcp", addr)
	}

	if err := s.SetPort(context.Background(), busy); err == nil {
		t.Fatal("两个端口都不可用时应报错")
	}
	st := s.Status()
	if st.State != StateFailed {
		t.Fatalf("应落到 failed（绝不假装在跑），实际 %s", st.State)
	}
	if !strings.Contains(st.Error, strconv.Itoa(busy)) || !strings.Contains(st.Error, strconv.Itoa(old)) {
		t.Fatalf("错误里应点名两个端口，实际 %q", st.Error)
	}
	if !strings.Contains(st.Error, "请手动选一个端口") {
		t.Fatalf("应告诉使用者下一步怎么做，实际 %q", st.Error)
	}
}

// 非法端口就地拒绝，**状态不变**（不许把正在跑的服务搞停）。
func TestSetPortRejectsOutOfRange(t *testing.T) {
	port := freePort(t)
	s := newTestService(t, port)
	startService(t, s)

	for _, bad := range []int{0, 80, 1023, 65536, 70000, -1} {
		if err := s.SetPort(context.Background(), bad); err == nil {
			t.Fatalf("端口 %d 应被拒绝", bad)
		}
	}
	st := s.Status()
	if st.State != StateRunning || st.Port != port {
		t.Fatalf("非法输入不该改变状态，实际 %+v", st)
	}
	if !dialable(port) {
		t.Fatal("非法输入不该把正在跑的服务停掉")
	}
}

// 停止幂等：没在跑时再 Stop 不该报错、不该改坏状态。
func TestStopIsIdempotent(t *testing.T) {
	s := newTestService(t, freePort(t))
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("未启动时 Stop 应无害，实际 %v", err)
	}
	startService(t, s)
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("第一次 Stop 失败: %v", err)
	}
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("第二次 Stop 应幂等，实际 %v", err)
	}
	if s.Status().State != StateStopped {
		t.Fatal("多次 Stop 后应停在 stopped")
	}
}

// 端口配置非法时归一到出厂默认，并**如实说明**（静默归一 = 使用者以为改了没生效）。
func TestNewNormalizesInvalidPort(t *testing.T) {
	s := New(Config{DataRoot: t.TempDir(), Port: 80, Version: "test"})
	st := s.Status()
	if st.Port != DefaultPort {
		t.Fatalf("非法端口应归一到 %d，实际 %d", DefaultPort, st.Port)
	}
	if !strings.Contains(st.Notice, "不合法") {
		t.Fatalf("应如实说明端口被归一，实际 %q", st.Notice)
	}

	// 没配过（0）是正常情况，不提示。
	s2 := New(Config{DataRoot: t.TempDir(), Version: "test"})
	if s2.Status().Port != DefaultPort || s2.Status().Notice != "" {
		t.Fatalf("未配置端口应静默用默认，实际 %+v", s2.Status())
	}
}

// 端点拼法只有一个出处：界面 / 复制配置 / 导出文档都调它。
func TestEndpointFormat(t *testing.T) {
	if got := Endpoint(9701); got != "http://127.0.0.1:9701/mcp" {
		t.Fatalf("端点格式不符，实际 %q", got)
	}
	if got := (&Service{port: 8123}).Endpoint(); got != "http://127.0.0.1:8123/mcp" {
		t.Fatalf("端点应由端口派生，实际 %q", got)
	}
}

// 真实 HTTP 上验一遍 `tools/list` 与 `tools/call`（不只是直接调 handler）。
//
// 为什么还要这一条：handler 单测绕过了 SDK 的协议层与 JSON 编解码 ——
// 那正是本项目栽过的地方（"单测里过了、真子进程一跑就死"）。这条走完整链路：
// HTTP → 门卫 → SDK 解析 → handler → 回包。
func TestHTTPToolsListAndCall(t *testing.T) {
	port := freePort(t)
	s := New(Config{DataRoot: t.TempDir(), Port: port, Version: "test",
		Invoker: &fakeInvoker{result: InvokeResult{TaskID: "t-1", Status: "succeeded", Total: 0}}})
	startService(t, s)
	tok := s.Status().Token

	// tools/list：默认档位下应看到 7 个工具，且不含高危的两个。
	code, body := postJSON(t, port, `{"jsonrpc":"2.0","id":2,"method":"tools/list"}`, tok)
	if code != http.StatusOK {
		t.Fatalf("tools/list 应 200，实际 %d（%s）", code, body)
	}
	for _, want := range []string{`"port_scan"`, `"dns_records"`, `"content_discovery"`} {
		if !strings.Contains(body, want) {
			t.Fatalf("工具清单应含 %s，实际 %s", want, body)
		}
	}
	for _, banned := range []string{`"vuln_scan"`, `"port_scan_full"`} {
		if strings.Contains(body, banned) {
			t.Fatalf("高危工具 %s 默认不该出现在清单里，实际 %s", banned, body)
		}
	}

	// tools/call 缺 target：HTTP 200 + `isError: true`（不是协议错误，也不是 4xx）。
	call := `{"jsonrpc":"2.0","id":3,"method":"tools/call",` +
		`"params":{"name":"port_scan","arguments":{"project":"内部演练"}}}`
	code, body = postJSON(t, port, call, tok)
	if code != http.StatusOK {
		t.Fatalf("参数错误的 tools/call 应 200（业务错误走 isError），实际 %d（%s）", code, body)
	}
	if !strings.Contains(body, `"isError":true`) {
		t.Fatalf("缺参数应 isError=true，实际 %s", body)
	}
	if !strings.Contains(body, "target") {
		t.Fatalf("正文应点名缺 target，实际 %s", body)
	}
}

// 协议版本守卫：**本包宣告的 `ProtocolVersion` 必须被当前 SDK 接受**。
//
// 为什么需要它：SDK 把"最新支持的协议版本"放在**未导出**常量里
// （`mcp.latestProtocolVersion`），我们读不到，只能在自己这边写一个
// —— 写死就必然有"换 SDK 版本后忘了同步"的风险，而症状极隐蔽：
// 客户端连上来握手失败，看起来像"地址填错了"。
//
// 判据：拿 `ProtocolVersion` 原样当客户端版本去握手，服务端回的必须是**同一个**。
// SDK 一旦不再支持这个版本，它会回落到自己支持的版本（或直接拒绝）→ 这里变红，
// 提醒"先查 SDK 支持到哪个版本，再改 `mcp.go` 的常量"。
func TestProtocolVersionIsAcceptedBySDK(t *testing.T) {
	port := freePort(t)
	s := New(Config{DataRoot: t.TempDir(), Port: port, Version: "test", Invoker: &fakeInvoker{}})
	startService(t, s)
	tok := s.Status().Token

	// ⚠️ 客户端故意报一个**不存在的版本**：服务端这时会回它自己支持的最新版
	// —— 这就是"读到 SDK 最新版"的唯一办法（那个常量未导出）。
	// 若 SDK 升级后支持了更新的协议，这里回的就不再是 ProtocolVersion → 变红。
	body := `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{` +
		`"protocolVersion":"2099-01-01",` +
		`"capabilities":{},` +
		`"clientInfo":{"name":"sagept-test","version":"1.0"}}}`
	code, resp := postJSON(t, port, body, tok)
	if code != http.StatusOK {
		t.Fatalf("握手应 200，实际 %d（%s）", code, resp)
	}
	if !strings.Contains(resp, `"protocolVersion":"`+ProtocolVersion+`"`) {
		t.Fatalf("SDK 不再接受本项目宣告的协议版本 %q —— 换 SDK 时先查它支持到哪个版本，"+
			"再同步 mcp.go 的 ProtocolVersion。服务端应答：%s", ProtocolVersion, resp)
	}
}

// 打开高危档后，tools/list 必须真的多出那两个（A-13 的接线级证据）。
func TestHTTPToolsListReflectsHighRiskToggle(t *testing.T) {
	port := freePort(t)
	s := New(Config{DataRoot: t.TempDir(), Port: port, Version: "test", Invoker: &fakeInvoker{}})
	startService(t, s)
	tok := s.Status().Token

	s.SetHighRiskAllowed(true)
	code, body := postJSON(t, port, `{"jsonrpc":"2.0","id":2,"method":"tools/list"}`, tok)
	if code != http.StatusOK {
		t.Fatalf("tools/list 应 200，实际 %d", code)
	}
	for _, want := range []string{`"vuln_scan"`, `"port_scan_full"`} {
		if !strings.Contains(body, want) {
			t.Fatalf("打开高危后应含 %s，实际 %s", want, body)
		}
	}
}

// 令牌只在本进程首次启动时生成一次；关闭再开沿用同一把
// （否则每次开关都要重配客户端，且默认关闭时不会在磁盘上留密钥）。
func TestTokenRotatesOncePerProcess(t *testing.T) {
	port := freePort(t)
	s := newTestService(t, port)
	startService(t, s)
	first := s.Status().Token
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("停止失败: %v", err)
	}
	if err := s.Start(context.Background()); err != nil {
		t.Fatalf("再次启动失败: %v", err)
	}
	if second := s.Status().Token; second != first {
		t.Fatal("同一进程内关闭再开不该换令牌")
	}
	if _, err := fmt.Sscanf(first, "%x", new(string)); err != nil {
		t.Fatalf("令牌不是十六进制：%v", err)
	}
}

// 状态里必须能分出三种情况（2026-10-20）：从没人来 / 有人被挡在门外 / 有人连上了。
//
// 没有这一组时，「令牌填错」与「服务没人连」在界面上长得一模一样 ——
// 使用者会为了一个填错的令牌去反复重启服务。
func TestStatusReportsSeenAndRejected(t *testing.T) {
	port := freePort(t)
	s := New(Config{DataRoot: t.TempDir(), Port: port, Version: "test", Invoker: &fakeInvoker{}})
	startService(t, s)
	tok := s.Status().Token

	// ① 刚起来：三个痕迹都空，拒绝数 0。
	st := s.Status()
	if !st.LastSeen.IsZero() || !st.LastReject.IsZero() || st.RejectCount != 0 ||
		st.LastSeenClient != "" || st.LastRejectReason != "" {
		t.Fatalf("刚启动不该有任何接入痕迹，实际 %+v", st)
	}

	// ② 令牌错：记一次拒绝（原因 token），且**不算**"有人连上"。
	if code, _ := postJSON(t, port, `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`, "wrong-token"); code != http.StatusUnauthorized {
		t.Fatalf("令牌错应 401，实际 %d", code)
	}
	st = s.Status()
	if st.RejectCount != 1 || st.LastRejectReason != RejectReasonToken || st.LastReject.IsZero() {
		t.Fatalf("令牌错应记 1 次 token 拒绝，实际 %+v", st)
	}
	if !st.LastSeen.IsZero() {
		t.Fatal("被门卫拒掉的请求不算「连上了」——两个字段混用会让界面说错话")
	}

	// ③ 合法握手：记"连上了" + 对方自报的名字，拒绝数保持。
	body := `{"jsonrpc":"2.0","id":2,"method":"initialize","params":{` +
		`"protocolVersion":"` + ProtocolVersion + `","capabilities":{},` +
		`"clientInfo":{"name":"Claude Desktop","version":"1.0"}}}`
	if code, resp := postJSON(t, port, body, tok); code != http.StatusOK {
		t.Fatalf("合法握手应 200，实际 %d（%s）", code, resp)
	}
	st = s.Status()
	if st.LastSeen.IsZero() {
		t.Fatal("通过门卫的请求必须记「最近一次连上」")
	}
	if st.LastSeenClient != "Claude Desktop" {
		t.Fatalf("应记下对方自报的名字，实际 %q", st.LastSeenClient)
	}
	if st.RejectCount != 1 {
		t.Fatalf("成功请求不该清掉拒绝计数，实际 %d", st.RejectCount)
	}

	// ④ 重新启动（关掉再开）：痕迹清零 —— 上周的拒答不该挂在界面上。
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("停止失败：%v", err)
	}
	startService(t, s)
	st = s.Status()
	if st.RejectCount != 0 || !st.LastSeen.IsZero() || !st.LastReject.IsZero() {
		t.Fatalf("重新启动后痕迹应清零，实际 %+v", st)
	}
}

// 参数层 / 授权层拒绝也要记进状态（2026-10-20）。
//
// 关键点：**没有接 OnRejected 回调时也得记**。单测与未接总线的场景就是那样，
// 而"被拒"恰恰发生在这些环境里最需要排查。记录若放在 `onRejected == nil`
// 的 return 之后，这一组会全绿但界面上永远空白 —— 所以这里不传回调。
func TestStatusKeepsDenialWithoutCallback(t *testing.T) {
	port := freePort(t)
	s := New(Config{DataRoot: t.TempDir(), Port: port, Version: "test", Invoker: &fakeInvoker{}})
	startService(t, s)
	tok := s.Status().Token

	if st := s.Status(); !st.LastDenied.IsZero() || st.LastDeniedReason != "" {
		t.Fatalf("刚起服务不该有被拒记录，实际 %+v", st)
	}

	// 缺 target → 参数层拒绝（业务层根本没被调到）。
	body := `{"jsonrpc":"2.0","id":3,"method":"tools/call","params":` +
		`{"name":"port_scan","arguments":{"project":"某项目"}}}`
	if code, resp := postJSON(t, port, body, tok); code != http.StatusOK {
		t.Fatalf("工具调用应 200（拒绝放在 isError 里），实际 %d（%s）", code, resp)
	}

	st := s.Status()
	if st.LastDenied.IsZero() || st.LastDeniedReason == "" {
		t.Fatalf("参数层拒绝必须记进状态（与有没有回调无关），实际 %+v", st)
	}
	if st.LastDeniedTool != "port_scan" {
		t.Fatalf("应记下被拒的工具名，实际 %q", st.LastDeniedTool)
	}
	// 门卫那组不许被污染：这条请求是**通过**了门卫的。
	if st.RejectCount != 0 {
		t.Fatalf("通过门卫的请求不该记成被挡在门外，实际 %d 次", st.RejectCount)
	}

	// 重新启动要清零 —— 与门卫痕迹同口径，不让旧警报挂着。
	if err := s.Stop(context.Background()); err != nil {
		t.Fatalf("停止失败：%v", err)
	}
	startService(t, s)
	if st := s.Status(); !st.LastDenied.IsZero() || st.LastDeniedReason != "" {
		t.Fatalf("重启后被拒痕迹应清零，实际 %+v", st)
	}
}
