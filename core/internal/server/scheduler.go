// ============================================================================
// scheduler.go · 计划任务（定时扫描）的调度循环
//
// 口径（登记簿 §102①，双栏清单钉死）：
//   · 每分钟看一眼到期计划（+ 启动 15s 首轮，让端口监听先就位）；
//   · **错过不补**：到期判定带进程内"上次见过的 next_run"记忆 ——
//     上一轮亲眼见过这个槽位、这轮到点了 → 触发；
//     启动首轮就看到已到期的 = 核心离线期间错过 → 跳过并记原因，next_run 照常推进；
//   · 同一计划同时只跑一个实例：到期时上一实例未结束 → 本轮跳过并记原因；
//   · 触发 = createTaskCore（source=scheduler、actor=system、IdemKey 带计划编号
//     与到期槽位）→ Executor.Start，照工作流工具节点的同一条路；
//   · 时区："每天定点 HH:MM" 按核心所在机器的本地时间算（使用者的钟），
//     落库一律转 UTC RFC 3339。
//
// ⚠️ 本文件是"到点触发什么"的**单点**：周期怎么算（nextRunAfter）、跳过原因的
// 措辞都在这里。存储层不懂时间语义，界面只显示 —— 别处不许再算一遍 next_run。
// ============================================================================

package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"log"
	"strconv"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
)

const (
	schedulerTickInterval = time.Minute      // 每分钟看一眼（口径 §102①）
	schedulerFirstWait    = 15 * time.Second // 启动首轮稍等：让端口监听与健康检查先就位
)

// StartScheduler 拉起计划任务调度循环，返回停止函数（照 StartMaintenance 同一形态）。
func StartScheduler(ctx context.Context, deps Deps) func() {
	done := make(chan struct{})
	// seen 是"上一轮见过的 next_run"（plan id → 那时看到的槽位）。
	// 进程重启即清空 —— 重启后第一次看到已到期的计划，按"离线错过"跳过，这就是口径。
	seen := map[string]string{}
	run := func(reason string) {
		schedulerTick(ctx, deps, seen, time.Now(), reason)
	}
	go func() {
		select {
		case <-time.After(schedulerFirstWait):
			run("启动首轮")
		case <-done:
			return
		}
	}()
	go func() {
		ticker := time.NewTicker(schedulerTickInterval)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				run("每分钟")
			case <-done:
				return
			}
		}
	}()
	return func() { close(done) }
}

// schedulerTick 跑一轮：读启用计划 → 逐条判到期 → 触发或跳过。
// 任何一条失败都不影响其余计划（一条卡死不该停摆别人的钟）。
func schedulerTick(ctx context.Context, deps Deps, seen map[string]string, now time.Time, reason string) {
	plans, err := deps.Store.ListEnabledPlans(ctx)
	if err != nil {
		log.Printf("[scheduler] 读到期清单失败（%s）：%v", reason, err)
		return
	}
	for _, p := range plans {
		schedulerTickOne(ctx, deps, seen, p, now)
	}
}

// schedulerTickOne 处理一条计划的到期判定。
func schedulerTickOne(ctx context.Context, deps Deps, seen map[string]string, p storage.PlanRow, now time.Time) {
	due, perr := time.Parse(time.RFC3339, p.NextRunAt)
	if perr != nil {
		// 库里存着解析不了的时间 = 数据坏了，如实记原因并停在原地（不推进不触发）。
		log.Printf("[scheduler] 计划 %s 的 next_run_at 解析不了（%q）：%v", p.ID, p.NextRunAt, perr)
		settlePlanRun(ctx, deps, p, p.LastRunAt, p.LastTaskID, p.NextRunAt,
			"next_run_at 存的值解析不了，本轮未动（数据问题）", false)
		return
	}
	watched := seen[p.ID] == p.NextRunAt
	seen[p.ID] = p.NextRunAt
	if due.After(now) {
		return // 还没到点
	}
	if !watched {
		// 进程没见过这个槽位它就已经到期 = 核心离线期间错过。口径：不补跑。
		next, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, due)
		if nerr != nil {
			log.Printf("[scheduler] 计划 %s 的周期算不出下一次（%s %s）：%v",
				p.ID, p.ScheduleKind, p.ScheduleValue, nerr)
			return
		}
		settlePlanRun(ctx, deps, p, p.LastRunAt, p.LastTaskID, next.UTC().Format(time.RFC3339),
			"到期时核心未在运行，按「错过不补」口径跳过这一次", false)
		return
	}
	// 同一计划同时只跑一个实例：上一实例没跑完，本轮让路（next_run 照常推进，不排队追赶）。
	if p.LastTaskID != "" {
		if t, gerr := deps.Store.GetTask(ctx, p.LastTaskID); gerr == nil && !task.IsTerminal(t.Status) {
			next, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, due)
			if nerr != nil {
				log.Printf("[scheduler] 计划 %s 的周期算不出下一次：%v", p.ID, nerr)
				return
			}
			settlePlanRun(ctx, deps, p, p.LastRunAt, p.LastTaskID, next.UTC().Format(time.RFC3339),
				"到期时上一实例未结束（同一计划同时只跑一个），本轮跳过", false)
			return
		}
	}
	firePlan(ctx, deps, p, due, now)
}

// firePlan 到期触发：建任务（唯一公共段）→ 立即起跑 → 记账推进 next_run。
func firePlan(ctx context.Context, deps Deps, p storage.PlanRow, due, now time.Time) {
	nowStr := now.UTC().Format(time.RFC3339)
	// 幂等键带上到期槽位：万一"建了任务还没记账"进程就断了，重启后同一槽位
	// 也不会真发两枪（第二次 createTaskCore 按幂等键回查拿到同一条任务）。
	idemKey := fmt.Sprintf("plan-%s-%s", p.ID, due.UTC().Format("20060102T150405Z"))
	cfg, _ := json.Marshal(map[string]any{
		"plan_id":   p.ID,
		"plan_name": p.Name,
	})
	t, serr := createTaskCore(ctx, deps, createTaskArgs{
		ProjectID: p.ProjectID,
		Type:      taskTypeForTool(p.Tool),
		Tool:      p.Tool,
		Target:    p.Target,
		Source:    "scheduler",
		Ports:     p.Ports,
		Actor:     audit.ActorSystem,
		IdemKey:   idemKey,
		Config:    string(cfg),
		Purpose:   "计划任务到期触发",
		// 归档项目那句用动作名：计划这条路上使用者看到的动作是"到期自动发任务"。
		ArchivePurpose: "到期自动发任务",
	})
	if serr != nil {
		// 到期但建不了（工具被移除 / 项目归档…）：原因如实记账，这一槽放弃（不补）。
		next, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, due)
		if nerr != nil {
			log.Printf("[scheduler] 计划 %s 建任务被拒且算不出下一次：%v（%s）", p.ID, nerr, serr.Message)
			return
		}
		settlePlanRun(ctx, deps, p, p.LastRunAt, p.LastTaskID, next.UTC().Format(time.RFC3339),
			"到期建任务被拒："+serr.Message, false)
		return
	}
	publishTaskEvent(deps, t.ProjectID, t.ID, t.Status, t.Progress, "")

	started, serr2 := deps.Executor.Start(ctx, t.ID)
	if serr2 != nil {
		publishTaskEvent(deps, t.ProjectID, t.ID, t.Status, t.Progress, "")
		// 任务已建（审计在 createTaskCore 里），起跑失败如实记在计划上 —— 不回滚不假装没发过。
		next, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, due)
		if nerr != nil {
			log.Printf("[scheduler] 计划 %s 起任务失败且算不出下一次：%v（%s）", p.ID, nerr, serr2.Message)
			return
		}
		settlePlanRun(ctx, deps, p, nowStr, t.ID, next.UTC().Format(time.RFC3339),
			"任务已建但起跑失败："+serr2.Message, true)
		return
	}
	publishTaskEvent(deps, started.ProjectID, started.ID, started.Status, started.Progress, "")

	next, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, due)
	if nerr != nil {
		log.Printf("[scheduler] 计划 %s 触发成功但算不出下一次：%v", p.ID, nerr)
		return
	}
	settlePlanRun(ctx, deps, p, nowStr, t.ID, next.UTC().Format(time.RFC3339), "", true)
}

// settlePlanRun 把这一轮的结算写回计划行：上次触发时间 / 上次任务 / 下次槽位 /
// 跳过原因 / 触发计数。一次写全（UpdatePlanRunStateTx），不留中间态。
// nextRunAt 传已格式化的 RFC 3339 字符串 —— 数据坏档那支要传原值（不动槽位）。
func settlePlanRun(ctx context.Context, deps Deps, p storage.PlanRow,
	lastRunAt, lastTaskID, nextRunAt, reason string, fired bool) {
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return deps.Store.UpdatePlanRunStateTx(ctx, tx, p.ID,
			lastRunAt, lastTaskID, nextRunAt, reason, fired)
	})
	if werr != nil {
		log.Printf("[scheduler] 计划 %s 的触发记账写不进去：%v", p.ID, werr)
	}
}

// nextRunAfter 算下一槽位（本文件单点的周期语义）。
//
//	daily「HH:MM」：after 之后的第一个**本地墙上时刻**（恰好等于 after 的不算 —— 已经是"这一次"）。
//	HH:MM 锚在 time.Local 折算，**不随 after 携带的时区走** —— 调度侧的 after
//	来自落库的 UTC next_run_at（Location=UTC），拿它定锚就把 HH:MM 读成了
//	UTC 的：UTC+8 机器「每天 09:00」第二轮起变 17:00 触发（10-27 bug 审查 #4；
//	创建侧传 time.Now() 是本地时区，所以首轮一直是对的，更具迷惑性）。
//	interval_hours「N」：after + N 小时（推进传"到期槽位"，保证整点对齐不漂移）。
//
// 返回 UTC（落库口径）。错误只在周期代号/值不合法时发生 —— 存储层 checkPlanRow
// 已挡过一道，这里再挡是因为它也可能被未来的调用方直接拿去用。
func nextRunAfter(kind, value string, after time.Time) (time.Time, *status.Error) {
	switch kind {
	case storage.PlanScheduleDaily:
		parts := strings.SplitN(value, ":", 2)
		if len(parts) != 2 {
			return time.Time{}, status.InvalidArgument("每天定点的时刻必须是 HH:MM：%q", value)
		}
		hh, err1 := strconv.Atoi(parts[0])
		mm, err2 := strconv.Atoi(parts[1])
		if err1 != nil || err2 != nil || hh < 0 || hh > 23 || mm < 0 || mm > 59 {
			return time.Time{}, status.InvalidArgument("每天定点的时刻必须是 HH:MM（24 小时制）：%q", value)
		}
		// 墙上时刻按调度器所在时区（time.Local）定锚；after 只用来回答
		// "今天这个点过没过"（跨时区比较按绝对时刻，Location 无关）。
		local := after.In(time.Local)
		candidate := time.Date(local.Year(), local.Month(), local.Day(), hh, mm, 0, 0, time.Local)
		if !candidate.After(after) {
			candidate = candidate.AddDate(0, 0, 1)
		}
		return candidate.UTC(), nil
	case storage.PlanScheduleIntervalHours:
		n, err := strconv.Atoi(value)
		if err != nil || n < 1 {
			return time.Time{}, status.InvalidArgument("每隔 N 小时的 N 必须是正整数：%q", value)
		}
		return after.Add(time.Duration(n) * time.Hour).UTC(), nil
	default:
		return time.Time{}, status.InvalidArgument(
			"不认识的周期类型：%s（当前支持 daily / interval_hours）", kind)
	}
}
