package server

// 对外 MCP 的**端到端**验收（方案 §36）：临时数据根 + 真核心 + 官方 SDK 客户端。
//
// # 这一批为什么必须单独有文件
//
// B1–B4 的断言大多是**进程内**的（直接调函数、或用手搓的 JSON 打 HTTP）。
// 它们证明"每个零件对"，证明不了"按真实客户端的方式连上来，整条链是通的"：
//   · 客户端会先 `initialize` 握手，再 `tools/list`、`tools/call`；
//   · 客户端会带 `Authorization: Bearer …`，也会因为 401/403 直接放弃；
//   · 客户端的 JSON 序列化与我们手搓的字符串不完全一样（少个字段就露）。
//
// 所以这里用 `go-sdk` 的**客户端**（不是服务端）走一遍，断言"外面真的能用"。
//
// # 这一批补的三条旧断言
//
// A-5（未授权工具不建任务）· A-8（令牌文件 0600 / 64 字符）· A-17（同 idem_key 同一条任务）。
// 再加一条**新口径**：任务行 `source` 必须是 `mcp`（界面据此显示「MCP 客户端」，
// 2026-10-17 所有者裁定 `mcp` 升为独立来源）。

import (
	"context"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"

	sdkmcp "github.com/modelcontextprotocol/go-sdk/mcp"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/storage"
)

// bearer 给每个请求补 Authorization 头 —— 真客户端就是这么干的。
type bearer struct {
	token string
	base  http.RoundTripper
}

func (b bearer) RoundTrip(r *http.Request) (*http.Response, error) {
	r2 := r.Clone(r.Context())
	r2.Header.Set("Authorization", "Bearer "+b.token)
	return b.base.RoundTrip(r2)
}

// resultText 拼出 `CallToolResult` 的正文（断言"人话里有没有那句话"用）。
func resultText(res *sdkmcp.CallToolResult) string {
	if res == nil {
		return ""
	}
	var b strings.Builder
	for _, c := range res.Content {
		if tc, ok := c.(*sdkmcp.TextContent); ok {
			b.WriteString(tc.Text)
		}
	}
	return b.String()
}

// e2eMCP 起一个**真正监听端口**的对外服务，并返回一个已经握手成功的 SDK 客户端会话。
func e2eMCP(t *testing.T, h *harness) (*mcp.Service, *sdkmcp.ClientSession) {
	t.Helper()

	// 借一个空闲端口：9701 在开发机上常见被占。
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("借端口失败: %v", err)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	_ = ln.Close()

	svc := mcp.New(mcp.Config{
		DataRoot: h.deps.Cfg.DataRoot,
		Port:     port,
		Version:  "test",
		Invoker:  NewMCPInvoker(h.deps),
	})
	t.Cleanup(func() { _ = svc.Stop(context.Background()) })
	if err := svc.Start(context.Background()); err != nil {
		t.Fatalf("对外服务起不来: %v", err)
	}
	st := svc.Status()
	if st.State != mcp.StateRunning || st.Token == "" {
		t.Fatalf("起服务后应 running 且有令牌，实际 %q token=%q", st.State, st.Token)
	}

	client := sdkmcp.NewClient(&sdkmcp.Implementation{
		Name: "sagept-e2e", Version: "1.0.0",
	}, nil)
	ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
	t.Cleanup(cancel)

	session, err := client.Connect(ctx, &sdkmcp.StreamableClientTransport{
		Endpoint: st.Endpoint,
		HTTPClient: &http.Client{
			Transport: bearer{token: st.Token, base: http.DefaultTransport},
		},
		// 官方客户端默认会再开一条 SSE 长连接收服务端主动消息；
		// 我们是"一问一答"，不开（与方案 §11 一致）。
		DisableStandaloneSSE: true,
	}, nil)
	if err != nil {
		t.Fatalf("SDK 客户端连不上（握手失败）：%v", err)
	}
	t.Cleanup(func() { _ = session.Close() })
	return svc, session
}

// 主链路：握手 → 列工具（7）→ 勾高危再列（9）→ 调工具真跑 → 拿到摘要与明细。
func TestMCPEndToEndWithRealClient(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "端到端项目")

	// 目标：本机开一个真端口，扫它才有"开放端口"这条结果。
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("起目标端口失败: %v", err)
	}
	defer ln.Close()
	openPort := ln.Addr().(*net.TCPAddr).Port

	svc, session := e2eMCP(t, h)

	// —— 握手：客户端从 initialize 拿到的是"我们"，不是某个静态字符串 ——
	init := session.InitializeResult()
	if init == nil || init.ServerInfo == nil || init.ServerInfo.Name != "sagept" {
		t.Fatalf("initialize 回的服务名不对：%+v", init)
	}
	if init.ProtocolVersion == "" {
		t.Fatal("initialize 必须带协议版本")
	}

	// —— 列工具：默认档位 7 个，高危两个不在 ——
	list, err := session.ListTools(context.Background(), nil)
	if err != nil {
		t.Fatalf("tools/list 失败: %v", err)
	}
	if len(list.Tools) != 7 {
		t.Fatalf("默认档位应有 7 个工具，实际 %d 个", len(list.Tools))
	}
	names := map[string]bool{}
	for _, tool := range list.Tools {
		names[tool.Name] = true
	}
	if !names["port_scan"] {
		t.Fatal("tools/list 里应有 port_scan")
	}
	for _, banned := range []string{"vuln_scan", "port_scan_full"} {
		if names[banned] {
			t.Fatalf("高危工具 %s 默认不该出现在 tools/list", banned)
		}
	}

	// —— 勾高危：客户端**重新列一次**就应该看到 9 个（A-13 的端到端证据）——
	svc.SetHighRiskAllowed(true)
	list2, err := session.ListTools(context.Background(), nil)
	if err != nil {
		t.Fatalf("勾高危后 tools/list 失败: %v", err)
	}
	if len(list2.Tools) != 9 {
		t.Fatalf("勾高危后应有 9 个工具，实际 %d 个", len(list2.Tools))
	}

	// —— 调工具：真建任务、真跑、跑完把摘要与明细带回来 ——
	call, err := session.CallTool(context.Background(), &sdkmcp.CallToolParams{
		Name: "port_scan",
		Arguments: map[string]any{
			"project": "端到端项目",
			"target":  "127.0.0.1",
			"ports":   []any{openPort},
		},
	})
	if err != nil {
		t.Fatalf("tools/call 失败: %v", err)
	}
	if call.IsError {
		t.Fatalf("正常调用不该是 isError：%s", toolText(call))
	}
	body := toolText(call)
	for _, want := range []string{`"task_id"`, `"status"`, `"items"`} {
		if !strings.Contains(body, want) {
			t.Fatalf("返回正文应含 %s，实际 %s", want, body)
		}
	}
	if !strings.Contains(body, strconv.Itoa(openPort)) {
		t.Fatalf("明细里应出现刚扫的那个端口 %d，实际 %s", openPort, body)
	}

	// —— 幂等（A-17）：同一个 idem_key 再发一次，拿回**同一条**任务，且不报错 ——
	firstID := jsonField(body, "task_id")
	again, err := session.CallTool(context.Background(), &sdkmcp.CallToolParams{
		Name: "port_scan",
		Arguments: map[string]any{
			"project":  "端到端项目",
			"target":   "127.0.0.1",
			"ports":    []any{openPort},
			"idem_key": "e2e-idem-1",
		},
	})
	if err != nil {
		t.Fatalf("带 idem_key 的第一次调用失败: %v", err)
	}
	secondID := jsonField(toolText(again), "task_id")
	if secondID == "" {
		t.Fatalf("带 idem_key 的调用应返回任务编号：%s", toolText(again))
	}
	repeat, err := session.CallTool(context.Background(), &sdkmcp.CallToolParams{
		Name: "port_scan",
		Arguments: map[string]any{
			"project":  "端到端项目",
			"target":   "127.0.0.1",
			"ports":    []any{openPort},
			"idem_key": "e2e-idem-1",
		},
	})
	if err != nil {
		t.Fatalf("同 idem_key 重发**不许报错**（幂等的定义）：%v", err)
	}
	if repeat.IsError {
		t.Fatalf("同 idem_key 重发不该是 isError：%s", toolText(repeat))
	}
	if got := jsonField(toolText(repeat), "task_id"); got != secondID {
		t.Fatalf("同 idem_key 应返回同一条任务（%s），实际 %s", secondID, got)
	}

	// —— 任务行：恰好 2 条（1 次普通 + 1 次幂等），来源都是 mcp ——
	list3, _, lerr := h.store.ListTasks(context.Background(),
		storage.TaskFilter{ProjectID: pidOf(t, h, "端到端项目"), Limit: 50})
	if lerr != nil {
		t.Fatalf("查任务失败: %s", lerr.Message)
	}
	if len(list3) != 2 {
		t.Fatalf("应恰好 2 条任务（幂等那次不该多建），实际 %d 条", len(list3))
	}
	for _, row := range list3 {
		if row.Source != "mcp" {
			t.Fatalf("MCP 建的任务 source 应为 mcp（界面据此显示「MCP 客户端」），实际 %q", row.Source)
		}
	}
	if firstID == "" {
		t.Fatal("第一次调用的返回里应带 task_id")
	}

	// —— 审计：actor 分得出来、链是 VALID ——
	recs, aerr := pb.NewAuditServiceClient(conn).QueryAuditLog(context.Background(),
		&pb.QueryAuditLogRequest{ProjectId: list3[0].ProjectID})
	if aerr != nil {
		t.Fatalf("查审计失败: %v", aerr)
	}
	var created int
	for _, r := range recs.GetRecords() {
		if r.GetEventType() != "task_created_intent" {
			continue
		}
		created++
		if r.GetActor() != "mcp-client" || r.GetSource() != "mcp" {
			t.Fatalf("建任务审计应为 actor=mcp-client / source=mcp，实际 actor=%q source=%q",
				r.GetActor(), r.GetSource())
		}
	}
	if created != 2 {
		t.Fatalf("应有 2 条 task_created_intent（幂等那次不新建），实际 %d 条", created)
	}

	ver, verr := h.auditLg.VerifyChain(context.Background(), 0)
	if verr != nil {
		t.Fatalf("校验审计链出错: %v", verr)
	}
	if ver.State != audit.StateValid {
		t.Fatalf("审计链应 VALID，实际 %q（%s）", ver.State, ver.Detail)
	}
}

// A-5：未授权 / 不存在的工具 —— 客户端收到的是错误，且**一条任务都不许建**。
func TestMCPEndToEndUnauthorizedToolCreatesNothing(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "越权项目")

	svc, session := e2eMCP(t, h)

	// 第一层：清单里就不许有它。**这一条才是授权闸门** ——
	// 而且必须**打开高危档之后**再列：`http_request` 本身是高危，
	// 默认档位下它不出现是因为"档位过滤"，不是因为"没授权"。
	// 只在默认档位验的话，把 `http_request` 加进 `exposed` 也照样绿 ——
	// 2026-10-17 反向对照实测抓到过这个假绿（补了"勾高危后再列"才红）。
	svc.SetHighRiskAllowed(true)
	list, err := session.ListTools(context.Background(), nil)
	if err != nil {
		t.Fatalf("tools/list 失败: %v", err)
	}
	if len(list.Tools) != 9 {
		t.Fatalf("勾高危后应是 9 个（A 档 7 + B 档 2），实际 %d 个", len(list.Tools))
	}
	for _, tool := range list.Tools {
		if tool.Name == "http_request" {
			t.Fatal("`http_request` 不在对外授权清单里（方案 §0.5 按「不放」落地），" +
				"打开高危档也不许出现在 tools/list")
		}
	}

	// 第二层：真去调它 —— 必须拿到**能照着做的** `isError` 人话，且一条任务都不许建。
	//
	// ⚠️ 2026-10-18 之前这里只要求"是错误就行"（协议错误也算过）。那是个宽松口径：
	// 客户端实际拿到的是 `unknown tool "vuln_scan"`，外部模型只会认为"没这个工具"，
	// **不知道该去界面开高危开关**（方案 §14 对授权层要求的是 `isError` + 人话）。
	// 现在 `mcp/unauthorized.go` 把这两种情况翻成人话，这里按新口径断言。
	svc.SetHighRiskAllowed(false)

	for _, c := range []struct{ tool, want string }{
		// 故意不对外（方案 §0.5）：高危档开不开都一样。
		{"http_request", "没有对外开放"},
		// 对外清单里有、但属高危且当前关着。
		{"vuln_scan", "允许高危工具"},
	} {
		res, err := session.CallTool(context.Background(), &sdkmcp.CallToolParams{
			Name:      c.tool,
			Arguments: map[string]any{"project": "越权项目", "target": "example.com"},
		})
		if err != nil {
			t.Fatalf("%s 应回 `isError` 人话，实际是协议错误：%v", c.tool, err)
		}
		if res == nil || !res.IsError {
			t.Fatalf("%s 必须被拒（isError=true），实际：%v", c.tool, res)
		}
		if text := resultText(res); !strings.Contains(text, c.want) {
			t.Fatalf("%s 的人话应含「%s」，实际正文：%q", c.tool, c.want, text)
		}
	}

	// 模型自己瞎编的工具名：**保留协议错误**。
	// 包装成"没授权"等于告诉它"名字是对的、只是没开"，它会一直试。
	if _, err := session.CallTool(context.Background(), &sdkmcp.CallToolParams{
		Name:      "not_a_tool_at_all",
		Arguments: map[string]any{"project": "越权项目", "target": "example.com"},
	}); err == nil {
		t.Fatal("不存在的工具名应保留协议错误，不能包装成授权问题")
	}

	tasks, _, lerr := h.store.ListTasks(context.Background(),
		storage.TaskFilter{ProjectID: pid, Limit: 50})
	if lerr != nil {
		t.Fatalf("查任务失败: %s", lerr.Message)
	}
	if len(tasks) != 0 {
		t.Fatalf("被拒的调用不许留下任务，实际 %d 条", len(tasks))
	}
}

// A-8：令牌文件权限 0600、内容 64 字符；**不进日志**（本包不写日志，故只验前三项）。
func TestMCPTokenFilePermissions(t *testing.T) {
	h := newHarness(t)
	svc, _ := e2eMCP(t, h)

	tok := svc.Status().Token
	if len(tok) != 64 {
		t.Fatalf("令牌应为 64 字符，实际 %d 字符", len(tok))
	}

	path := filepath.Join(h.deps.Cfg.DataRoot, "runtime", ".mcp_token")
	info, err := os.Stat(path)
	if err != nil {
		t.Fatalf("令牌文件应落盘：%v", err)
	}
	if perm := info.Mode().Perm(); perm != 0o600 {
		t.Fatalf("令牌文件权限应为 0600，实际 %04o", perm)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("读令牌文件失败：%v", err)
	}
	if strings.TrimSpace(string(raw)) != tok {
		t.Fatal("状态里给的令牌应与磁盘上的一致（否则客户端拿到的用不了）")
	}
}

// toolText 取 MCP 工具结果的纯文本（我们只回一段 JSON 文本）。
func toolText(res *sdkmcp.CallToolResult) string {
	if res == nil {
		return ""
	}
	var b strings.Builder
	for _, c := range res.Content {
		if tc, ok := c.(*sdkmcp.TextContent); ok {
			b.WriteString(tc.Text)
		}
	}
	return b.String()
}

// jsonField 从结果 JSON 里抠一个字符串字段。
//
// ⚠️ 不要用"找 `"key":"` 子串"那种写法：结果 JSON 是缩进过的，
// 冒号后面有空格（`"task_id": "…"`），子串匹配会永远找不到 —— 第一版就这么红的。
func jsonField(body, key string) string {
	var payload map[string]any
	if err := json.Unmarshal([]byte(body), &payload); err != nil {
		return ""
	}
	if v, ok := payload[key].(string); ok {
		return v
	}
	return ""
}

// 业务层拒绝必须留在状态里（2026-10-20）。
//
// 为什么这条重要：这些拒绝以前**只发事件**（进「最近活动」）。事件是推送的，
// 而 MCP 页是拉取的 —— 页面打开时看不到过去发生过的事。于是外部 AI 调一个
// 归档项目被拒，界面写着"还没有调用过工具"，与"根本没人来"完全同形。
// 所有者实机遇到过：一个 agent 拿归档项目试，失败后换项目才成功，界面毫无痕迹。
func TestStatusKeepsBusinessDenial(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pid := newProject(t, conn, "待归档的对外项目")
	if _, err := pb.NewProjectServiceClient(conn).ArchiveProject(ctx,
		&pb.ArchiveProjectRequest{Id: pid}); err != nil {
		t.Fatal(err)
	}

	svc, session := e2eMCP(t, h)

	if st := svc.Status(); !st.LastDenied.IsZero() || st.LastDeniedReason != "" {
		t.Fatalf("动手之前不该有被拒记录，实际 %+v", st)
	}

	res, err := session.CallTool(ctx, &sdkmcp.CallToolParams{
		Name:      "port_scan",
		Arguments: map[string]any{"project": "待归档的对外项目", "target": "127.0.0.1"},
	})
	// 拒绝可以是协议错误，也可以是 isError 结果；**不许**是成功。
	if err == nil && (res == nil || !res.IsError) {
		t.Fatalf("归档项目应被拒，实际调用成功：%v", res)
	}

	st := svc.Status()
	if st.LastDenied.IsZero() {
		t.Fatal("业务层拒绝必须留在状态里，否则界面只能显示「还没有调用过工具」")
	}
	if !strings.Contains(st.LastDeniedReason, "归档") {
		t.Fatalf("被拒原因应是核心原话（含「归档」二字），实际 %q", st.LastDeniedReason)
	}
	if st.LastDeniedTool != "port_scan" {
		t.Fatalf("应记下被拒的工具名，实际 %q", st.LastDeniedTool)
	}
	// 门卫那组不许被污染：这条请求是**通过**了门卫的。
	if st.RejectCount != 0 || !st.LastReject.IsZero() {
		t.Fatalf("通过门卫的请求不该记成被挡在门外（%d 次 / %v）",
			st.RejectCount, st.LastReject)
	}
	// 拒绝不许留下任务 —— 与"记了痕"是两件事，别混。
	tasks, _, lerr := h.store.ListTasks(ctx, storage.TaskFilter{ProjectID: pid, Limit: 10})
	if lerr != nil {
		t.Fatalf("查任务失败: %s", lerr.Message)
	}
	if len(tasks) != 0 {
		t.Fatalf("被拒的调用不许留下任务，实际 %d 条", len(tasks))
	}
}
