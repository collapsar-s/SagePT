package server

import (
	"context"
	"fmt"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// A-14：项目名必须**逐字**匹配。
//
// 这一条挡的是一个很隐蔽的坑：`ListProjects` 的 Keyword 是
// `name LIKE %kw% OR description LIKE %kw%`，项目叫「内部演练2026」时，
// 说「内部演练」也会命中 —— 如果直接采信查询结果，**恰好一条就会被静默采用**，
// 任务挂到别人的项目上，而界面上一切正常。
func TestResolveProjectArgRequiresExactName(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "内部演练2026")

	_, err := resolveProjectArg(context.Background(), h.deps, "内部演练")
	if err == nil {
		t.Fatal("只有「内部演练2026」时，问「内部演练」必须报找不到（不许模糊命中）")
	}
	if !strings.Contains(err.Message, "找不到项目") {
		t.Fatalf("错误正文应说找不到，实际 %q", err.Message)
	}
	if !strings.Contains(err.Message, "内部演练2026") {
		t.Fatalf("应列出候选项目名，实际 %q", err.Message)
	}
}

func TestResolveProjectArgPicksExactAmongSimilar(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	exact := newProject(t, conn, "内部演练")
	newProject(t, conn, "内部演练2026")

	got, err := resolveProjectArg(context.Background(), h.deps, "内部演练")
	if err != nil {
		t.Fatalf("应解析成功，实际 %s", err.Message)
	}
	if got != exact {
		t.Fatalf("应命中逐字相同的项目 %s，实际 %s", exact, got)
	}
}

func TestResolveProjectArgAcceptsID(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "按编号解析")

	got, err := resolveProjectArg(context.Background(), h.deps, pid)
	if err != nil {
		t.Fatalf("按编号应解析成功，实际 %s", err.Message)
	}
	if got != pid {
		t.Fatalf("应解析成 %s，实际 %s", pid, got)
	}
}

func TestResolveProjectArgRejectsBlank(t *testing.T) {
	h := newHarness(t)
	if _, err := resolveProjectArg(context.Background(), h.deps, "   "); err == nil {
		t.Fatal("空白项目名应被拒绝")
	}
}

// 端到端（真核心 + 真执行器）：tools/call → 建任务 → 真跑 → 终态 → 明细。
// 端口用本机临时监听，扫出来必须恰好 1 条 open（A-6 的"恰好一条任务"也在这一条里）。
func TestMCPInvokeRunsRealTaskAndReturnsDetail(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "MCP 项目")

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("起临时监听失败: %v", err)
	}
	defer ln.Close()
	openPort := ln.Addr().(*net.TCPAddr).Port

	res, serr := NewMCPInvoker(h.deps).Invoke(context.Background(), mcp.InvokeRequest{
		Tool:    "port_scan",
		Project: "MCP 项目",
		Target:  "127.0.0.1",
		Ports:   []int{openPort},
	})
	if serr != nil {
		t.Fatalf("调用失败: %s", serr.Message)
	}
	if res.TaskID == "" {
		t.Fatal("应返回任务编号")
	}
	if res.Status != "succeeded" {
		t.Fatalf("任务应成功，实际 %s（%s）", res.Status, res.Err)
	}
	if res.Err != "" || res.Timeout {
		t.Fatalf("成功不该带错误/超时：%+v", res)
	}
	if res.Total != 1 || len(res.Items) != 1 {
		t.Fatalf("应恰好 1 条开放端口，实际 total=%d items=%v", res.Total, res.Items)
	}
	if !strings.Contains(res.Items[0], "127.0.0.1") || !strings.Contains(res.Items[0], "open") {
		t.Fatalf("明细形状不对：%q", res.Items[0])
	}

	// A-6：恰好一条任务；建任务那条审计的 actor/source 必须分得出来。
	list, _, lerr := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: pidOf(t, h, "MCP 项目"), Limit: 50})
	if lerr != nil {
		t.Fatalf("查任务失败: %s", lerr.Message)
	}
	if len(list) != 1 {
		t.Fatalf("应恰好建 1 条任务，实际 %d 条", len(list))
	}

	recs, aerr := pb.NewAuditServiceClient(conn).QueryAuditLog(context.Background(),
		&pb.QueryAuditLogRequest{ProjectId: list[0].ProjectID})
	if aerr != nil {
		t.Fatalf("查审计失败: %v", aerr)
	}
	var found bool
	for _, r := range recs.GetRecords() {
		if r.GetEventType() != "task_created_intent" {
			continue
		}
		found = true
		if r.GetActor() != "mcp-client" {
			t.Fatalf("建任务那条审计的 actor 应为 mcp-client，实际 %q", r.GetActor())
		}
		if r.GetSource() != "mcp" {
			t.Fatalf("建任务那条审计的 source 应为 mcp，实际 %q", r.GetSource())
		}
	}
	if !found {
		t.Fatal("审计里没有 task_created_intent —— 说明这次调用没走 createTaskCore")
	}
}

// 未登记的工具：业务层原话拒绝，**不许**留下任务。
func TestMCPInvokeRejectsUnknownTool(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "未登记工具项目")

	_, serr := NewMCPInvoker(h.deps).Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "not_a_tool", Project: "未登记工具项目", Target: "example.com",
	})
	if serr == nil {
		t.Fatal("未登记工具应被拒绝")
	}
	list, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: pidOf(t, h, "未登记工具项目"), Limit: 50})
	if len(list) != 0 {
		t.Fatalf("被拒绝的调用不该留下任务，实际 %d 条", len(list))
	}
}

// 客户端在建任务**之前**就断了 → 不建任务（方案 §7）。
func TestMCPInvokeDoesNotCreateTaskWhenClientGone(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "断开项目")

	ctx, cancel := context.WithCancel(context.Background())
	cancel() // 模拟"请求还没处理完，客户端就没了"

	_, serr := NewMCPInvoker(h.deps).Invoke(ctx, mcp.InvokeRequest{
		Tool: "port_scan", Project: "断开项目", Target: "127.0.0.1", Ports: []int{80},
	})
	if serr == nil {
		t.Fatal("客户端已断开时应拒绝")
	}
	if !strings.Contains(serr.Message, "没有创建任务") {
		t.Fatalf("正文应说清没建任务，实际 %q", serr.Message)
	}
	list, _, _ := h.store.ListTasks(context.Background(), storage.TaskFilter{ProjectID: pidOf(t, h, "断开项目"), Limit: 50})
	if len(list) != 0 {
		t.Fatalf("客户端断开后不该留下任务，实际 %d 条", len(list))
	}
}

// A-15：四种终态**都要**翻成人话。只判 failed 是最容易犯的错 ——
// 取消 / 中断会被当成"成功"，外部模型拿一份空结果当结论用。
func TestTerminalProblemCoversEveryTerminalState(t *testing.T) {
	cases := []struct {
		name    string
		row     storage.TaskRow
		wantErr bool
		want    string
	}{
		{"成功", storage.TaskRow{ID: "t-1", Status: "succeeded"}, false, ""},
		{"失败（带原始错误）", storage.TaskRow{ID: "t-2", Status: "failed", Error: "目标不可达"}, true, "目标不可达"},
		{"失败（无原始错误）", storage.TaskRow{ID: "t-3", Status: "failed"}, true, "任务日志"},
		{"取消", storage.TaskRow{ID: "t-4", Status: "cancelled"}, true, "已被取消"},
		{"中断", storage.TaskRow{ID: "t-5", Status: "interrupted"}, true, "核心重启"},
		{"非终态却返回了", storage.TaskRow{ID: "t-6", Status: "running"}, true, "未到终态"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got := terminalProblem(c.row)
			if c.wantErr && got == "" {
				t.Fatalf("%s 应报错，实际当成成功了", c.name)
			}
			if !c.wantErr && got != "" {
				t.Fatalf("%s 不该报错，实际 %q", c.name, got)
			}
			if c.want != "" && !strings.Contains(got, c.want) {
				t.Fatalf("%s 的正文应含 %q，实际 %q", c.name, c.want, got)
			}
			if c.wantErr && c.row.ID != "" && !strings.Contains(got, c.row.ID) {
				t.Fatalf("%s 的正文必须带任务编号，实际 %q", c.name, got)
			}
		})
	}
}

// 等待档位按工具类别给（方案 §25）：DNS 查询 10 分钟，扫描类 30 分钟。
func TestMCPWaitTimeoutByKind(t *testing.T) {
	dns, _ := tools.GetByAIAlias("dns_records")
	if got := mcpWaitTimeout(dns); got != mcpQueryWaitTimeout {
		t.Fatalf("DNS 查询应走 10 分钟档，实际 %v", got)
	}
	scan, _ := tools.GetByAIAlias("port_scan_full")
	if got := mcpWaitTimeout(scan); got != mcpScanWaitTimeout {
		t.Fatalf("扫描类应走 30 分钟档，实际 %v", got)
	}
}

// B3：被拒的调用**只发事件、不写审计**（方案 §18）。
// 事件必须是关键事件（立即推送，不吃 200ms 合并窗口）—— 否则测试就不稳定了，
// 界面上的"最近活动"也会迟到。
func TestMCPInvokePublishesRejectionEvent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	newProject(t, conn, "拒绝事件项目")

	ch, cancel := h.deps.Bus.Subscribe(context.Background(),
		[]string{event.MCPCallRejected}, "")
	defer cancel()

	_, serr := NewMCPInvoker(h.deps).Invoke(context.Background(), mcp.InvokeRequest{
		Tool: "port_scan", Project: "不存在的项目XYZ", Target: "example.com",
	})
	if serr == nil {
		t.Fatal("项目不存在应被拒")
	}

	select {
	case ev := <-ch:
		if ev.Type != event.MCPCallRejected {
			t.Fatalf("事件类型应为 mcp_call_rejected，实际 %q", ev.Type)
		}
		if ev.Actor != "mcp-client" || ev.Source != "mcp" {
			t.Fatalf("事件的 actor/source 应为 mcp-client/mcp，实际 %q/%q", ev.Actor, ev.Source)
		}
		if !strings.Contains(ev.Payload, "port_scan") || !strings.Contains(ev.Payload, "reason") {
			t.Fatalf("载荷应带工具名与原因，实际 %q", ev.Payload)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("2 秒内没等到拒绝事件（它应是立即推送的关键事件）")
	}

	// 事件流里有了，审计里**不许**有 —— 被拒的调用没有业务动作（方案 §18）。
	recs, aerr := pb.NewAuditServiceClient(conn).QueryAuditLog(context.Background(),
		&pb.QueryAuditLogRequest{Actor: "mcp-client"})
	if aerr != nil {
		t.Fatalf("查审计失败: %v", aerr)
	}
	for _, r := range recs.GetRecords() {
		t.Fatalf("被拒的调用不该写审计，却出现了 %s", r.GetEventType())
	}
}

// 词表守卫的 Go 侧一半：新事件必须进词表，且它既然在设计的关键事件名单里，
// 就必须真的立即推送（两处名单不一致 = 一边说紧急一边慢慢吞吞）。
func TestMCPCallRejectedInVocabularyAndCriticalTypes(t *testing.T) {
	found := false
	for _, v := range event.Vocabulary() {
		if v == event.MCPCallRejected {
			found = true
		}
	}
	if !found {
		t.Fatal("mcp_call_rejected 必须在事件词表里（否则界面显示英文代号）")
	}
	for _, c := range event.CriticalTypes() {
		if c == event.MCPCallRejected {
			return
		}
	}
	t.Fatal("mcp_call_rejected 必须在关键事件名单里（立即推送）")
}

// pidOf 按名字取项目编号（测试里只建一个，取第一条即可）。
func pidOf(t *testing.T, h *harness, name string) string {
	t.Helper()
	id, err := resolveProjectArg(context.Background(), h.deps, name)
	if err != nil {
		t.Fatalf("解析项目 %q 失败: %s", name, err.Message)
	}
	return id
}

// A-17 的**并发那一半**：两个请求同时拿同一个 `idem_key` 建任务，
// 必须都成功、拿到同一条、库里只留一条。
//
// ⚠️ 这条为什么单独写：2026-10-17 修的只是"**先后**重发"（起不动 → 看库里状态）。
// 并发是另一条路：两个请求可能同时查不到、同时插入，最后撞 `idx_task_idem`
// 唯一索引 —— 而唯一索引只会报错。2026-10-18 实测（未修前）40 轮、每轮两个
// 同时进：80 次里 **39 次**拿到「同一项目下幂等键重复」。
//
// 判据必须是"客户端视角"：不能只断言"库里没多一条"——那在报错的实现下也成立。
func TestCreateTaskCoreConcurrentSameIdemKey(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	pid := newProject(t, conn, "并发幂等项目")

	spec, ok := tools.GetByAIAlias("port_scan")
	if !ok {
		t.Fatal("注册表里应有 port_scan")
	}
	typ := taskTypeForTool(spec.Name)

	const rounds = 20
	var mu sync.Mutex
	ids := make(map[string]string, rounds)
	var problems []string

	for i := 0; i < rounds; i++ {
		key := fmt.Sprintf("concurrent-%d", i)
		start := make(chan struct{})
		var wg sync.WaitGroup

		for j := 0; j < 2; j++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				<-start // 尽量让两个请求真正同时进 createTaskCore
				row, serr := createTaskCore(context.Background(), h.deps, createTaskArgs{
					ProjectID: pid,
					Type:      typ,
					Tool:      spec.Name,
					Target:    "127.0.0.1",
					Source:    audit.SourceMCP,
					Actor:     audit.ActorMCPClient,
					IdemKey:   key,
				})
				mu.Lock()
				defer mu.Unlock()
				if serr != nil {
					problems = append(problems, fmt.Sprintf("%s 第 %d 个请求报错：%s", key, j, serr.Message))
					return
				}
				if prev, seen := ids[key]; seen && prev != row.ID {
					problems = append(problems, fmt.Sprintf("%s 建出两条：%s / %s", key, prev, row.ID))
				}
				ids[key] = row.ID
			}()
		}
		close(start)
		wg.Wait()
	}

	if len(problems) > 0 {
		t.Fatalf("并发同 idem_key 必须都成功且同一条，实际有 %d 处问题：%v",
			len(problems), problems[:min(len(problems), 5)])
	}

	tasks, _, lerr := h.store.ListTasks(context.Background(),
		storage.TaskFilter{ProjectID: pid, Limit: 100})
	if lerr != nil {
		t.Fatalf("查任务失败: %s", lerr.Message)
	}
	if len(tasks) != rounds {
		t.Fatalf("%d 个 key 应恰好 %d 条任务，实际 %d 条", rounds, rounds, len(tasks))
	}
}
