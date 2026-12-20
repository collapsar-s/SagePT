package executor

import (
	"context"
	"database/sql"
	"time"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// ExecutionAuthorizationGuard 是任务生命周期侧唯一 AuthorizationGuard 的
// 执行器接口。具体判断全部留在 server 层，执行器只负责在启动事务与派发边界调用。
type ExecutionAuthorizationGuard interface {
	// AuthorizeStartTx 在任务转 running 的同一事务里完成授权复核、审批原子消费
	// 与状态迁移。persist=true 表示需要提交守卫写入的拒绝决定/待审批记录。
	AuthorizeStartTx(ctx context.Context, tx *sql.Tx, taskID string) (persist bool, serr *status.Error)
	// ValidateRuntime 在开始执行与进入新批次/循环项前复核授权仍然有效。
	ValidateRuntime(ctx context.Context, task storage.TaskRow) *status.Error
	// RecordStopRequested / RecordStopUnconfirmed 只记录控制事实，不冒充执行器已停止。
	RecordStopRequested(ctx context.Context, taskID, reason string) error
	RecordStopUnconfirmed(ctx context.Context, taskID, reason string) error
}

// checkAuthorization 在派发边界复核授权；失效时只记录 stop_requested 并请求
// 执行器取消，不直接伪造 cancelled/stop_confirmed。
func (e *Executor) checkAuthorization(ctx context.Context, t storage.TaskRow) bool {
	if ctx.Err() != nil {
		return false
	}
	guard := e.deps.AuthorizationGuard
	if guard == nil {
		e.logLine(t, "授权守卫未接入，停止后续派发")
		e.RequestCancel(t.ID)
		return false
	}
	if serr := guard.ValidateRuntime(ctx, t); serr != nil {
		reason := serr.Message
		e.logLine(t, "授权状态已失效，停止后续派发："+reason)
		_ = guard.RecordStopRequested(context.Background(), t.ID, reason)
		if !e.RequestCancel(t.ID) {
			_ = guard.RecordStopUnconfirmed(
				context.Background(), t.ID, "执行器无法确认停止："+reason)
		}
		return false
	}
	return true
}

const authorizationWatchInterval = 500 * time.Millisecond

// watchAuthorization 在长循环/外部进程运行期间持续复核授权；失效时通过
// checkAuthorization 记录 stop_requested 并取消任务上下文。
func (e *Executor) watchAuthorization(
	ctx context.Context, t storage.TaskRow, done <-chan struct{},
) {
	ticker := time.NewTicker(authorizationWatchInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-done:
			return
		case <-ticker.C:
			if !e.checkAuthorization(ctx, t) {
				return
			}
		}
	}
}
