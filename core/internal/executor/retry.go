package executor

import (
	"context"
	"database/sql"
	"time"

	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/storage"
)

// TerminalRetryPlan 是失败终态事务里得到的自动重试计划。
// Note 会并入同一终态事务的任务日志。
type TerminalRetryPlan struct {
	Scheduled bool
	Attempt   int
	Limit     int
	Delay     time.Duration
	Note      string
}

// TerminalRetryPlanner 由任务生命周期实现：决定失败终态是否派生持久化
// 自动重试任务。执行器不再持有 time.Sleep 协程或重复的策略判断。
type TerminalRetryPlanner interface {
	PlanTerminalTx(
		ctx context.Context, tx *sql.Tx, task storage.TaskRow, finalStatus string,
	) (TerminalRetryPlan, error)
}

func (e *Executor) publishEvent(ev event.Event) {
	if e.deps.Bus == nil {
		return
	}
	e.deps.Bus.Publish(ev)
}
