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
	"github.com/sagept/sagept/core/internal/mcp"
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

// Invoke 实现 mcp.Invoker。
func (i mcpInvoker) Invoke(ctx context.Context, req mcp.InvokeRequest) (mcp.InvokeResult, *status.Error) {
	// ① 客户端在建任务**之前**就断了 → 不建任务（方案 §7）。
	// 判断放在最前面是刻意的：建了再发现没人要，就是一条白跑的任务 + 一条审计。
	if err := ctx.Err(); err != nil {
		reason := "客户端已断开，这次调用没有创建任务"
		publishRejection(i.deps, req.Tool, "", reason)
		return mcp.InvokeResult{}, status.InvalidArgument("%s", reason)
	}

	// ② 工具必须仍然在对外名单里。**这一道不能省**：`tools/list` 与 `tools/call`
	// 之间可能隔着很久（外部模型想半天），期间工具可能被禁用、档位可能被关掉。
	spec, _, terr := resolveToolSpec(ctx, i.deps, req.Tool, "对外 MCP 调用")
	if terr != nil {
		publishRejection(i.deps, req.Tool, "", terr.Message)
		return mcp.InvokeResult{}, terr
	}
	if !mcpToolExposed(spec) {
		publishRejection(i.deps, req.Tool, "",
			fmt.Sprintf("工具 %s 没有对外授权（可能刚被关掉），本次未执行", spec.DisplayName))
		return mcp.InvokeResult{}, status.InvalidArgument(
			"工具 %s 没有对外授权（可能刚被关掉），本次未执行", spec.DisplayName)
	}

	// ③ 项目：名字或编号，**逐字比对**，歧义报错列候选（方案 §26 / 断言 A-14）。
	projectID, perr := resolveProjectArg(ctx, i.deps, req.Project)
	if perr != nil {
		publishRejection(i.deps, req.Tool, "", perr.Message)
		return mcp.InvokeResult{}, perr
	}

	// ④ 建任务 —— 唯一入口。审计字段是 MCP 与 AI 两条链**唯一**的差异。
	// `Source` 回答"从哪条通道进来"，`Actor` 回答"谁发起的"，两个字段各管一件事。
	t, serr := createTaskCore(ctx, i.deps, createTaskArgs{
		ProjectID:      projectID,
		Type:           taskTypeForTool(spec.Name),
		Tool:           spec.Name,
		Target:         req.Target,
		Source:         audit.SourceMCP,
		Actor:          audit.ActorMCPClient,
		Ports:          req.Ports,
		IdemKey:        req.IdemKey,
		Purpose:        "为外部 MCP 客户端创建任务",
		ArchivePurpose: "通过外部 MCP 调用创建任务",
	})
	if serr != nil {
		// 项目已归档 / 工具未登记 / 参数不合法 —— **原话带回去**，别吞成"执行失败"。
		// 这里 projectID 已经解析出来了，事件带上它（界面能定位到项目）。
		publishRejection(i.deps, spec.AIAlias, projectID, serr.Message)
		return mcp.InvokeResult{}, serr
	}
	publishTaskEvent(i.deps, t.ProjectID, t.ID, t.Status, t.Progress, "")

	// ⑤ 起执行。⚠️ 从这里开始**不跟随请求的 ctx**：客户端断开是它的事，
	// 任务已经建了就必须跑完（方案 §7）。否则会出现"任务卡在 queued、
	// 没人推、界面上一片等待中"——那比失败更难查。
	runCtx, cancel := context.WithTimeout(context.Background(), mcpWaitTimeout(spec)+time.Minute)
	defer cancel()

	started, serr := i.deps.Executor.Start(runCtx, t.ID)
	if serr != nil {
		// 幂等命中（方案 A-17）：同一个 `idem_key` 的第二次调用拿回的是**同一条**
		// 任务，而那条任务已经被前一次跑起来了（或早就跑完了）。
		//
		// ⚠️ 2026-10-17（B5 端到端）实测的真缺陷：这里原先是**直接返回错误**
		//    `当前状态「运行中」不支持「start」`，于是"拿同一个 idem_key 重发"
		//    会得到一个失败 —— 而幂等的定义恰恰是"重发不该失败，也不该多建一条"。
		//
		// 判据不是"错误长什么样"，而是**库里这条任务现在是什么状态**：
		// 已经离开 pending = 前一次调用接手了它 → 我们只负责等结果。
		// 仍是 pending 却起不来 = 真的起不来（工具被禁用 / 项目刚归档）→ 原话返回。
		cur, gerr := i.deps.Store.GetTask(runCtx, t.ID)
		if gerr != nil || cur.Status == "pending" {
			return mcp.InvokeResult{}, serr
		}
		started = &cur
	}
	publishTaskEvent(i.deps, started.ProjectID, started.ID, started.Status, started.Progress, "")

	// ⑥ 等终态：**轮询数据库，以库为唯一真值**。
	final, timeout := waitTaskTerminal(runCtx, i.deps, t.ID, mcpWaitTimeout(spec))
	if timeout {
		return mcp.InvokeResult{
			TaskID:  final.ID,
			Status:  final.Status,
			Summary: final.ResultSummary,
			Timeout: true,
		}, nil
	}

	res := mcp.InvokeResult{
		TaskID:  final.ID,
		Status:  final.Status,
		Summary: final.ResultSummary,
	}
	// ⑦ 终态翻译（方案 §14）：**超时不报失败**（上面已返回），
	// 失败 / 取消 / 中断都是 `isError=true` + 人话 + task_id。
	if msg := terminalProblem(final); msg != "" {
		res.Err = msg
		return res, nil
	}

	// ⑧ 取明细（三张表现成，方案 §22）。
	items, total, derr := mcpDetails(runCtx, i.deps, spec, final)
	if derr != nil {
		// 取明细失败**不改判任务结果**：任务确实成功了，只是这一趟没把明细读出来。
		// 如实说明，别让外部以为"扫失败了"（那会诱导它重扫一遍）。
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

// resolveProjectArg 把"项目名或编号"解析成项目 id（方案 §26）。
//
// ⚠️ **不能直接用 `ListProjects` 的结果**：它的 Keyword 是
// `name LIKE %kw% OR description LIKE %kw%`。项目叫「内部演练2026」时，
// 说「内部演练」也会命中 —— **恰好一条就会被静默采用**，任务挂错项目。
// 所以：LIKE 只用来缩小范围，判据在 Go 里逐字比对（断言 A-14）。
func resolveProjectArg(ctx context.Context, deps Deps, raw string) (string, *status.Error) {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return "", status.InvalidArgument("必须指定项目：可以填项目名称，或项目编号（界面「项目」列里那串 UUID）")
	}
	// 先按**编号**取一次（主键查询，最便宜）。命中就是它。
	// ⚠️ 项目编号是 **UUID**（形如 `1189d180-7882-…`），**不是**方案 §26 写的
	// `p-xxxx` —— 那是方案里对编号形态的误记，实测以库里的值为准。
	// 所以这里**不按前缀判断**，直接查：查不到再当名字找。
	if p, err := deps.Store.GetProject(ctx, raw); err == nil {
		return p.ID, nil
	}

	list, _, lerr := deps.Store.ListProjects(ctx, storage.ProjectFilter{Keyword: raw, Limit: 50})
	if lerr != nil {
		return "", lerr
	}
	var hits []storage.Project
	for _, p := range list {
		if p.Name == raw {
			hits = append(hits, p)
		}
	}
	switch len(hits) {
	case 1:
		return hits[0].ID, nil
	case 0:
		return "", status.NotFound("找不到项目「%s」。%s", raw, candidateHint(ctx, deps))
	default:
		names := make([]string, 0, len(hits))
		for _, p := range hits {
			names = append(names, fmt.Sprintf("%s（%s）", p.ID, p.Status))
		}
		return "", status.InvalidArgument(
			"项目名「%s」不唯一，有 %d 个同名项目：%s。请改用项目编号",
			raw, len(hits), strings.Join(names, "、"))
	}
}

// candidateHint 在"找不到项目"时给出候选，让模型能自己纠正而不是反复猜。
//
// 只列前 10 个：这是提示，不是清单接口 —— 真要看全量请到界面。
func candidateHint(ctx context.Context, deps Deps) string {
	list, _, err := deps.Store.ListProjects(ctx, storage.ProjectFilter{Limit: 10})
	if err != nil || len(list) == 0 {
		return "当前没有任何项目，请先在 SagePT 界面创建项目。"
	}
	names := make([]string, 0, len(list))
	for _, p := range list {
		names = append(names, p.Name)
	}
	return "现有项目：" + strings.Join(names, "、") + "（名称须逐字一致）"
}
