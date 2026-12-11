// ============================================================================
// scheduler_test.go · 计划任务调度循环与 RPC 的行为判据
//
// 判据落在**行为**上（照 maintenance_test.go 的口径：直接调 tick，不等真实 ticker）：
//   · nextRunAfter 纯函数的边界（恰好到点算明天 / 跨天 / 整点对齐 / 非法值拒）；
//   · 启动首轮看到已到期 = 离线错过 → 跳过 + 记原因 + 推进（不补跑）；
//   · 亲眼看着到期的槽位 → 真触发：source=scheduler、审计 actor=system、
//     计划行记账完整（run_count / last_task_id / next_run 推进）；
//   · 上一实例没跑完 → 本轮让路并记原因；
//   · RPC 全链：建（审计预写）→ 列（派生列现查）→ 删（历史任务不动、快照进审计）。
// ============================================================================

package server

import (
	"context"
	"database/sql"
	"strings"
	"testing"
	"time"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// ── nextRunAfter（纯函数）───────────────────────────────────────────────────

func TestNextRunAfterDaily(t *testing.T) {
	// 「每天 HH:MM」的 HH:MM 是**本地墙上时间**，锚在 time.Local（10-27 bug
	// 审查 #4：此前锚 after.Location()，调度侧 after 来自落库的 UTC
	// next_run_at，UTC+8 机器第二轮起 HH:MM 被读成 UTC 的，09:00 变 17:00）。
	// 用固定时区 UTC+8 钉死语义，与跑测试的机器真实时区无关。
	old := time.Local
	time.Local = time.FixedZone("测试+8", 8*3600)
	defer func() { time.Local = old }()

	localDay := func(d, h, m int) time.Time {
		return time.Date(2026, 10, d, h, m, 0, 0, time.Local)
	}
	cases := []struct {
		name  string
		at    time.Time
		value string
		want  time.Time
	}{
		{"还没到点：今天那个时刻（本地）", localDay(26, 8, 0), "09:00", localDay(26, 9, 0)},
		{"恰好到点：算明天（这一槽就是现在这轮，下一槽在明天）", localDay(26, 9, 0), "09:00", localDay(27, 9, 0)},
		{"过了点：明天同一时刻", localDay(26, 23, 30), "09:00", localDay(27, 9, 0)},
		// 调度侧现场（咬缺陷的那条腿）：after 是落库的 UTC next_run_at
		// （01:00Z = 本地 09:00，恰好到点）→ 下一槽 = 明天本地 09:00。
		// 缺陷版会把它读成"UTC 的 09:00"→ 当天 09:00Z（本地 17:00）。
		{"after 带 UTC 时区：01:00Z=本地09:00 恰好到点 → 明天本地09:00",
			time.Date(2026, 10, 28, 1, 0, 0, 0, time.UTC), "09:00", localDay(29, 9, 0)},
		{"after 带 UTC 时区且本地已过点：01:00Z 时本地 09:00 已过 → 明天",
			time.Date(2026, 10, 28, 1, 0, 0, 0, time.UTC), "08:00", localDay(29, 8, 0)},
	}
	for _, c := range cases {
		got, err := nextRunAfter(storage.PlanScheduleDaily, c.value, c.at)
		if err != nil {
			t.Fatalf("%s：合法周期不应报错: %s", c.name, err.Message)
		}
		if !got.Equal(c.want) {
			t.Fatalf("%s：want %s got %s", c.name, c.want, got)
		}
	}
	if _, err := nextRunAfter(storage.PlanScheduleDaily, "24:00", time.Now()); err == nil {
		t.Fatal("非法时刻应被拒")
	}
}

func TestNextRunAfterIntervalHours(t *testing.T) {
	due := time.Date(2026, 10, 26, 8, 0, 0, 0, time.UTC)
	got, err := nextRunAfter(storage.PlanScheduleIntervalHours, "6", due)
	if err != nil {
		t.Fatalf("合法周期不应报错: %s", err.Message)
	}
	if want := due.Add(6 * time.Hour); !got.Equal(want) {
		t.Fatalf("每隔 N 小时应对齐到期槽位 +N：want %s got %s", want, got)
	}
	if _, err := nextRunAfter(storage.PlanScheduleIntervalHours, "0", due); err == nil {
		t.Fatal("N=0 应被拒")
	}
	if _, err := nextRunAfter("cron", "*/5", due); err == nil {
		t.Fatal("不认识的周期类型应被拒")
	}
}

// ── 调度循环（直接调 tick，不等 ticker）────────────────────────────────────

// seedPlanForTest 直接走存储层备料（不走 RPC），返回计划行。
// 工具用内置 portscan、目标 127.0.0.1:1 —— 真触发时扫得快、不出网。
func seedPlanForTest(t *testing.T, h *harness, projectID, name, nextRunAt string) storage.PlanRow {
	t.Helper()
	p := storage.NewPlan(name, projectID, tools.BuiltinPortScan, "127.0.0.1", []int{1},
		storage.PlanScheduleDaily, "09:00")
	p.NextRunAt = nextRunAt
	if err := h.deps.Store.CreatePlan(context.Background(), p); err != nil {
		t.Fatalf("种计划失败: %v", err)
	}
	return p
}

func TestSchedulerMissedPlanIsSkippedNotCaughtUp(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	pid := newProject(t, dialWithToken(t, h.addr), "错过不补-宿主")

	due := time.Now().UTC().Add(-2 * time.Hour).Format(time.RFC3339)
	p := seedPlanForTest(t, h, pid, "离线期间到期的计划", due)

	// 启动首轮：seen 空 → 这个槽位是"没见过就已到期" = 离线错过。
	schedulerTick(ctx, h.deps, map[string]string{}, time.Now(), "启动首轮")

	got, gerr := h.deps.Store.GetPlan(ctx, p.ID)
	if gerr != nil {
		t.Fatalf("回读计划失败: %s", gerr.Message)
	}
	if got.RunCount != 0 || got.LastRunAt != "" || got.LastTaskID != "" {
		t.Fatalf("错过不补：不该建出任务，实际 %+v", got)
	}
	if got.LastSkipReason == "" {
		t.Fatal("跳过必须留下原因（列表要看得见为什么没跑）")
	}
	next, _ := time.Parse(time.RFC3339, got.NextRunAt)
	// "推进到下一个 09:00"的确切形状：小时=9、分=0、在未来
	// （相对时长会跟着当前钟点漂，不是稳定判据）。
	// 「每天 09:00」是本地墙上时间（10-27 bug 审查 #4 起口径）：落库是 UTC，
	// 断言按本地墙钟折算 —— 旧断言直接比 UTC 小时，把缺陷口径钉成了契约。
	if next.In(time.Local).Hour() != 9 || next.In(time.Local).Minute() != 0 || !next.After(time.Now()) {
		t.Fatalf("next_run 应推进到未来的某个 09:00，实际 %s", got.NextRunAt)
	}
}

func TestSchedulerFiresWatchedDuePlan(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	pid := newProject(t, dialWithToken(t, h.addr), "到期触发-宿主")

	due := time.Now().UTC().Add(-time.Minute)
	p := seedPlanForTest(t, h, pid, "到点的计划", due.Format(time.RFC3339))

	// 上一轮亲眼见过这个槽位（seen 里记着同一个 next_run）→ 这轮到期 = 真触发。
	seen := map[string]string{p.ID: p.NextRunAt}
	schedulerTick(ctx, h.deps, seen, time.Now(), "每分钟")

	got, gerr := h.deps.Store.GetPlan(ctx, p.ID)
	if gerr != nil {
		t.Fatalf("回读计划失败: %s", gerr.Message)
	}
	if got.RunCount != 1 || got.LastTaskID == "" || got.LastRunAt == "" || got.LastSkipReason != "" {
		t.Fatalf("触发后计划应记账完整: %+v", got)
	}
	next, _ := time.Parse(time.RFC3339, got.NextRunAt)
	// 「每天 09:00」是本地墙上时间（10-27 bug 审查 #4 起口径）：落库是 UTC，
	// 断言按本地墙钟折算 —— 旧断言直接比 UTC 小时，把缺陷口径钉成了契约。
	if next.In(time.Local).Hour() != 9 || next.In(time.Local).Minute() != 0 || !next.After(time.Now()) {
		t.Fatalf("next_run 应推进到未来的某个 09:00，实际 %s", got.NextRunAt)
	}

	taskRow, terr := h.deps.Store.GetTask(ctx, got.LastTaskID)
	if terr != nil {
		t.Fatalf("触发建出的任务应可读: %s", terr.Message)
	}
	if taskRow.Source != "scheduler" {
		t.Fatalf("任务来源应为 scheduler，实际 %q", taskRow.Source)
	}
	if !strings.Contains(taskRow.Config, p.ID) {
		t.Fatalf("任务 config 应带 plan_id（事后答得出「这条任务是哪个计划发的」）: %q", taskRow.Config)
	}
	// 审计：到期触发那条 task_created_intent 的操作者必须是 system（记「系统·定时」）。
	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{EventType: "task_created_intent"})
	if qerr != nil || len(recs) == 0 {
		t.Fatalf("应查到 task_created_intent 审计: %v", qerr)
	}
	found := false
	for _, r := range recs {
		if r.Actor == audit.ActorSystem && r.Target == "127.0.0.1" {
			found = true
		}
	}
	if !found {
		t.Fatal("调度触发的那条审计操作者应是 system（「系统·定时」口径）")
	}
	// 等任务跑完再收尾（清理会关库，别让执行 goroutine 活到那之后）。
	waitTaskTerminal(ctx, h.deps, taskRow.ID, 20*time.Second)
}

func TestSchedulerSkipsWhenPreviousInstanceRunning(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	pid := newProject(t, dialWithToken(t, h.addr), "单实例-宿主")

	// 上一实例：建一条任务但**不起跑**（pending 非终态 = 还没跑完）。
	row, serr := createTaskCore(ctx, h.deps, createTaskArgs{
		ProjectID: pid,
		Type:      taskTypeForTool(tools.BuiltinPortScan),
		Tool:      tools.BuiltinPortScan,
		Target:    "127.0.0.1",
		Source:    "scheduler",
		Ports:     []int{1},
		Actor:     audit.ActorSystem,
	})
	if serr != nil {
		t.Fatalf("造上一实例失败: %s", serr.Message)
	}

	due := time.Now().UTC().Add(-time.Minute)
	p := seedPlanForTest(t, h, pid, "上一实例没跑完的计划", due.Format(time.RFC3339))
	// 把上一实例挂到计划上（记账口径：fired=false，不动 run_count）。
	if err := h.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return h.deps.Store.UpdatePlanRunStateTx(ctx, tx, p.ID,
			"", row.ID, p.NextRunAt, "", false)
	}); err != nil {
		t.Fatalf("挂上一实例失败: %v", err)
	}

	seen := map[string]string{p.ID: p.NextRunAt}
	schedulerTick(ctx, h.deps, seen, time.Now(), "每分钟")

	got, gerr := h.deps.Store.GetPlan(ctx, p.ID)
	if gerr != nil {
		t.Fatalf("回读计划失败: %s", gerr.Message)
	}
	if got.RunCount != 0 {
		t.Fatalf("上一实例没跑完就不该再发：run_count=%d", got.RunCount)
	}
	if got.LastSkipReason == "" {
		t.Fatal("让路必须留下原因")
	}
	next, _ := time.Parse(time.RFC3339, got.NextRunAt)
	// 「每天 09:00」是本地墙上时间（10-27 bug 审查 #4 起口径）：落库是 UTC，
	// 断言按本地墙钟折算 —— 旧断言直接比 UTC 小时，把缺陷口径钉成了契约。
	if next.In(time.Local).Hour() != 9 || next.In(time.Local).Minute() != 0 || !next.After(time.Now()) {
		t.Fatalf("让路也要推进 next_run（不排队追赶），实际 %s", got.NextRunAt)
	}
}

// ── RPC 全链 ────────────────────────────────────────────────────────────────

func planUpsert(t *testing.T, conn *grpc.ClientConn, req *pb.UpsertPlanRequest) *pb.UpsertPlanResponse {
	t.Helper()
	resp, err := pb.NewPlanServiceClient(conn).UpsertPlan(context.Background(), req)
	if err != nil {
		t.Fatalf("UpsertPlan RPC 失败: %v", err)
	}
	return resp
}

func TestPlanRPCLifecycle(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	pid := newProject(t, conn, "计划任务-RPC 宿主")

	created := planUpsert(t, conn, &pb.UpsertPlanRequest{
		Name:          "每天早上全端口侦察",
		ProjectId:     pid,
		Tool:          tools.BuiltinPortScan,
		Target:        "127.0.0.1",
		Ports:         []int32{1},
		ScheduleKind:  storage.PlanScheduleDaily,
		ScheduleValue: "09:00",
	})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建应成功，实际 %s: %s", code, created.GetStatus().GetMessage())
	}
	if !created.GetCreated() || created.GetPlan().GetId() == "" {
		t.Fatalf("应回 created=true 与编号: %+v", created.GetPlan())
	}
	if created.GetPlan().GetNextRunAt() == "" {
		t.Fatal("核心应算好 next_run_at 落库")
	}
	if created.GetPlan().GetProjectName() == "" {
		t.Fatal("回读应带派生列 project_name")
	}

	// 保存时拦"到期必然失败"的三件事之一：未登记的工具。
	bad := planUpsert(t, conn, &pb.UpsertPlanRequest{
		Name: "工具没登记", ProjectId: pid, Tool: "不存在的工具",
		Target: "127.0.0.1", ScheduleKind: storage.PlanScheduleDaily, ScheduleValue: "09:00",
	})
	if bad.GetStatus().GetCode() == "" {
		t.Fatal("未登记的工具应被当场拒")
	}

	// 第一版只支持扫描类（口径 §102①）：HTTP / API 调用不是扫描 —— 保存当场拒
	// （2026-10-27 真机验收发现它摆进了下拉且核心不拦，补上这条纵深）。
	httpreq := planUpsert(t, conn, &pb.UpsertPlanRequest{
		Name: "定时调 API", ProjectId: pid, Tool: tools.BuiltinHTTPRequest,
		Target: "127.0.0.1", ScheduleKind: storage.PlanScheduleDaily, ScheduleValue: "09:00",
	})
	if httpreq.GetStatus().GetCode() == "" ||
		!strings.Contains(httpreq.GetStatus().GetMessage(), "扫描类") {
		t.Fatalf("HTTP / API 调用应被当场拒并说明口径: %+v", httpreq.GetStatus())
	}

	listed, err := pb.NewPlanServiceClient(conn).ListPlans(context.Background(),
		&pb.ListPlansRequest{Keyword: "侦察"})
	if err != nil {
		t.Fatalf("ListPlans RPC 失败: %v", err)
	}
	if listed.GetStatus().GetCode() != "" || listed.GetPage().GetTotal() != 1 ||
		len(listed.GetPlans()) != 1 || listed.GetPlans()[0].GetId() != created.GetPlan().GetId() {
		t.Fatalf("列表应只有这一条: total=%d len=%d", listed.GetPage().GetTotal(), len(listed.GetPlans()))
	}

	// 更新：改目标 —— 触发账仍为初始值（run_count=0）。
	updated := planUpsert(t, conn, &pb.UpsertPlanRequest{
		Id: created.GetPlan().GetId(), Name: "每天早上全端口侦察",
		ProjectId: pid, Tool: tools.BuiltinPortScan, Target: "127.0.0.2",
		Ports: []int32{1}, ScheduleKind: storage.PlanScheduleDaily, ScheduleValue: "09:00",
		Enabled: true,
	})
	if code := updated.GetStatus().GetCode(); code != "" || updated.GetCreated() {
		t.Fatalf("更新应成功且 created=false，实际 %s / %v", code, updated.GetCreated())
	}
	if updated.GetPlan().GetTarget() != "127.0.0.2" || updated.GetPlan().GetRunCount() != 0 {
		t.Fatalf("更新后字段应生效且不清账: %+v", updated.GetPlan())
	}

	// 删除：历史任务不动（这里没有任务，断言"删完回名字 + 再删 NOT_FOUND"）。
	deleted, derr := pb.NewPlanServiceClient(conn).DeletePlan(context.Background(),
		&pb.DeletePlanRequest{Id: created.GetPlan().GetId()})
	if derr != nil {
		t.Fatalf("DeletePlan RPC 失败: %v", derr)
	}
	if deleted.GetStatus().GetCode() != "" || deleted.GetName() != "每天早上全端口侦察" {
		t.Fatalf("删除应成功并回名字: %+v", deleted.GetStatus())
	}
	again, aerr := pb.NewPlanServiceClient(conn).DeletePlan(context.Background(),
		&pb.DeletePlanRequest{Id: created.GetPlan().GetId()})
	if aerr != nil {
		t.Fatalf("重复删除 RPC 失败: %v", aerr)
	}
	if again.GetStatus().GetCode() == "" {
		t.Fatal("重复删除应 NOT_FOUND")
	}

	// 审计链：恰好三条（created / updated / deleted），被拒的工具那条**不留审计**。
	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{})
	if qerr != nil {
		t.Fatalf("查审计失败: %s", qerr.Message)
	}
	planEvents := map[string]int{}
	for _, r := range recs {
		switch r.EventType {
		case "plan_created_intent", "plan_updated_intent", "plan_deleted_intent":
			planEvents[r.EventType]++
		}
	}
	if planEvents["plan_created_intent"] != 1 || planEvents["plan_updated_intent"] != 1 ||
		planEvents["plan_deleted_intent"] != 1 {
		t.Fatalf("计划审计应各恰好一条: %v", planEvents)
	}
}
