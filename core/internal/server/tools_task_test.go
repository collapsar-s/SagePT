// tools_task_test.go —— 外部工具的任务链路测试（批次 B/C，2026-09-19）。
//
// 对应【通俗效果描述】里的几条可见行为：
//   - 用已登记的外部工具建任务 → 任务停在等待中（pending），可直接开始执行；
//     （审批模块已整体删除，外部工具任务不再需要审批。）
//   - 产出与内置工具同一口径：子域名 / HTTP 端点进发现结果（待确认），
//     端口发现进扫描结果并自动沉淀资产；
//   - 已禁用 / 未登记的工具建任务被拒，两种提示语不同；
//   - 外部 nmap 不给端口集 → 建任务被拒。
//
// 注：原「审批冻结工具身份（F2）」用例因依赖已被删除的审批模块，整组移除，
// 见文件末尾说明。
package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// fakeTool 造一个可执行脚本，替代真装的外部工具（验收只关心链路，不关心工具本体）。
func fakeTool(t *testing.T, name, body string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), name)
	if err := os.WriteFile(path, []byte("#!/bin/sh\n"+body), 0o755); err != nil {
		t.Fatal(err)
	}
	return path
}

// registerExternal 通过真接口登记一个外部工具，返回它的 id。
func registerExternal(t *testing.T, h *harness, name, kind, command string) string {
	t.Helper()
	tc := toolClient(t, h)
	reg, err := tc.RegisterExternalTool(context.Background(), &pb.RegisterExternalToolRequest{
		Name: name, Kind: kind, Command: command,
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := reg.GetStatus().GetCode(); code != "" {
		t.Fatalf("登记外部工具失败 [%s] %s", code, reg.GetStatus().GetMessage())
	}
	return reg.GetTool().GetId()
}

// 外部工具建任务：审批模块已整体删除，外部工具任务不再需要审批，
// 建出来即停在等待中（pending），可直接进入执行。
func TestExternalToolTaskNeedsNoApproval(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-subfinder", "echo www.example.com\necho api.example.com\n")
	id := registerExternal(t, h, "subfinder", "subfinder", fake)

	pid := newProject(t, conn, "外部工具项目")
	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建外部工具任务失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	if created.GetTask().GetStatus() != "pending" {
		t.Fatalf("外部工具任务应停在等待中，实际 %s", created.GetTask().GetStatus())
	}
}

// 已禁用 / 未登记：两种拒绝，提示语不同（人话要指得出下一步）。
func TestExternalToolRefusals(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)
	toolc := toolClient(t, h)

	fake := fakeTool(t, "fake-httpx", "echo http://example.com [200]\n")
	id := registerExternal(t, h, "httpx", "httpx", fake)
	pid := newProject(t, conn, "拒绝项目")

	// 未登记
	unknown, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: "不存在的工具", Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := unknown.GetStatus().GetCode(); code != "INVALID_ARGUMENT" ||
		!strings.Contains(unknown.GetStatus().GetMessage(), "未登记") {
		t.Fatalf("未登记工具应被拒，实际 [%s] %s", code, unknown.GetStatus().GetMessage())
	}

	// 禁用后再建
	if _, err := toolc.SetExternalToolState(ctx, &pb.SetExternalToolStateRequest{
		Id: id, Enabled: false,
	}); err != nil {
		t.Fatal(err)
	}
	disabled, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := disabled.GetStatus().GetCode(); code != "INVALID_ARGUMENT" ||
		!strings.Contains(disabled.GetStatus().GetMessage(), "已禁用") {
		t.Fatalf("禁用工具应被拒并提示启用去处，实际 [%s] %s",
			code, disabled.GetStatus().GetMessage())
	}
}

// 外部 nmap 不给端口集 → 建任务被拒（端口必须显式给出，避免"默认全端口"）。
func TestExternalNmapNeedsPorts(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	fake := fakeTool(t, "fake-nmap", "echo '80/tcp open http'\n")
	id := registerExternal(t, h, "nmap", "nmap", fake)
	pid := newProject(t, conn, "外部 nmap 项目")

	res, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "port_scan", Tool: id, Target: "127.0.0.1", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := res.GetStatus().GetCode(); code != "INVALID_ARGUMENT" ||
		!strings.Contains(res.GetStatus().GetMessage(), "端口集") {
		t.Fatalf("外部 nmap 不给端口集应被拒，实际 [%s] %s", code, res.GetStatus().GetMessage())
	}
}

// 端到端：开始执行 → 子域名进发现结果（待确认）+ 原始输出进日志。
// （审批模块已删除，建任务后直接开始执行即可。）
func TestExternalSubfinderExecutionWritesFindings(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-subfinder",
		"echo www.example.com\necho api.example.com\n\necho 这不是域名\n")
	id := registerExternal(t, h, "subfinder", "subfinder", fake)
	pid := newProject(t, conn, "子域名项目")

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	tid := created.GetTask().GetId()

	started, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	if code := started.GetStatus().GetCode(); code != "" {
		t.Fatalf("开始后执行应成功，实际 [%s] %s", code, started.GetStatus().GetMessage())
	}

	row := waitTaskStatus(t, h, tid, "succeeded")
	if !strings.Contains(row.ResultSummary, "发现 2 个子域名") {
		t.Fatalf("结果摘要应写发现 2 个子域名，实际 %q", row.ResultSummary)
	}

	findings, total, ferr := h.store.ListFindings(ctx, pid, tid, "", 100, 0)
	if ferr != nil {
		t.Fatal(ferr)
	}
	if total != 2 {
		t.Fatalf("应有 2 条待确认子域名发现，实际 %d", total)
	}
	for _, f := range findings {
		if f.FindingType != storage.FindingTypeSubdomain ||
			f.IngestState != storage.FindingPending || f.SourceTarget != "example.com" {
			t.Fatalf("发现字段不符：%+v", f)
		}
	}
	// 子域名确认后才进资产 —— 自动入库不发生
	assets, _, aerr := h.store.ListAssets(ctx, storage.AssetFilter{ProjectID: pid})
	if aerr != nil {
		t.Fatal(aerr)
	}
	if len(assets) != 0 {
		t.Fatalf("子域名发现不应自动进资产，实际 %d 条", len(assets))
	}

	// 原始输出进执行日志（使用者能看到外部工具到底打印了什么）
	logs, lerr := h.store.ListTaskLogs(ctx, tid)
	if lerr != nil {
		t.Fatal(lerr)
	}
	joined := ""
	for _, l := range logs {
		joined += l.Line + "\n"
	}
	if !strings.Contains(joined, "输出｜www.example.com") {
		t.Fatalf("执行日志应含原始输出行，实际：%s", joined)
	}
}

// 端到端：外部 nmap 的 open 端口进扫描结果并自动沉淀资产（与内置端口扫描同口径）。
func TestExternalNmapExecutionWritesScanResults(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-nmap",
		"echo 'Starting Nmap 7.94'\necho '80/tcp open  http'\necho '443/tcp open  https'\necho '22/tcp closed ssh'\n")
	id := registerExternal(t, h, "nmap", "nmap", fake)

	pid := newProject(t, conn, "外部 nmap 端口项目")
	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "port_scan", Tool: id, Target: "127.0.0.1",
		Ports: []int32{80, 443}, Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建任务失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	tid := created.GetTask().GetId()

	if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid}); err != nil {
		t.Fatal(err)
	}

	row := waitTaskStatus(t, h, tid, "succeeded")
	if !strings.Contains(row.ResultSummary, "发现 2 个开放端口") {
		t.Fatalf("结果摘要应为发现 2 个开放端口，实际 %q", row.ResultSummary)
	}

	results, rerr := h.store.ListScanResults(ctx, tid)
	if rerr != nil {
		t.Fatal(rerr)
	}
	if len(results) != 2 {
		t.Fatalf("应只记 open 的两条（closed 不入账），实际 %d 条", len(results))
	}
	for _, r := range results {
		if r.State != "open" || r.Host != "127.0.0.1" {
			t.Fatalf("扫描结果不符：%+v", r)
		}
	}

	// 自动沉淀资产（与内置端口扫描同一落账路径）
	assets, _, aerr := h.store.ListAssets(ctx, storage.AssetFilter{ProjectID: pid})
	if aerr != nil {
		t.Fatal(aerr)
	}
	// ★ 2026-10-26「关系链补根」批：host 是 IP 字面量 → 多一个 IP 根节点 → 2 → 3
	if len(assets) != 3 {
		t.Fatalf("应自动沉淀 3 条资产（IP 根节点 + 2 个端口），实际 %d 条", len(assets))
	}

	verify, _ := h.auditLg.VerifyChain(ctx, 1)
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 外部 httpx：URL 行进发现结果，值格式与内置 httpx 同口径（「状态码 URL」）。
func TestExternalHttpxExecutionWritesFindings(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-httpx",
		"while read -r line; do echo \"http://$line [200]\"; done\n")
	id := registerExternal(t, h, "httpx", "httpx", fake)

	pid := newProject(t, conn, "外部 httpx 项目")
	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "127.0.0.1",
		Ports: []int32{80}, Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建任务失败 [%s] %s", code, created.GetStatus().GetMessage())
	}
	tid := created.GetTask().GetId()

	if _, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid}); err != nil {
		t.Fatal(err)
	}

	row := waitTaskStatus(t, h, tid, "succeeded")
	if !strings.Contains(row.ResultSummary, "发现 1 个 HTTP 端点") {
		t.Fatalf("结果摘要应为发现 1 个 HTTP 端点，实际 %q", row.ResultSummary)
	}

	findings, total, ferr := h.store.ListFindings(ctx, pid, tid, "", 100, 0)
	if ferr != nil {
		t.Fatal(ferr)
	}
	if total != 1 {
		t.Fatalf("应有 1 条 HTTP 端点发现，实际 %d", total)
	}
	f := findings[0]
	// a723396（方案 A）后 httpx 端点属自动沉淀：入库成功即如实标 ingested，不再停留 pending。
	if f.FindingType != storage.FindingTypeHttpEndpoint || f.IngestState != storage.FindingIngested {
		t.Fatalf("发现字段不符：%+v", f)
	}
	if !strings.HasPrefix(f.Value, "200 ") || !strings.Contains(f.Value, "127.0.0.1") {
		t.Fatalf("发现值应为「状态码 URL」形式，实际 %q", f.Value)
	}
}

// 命令不可用（没装 / 路径填错）：任务按失败收尾，不许永远"运行中"。
func TestExternalToolMissingBinaryFailsHonestly(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	id := registerExternal(t, h, "subfinder", "subfinder", "/no/such/binary/subfinder")
	pid := newProject(t, conn, "缺工具项目")

	created, _ := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	tid := created.GetTask().GetId()
	started, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	// 开始是允许的（命令存在性要到真跑才知道），收尾必须是失败
	if code := started.GetStatus().GetCode(); code != "" {
		t.Fatalf("开始执行本身应被接受，实际 [%s] %s", code, started.GetStatus().GetMessage())
	}
	row := waitTaskStatus(t, h, tid, "failed")
	if !strings.Contains(row.ResultSummary, "不可用") {
		t.Fatalf("失败摘要应说清工具不可用，实际 %q", row.ResultSummary)
	}
}

// 外部工具任务也要能派生（「重试」/「重新执行」）。
//
// 这条抓的是「闸门只查内置注册表」那类洞的**兄弟**：RetryTask 若只查内置注册表，
// 外部工具任务的 tool 是外部登记 id（t-xxxx），查不到 → 重试被误拒。
// 它是 fail-closed（拒绝而不是放行），所以不构成安全洞，但**功能是坏的**：
// 界面上外部工具任务的「重试 / 重新执行」点了会报「未在注册表登记」。
//
// 与 Start() 那次修的是同一类判据漂移：**任何按工具语义做判断的地方，
// 都必须走同一份「内置 + 外部登记」的解析**，否则早晚会漏一处。
func TestExternalToolTaskCanBeRetried(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-subfinder", "echo www.example.com\n")
	id := registerExternal(t, h, "subfinder", "subfinder", fake)
	pid := newProject(t, conn, "外部工具重试项目")

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	origin := created.GetTask().GetId()

	// 等待中的任务不支持重试（与内置工具同一状态机），先取消
	if _, err := tc.CancelTask(ctx, &pb.TaskControlRequest{Id: origin}); err != nil {
		t.Fatal(err)
	}

	derived, err := tc.RetryTask(ctx, &pb.RetryTaskRequest{Id: origin})
	if err != nil {
		t.Fatal(err)
	}
	if code := derived.GetStatus().GetCode(); code != "" {
		t.Fatalf("外部工具任务应能派生，实际 [%s] %s",
			code, derived.GetStatus().GetMessage())
	}
	// 派生任务保留原工具（外部登记 id），执行时执行器再解析一次
	if got := derived.GetTask().GetTool(); got != id {
		t.Fatalf("派生任务应保留原工具 %q，实际 %q", id, got)
	}
}

// 执行侧拒绝的**理由清单必须完整**（E-1 收口，2026-09-22）。
//
// 收口前：建任务侧认三种原因（未登记 / 已禁用 / 类型不在清单），执行侧只认
// "登记在不在" —— 两边判据不一样。收口后两边同走 tools.Resolve，执行侧那句
// 提示的括号相应扩成三项。这条断言把它钉住：改回两项即变红。
//
// 顺带守住一条**执行前的 fail-closed**：工具建任务时可用、之后被禁用，
// 「开始执行」也必须被拒（此前只有建任务侧有断言）。
func TestStartRefusalListsAllThreeReasons(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	tc := pb.NewTaskServiceClient(conn)

	fake := fakeTool(t, "fake-httpx", "echo http://example.com [200]\n")
	id := registerExternal(t, h, "httpx", "httpx", fake)
	pid := newProject(t, conn, "执行侧拒绝项目")

	created, err := tc.CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: id, Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建任务应成功，实际 [%s] %s", code, created.GetStatus().GetMessage())
	}
	tid := created.GetTask().GetId()

	// 建完任务后把工具禁用：任务还在等待中，工具已经不可用
	if _, err := toolClient(t, h).SetExternalToolState(ctx, &pb.SetExternalToolStateRequest{
		Id: id, Enabled: false,
	}); err != nil {
		t.Fatal(err)
	}

	started, err := tc.StartTask(ctx, &pb.StartTaskRequest{Id: tid})
	if err != nil {
		t.Fatal(err)
	}
	msg := started.GetStatus().GetMessage()
	if code := started.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("已禁用的工具不该能开始执行，实际 [%s] %s", code, msg)
	}
	// 三种原因都要在提示里出现（使用者据此知道下一步该做什么）
	for _, want := range []string{"未登记", "已禁用", "类型不支持", "不能开始执行"} {
		if !strings.Contains(msg, want) {
			t.Fatalf("执行侧拒绝理由应含「%s」，实际：%s", want, msg)
		}
	}
}

// 拒绝文案里的**类型清单必须来自白名单本身**，不能写死。
//
// 起因（2026-09-22 复核抓到）：这句原本写死「subfinder / httpx / nmap」，而
// `tools.ExternalKinds` 是四种（含 nuclei）—— **用户可见文案在说假话**：
// 它告诉使用者 nuclei 不在支持清单，而白名单里明明有它。
//
// 这条断言钉住"清单是由白名单生成的"：白名单增删一项，这句文案必须跟着变；
// 改回写死的三项 → 立刻变红。
//
// 怎么造出 VerdictBadKind：登记接口会验白名单（正常路径造不出坏类型），
// 所以这里直接把一条"类型不在白名单"的登记写进 settings —— 对应**手工改库**
// 或**某种类型被下线后留下的历史登记**这两种真实来源。
func TestBadKindRefusalListsTheWholeWhitelist(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	raw, merr := json.Marshal([]tools.ExternalEntry{{
		ID: "t-bad", Name: "过气工具", Kind: "已下线的类型",
		Command: "/usr/bin/old", Enabled: true,
	}})
	if merr != nil {
		t.Fatal(merr)
	}
	if werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.store.SetSettingTx(ctx, tx, tools.ExternalSettingKey, string(raw), 0)
	}); werr != nil {
		t.Fatalf("写外部工具登记失败：%v", werr)
	}

	pid := newProject(t, conn, "坏类型项目")
	res, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: pid, Type: "recon", Tool: "t-bad", Target: "example.com", Source: "ui",
	})
	if err != nil {
		t.Fatal(err)
	}
	msg := res.GetStatus().GetMessage()
	if code := res.GetStatus().GetCode(); code != "INVALID_ARGUMENT" {
		t.Fatalf("类型不在白名单的工具应被拒建任务，实际 [%s] %s", code, msg)
	}
	// 阳性对照：确认命中的是「类型不在支持清单」这条分支，而不是别的原因被拒
	if !strings.Contains(msg, "不在支持清单") || !strings.Contains(msg, "已下线的类型") {
		t.Fatalf("应命中「类型不在支持清单」分支，实际：%s", msg)
	}
	// 白名单里**每一种**类型都必须出现在文案里（少一种 = 又是照抄写死的清单）
	for _, kind := range tools.ExternalKinds {
		if !strings.Contains(msg, kind) {
			t.Fatalf("拒绝文案里应列出白名单类型「%s」，实际：%s", kind, msg)
		}
	}
}

// ============================================================
// 审批冻结工具身份（原 F2 用例）已整体移除
//
// 背景：原用例验证「审批单冻结命令路径，批准后改命令/类型再执行必须被拦」。
// 审批模块（ApprovalService / approvalServer / approval_requests 表）已整体删除，
// 外部工具任务不再需要审批，因此「批准后改命令再执行被拦」这条链路已不存在。
// 该组用例失去验证对象，整组删除，不在本测试文件中保留。
// ============================================================
