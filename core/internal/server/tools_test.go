// tools_test.go —— 外部工具登记接口的服务端测试（外部工具批次 A）。
//
// 对应【通俗效果描述】里的几条可见行为：
//   - 列表一开始是空的（没登记过就是空，不报错）；
//   - 点「添加外部工具」能真的登出来一行；
//   - 名称/路径没填、类型不在白名单、重名 —— 都会被拦下并说人话；
//   - 编辑后旧状态作废（探测结论清空，由使用者重新点「测试」）；
//   - 启停、移除立刻生效；
//   - 「测试」按钮真的跑：填真命令显示版本号，填没装的路径显示「未安装」；
//   - 每一次增删改都在审计链上留痕（intent → committed）。
package server

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func toolClient(t *testing.T, h *harness) pb.ToolServiceClient {
	t.Helper()
	conn := dialWithToken(t, h.addr)
	t.Cleanup(func() { _ = conn.Close() })
	return pb.NewToolServiceClient(conn)
}

func TestExternalToolsEmptyListIsNotAnError(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)

	resp, err := tc.ListExternalTools(context.Background(), &pb.ListExternalToolsRequest{})
	if err != nil {
		t.Fatal(err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("空登记列表应正常返回，实际 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if len(resp.GetTools()) != 0 {
		t.Fatalf("未登记时应返回 0 条，实际 %d 条", len(resp.GetTools()))
	}
}

func TestRegisterExternalToolValidation(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	cases := []struct {
		name string
		req  *pb.RegisterExternalToolRequest
		want string // 期望的错误消息片段
	}{
		{"名称为空", &pb.RegisterExternalToolRequest{Name: "", Kind: "nmap", Command: "/usr/bin/nmap"}, "不能为空"},
		{"路径为空", &pb.RegisterExternalToolRequest{Name: "nmap", Kind: "nmap", Command: "  "}, "不能为空"},
		{"类型不在白名单", &pb.RegisterExternalToolRequest{Name: "x", Kind: "masscan", Command: "/usr/bin/masscan"}, "未知工具类型"},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp, err := tc.RegisterExternalTool(ctx, c.req)
			if err != nil {
				t.Fatal(err)
			}
			if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
				t.Fatalf("应返回 INVALID_ARGUMENT，实际 [%s] %s",
					resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
			}
			if !strings.Contains(resp.GetStatus().GetMessage(), c.want) {
				t.Fatalf("错误消息应包含 %q，实际：%s", c.want, resp.GetStatus().GetMessage())
			}
		})
	}
}

func TestRegisterExternalToolDuplicateNameRejected(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	first, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "nmap", Kind: "nmap", Command: "/usr/bin/nmap",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := first.GetStatus().GetCode(); code != "" {
		t.Fatalf("首次登记应成功，实际 [%s] %s", code, first.GetStatus().GetMessage())
	}

	dup, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "nmap", Kind: "nmap", Command: "/opt/other/nmap",
	})
	if err != nil {
		t.Fatal(err)
	}
	if dup.GetStatus().GetCode() != "INVALID_ARGUMENT" || !strings.Contains(dup.GetStatus().GetMessage(), "同名") {
		t.Fatalf("重名应被拦下，实际 [%s] %s", dup.GetStatus().GetCode(), dup.GetStatus().GetMessage())
	}
}

func TestExternalToolsLifecycle(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	// 新增
	reg, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "nmap", Kind: "nmap", Command: "/usr/bin/nmap", Note: "常用",
	})
	if err != nil {
		t.Fatal(err)
	}
	tool := reg.GetTool()
	if tool.GetId() == "" || !strings.HasPrefix(tool.GetId(), "t-") {
		t.Fatalf("新登记应带 t- 前缀 id，实际 %q", tool.GetId())
	}
	if !tool.GetEnabled() {
		t.Fatal("新登记默认应启用")
	}
	if tool.GetDetectState() != "" {
		t.Fatalf("新登记应从未探测，实际状态 %q", tool.GetDetectState())
	}

	// 列表里能看到
	list, _ := tc.ListExternalTools(ctx, &pb.ListExternalToolsRequest{})
	if len(list.GetTools()) != 1 {
		t.Fatalf("登记后列表应有 1 条，实际 %d 条", len(list.GetTools()))
	}

	// 编辑：换路径，探测结论应作废
	edit, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Id: tool.GetId(), Name: "nmap", Kind: "nmap", Command: "/opt/nmap/bin/nmap", Note: "换路径",
	})
	if err != nil {
		t.Fatal(err)
	}
	if edit.GetTool().GetCommand() != "/opt/nmap/bin/nmap" || edit.GetTool().GetNote() != "换路径" {
		t.Fatalf("编辑应整体替换，实际 command=%q note=%q", edit.GetTool().GetCommand(), edit.GetTool().GetNote())
	}

	// 编辑不存在的 id
	ghost, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Id: "t-notexist", Name: "x", Kind: "nmap", Command: "/bin/x",
	})
	if err != nil {
		t.Fatal(err)
	}
	if ghost.GetStatus().GetCode() != "NOT_FOUND" {
		t.Fatalf("编辑不存在的工具应返回 NOT_FOUND，实际 [%s]", ghost.GetStatus().GetCode())
	}

	// 禁用
	dis, err := tc.SetExternalToolState(ctx, &pb.SetExternalToolStateRequest{Id: tool.GetId(), Enabled: false})
	if err != nil {
		t.Fatal(err)
	}
	if dis.GetTool().GetEnabled() {
		t.Fatal("禁用后 enabled 应为 false")
	}

	// 移除
	rm, err := tc.RemoveExternalTool(ctx, &pb.RemoveExternalToolRequest{Id: tool.GetId()})
	if err != nil {
		t.Fatal(err)
	}
	if code := rm.GetStatus().GetCode(); code != "" {
		t.Fatalf("移除应成功，实际 [%s] %s", code, rm.GetStatus().GetMessage())
	}
	after, _ := tc.ListExternalTools(ctx, &pb.ListExternalToolsRequest{})
	if len(after.GetTools()) != 0 {
		t.Fatalf("移除后列表应空，实际 %d 条", len(after.GetTools()))
	}

	// 再移除一次：NOT_FOUND
	again, _ := tc.RemoveExternalTool(ctx, &pb.RemoveExternalToolRequest{Id: tool.GetId()})
	if again.GetStatus().GetCode() != "NOT_FOUND" {
		t.Fatalf("重复移除应返回 NOT_FOUND，实际 [%s]", again.GetStatus().GetCode())
	}
}

// 检测接口：造一个会打印版本号的假工具脚本，应探测成功并解析出版本号；
// 填一个不存在的路径，应如实报「未安装」而不是报错。
func TestDetectExternalTool(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	// 假工具：无论收到什么参数都打印一行版本信息（模拟真 nmap 的 --version 输出）
	fake := filepath.Join(t.TempDir(), "fake-nmap")
	if err := os.WriteFile(fake, []byte("#!/bin/sh\necho 'Nmap version 7.94 ( https://nmap.org )'\n"), 0o755); err != nil {
		t.Fatal(err)
	}

	reg, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "nmap", Kind: "nmap", Command: fake,
	})
	if err != nil {
		t.Fatal(err)
	}
	id := reg.GetTool().GetId()

	det, err := tc.DetectExternalTool(ctx, &pb.DetectExternalToolRequest{Id: id})
	if err != nil {
		t.Fatal(err)
	}
	if code := det.GetStatus().GetCode(); code != "" {
		t.Fatalf("探测调用本身应成功，实际 [%s] %s", code, det.GetStatus().GetMessage())
	}
	if det.GetTool().GetDetectState() != "ok" {
		t.Fatalf("对假工具探测应成功，实际状态 %q", det.GetTool().GetDetectState())
	}
	if det.GetTool().GetVersion() != "7.94" {
		t.Fatalf("应解析出版本号 7.94，实际 %q", det.GetTool().GetVersion())
	}

	// 没装的路径：not_installed，而不是 RPC 错误
	reg2, err := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "subfinder", Kind: "subfinder", Command: "/no/such/binary/subfinder",
	})
	if err != nil {
		t.Fatal(err)
	}
	if code := reg2.GetStatus().GetCode(); code != "" {
		t.Fatalf("第二条登记应成功，实际 [%s] %s", code, reg2.GetStatus().GetMessage())
	}
	det2, err := tc.DetectExternalTool(ctx, &pb.DetectExternalToolRequest{Id: reg2.GetTool().GetId()})
	if err != nil {
		t.Fatal(err)
	}
	if det2.GetTool().GetDetectState() != "not_installed" {
		t.Fatalf("不存在的路径应报 not_installed，实际 %q", det2.GetTool().GetDetectState())
	}

	// 探测结论应落库（重列能看到）
	list, _ := tc.ListExternalTools(ctx, &pb.ListExternalToolsRequest{})
	var found bool
	for _, tool := range list.GetTools() {
		if tool.GetId() == id && tool.GetDetectState() == "ok" && tool.GetVersion() != "" {
			found = true
		}
	}
	if !found {
		t.Fatal("探测结论应写回登记并能在列表里读到")
	}
}

// 审计留痕：登记 / 移除 / 启停都要在审计链上留下 intent + committed。
func TestExternalToolsAuditTrail(t *testing.T) {
	h := newHarness(t)
	tc := toolClient(t, h)
	ctx := context.Background()

	reg, _ := tc.RegisterExternalTool(ctx, &pb.RegisterExternalToolRequest{
		Name: "httpx", Kind: "httpx", Command: "/bin/echo",
	})
	id := reg.GetTool().GetId()
	_, _ = tc.SetExternalToolState(ctx, &pb.SetExternalToolStateRequest{Id: id, Enabled: false})
	_, _ = tc.RemoveExternalTool(ctx, &pb.RemoveExternalToolRequest{Id: id})

	rows, err := h.auditLg.DB().QueryContext(ctx,
		`SELECT event_type, status, COALESCE(target, '') FROM audit_log ORDER BY seq`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()

	got := map[string]int{}
	targets := map[string]string{}
	for rows.Next() {
		var et, st, tg string
		if err := rows.Scan(&et, &st, &tg); err != nil {
			t.Fatal(err)
		}
		got[et+"/"+st]++
		if tg != "" {
			targets[et] = tg
		}
	}
	// intent 记录写入时是 intent 态，业务落库后会被转成 committed ——
	// 所以查库时应断言「三次操作的 intent 都已转成 committed」，
	// 而不是找 intent 态（那是还没走完三段式的半成品）。
	for _, want := range []string{
		"external_tool_registered_intent/committed",
		"external_tool_state_intent/committed",
		"external_tool_removed_intent/committed",
	} {
		if got[want] == 0 {
			t.Fatalf("审计链缺记录 %s，实际：%v", want, got)
		}
	}
	if got["audit_committed/committed"] < 3 {
		t.Fatalf("三次写操作应各有一条 committed 标记，实际 %d 条", got["audit_committed/committed"])
	}

	// 外部工具**不属于任何项目**（ProjectID 为空），所以"对象"（target）是它在审计
	// 记录里**唯一**的人话标识 —— 不写的话，全局检索里那一行读起来是
	// 「登记外部工具 | 项目 — | 对象 —」，看不出操作的是哪个工具。
	// 工具名只躺在 detail JSON 里，而界面按约定**不解析 detail**，因此必须写进 target。
	for _, want := range []string{
		"external_tool_registered_intent",
		"external_tool_state_intent",
		"external_tool_removed_intent",
	} {
		if targets[want] != "httpx" {
			t.Fatalf("%s 的 target 应为工具名 httpx，实际 %q（targets=%v）",
				want, targets[want], targets)
		}
	}
}
