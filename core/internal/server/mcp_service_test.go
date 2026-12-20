package server

import (
	"context"
	"net"
	"strconv"
	"strings"
	"testing"

	"google.golang.org/grpc/codes"
	grpcstatus "google.golang.org/grpc/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/mcp"
)

// 一句话说明这批断言在挡什么：
//
//	控制面（proto/core/v1/mcp.proto）是**界面唯一的信息来源**。它一旦说谎，
//	界面就会用错的方式骗人 —— 把"没装配"显示成"未启用"、把"已退回旧端口"
//	显示成"改成功了"、把"没连上"显示成"你把它关了"。所以这里逐条钉住
//	"核心说了什么"与"核心实际是什么"必须一致。

// —— 装配一个小工具：真实 Store（走 harness）+ 真实 MCP 句柄（**不启动**）。

type mcpHarness struct {
	svc  mcpServiceServer
	h    *harness
	raw  *mcp.Service
	ctx  context.Context
	temp string
}

func newMcpHarness(t *testing.T) *mcpHarness {
	t.Helper()
	h := newHarness(t)
	raw := mcp.New(mcp.Config{
		DataRoot: h.deps.Cfg.DataRoot,
		Port:     0, // 0 = 交给 New 归一到出厂默认，顺便验"默认端口"这条
		Version:  "test",
	})
	t.Cleanup(func() { _ = raw.Stop(context.Background()) })

	deps := h.deps
	deps.Mcp = raw
	return &mcpHarness{
		svc:  mcpServiceServer{deps: deps},
		h:    h,
		raw:  raw,
		ctx:  context.Background(),
		temp: h.deps.Cfg.DataRoot,
	}
}

// freePort 借一个当前空闲的高位端口（改端口的用例要用）。
//
// 只是"借"：拿到号就立刻关掉，之后由 MCP 服务去真监听。理论上有被抢占的
// 窗口，但这是测试环境里唯一能拿到"确定可用"端口号的办法；真被占了，
// 用例会失败而不是静默通过 —— 失败是对的，不许把它包装成能容忍。
func freePort(t *testing.T) int {
	t.Helper()
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("借端口失败: %v", err)
	}
	port := lis.Addr().(*net.TCPAddr).Port
	_ = lis.Close()
	return port
}

func (m *mcpHarness) setting(t *testing.T, key string) string {
	t.Helper()
	return m.h.store.GetSettingWithDefault(m.ctx, key, "")
}

// ① 未装配时**如实说没装配**，不许返回一个"看起来正常"的零值状态。
//
// 走真 gRPC（不是直调方法）：这样连"服务有没有注册进 gRPC"一起验了。
// 若哪天接线漏了 `Deps.Mcp`，界面会看到"未启用"而不是"内部缺失" ——
// 使用者会一直点开关，永远开不起来，且找不到原因。
func TestMcpServiceNotWiredReportsInternal(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	_, err := pb.NewMcpServiceClient(conn).GetMcpStatus(
		context.Background(), &pb.GetMcpStatusRequest{})
	if err == nil {
		t.Fatal("核心没装配 MCP 服务时必须报错，不许回一个假状态")
	}
	if code := grpcstatus.Code(err); code != codes.Internal {
		t.Fatalf("应是 Internal（内部接线缺失），实际 %v", code)
	}
	if !strings.Contains(err.Error(), "未装配") {
		t.Fatalf("错误正文应说清「未装配」，实际 %q", err.Error())
	}
}

// ② 核心启动后默认是**关闭**的（方案 §6 / D-7），且端口来自出厂默认。
func TestMcpStatusDefaultsToStopped(t *testing.T) {
	m := newMcpHarness(t)

	resp, err := m.svc.GetMcpStatus(m.ctx, &pb.GetMcpStatusRequest{})
	if err != nil {
		t.Fatalf("取状态失败: %v", err)
	}
	st := resp.GetMcp()
	if st.GetState() != "stopped" {
		t.Fatalf("核心启动后必须是 stopped，实际 %q", st.GetState())
	}
	if st.GetEnabled() || st.GetListening() {
		t.Fatal("stopped 时 enabled / listening 必须都是 false")
	}
	if st.GetPort() != int32(mcp.DefaultPort) {
		t.Fatalf("没配过时端口应是出厂默认 %d，实际 %d", mcp.DefaultPort, st.GetPort())
	}
	if !strings.Contains(st.GetEndpoint(), strconv.Itoa(mcp.DefaultPort)) {
		t.Fatalf("端点应由端口派生，实际 %q", st.GetEndpoint())
	}
	if st.GetToken() != "" || st.GetTokenMasked() != "" {
		t.Fatal("没运行就不许给令牌 —— 会给使用者「现在就能用」的错觉")
	}
	// 工具清单**不看状态、也不看档位**：未启用时界面也要能预告"开了以后有哪些"，
	// 且 B 档要留在清单里供界面**灰化**展示（2026-10-18 口径）。
	if got := len(st.GetTools()); got != 9 {
		t.Fatalf("应恒为 9 个工具（A 7 + B 2），实际 %d", got)
	}
	if st.GetProtocolVersion() != mcp.ProtocolVersion {
		t.Fatalf("协议版本必须与核心常量一致，实际 %q", st.GetProtocolVersion())
	}
}

// ③ 开关 + 高危档：开启后有令牌；勾高危后清单从 7 变 9；关掉回到 7；关闭服务后令牌收回。
func TestMcpEnableTokenAndHighRisk(t *testing.T) {
	m := newMcpHarness(t)

	// 先挪到一个确定空闲的端口，避免 9701 在开发机上被占。
	if resp := m.mustPort(t, freePort(t)); resp.GetStatus().GetCode() != "" {
		t.Fatalf("改端口失败: %s", resp.GetStatus().GetMessage())
	}

	on, err := m.svc.SetMcpEnabled(m.ctx, &pb.SetMcpEnabledRequest{Enabled: true})
	if err != nil {
		t.Fatalf("开启失败: %v", err)
	}
	if code := on.GetStatus().GetCode(); code != "" {
		t.Fatalf("开启返回错误 [%s] %s", code, on.GetStatus().GetMessage())
	}
	st := on.GetMcp()
	if st.GetState() != "running" || !st.GetListening() || !st.GetEnabled() {
		t.Fatalf("开启后应 running/listening/enabled，实际 %q listen=%v enabled=%v",
			st.GetState(), st.GetListening(), st.GetEnabled())
	}
	if st.GetToken() == "" || st.GetTokenMasked() == "" {
		t.Fatal("运行中必须给令牌与掩码（界面要「复制令牌」）")
	}
	if strings.Contains(st.GetTokenMasked(), st.GetToken()) {
		t.Fatal("掩码里不该含明文")
	}
	// 状态里的工具清单**恒为 9 个**（B 档也在，界面据此灰化）；
	// 是否"当前可用"由 high_risk_allowed 表达，不由清单长度表达。
	if got := len(st.GetTools()); got != 9 {
		t.Fatalf("应恒为 9 个工具（含未开启的 B 档），实际 %d", got)
	}
	if st.GetHighRiskAllowed() {
		t.Fatal("默认不该允许高危")
	}

	hi, err := m.svc.SetMcpHighRiskAllowed(m.ctx,
		&pb.SetMcpHighRiskAllowedRequest{Allowed: true})
	if err != nil {
		t.Fatalf("勾高危失败: %v", err)
	}
	if !hi.GetMcp().GetHighRiskAllowed() {
		t.Fatal("勾了高危，状态里必须如实为 true")
	}
	if got := len(hi.GetMcp().GetTools()); got != 9 {
		t.Fatalf("勾高危后应有 9 个工具（A 7 + B 2），实际 %d", got)
	}

	back, err := m.svc.SetMcpHighRiskAllowed(m.ctx,
		&pb.SetMcpHighRiskAllowedRequest{Allowed: false})
	if err != nil {
		t.Fatalf("取消高危失败: %v", err)
	}
	if got := len(back.GetMcp().GetTools()); got != 9 {
		t.Fatalf("取消高危后清单仍是 9 个（B 档留作灰化展示），实际 %d", got)
	}
	if back.GetMcp().GetHighRiskAllowed() {
		t.Fatal("取消高危后状态必须标回 false")
	}

	off, err := m.svc.SetMcpEnabled(m.ctx, &pb.SetMcpEnabledRequest{Enabled: false})
	if err != nil {
		t.Fatalf("关闭失败: %v", err)
	}
	if off.GetMcp().GetState() != "stopped" {
		t.Fatalf("关闭后应 stopped，实际 %q", off.GetMcp().GetState())
	}
	if off.GetMcp().GetToken() != "" {
		t.Fatal("关闭后不许再给令牌")
	}
}

// ④ 端口：**只有真换成才落库**。
//
// 这条挡的是"界面写 9801、库里是 9701"的分叉 —— 下次重启回到 9701，
// 使用者会认为"改了没生效"，而其实是他改的那次本来就没成功。
func TestMcpPortPersistsOnlyWhenApplied(t *testing.T) {
	m := newMcpHarness(t)

	good := freePort(t)
	resp := m.mustPort(t, good)
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("改到空闲端口应成功，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if got := m.setting(t, mcp.SettingKeyPort); got != strconv.Itoa(good) {
		t.Fatalf("成功后应落库 %d，实际 %q", good, got)
	}
	if resp.GetMcp().GetPort() != int32(good) {
		t.Fatalf("状态里的端口应同步，实际 %d", resp.GetMcp().GetPort())
	}
	if !strings.Contains(resp.GetMcp().GetEndpoint(), strconv.Itoa(good)) {
		t.Fatalf("端点应跟着端口变，实际 %q", resp.GetMcp().GetEndpoint())
	}

	// 非法端口（低于 1024）：请求被拒，**库里必须还是上一个好值**。
	bad := m.mustPort(t, 80)
	if code := bad.GetStatus().GetCode(); code == "" {
		t.Fatal("80 端口应被拒（1024 以下要特权，核心不许静默接受）")
	}
	if bad.GetStatus().GetMessage() == "" {
		t.Fatal("拒绝必须给一句人话原因")
	}
	if got := m.setting(t, mcp.SettingKeyPort); got != strconv.Itoa(good) {
		t.Fatalf("改失败时库里必须保持旧值 %d，实际 %q（会与界面分叉）", good, got)
	}
}

// ⑤ 令牌重生成：换出来的新令牌必须真的生效，且与旧的**不一样**。
func TestMcpRegenerateTokenRotates(t *testing.T) {
	m := newMcpHarness(t)

	if resp := m.mustPort(t, freePort(t)); resp.GetStatus().GetCode() != "" {
		t.Fatalf("改端口失败: %s", resp.GetStatus().GetMessage())
	}
	on, err := m.svc.SetMcpEnabled(m.ctx, &pb.SetMcpEnabledRequest{Enabled: true})
	if err != nil || on.GetStatus().GetCode() != "" {
		t.Fatalf("开启失败: %v / %s", err, on.GetStatus().GetMessage())
	}
	first := on.GetMcp().GetToken()

	rotated, err := m.svc.RegenerateMcpToken(m.ctx, &pb.RegenerateMcpTokenRequest{})
	if err != nil {
		t.Fatalf("重生成失败: %v", err)
	}
	second := rotated.GetMcp().GetToken()
	if second == "" {
		t.Fatal("重生成后必须给新令牌")
	}
	if second == first {
		t.Fatal("重生成后令牌没变 —— 那这个按钮是假的")
	}
	// 新令牌必须真的被服务在用：再取一次状态，拿到的是新的那把。
	again, _ := m.svc.GetMcpStatus(m.ctx, &pb.GetMcpStatusRequest{})
	if again.GetMcp().GetToken() != second {
		t.Fatal("重生成后状态里的令牌应与返回的新令牌一致")
	}
}

// ⑥ 说明书：能取到、写明端点与协议版本、**不含令牌**。
func TestMcpDocOmitsToken(t *testing.T) {
	m := newMcpHarness(t)

	if resp := m.mustPort(t, freePort(t)); resp.GetStatus().GetCode() != "" {
		t.Fatalf("改端口失败: %s", resp.GetStatus().GetMessage())
	}
	on, err := m.svc.SetMcpEnabled(m.ctx, &pb.SetMcpEnabledRequest{Enabled: true})
	if err != nil || on.GetStatus().GetCode() != "" {
		t.Fatalf("开启失败: %v / %s", err, on.GetStatus().GetMessage())
	}
	token := on.GetMcp().GetToken()
	endpoint := on.GetMcp().GetEndpoint()

	doc, err := m.svc.GetMcpDoc(m.ctx, &pb.GetMcpDocRequest{})
	if err != nil {
		t.Fatalf("取说明书失败: %v", err)
	}
	if doc.GetStatus().GetCode() != "" {
		t.Fatalf("取说明书返回错误: %s", doc.GetStatus().GetMessage())
	}
	if !strings.Contains(doc.GetDoc(), endpoint) {
		t.Fatal("说明书里应含当前端点（从状态派生，不许写死）")
	}
	if !strings.Contains(doc.GetDoc(), mcp.ProtocolVersion) {
		t.Fatal("说明书里应含协议版本")
	}
	if strings.Contains(doc.GetDoc(), token) {
		t.Fatal("说明书里出现了令牌全文 —— A-12 破了")
	}
	if doc.GetSuggestedName() == "" || strings.ContainsAny(doc.GetSuggestedName(), `/\`) {
		t.Fatalf("建议文件名应非空且不含路径分隔符，实际 %q", doc.GetSuggestedName())
	}
}

func (m *mcpHarness) mustPort(t *testing.T, port int) *pb.SetMcpPortResponse {
	t.Helper()
	resp, err := m.svc.SetMcpPort(m.ctx, &pb.SetMcpPortRequest{Port: int32(port)})
	if err != nil {
		t.Fatalf("改端口调用本身失败: %v", err)
	}
	return resp
}
