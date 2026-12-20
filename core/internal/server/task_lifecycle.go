package server

import (
	"context"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// taskLifecycle 是业务入口与执行器之间唯一的任务命令适配层。
//
// 来源模块只“提交任务/请求开始”，任务中心只“查询/控制”，执行器只运行并
// 回报结果。授权链尚未落地时，这里保留现有校验和状态规则；后续把
// AuthorizationGuard 接在 Submit 与 Start 的边界，不必再改各来源模块。
type taskLifecycle struct {
	deps Deps
}

func newTaskLifecycle(deps Deps) *taskLifecycle {
	return &taskLifecycle{deps: deps}
}

func (l *taskLifecycle) submit(
	ctx context.Context, args createTaskArgs,
) (storage.TaskRow, *status.Error) {
	return createTaskCore(ctx, l.deps, args)
}

func (l *taskLifecycle) start(
	ctx context.Context, taskID string,
) (*storage.TaskRow, *status.Error) {
	return l.deps.Executor.Start(ctx, taskID)
}
