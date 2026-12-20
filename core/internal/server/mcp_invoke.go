// 对外 MCP 的**业务落点**：把一次"要跑什么"翻译成一条真任务，等它到终态，把结果带回去。
//
// 这个文件与 `ai_dispatch.go::aiToolInvoke` 是**同一条纪律的两个入口**：
// 建任务只走 `createTaskCore`，起执行只走 `Executor.Start`，等终态**轮询数据库**
// （成功事件恰是 200ms 合并窗口丢弃的那类，等事件会永远卡住）。
//
// ⚠️ **唯一允许的差异**：审计字段（`mcp-client` / `mcp`）、明细返回、超时档位。
// 其余一律复用函数，**不许复制逻辑**（方案 §23）。
package server

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/mcp"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

const (
	// mcpQueryWaitTimeout 是"查询 / 轻量"档的等待上限（方案 §25）。
	// DNS 记录解析这类几乎瞬时完成，10 分钟与 AI 那条链同一档。
	mcpQueryWaitTimeout = 10 * time.Minute
	// mcpScanWaitTimeout 是扫描类档位：30 分钟。全端口扫描在慢链路上确实会很久，
	// 但**再长也不该让外部请求无限挂着** —— 到点如实说"还在跑"。
	mcpScanWaitTimeout = 30 * time.Minute
	// mcpDetailFetchLimit 是**取数上限**（不是返回上限）。
	// 返回上限（200 条 / 16000 字符）在 mcp 包；这里多取一些是为了让"还剩多少条"
	// 有真数可算 —— 但也不能无上限：全端口扫描有 6 万多个 closed 行。
	mcpDetailFetchLimit = 500
)

// NewMCPInvoker 构造对外 MCP 的业务出口。
//
// ⚠️ 只传 `Deps`（而不是拆成几个字段）：Invoke 需要的正是"建任务 + 起执行 + 查库"
// 这三样，与 `aiToolInvoke` 完全同源 —— 拆开只会诱使有人再拼一个半边依赖。
func NewMCPInvoker(deps Deps) mcp.Invoker { return mcpInvoker{deps: deps} }

type mcpInvoker struct{ deps Deps }

func (i mcpInvoker) serviceRunning() bool {
	if i.deps.McpBindings != nil && i.deps.McpBindings.ServiceRunning() {
		return true
	}
	return i.deps.Mcp != nil && i.deps.Mcp.Status().State == mcp.StateRunning
}

func (i mcpInvoker) highRiskAllowed() bool {
	if i.deps.McpBindings != nil && i.deps.McpBindings.ServiceRunning() {
		return i.deps.McpBindings.HighRiskAllowed()
	}
	return i.deps.Mcp != nil && i.deps.Mcp.HighRiskAllowed()
}

// Invoke 实现 mcp.Invoker。
func (i mcpInvoker) Invoke(ctx context.Context, req mcp.InvokeRequest) (mcp.InvokeResult, *status.Error) {
	if err := ctx.Err(); err != nil {
		return mcp.InvokeResult{}, status.InvalidArgument(
			"客户端已断开，这次调用没有创建任务")
	}
	if required, serr := i.deps.Store.IsolationRequired(ctx); serr != nil || required {
		return mcp.InvokeResult{}, status.IsolationMigrationRequired(
			"旧数据项目隔离迁移尚未完成；外部 MCP 调用保持关闭",
		)
	}
	if !i.serviceRunning() {
		return mcp.InvokeResult{}, status.ProjectScopeRequired(
			"对外 MCP 服务未开启，本次调用没有执行")
	}
	resolveBinding := func() (executionauth.McpBinding, context.Context, *status.Error) {
		if i.deps.McpBindings == nil {
			return executionauth.McpBinding{}, ctx, status.ProjectScopeRequired(
				"外部 MCP 尚未接线项目绑定")
		}
		binding, serr := i.deps.McpBindings.Resolve(ctx, executionauth.MCPServiceName)
		if serr != nil {
			return executionauth.McpBinding{}, ctx, serr
		}
		if !i.serviceRunning() {
			i.deps.McpBindings.Clear()
			return executionauth.McpBinding{}, ctx, status.ProjectScopeClosed(
				"对外 MCP 服务已停用，绑定已撤销")
		}
		projectCtx := projectscope.WithContext(ctx, projectscope.Resolved{
			Class: projectscope.ClassProject, ScopeID: binding.ScopeID,
			WindowID: binding.WindowID, ProjectID: binding.ProjectID,
			Generation: binding.Generation,
		})
		return binding, projectCtx, nil
	}
	binding, authCtx, berr := resolveBinding()
	if berr != nil {
		return mcp.InvokeResult{}, berr
	}
	spec, _, terr := resolveToolSpec(authCtx, i.deps, req.Tool, "对外 MCP 调用")
	if terr != nil {
		return mcp.InvokeResult{}, terr
	}
	if !mcpToolExposed(spec) ||
		(mcp.TierOf(spec) == mcp.TierHigh && !i.highRiskAllowed()) {
		return mcp.InvokeResult{}, status.InvalidArgument(
			"工具 %s 没有对外授权（可能刚被关掉），本次未执行", spec.DisplayName)
	}

	binding, authCtx, berr = resolveBinding()
	if berr != nil {
		return mcp.InvokeResult{}, berr
	}
	if err := ctx.Err(); err != nil {
		return mcp.InvokeResult{}, status.InvalidArgument(
			"客户端已断开，这次调用没有创建任务")
	}
	lifecycle := newTaskLifecycle(i.deps)
	t, submitErr := lifecycle.submit(authCtx, createTaskArgs{
		ProjectID: binding.ProjectID,
		Type:      taskTypeForTool(spec.Name),
		Tool:      spec.Name,
		Target:    req.Target,
		Source:    audit.SourceMCP,
		Actor:     audit.ActorMCPClient,
		Ports:     req.Ports,
		IdemKey:   req.IdemKey,
		Origin: storage.TaskOriginRow{
			Channel: audit.SourceMCP, RootRef: req.SessionID,
			ItemRef: req.CallRef, Label: "外部 MCP 调用",
		},
		Purpose:        "为外部 MCP 客户端创建任务",
		ArchivePurpose: "通过外部 MCP 调用创建任务",
	})
	if submitErr != nil {
		return mcp.InvokeResult{}, submitErr
	}
	publishTaskEvent(i.deps, t.ProjectID, t.ID, t.Status, t.Progress, "")

	runCtx, cancel := context.WithTimeout(
		runLifecycleContext(t.ProjectID), mcpWaitTimeout(spec)+time.Minute)
	defer cancel()
	started, startErr := lifecycle.start(runCtx, t.ID)
	if startErr != nil {
		cur, gerr := i.deps.Store.GetTask(runCtx, t.ID)
		if gerr != nil || cur.Status == task.StatusPending {
			if startErr.Code == status.CodeApprovalRequired {
				return mcp.InvokeResult{}, startErr.WithMessage(
					"%s（任务编号 %s，请在任务中心完成审批后再执行）", startErr.Message, t.ID)
			}
			return mcp.InvokeResult{}, startErr
		}
		started = &cur
	}
	publishTaskEvent(i.deps, started.ProjectID, started.ID, started.Status, started.Progress, "")

	final, timeout := waitTaskTerminal(runCtx, i.deps, t.ID, mcpWaitTimeout(spec))
	if timeout {
		return mcp.InvokeResult{
			TaskID: final.ID, Status: final.Status,
			Summary: final.ResultSummary, Timeout: true,
		}, nil
	}
	res := mcp.InvokeResult{
		TaskID: final.ID, Status: final.Status, Summary: final.ResultSummary,
	}
	if msg := terminalProblem(final); msg != "" {
		res.Err = msg
		return res, nil
	}
	items, total, derr := mcpDetails(runCtx, i.deps, spec, final)
	if derr != nil {
		res.Summary = strings.TrimSpace(res.Summary + "（明细读取失败：" + derr.Message + "）")
		return res, nil
	}
	res.Items, res.Total = items, total
	return res, nil
}

// mcpWaitTimeout 按工具类别给等待档位（方案 §25）。
//
// 判据用 `Spec.Kind` 而不是工具名：新增工具时不会因为"忘了加名字"而错档。
func mcpWaitTimeout(spec tools.Spec) time.Duration {
	switch spec.Kind {
	case tools.KindPortScan, tools.KindSubdomain, tools.KindHttpProbe, tools.KindIpSweep,
		tools.KindFingerprint, tools.KindContentDiscover, tools.KindVulnScan:
		return mcpScanWaitTimeout
	}
	// 其余（DNS 记录解析等）属"查询 / 轻量"档。
	return mcpQueryWaitTimeout
}

// terminalProblem 把"非成功终态"翻成人话；成功返回空串。
//
// ⚠️ 四种终态必须都处理（断言 A-15）：只判 failed 会让 `cancelled` / `interrupted`
// 被当成"成功"，外部模型会拿着一份空结果当结论用。
func terminalProblem(t storage.TaskRow) string {
	switch t.Status {
	case task.StatusSucceeded:
		return ""
	case task.StatusCancelled:
		return fmt.Sprintf("任务已被取消（可能在 SagePT 界面上手动取消），任务编号 %s", t.ID)
	case task.StatusInterrupted:
		return fmt.Sprintf("核心重启中断了这次任务，可到任务中心重跑，任务编号 %s", t.ID)
	case task.StatusFailed:
		if strings.TrimSpace(t.Error) != "" {
			return fmt.Sprintf("任务执行失败：%s（任务编号 %s）", t.Error, t.ID)
		}
		return fmt.Sprintf("任务执行失败（任务编号 %s），具体原因见任务日志", t.ID)
	}
	// 走到这里说明"不是终态却返回了"—— 结构上不该发生，如实说，不假装成功。
	return fmt.Sprintf("任务未到终态（当前 %s，任务编号 %s）", t.Status, t.ID)
}

// mcpDetails 按工具类别从三张表取明细（方案 §22）。
//
// 为什么分三张而不是一张：端口发现的"每次尝试"在 `scan_results`，
// 非端口发现在 `findings`，漏洞在 `vulns` —— 三张表的键与语义各不相同。
// **不要去查资产表**：资产按去重键刷新，"这次任务发现了什么"在资产表里说不清。
func mcpDetails(ctx context.Context, deps Deps, spec tools.Spec, t storage.TaskRow) ([]string, int, *status.Error) {
	switch spec.Kind {
	case tools.KindPortScan:
		rows, total, err := deps.Store.ListOpenScanResults(ctx, t.ID, mcpDetailFetchLimit)
		if err != nil {
			return nil, 0, err
		}
		items := make([]string, 0, len(rows))
		for _, r := range rows {
			items = append(items, fmt.Sprintf("%s:%d open", r.Host, r.Port))
		}
		return items, int(total), nil

	case tools.KindVulnScan:
		rows, total, err := deps.Store.ListVulnsByTask(ctx, t.ID, mcpDetailFetchLimit)
		if err != nil {
			return nil, 0, err
		}
		items := make([]string, 0, len(rows))
		for _, v := range rows {
			line := fmt.Sprintf("[%s] %s", v.Severity, v.Title)
			if v.AffectedAsset != "" {
				line += " @ " + v.AffectedAsset
			}
			if v.CveID != "" {
				line += " (" + v.CveID + ")"
			}
			items = append(items, line)
		}
		return items, int(total), nil
	}

	// 其余（子域 / DNS / HTTP 探测 / 存活 / 指纹 / 内容发现）→ findings。
	// findingType 传空串 = 这条任务的全部发现类型（一次任务可能同时产服务与证书）。
	rows, total, err := deps.Store.ListFindings(ctx, t.ProjectID, t.ID, "", mcpDetailFetchLimit, 0)
	if err != nil {
		return nil, 0, err
	}
	items := make([]string, 0, len(rows))
	for _, f := range rows {
		items = append(items, fmt.Sprintf("%s: %s", f.FindingType, f.Value))
	}
	return items, int(total), nil
}

// publishRejection 发一条 `mcp_call_rejected`（关键事件，立即推送、不吃合并窗口）。
//
// ⚠️ **只发事件、不写审计**（方案 §18，刻意的不是漏了）：审计链记的是**业务动作**，
// 被拒的调用没有建任务、没有业务动作 —— 硬写进去，"审计条数"和"任务数"就对不上，
// 而且"谁被拒了几次"这种问题靠事件流回答比靠审计流更对味。
func publishRejection(deps Deps, tool, projectID, reason string) {
	if deps.Bus == nil {
		return // 单测里有的场景不接总线；拒绝本身照常生效，只是没人收到通知
	}
	payload, _ := json.Marshal(map[string]string{"tool": tool, "reason": reason})
	deps.Bus.Publish(event.Event{
		Type:      event.MCPCallRejected,
		Source:    audit.SourceMCP,
		Actor:     audit.ActorMCPClient,
		ProjectID: projectID,
		Payload:   string(payload),
	})
}

// mcpToolExposed 判断一个工具是否在对外授权名单里。
//
// ⚠️ 这里**再查一次** `mcp.ExposedTools`（而不是只信 `tools/list` 时的判断）：
// 列表是给模型看的，调用才是真动作。两处都查的代价是一次切片遍历，
// 换来的是"关掉高危档之后，正在半路上的调用也进不来"。
func mcpToolExposed(spec tools.Spec) bool {
	for _, s := range mcp.ExposedTools(true) {
		if s.Name == spec.Name {
			return true
		}
	}
	return false
}
