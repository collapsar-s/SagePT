// ============================================================================
// plans_test.go · 计划任务存储层的行为判据
//
// 判据落在行为上（照 agents_test.go 的口径）：存进去什么样、读出来什么样、
// 编辑定义不动触发账、触发记账不碰定义字段、删除只删计划行不牵动任务表。
// ============================================================================

package storage

import (
	"context"
	"database/sql"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// mustPlan 造一条能通过校验的计划（NextRunAt 给一个将来时刻 —— 校验不管它，
// 但库里存着的就应该是合法 RFC 3339）。
func mustPlan(t *testing.T, s *Store, projectID, name string) PlanRow {
	t.Helper()
	p := NewPlan(name, projectID, "内置 portscan", "127.0.0.1", []int{1},
		PlanScheduleDaily, "09:00")
	p.NextRunAt = time.Now().UTC().Add(time.Hour).Format(time.RFC3339)
	return p
}

func TestPlanCreateGetList(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, s, "计划任务宿主")

	p := mustPlan(t, s, proj.ID, "每天早上扫一遍")
	if err := s.CreatePlan(ctx, p); err != nil {
		t.Fatalf("写入计划失败: %v", err)
	}

	got, gerr := s.GetPlan(ctx, p.ID)
	if gerr != nil {
		t.Fatalf("回读计划失败: %s", gerr.Message)
	}
	if got.Name != p.Name || got.Tool != p.Tool || got.Target != p.Target ||
		got.ScheduleKind != PlanScheduleDaily || got.ScheduleValue != "09:00" ||
		!got.Enabled || len(got.Ports) != 1 || got.Ports[0] != 1 {
		t.Fatalf("回读的字段与写入不一致: %+v", got)
	}
	if got.NextRunAt != p.NextRunAt {
		t.Fatalf("next_run_at 应原样落库（计算在 server 层）: %q vs %q", got.NextRunAt, p.NextRunAt)
	}
	if got.LastRunAt != "" || got.RunCount != 0 {
		t.Fatalf("新计划的触发账应是初始值: last_run=%q run_count=%d", got.LastRunAt, got.RunCount)
	}

	list, total, lerr := s.ListPlans(ctx, "早上", 0, 0)
	if lerr != nil {
		t.Fatalf("列计划失败: %s", lerr.Message)
	}
	if total != 1 || len(list) != 1 || list[0].ID != p.ID {
		t.Fatalf("keyword 应按名称匹配到这一条: total=%d len=%d", total, len(list))
	}
	if _, total2, _ := s.ListPlans(ctx, "不存在的关键字", 0, 0); total2 != 0 {
		t.Fatalf("不匹配的关键字应返回 0 条，实际 %d", total2)
	}

	enabled, eerr := s.ListEnabledPlans(ctx)
	if eerr != nil {
		t.Fatalf("读到到期清单失败: %s", eerr.Message)
	}
	if len(enabled) != 1 {
		t.Fatalf("新建默认启用，到期清单应有这一条，实际 %d 条", len(enabled))
	}
}

func TestPlanDeleteOnlyRemovesPlanRow(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, s, "删除不牵动任务")

	row, terr := NewTask(proj.ID, "port_scan", "内置 portscan", "127.0.0.1", "scheduler", nil)
	if terr != nil {
		t.Fatalf("造任务失败: %s", terr.Message)
	}
	if werr := s.CreateTask(ctx, row); werr != nil {
		t.Fatalf("写入任务失败: %s", status.As(werr).Message)
	}

	p := mustPlan(t, s, proj.ID, "删除语义看这条")
	p.LastTaskID = row.ID
	if err := s.CreatePlan(ctx, p); err != nil {
		t.Fatalf("写入计划失败: %v", err)
	}

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := s.DeletePlanTx(ctx, tx, p.ID)
		if e != nil {
			return e
		}
		if n != 1 {
			t.Fatalf("删除应影响 1 行，实际 %d", n)
		}
		return nil
	}); err != nil {
		t.Fatalf("删除计划失败: %v", err)
	}

	if _, gerr := s.GetPlan(ctx, p.ID); gerr == nil || gerr.Code != status.CodeNotFound {
		t.Fatalf("删后应 NOT_FOUND，实际 %v", gerr)
	}
	if _, gerr := s.GetTask(ctx, row.ID); gerr != nil {
		t.Fatalf("删计划不能牵动任务表（历史一条不动）: %s", gerr.Message)
	}
}

func TestPlanUniqueNameRejected(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, s, "重名计划")

	first := mustPlan(t, s, proj.ID, "同名计划")
	if err := s.CreatePlan(ctx, first); err != nil {
		t.Fatalf("第一次写入失败: %v", err)
	}
	second := mustPlan(t, s, proj.ID, "同名计划")
	err := s.CreatePlan(ctx, second)
	if status.As(err).Code != status.CodeAlreadyExists {
		t.Fatalf("重名应报 ALREADY_EXISTS，实际 %v", err)
	}
}

func TestPlanRowValidation(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, s, "校验计划")

	cases := []struct {
		name   string
		mutate func(*PlanRow)
	}{
		{"名字为空", func(p *PlanRow) { p.Name = "  " }},
		{"项目为空", func(p *PlanRow) { p.ProjectID = "" }},
		{"工具为空", func(p *PlanRow) { p.Tool = "" }},
		{"目标为空", func(p *PlanRow) { p.Target = "" }},
		{"周期类型不认识", func(p *PlanRow) { p.ScheduleKind = "cron" }},
		{"每天定点的时刻不合法", func(p *PlanRow) { p.ScheduleValue = "24:00" }},
		{"每隔 N 小时越界", func(p *PlanRow) {
			p.ScheduleKind = PlanScheduleIntervalHours
			p.ScheduleValue = "169"
		}},
	}
	for _, c := range cases {
		p := mustPlan(t, s, proj.ID, "校验-"+c.name)
		c.mutate(&p)
		err := s.CreatePlan(ctx, p)
		if status.As(err).Code != status.CodeInvalidArgument {
			t.Fatalf("%s 应报 INVALID_ARGUMENT，实际 %v", c.name, err)
		}
	}
}

func TestPlanUpdateKeepsRunAccounting(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	proj := mustProject(t, s, "改定义不清账")

	p := mustPlan(t, s, proj.ID, "编辑不清账")
	if err := s.CreatePlan(ctx, p); err != nil {
		t.Fatalf("写入计划失败: %v", err)
	}
	// 先记一笔"跑过一次"的账。
	lastRun := time.Now().UTC().Format(time.RFC3339)
	next := time.Now().UTC().Add(2 * time.Hour).Format(time.RFC3339)
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdatePlanRunStateTx(ctx, tx, p.ID, lastRun, "task-1", next, "", true)
	}); err != nil {
		t.Fatalf("记触发账失败: %v", err)
	}

	// 改定义字段：换目标、停用。
	p.Target = "10.0.0.1"
	p.Enabled = false
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := s.UpdatePlanTx(ctx, tx, p)
		if e != nil {
			return e
		}
		if n != 1 {
			t.Fatalf("更新应影响 1 行，实际 %d", n)
		}
		return nil
	}); err != nil {
		t.Fatalf("更新计划失败: %v", err)
	}

	got, gerr := s.GetPlan(ctx, p.ID)
	if gerr != nil {
		t.Fatalf("回读失败: %s", gerr.Message)
	}
	if got.Target != "10.0.0.1" || got.Enabled {
		t.Fatalf("定义字段应已更新: %+v", got)
	}
	if got.RunCount != 1 || got.LastTaskID != "task-1" || got.LastRunAt != lastRun {
		t.Fatalf("改定义不能清触发账: run_count=%d last_task=%q last_run=%q",
			got.RunCount, got.LastTaskID, got.LastRunAt)
	}
	if got.NextRunAt != p.NextRunAt {
		t.Fatalf("next_run_at 应原样写调用方给的那份（计算在 server 层）: %q vs %q", got.NextRunAt, p.NextRunAt)
	}

	// 停用后不再出现在到期清单里。
	if enabled, _ := s.ListEnabledPlans(ctx); len(enabled) != 0 {
		t.Fatalf("停用的计划不应进到期清单，实际 %d 条", len(enabled))
	}
}

func TestPlanRunStateZeroAffectedOnMissingRow(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdatePlanRunStateTx(ctx, tx, "plan-none",
			"", "", time.Now().UTC().Format(time.RFC3339), "", false)
	})
	if status.As(err).Code != status.CodeNotFound {
		t.Fatalf("给不存在的计划记账应报 NOT_FOUND，实际 %v", err)
	}
}
