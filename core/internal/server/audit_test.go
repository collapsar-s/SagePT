package server

import (
	"context"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// TestQueryAuditLogReturnsProjectOperations 走真 RPC 链路验一遍：
// 建两个项目 → 各自只看到自己的操作记录，且**看不到链机制记录**。
//
// 为什么在服务端这一层再测一遍（audit 包已有单测）：这里验的是"接线"——
// 服务注册了没有、Status 填了没有、分页游标算得对不对。audit 包的单测
// 覆盖不到这三件事，而它们出错的表现恰恰是"界面一片空白"。
func TestQueryAuditLogReturnsProjectOperations(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()

	ctx := context.Background()
	p1 := newProject(t, conn, "审计查询项目一")
	p2 := newProject(t, conn, "审计查询项目二")

	cli := pb.NewAuditServiceClient(conn)

	resp, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: p1})
	if err != nil {
		t.Fatalf("查询审计记录失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("查询返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}

	// 建项目走三段式：intent 一行（已原地更新为 committed）+ 二级链一行。
	// 二级链那行必须被过滤掉，否则界面上一次操作显示成两行。
	if got := resp.GetPage().GetTotal(); got != 1 {
		t.Fatalf("项目一应有 1 条业务记录，实际 total=%d（链机制记录没被过滤？）", got)
	}
	if len(resp.GetRecords()) != 1 {
		t.Fatalf("应返回 1 行，实际 %d", len(resp.GetRecords()))
	}

	rec := resp.GetRecords()[0]
	if rec.GetEventType() != "project_created_intent" {
		t.Fatalf("事件类型应为 project_created_intent，实际 %q", rec.GetEventType())
	}
	if rec.GetStatus() != "committed" {
		t.Fatalf("intent 行应已更新为 committed，实际 %q", rec.GetStatus())
	}
	if rec.GetProjectId() != p1 {
		t.Fatalf("归属项目应为 %s，实际 %s", p1, rec.GetProjectId())
	}
	if rec.GetTarget() == "" {
		t.Fatalf("目标（项目名）应透出，实际为空")
	}
	if rec.GetActor() != "user" || rec.GetSource() != "ui" {
		t.Fatalf("操作者/来源应透出，实际 actor=%q source=%q", rec.GetActor(), rec.GetSource())
	}
	if rec.GetTsUtc() == "" {
		t.Fatalf("时间戳应透出，实际为空")
	}

	// 项目二看不到项目一的记录
	resp2, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: p2})
	if err != nil {
		t.Fatalf("查询项目二失败: %v", err)
	}
	for _, r := range resp2.GetRecords() {
		if r.GetProjectId() != p2 {
			t.Fatalf("项目二里混进了别的项目的记录：%+v", r)
		}
	}

	// 不存在的项目 = 空，不是错误
	resp3, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: "p-nonexistent"})
	if err != nil {
		t.Fatalf("查询不存在的项目失败: %v", err)
	}
	if code := resp3.GetStatus().GetCode(); code != "" {
		t.Fatalf("空结果不该是错误，实际 [%s] %s", code, resp3.GetStatus().GetMessage())
	}
	if resp3.GetPage().GetTotal() != 0 || len(resp3.GetRecords()) != 0 {
		t.Fatalf("不存在的项目应返回空，实际 total=%d rows=%d",
			resp3.GetPage().GetTotal(), len(resp3.GetRecords()))
	}
}

// TestQueryAuditLogNewestFirstAndPaginated 验倒序与游标：
// 界面按"越靠上越新"渲染，顺序错了会把操作历史讲反。
func TestQueryAuditLogNewestFirstAndPaginated(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()

	ctx := context.Background()
	pid := newProject(t, conn, "分页项目")
	cli := pb.NewAuditServiceClient(conn)

	// 再补两条该项目的操作记录（改项目名两次），凑够 3 条。
	for i := 0; i < 2; i++ {
		name := "分页项目-改名" + string(rune('A'+i))
		upd, err := pb.NewProjectServiceClient(conn).UpdateProject(ctx,
			&pb.UpdateProjectRequest{Id: pid, Name: name})
		if err != nil {
			t.Fatalf("改项目名失败: %v", err)
		}
		if code := upd.GetStatus().GetCode(); code != "" {
			t.Fatalf("改项目名返回错误 [%s] %s", code, upd.GetStatus().GetMessage())
		}
	}

	all, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: pid})
	if err != nil {
		t.Fatalf("查询失败: %v", err)
	}
	if got := all.GetPage().GetTotal(); got != 3 {
		t.Fatalf("应有 3 条，实际 total=%d", got)
	}
	seqs := make([]int64, 0, 3)
	for _, r := range all.GetRecords() {
		seqs = append(seqs, r.GetSeq())
	}
	for i := 1; i < len(seqs); i++ {
		if seqs[i-1] <= seqs[i] {
			t.Fatalf("应为倒序（最新在前），实际 %v", seqs)
		}
	}

	// 第一页取 2 条 → 游标非空；第二页取剩下 1 条 → 游标为空
	page1, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{
		ProjectId: pid, Page: &pb.PageRequest{PageSize: 2},
	})
	if err != nil {
		t.Fatalf("第一页查询失败: %v", err)
	}
	if len(page1.GetRecords()) != 2 {
		t.Fatalf("第一页应 2 条，实际 %d", len(page1.GetRecords()))
	}
	cursor := page1.GetPage().GetNextCursor()
	if cursor == "" {
		t.Fatalf("还有下一页时游标不该为空")
	}

	page2, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{
		ProjectId: pid, Page: &pb.PageRequest{PageSize: 2, Cursor: cursor},
	})
	if err != nil {
		t.Fatalf("第二页查询失败: %v", err)
	}
	if len(page2.GetRecords()) != 1 {
		t.Fatalf("第二页应剩 1 条，实际 %d", len(page2.GetRecords()))
	}
	if page2.GetRecords()[0].GetSeq() >= page1.GetRecords()[1].GetSeq() {
		t.Fatalf("第二页应从更早的记录继续：第二页 %d，第一页末 %d",
			page2.GetRecords()[0].GetSeq(), page1.GetRecords()[1].GetSeq())
	}
	if page2.GetPage().GetNextCursor() != "" {
		t.Fatalf("没有下一页时游标应为空，实际 %q", page2.GetPage().GetNextCursor())
	}
}

// TestQueryAuditLogGlobalSearchAndFilters 验"系统设置 → 日志"的全局检索
// （设计方案 D-23 / C-14）：不带 project_id = 看全部项目，再按
// 项目 / 操作者 / 事件类型 任意组合收窄。
//
// 为什么在服务端这层再测一遍：audit 包的单测验的是 SQL，这里验的是
// **proto 字段有没有接到 QueryFilter 上** —— 漏接的表现是"界面上的筛选器
// 点了没反应、永远返回全量"，而那正是本轮要修的那类缺陷。
func TestQueryAuditLogGlobalSearchAndFilters(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()

	ctx := context.Background()
	p1 := newProject(t, conn, "全局检索项目甲")
	p2 := newProject(t, conn, "全局检索项目乙")
	cli := pb.NewAuditServiceClient(conn)
	proj := pb.NewProjectServiceClient(conn)

	// 给 p1 补两条改名记录：事件类型与"建项目"不同、操作者相同 ——
	// 这样"按事件类型收窄"与"按操作者收窄"才能分别验出来。
	for i := 0; i < 2; i++ {
		upd, err := proj.UpdateProject(ctx, &pb.UpdateProjectRequest{
			Id: p1, Name: "全局检索项目甲-改名" + string(rune('A'+i)),
		})
		if err != nil {
			t.Fatalf("改项目名失败: %v", err)
		}
		if code := upd.GetStatus().GetCode(); code != "" {
			t.Fatalf("改项目名返回错误 [%s] %s", code, upd.GetStatus().GetMessage())
		}
	}

	// ① 不带任何过滤 = 全局检索：两个项目的记录都要看得到
	all, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{})
	if err != nil {
		t.Fatalf("全局查询失败: %v", err)
	}
	if code := all.GetStatus().GetCode(); code != "" {
		t.Fatalf("全局查询返回错误 [%s] %s", code, all.GetStatus().GetMessage())
	}
	seen := map[string]bool{}
	for _, r := range all.GetRecords() {
		seen[r.GetProjectId()] = true
	}
	if !seen[p1] || !seen[p2] {
		t.Fatalf("全局检索应同时看到两个项目的记录，实际只看到 %v", seen)
	}

	// ② 按项目收窄：p1 一共 3 条（1 建 + 2 改名）
	byProject, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: p1})
	if err != nil {
		t.Fatalf("按项目查询失败: %v", err)
	}
	if got := byProject.GetPage().GetTotal(); got != 3 {
		t.Fatalf("p1 应有 3 条，实际 total=%d", got)
	}
	for _, r := range byProject.GetRecords() {
		if r.GetProjectId() != p1 {
			t.Fatalf("按项目收窄后混进了别的项目：%+v", r)
		}
	}

	// ③ 再按事件类型收窄：只剩两次改名
	byType, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{
		ProjectId: p1, EventType: "project_updated_intent",
	})
	if err != nil {
		t.Fatalf("按事件类型查询失败: %v", err)
	}
	if got := byType.GetPage().GetTotal(); got != 2 {
		t.Fatalf("project_updated_intent 应有 2 条，实际 total=%d", got)
	}
	for _, r := range byType.GetRecords() {
		if r.GetEventType() != "project_updated_intent" {
			t.Fatalf("按事件类型收窄后混进了别的类型：%+v", r)
		}
	}

	// ④ 按操作者：建项目与改名都是人在界面上做的 → user
	byUser, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{ProjectId: p1, Actor: "user"})
	if err != nil {
		t.Fatalf("按操作者查询失败: %v", err)
	}
	if got := byUser.GetPage().GetTotal(); got != 3 {
		t.Fatalf("actor=user 应有 3 条，实际 total=%d", got)
	}

	// ⑤ 库里没有的取值 → 空。**不是"忽略这个条件"**：
	//    忽略会让筛选器看起来失效（筛了却全量返回），比空结果更难查。
	byNobody, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{
		ProjectId: p1, Actor: "mcp-client",
	})
	if err != nil {
		t.Fatalf("查询失败: %v", err)
	}
	if byNobody.GetPage().GetTotal() != 0 || len(byNobody.GetRecords()) != 0 {
		t.Fatalf("无写入方的操作者应返回空，实际 total=%d rows=%d",
			byNobody.GetPage().GetTotal(), len(byNobody.GetRecords()))
	}

	// ⑥ 组合条件互相独立：p1 + user + 不存在的事件类型 → 0
	combo, err := cli.QueryAuditLog(ctx, &pb.QueryAuditLogRequest{
		ProjectId: p1, Actor: "user", EventType: "no_such_event",
	})
	if err != nil {
		t.Fatalf("组合查询失败: %v", err)
	}
	if combo.GetPage().GetTotal() != 0 {
		t.Fatalf("组合条件应各自生效（结果应为空），实际 total=%d",
			combo.GetPage().GetTotal())
	}
}
