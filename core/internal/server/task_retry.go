package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

// SettingKeyTaskRetryAuto 是「任务失败自动重试」在核心 settings 表里的键。
// Python 侧 app/core/core_settings.py::KEY_TASK_RETRY_AUTO 必须同值。
const SettingKeyTaskRetryAuto = "task.retry.auto"

// AutoRetryMax 是自动重试档位上限（1..3）。
const AutoRetryMax = 3

// AutoRetryLimit 把设置值折成最多自动重试次数；档外与关闭都回落 0。
func AutoRetryLimit(value string) int {
	n, err := strconv.Atoi(strings.TrimSpace(value))
	if err != nil || n <= 0 {
		return 0
	}
	if n > AutoRetryMax {
		return AutoRetryMax
	}
	return n
}

func taskRetryDelay(attempt int) time.Duration {
	switch attempt {
	case 1:
		return 5 * time.Second
	case 2:
		return 15 * time.Second
	default:
		return 45 * time.Second
	}
}

func humanDelay(d time.Duration) string {
	if d%time.Second == 0 {
		return fmt.Sprintf("%d 秒", int(d/time.Second))
	}
	return d.String()
}

// taskRetryPlanner 在失败终态事务里把“是否自动重试”落成持久任务。
// 决定由任务生命周期这一侧做，执行器只提供终态提交事务。
type taskRetryPlanner struct {
	store *storage.Store
	limit int
}

func NewTaskRetryPlanner(store *storage.Store, limit int) executor.TerminalRetryPlanner {
	return &taskRetryPlanner{store: store, limit: limit}
}

func (p *taskRetryPlanner) PlanTerminalTx(
	ctx context.Context, tx *sql.Tx, t storage.TaskRow, finalStatus string,
) (executor.TerminalRetryPlan, error) {
	if finalStatus != task.StatusFailed || p.limit <= 0 {
		return executor.TerminalRetryPlan{}, nil
	}
	groupID := t.AttemptGroupID
	if groupID == "" {
		groupID = t.ID
	}
	newer, err := p.store.HasNewerAttemptTx(ctx, tx, groupID, t.AttemptNo)
	if err != nil {
		return executor.TerminalRetryPlan{}, err
	}
	if newer {
		return executor.TerminalRetryPlan{}, nil
	}
	used, err := p.store.CountAutoRetryAttemptsTx(ctx, tx, groupID)
	if err != nil {
		return executor.TerminalRetryPlan{}, err
	}
	if used >= p.limit {
		return executor.TerminalRetryPlan{
			Attempt: used + 1,
			Limit:   p.limit,
			Note: fmt.Sprintf("自动重试已用尽（共 %d 次均失败），不再重试",
				p.limit),
		}, nil
	}
	round := used + 1
	delay := taskRetryDelay(round)
	due := time.Now().Add(delay)
	job := storage.TaskRetryJobRow{
		OriginTaskID:   t.ID,
		AttemptGroupID: groupID,
		RetryRound:     round,
		DueAt:          storage.FormatRetryTime(due),
		Status:         storage.RetryJobScheduled,
		IdemKey:        fmt.Sprintf("auto-retry:%s:%d", t.ID, round),
	}
	inserted, err := p.store.ScheduleTaskRetryTx(ctx, tx, job)
	if err != nil {
		return executor.TerminalRetryPlan{}, err
	}
	if !inserted {
		return executor.TerminalRetryPlan{}, nil
	}
	return executor.TerminalRetryPlan{
		Scheduled: true,
		Attempt:   round,
		Limit:     p.limit,
		Delay:     delay,
		Note: fmt.Sprintf(
			"将在 %s 后自动重试（第 %d / %d 次）—— 重试会派生一条新任务，本条留档",
			humanDelay(delay), round, p.limit,
		),
	}, nil
}

// taskRetryWorker 从 SQLite 延迟任务表领取到期自动重试，不依赖进程内计时器
// 保存重试意图，因此核心重启后仍会继续处理。
type taskRetryWorker struct {
	deps     Deps
	interval time.Duration
	lease    time.Duration
}

const (
	taskRetryPollInterval = 500 * time.Millisecond
	taskRetryLease        = 30 * time.Second
	taskRetryBatchSize    = 20
)

// StartTaskRetryWorker 拉起持久化自动重试循环，返回停止函数。
func StartTaskRetryWorker(ctx context.Context, deps Deps) func() {
	w := &taskRetryWorker{
		deps: deps, interval: taskRetryPollInterval, lease: taskRetryLease,
	}
	if err := deps.Store.ResetClaimedTaskRetryJobs(ctx, time.Now()); err != nil {
		fmt.Printf("[task-retry] 启动时释放上次租约失败：%v\n", err)
	}
	done := make(chan struct{})
	go func() {
		ticker := time.NewTicker(w.interval)
		defer ticker.Stop()
		w.runOnce(ctx, time.Now())
		for {
			select {
			case <-ticker.C:
				w.runOnce(ctx, time.Now())
			case <-done:
				return
			case <-ctx.Done():
				return
			}
		}
	}()
	return func() { close(done) }
}

func (w *taskRetryWorker) runOnce(ctx context.Context, now time.Time) {
	_ = runDueTaskRetries(ctx, w.deps, now, w.lease)
}

// runDueTaskRetries 是 worker 的单轮核心；拆分出来便于测试重启、租约与并发边界。
func runDueTaskRetries(
	ctx context.Context, deps Deps, now time.Time, lease time.Duration,
) error {
	if required, ierr := deps.Store.IsolationRequired(ctx); ierr != nil {
		return status.As(ierr)
	} else if required {
		// 维护模式下不领取、不消费到期重试任务：迁移完成前后台派发保持关闭。
		return status.IsolationMigrationRequired(
			"旧数据项目隔离迁移尚未完成，自动重试保持关闭")
	}
	taskRetryClaimMu.Lock()
	jobs, err := deps.Store.ClaimDueTaskRetryJobs(ctx, now, lease, taskRetryBatchSize)
	taskRetryClaimMu.Unlock()
	if err != nil {
		return err
	}
	for _, job := range jobs {
		if err := processTaskRetryJob(ctx, deps, job); err != nil {
			_ = deps.Store.FailTaskRetryJob(ctx, job.ID, clipText(err.Error(), 500))
		}
	}
	return nil
}

var taskRetryClaimMu sync.Mutex

type autoRetryEligibility struct {
	ok     bool
	reason string
}

func checkAutoRetryEligibility(
	ctx context.Context, deps Deps, job storage.TaskRetryJobRow,
) (storage.TaskRow, autoRetryEligibility) {
	if job.RetryRound <= 0 || job.RetryRound > deps.AutoRetryLimit {
		return storage.TaskRow{}, autoRetryEligibility{
			reason: "自动重试策略已关闭或轮次超出当前上限",
		}
	}
	origin, gerr := deps.Store.GetTask(ctx, job.OriginTaskID)
	if gerr != nil {
		return storage.TaskRow{}, autoRetryEligibility{
			reason: "原任务已不存在，自动重试取消",
		}
	}
	if origin.Status != task.StatusFailed {
		return origin, autoRetryEligibility{
			reason: fmt.Sprintf("原任务状态已变为「%s」，自动重试取消", origin.Status),
		}
	}
	if job.ProjectID != "" && job.ProjectID != origin.ProjectID {
		return origin, autoRetryEligibility{
			reason: "自动重试记录与来源任务不属于同一项目，已跳过",
		}
	}
	if deps.Scopes == nil || !deps.Scopes.HasActiveProject(origin.ProjectID) {
		return origin, autoRetryEligibility{
			reason: "项目当前没有打开的有效作用域，跳过本次自动重试（重新打开后不自动补跑）",
		}
	}
	if required, ierr := deps.Store.IsolationRequired(ctx); ierr != nil || required {
		return origin, autoRetryEligibility{
			reason: "项目隔离迁移尚未完成，跳过自动重试",
		}
	}
	if origin.AttemptGroupID != job.AttemptGroupID {
		return origin, autoRetryEligibility{reason: "任务组已变化，自动重试取消"}
	}
	proj, perr := deps.Store.GetProject(ctx, origin.ProjectID)
	if perr != nil {
		return origin, autoRetryEligibility{reason: "项目已不存在，自动重试取消"}
	}
	if proj.Status == "archived" {
		return origin, autoRetryEligibility{reason: "项目已归档，不再自动重试"}
	}
	if _, _, terr := resolveToolSpec(ctx, deps, origin.Tool, "自动重试任务"); terr != nil {
		return origin, autoRetryEligibility{reason: "工具不可用：" + terr.Message}
	}
	return origin, autoRetryEligibility{ok: true}
}

func processTaskRetryJob(
	ctx context.Context, deps Deps, job storage.TaskRetryJobRow,
) error {
	origin, eligible := checkAutoRetryEligibility(ctx, deps, job)
	if !eligible.ok {
		return deps.Store.SkipTaskRetryJob(ctx, job.ID, eligible.reason)
	}
	cfg, cfgErr := task.CopyExecutionConfig(origin.Config)
	if cfgErr != nil {
		return deps.Store.SkipTaskRetryJob(ctx, job.ID, cfgErr.Error())
	}
	derived, terr := storage.NewTask(origin.ProjectID, origin.Type, origin.Tool,
		origin.Target, origin.Source, origin.Ports)
	if terr != nil {
		return deps.Store.SkipTaskRetryJob(ctx, job.ID, terr.Message)
	}
	derived.ParentTaskID = origin.ParentTaskID
	derived.RetryOf = origin.ID
	derived.PreviousTaskID = origin.ID
	derived.AttemptGroupID = origin.AttemptGroupID
	derived.AttemptNo = 0
	if derived.AttemptGroupID == "" {
		derived.AttemptGroupID = origin.ID
	}
	derived.TriggerKind = task.TriggerAutoRetry
	derived.Config = cfg
	derived.IdemKey = job.IdemKey
	derived.SpecHash = task.SpecHash(
		derived.ProjectID, derived.Type, derived.Tool, derived.Target,
		derived.Ports, derived.Config,
	)
	if origin.HasOrigin {
		derived.Origin = origin.Origin
		derived.Origin.TaskID = ""
		derived.HasOrigin = true
	}

	detail, _ := json.Marshal(map[string]any{
		"task_id": derived.ID, "previous_task_id": origin.ID,
		"attempt_group_id": derived.AttemptGroupID,
		"attempt_no":       origin.AttemptNo + 1,
		"trigger_kind":     task.TriggerAutoRetry,
		"retry_round":      job.RetryRound,
		"job_id":           job.ID,
	})
	intentSeq, aerr := deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_auto_retry_intent",
		Actor:     audit.ActorSystem,
		Source:    "core",
		ProjectID: origin.ProjectID,
		Target:    origin.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return fmt.Errorf("自动重试审计预写失败：%s", aerr.Message)
	}

	var (
		created          storage.TaskRow
		skip             string
		requiresApproval bool
	)
	guard := newAuthorizationGuard(deps)
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		cur, gerr := deps.Store.GetTaskTx(ctx, tx, origin.ID)
		if gerr != nil {
			skip = "原任务已不存在，自动重试取消"
			return nil
		}
		if cur.Status != task.StatusFailed {
			skip = fmt.Sprintf("原任务状态已变为「%s」，自动重试取消", cur.Status)
			return nil
		}
		if job.ProjectID != "" && cur.ProjectID != job.ProjectID {
			skip = "自动重试记录与来源任务不属于同一项目，已跳过"
			return nil
		}
		if cur.AttemptGroupID != job.AttemptGroupID {
			skip = "任务组已变化，自动重试取消"
			return nil
		}
		projectStatus, err := deps.Store.ProjectStatusTx(ctx, tx, cur.ProjectID)
		if err != nil {
			skip = "项目已不存在，自动重试取消"
			return nil
		}
		if projectStatus == "archived" {
			skip = "项目已归档，不再自动重试"
			return nil
		}
		if deps.Scopes == nil || !deps.Scopes.HasActiveProject(cur.ProjectID) {
			skip = "项目当前没有打开的有效作用域，跳过本次自动重试（重新打开后不自动补跑）"
			return nil
		}
		rawTools, _, err := deps.Store.SettingValueTx(
			ctx, tx, tools.ExternalSettingKey,
		)
		if err != nil {
			return err
		}
		if _, _, verdict := tools.Resolve(rawTools, cur.Tool); verdict != tools.VerdictOK {
			skip = "工具已不可用，自动重试取消"
			return nil
		}
		newer, err := deps.Store.HasNewerAttemptTx(
			ctx, tx, job.AttemptGroupID, cur.AttemptNo,
		)
		if err != nil {
			return err
		}
		if newer {
			skip = "已有更新尝试（可能已手动重试），自动重试取消"
			return nil
		}
		child, err := deps.Store.HasChildAttemptTx(ctx, tx, cur.ID)
		if err != nil {
			return err
		}
		if child {
			skip = "原任务已有派生尝试，自动重试取消"
			return nil
		}
		nextNo, nerr := deps.Store.NextAttemptNoTx(ctx, tx, job.AttemptGroupID)
		if nerr != nil {
			return nerr
		}
		derived.AttemptNo = nextNo
		derived.PlanVersionID = cur.PlanVersionID
		derived.PlanStepID = cur.PlanStepID
		eval := guard.evaluateNewAttemptTx(
			ctx, tx, derived, task.TriggerAutoRetry, audit.ActorSystem, time.Now().UTC(),
		)
		if eval.Err != nil && eval.Decision.ID == "" {
			return eval.Err
		}
		if eval.DecisionResult == storage.DecisionDenied {
			if err := deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); err != nil {
				return err
			}
			skip = eval.Err.Message
			return nil
		}
		derived.AuthorizationDecisionID = eval.Decision.ID
		if eval.Approval != nil {
			derived.ApprovalRequestID = eval.Approval.ID
		}
		created, err = deps.Store.CreateAttemptTx(ctx, tx, derived)
		if err != nil {
			return err
		}
		if cerr := deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); cerr != nil {
			return cerr
		}
		if eval.Approval != nil {
			if cerr := deps.Store.CreateApprovalRequestTx(ctx, tx, *eval.Approval); cerr != nil {
				return cerr
			}
		}
		requiresApproval = eval.DecisionResult == storage.DecisionApprovalRequired
		return deps.Store.CompleteTaskRetryJobTx(ctx, tx, job.ID, created.ID)
	})
	if werr != nil {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "自动重试业务写入失败")
		// 唯一约束可能由并发人工重试触发：回读后按“已派生”处理，不重复创建。
		if _, gerr := deps.Store.GetTask(ctx, origin.ID); gerr == nil {
			if children, lerr := deps.Store.ListTaskAttempts(ctx, job.AttemptGroupID); lerr == nil {
				for _, item := range children {
					if item.PreviousTaskID == origin.ID {
						return deps.Store.SkipTaskRetryJob(ctx, job.ID,
							"原任务已有派生尝试，自动重试取消")
					}
				}
			}
		}
		return werr
	}
	if skip != "" {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, skip)
		return deps.Store.SkipTaskRetryJob(ctx, job.ID, skip)
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, created.ID); err != nil {
		deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: created.ProjectID,
			Payload:   fmt.Sprintf(`{"reason":"task_auto_retry 的 committed 标记失败（%s）"}`, created.ID),
		})
	}
	publishTaskEvent(deps, created.ProjectID, created.ID, created.Status, created.Progress, "")
	if requiresApproval {
		appendTaskLogLine(deps, created,
			"自动重试需要人工审批，已停在待审批；原审批不可复用")
		return nil
	}

	started, serr := newTaskLifecycle(deps).start(ctx, created.ID)
	if serr != nil {
		publishTaskEvent(deps, created.ProjectID, created.ID, created.Status, created.Progress, "")
		appendTaskLogLine(deps, created, "自动重试未能开始执行："+serr.Message)
		return nil
	}
	publishTaskEvent(deps, started.ProjectID, started.ID, started.Status, started.Progress, "")
	return nil
}

func appendTaskLogLine(deps Deps, t storage.TaskRow, line string) {
	_ = deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		var next int
		if err := tx.QueryRowContext(context.Background(),
			`SELECT COALESCE(MAX(seq),0)+1 FROM task_logs WHERE task_id = ?`, t.ID,
		).Scan(&next); err != nil {
			return err
		}
		return deps.Store.AppendTaskLogsTx(context.Background(), tx, t.ID, next, []string{line})
	})
}

func containsString(items []string, wanted string) bool {
	for _, item := range items {
		if item == wanted {
			return true
		}
	}
	return false
}
