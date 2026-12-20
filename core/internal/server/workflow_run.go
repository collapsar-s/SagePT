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

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executionauth"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
	"github.com/sagept/sagept/core/internal/workflow"
)

// ============================================================================
// 工作流运行（第二批：引擎落地）
//
// ## 这一层负责什么（引擎不负责的那些）
//
// `internal/workflow` 是纯逻辑包：**只管把图跑完**。它不碰数据库、不发事件、
// 不写审计、也不认识 gRPC。所以"一次运行"的完整链路在这里拼：
//
//	校验 → 建运行记录（含**定义快照**）→ 审计预写 → 异步调度
//	     → 逐节点痕迹落库 + 发事件 → 收尾（终态/输出/痕迹同一事务）→ 审计结账
//
// ## 三条不许破的边界
//
//  1. **工具节点只能走建任务通道**：`workflowToolRunner` 用的是
//     `createTaskCore`（与界面建任务**同一个**公共段）。于是工具是否登记、
//     是否留痕、出站是否越界、资产漏洞是否入库、任务中心是否可见 ——
//     五件事全部自动生效，工作流这边一行校验都不用写，也**写不出来**。
//  2. **不许自己拨号 / 自己写业务表 / 自己审计**：工作流只通过执行器动手。
//     工具产出的结果**只从库里读回**（`ListScanResults`），不截流、不解析进程输出。
//  3. **等终态靠轮询数据库，不靠等事件**：实测"慢订阅方的事件会被直接丢掉"，
//     而**成功事件恰是被丢的那一类** —— 等事件会永远等下去。
//
// ## 取消的语义（如实说，不假装）
//
// 取消 = 停止调度 + 把还没跑的节点置 skipped。**已经交给执行器的任务仍会自己跑完**：
// 它同时是任务中心里的一条任务（谁都可以在那里单独取消它）。所以界面上那句提示
// 逐字写明了这件事，不让人以为"点了取消就什么都没发生"。
// ============================================================================

// 运行相关的事件类型：**不在本文件定义**，唯一出处是
// `internal/event/vocabulary.go`（那里有一份跨语言守卫盯着的完整词表）。
//
// 这里只用，不定义 —— 定义两处就会漂移，而漂移的症状是界面上显示英文代号
// 或默认灰点（不报错、不崩，所以没人会发现）。
// runRegistry 是"进程内正在跑的运行"的取消句柄表。
//
// 为什么必须在内存里：取消一个正在跑的运行要能**立刻**打断它的 ctx，
// 而"运行正在跑"这件事本身没有落库（落库的是状态，不是句柄）。
// 进程重启后表是空的，那些运行由启动时的 `FailStaleRuns` 收尾 ——
// 两条路径合起来保证"运行不会永远挂在运行中"。
type runRegistry struct {
	mu   sync.Mutex
	byID map[string]*runHandle
}

type runHandle struct {
	cancel      context.CancelFunc
	cancelCause context.CancelCauseFunc
	stop        chan struct{}
	stopOnce    sync.Once
}

// AgentRunRegistry 是核心后台智能体运行的取消句柄表。AI 能力入口与
// AgentService 共用同一实例，否则智能体页的中止找不到对话发起的运行。
type AgentRunRegistry = runRegistry

func newRunRegistry() *runRegistry {
	return &runRegistry{byID: map[string]*runHandle{}}
}

// NewAgentRunRegistry 构造一张可共享的智能体运行控制表。
func NewAgentRunRegistry() *AgentRunRegistry {
	return newRunRegistry()
}

// NewWorkflowRunRegistry 构造一张可共享的工作流运行控制表。
func NewWorkflowRunRegistry() *runRegistry {
	return newRunRegistry()
}

func (r *runRegistry) add(id string, cancel context.CancelFunc) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.byID[id] = &runHandle{cancel: cancel}
}

func (r *runRegistry) addWorkflow(id string, cancel context.CancelCauseFunc, stop chan struct{}) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.byID[id] = &runHandle{cancelCause: cancel, stop: stop}
}

func (r *runRegistry) remove(id string) {
	r.mu.Lock()
	defer r.mu.Unlock()
	delete(r.byID, id)
}

// cancel 打断一次运行。返回 false = 这次运行不在本进程里跑
// （已结束 / 进程重启过）—— 调用方要如实告诉使用者，而不是假装取消成功。
func (r *runRegistry) cancel(id string) bool {
	r.mu.Lock()
	handle, ok := r.byID[id]
	r.mu.Unlock()
	if !ok {
		return false
	}
	if handle.cancelCause != nil {
		handle.cancelCause(workflow.ErrStopFlow)
	} else if handle.cancel != nil {
		handle.cancel()
	}
	return true
}

func (r *runRegistry) signalStop(id string) bool {
	r.mu.Lock()
	handle, ok := r.byID[id]
	r.mu.Unlock()
	if !ok || handle.stop == nil {
		return false
	}
	handle.stopOnce.Do(func() { close(handle.stop) })
	return true
}

func (r *runRegistry) has(id string) bool {
	r.mu.Lock()
	_, ok := r.byID[id]
	r.mu.Unlock()
	return ok
}

func (r *runRegistry) cancelCause(id string, cause error) bool {
	r.mu.Lock()
	handle, ok := r.byID[id]
	r.mu.Unlock()
	if !ok || handle.cancelCause == nil {
		return false
	}
	handle.cancelCause(cause)
	return true
}

// ----------------------------------------------------------------------------
// 工具节点通道
// ----------------------------------------------------------------------------

// workflowToolRunner 是工具节点的执行通道实现（注入给引擎）。
//
// ⚠️ 它的**全部**动作就是：建任务 → 起执行 → 等终态 → 读回产出。
// 不做任何"顺手的"事（不解析进程输出、不直接写资产表、不自己记审计）——
// 那四件事在执行器里已经各有一处实现，重做一遍就是第四份判据。
type workflowToolRunner struct {
	deps      Deps
	projectID string
	authToken string
	onTask    func(workflow.ToolRequest, string)
	onResult  func(workflow.ToolRequest, string, workflow.ToolOutcome, error)
}

// toolPollInterval 是等任务终态的轮询间隔（与参考实现的 hitl_wait 同款手法）。
const toolPollInterval = 500 * time.Millisecond

func (r *workflowToolRunner) RunTool(
	ctx context.Context, req workflow.ToolRequest,
) (result workflow.ToolOutcome, runErr error) {
	auth, authCtx, serr := validateExecutionAuthorization(
		runLifecycleContext(r.projectID), r.deps, r.authToken,
		executionauth.KindWorkflowRun, req.RunID,
	)
	if serr != nil {
		return workflow.ToolOutcome{}, workflow.Errorf(
			workflow.CodeRuntime, "工作流执行授权已失效，停止后续任务派发：%s", serr.Message)
	}
	if !auth.AllowsTool(req.Tool) {
		return workflow.ToolOutcome{}, workflow.Errorf(
			workflow.CodeRuntime, "工具「%s」不在本次工作流执行授权允许的集合里", req.Tool)
	}
	ctx = authCtx
	var taskID string
	defer func() {
		if r.onResult != nil && taskID != "" {
			r.onResult(req, taskID, result, runErr)
		}
	}()
	// ① 建任务：与界面建任务**共用同一道门**（工具是否登记、项目是否归档、
	//    审计三段式全在里面）。来源记 `workflow`，配置里留下"是哪次运行的哪个节点"。
	//    技能节点发起的再把来源技能记上（技能批）—— "这条任务是工作流里
	//    哪个技能产生的"要能从任务中心回答。
	cfgMap := map[string]any{
		"workflow_run_id":  req.RunID,
		"workflow_node_id": req.NodeID,
	}
	if req.SkillID != "" {
		cfgMap["workflow_skill_id"] = req.SkillID
	}
	// 节点编译出的其余参数（HTTP 节点的 method/headers/body）原样记进任务
	// config：执行器按它发请求，"这次到底发了什么"在任务详情里看得到。
	for k, v := range req.ToolArg {
		cfgMap[k] = v
	}
	cfg, _ := json.Marshal(cfgMap)
	stepID := ""
	if step, ok, err := r.deps.Store.GetWorkflowRunStepByKey(
		ctx, nil, req.RunID, stepInstanceKey(req.NodeID, req.IterationIndex),
	); err == nil && ok {
		stepID = step.ID
	} else if req.IterationIndex >= 0 {
		if parentStep, ok, err := r.deps.Store.GetWorkflowRunStepByKey(
			ctx, nil, req.RunID, stepInstanceKey(req.NodeID, -1),
		); err == nil && ok {
			stepID = parentStep.ID
		}
	}
	originLabel := fmt.Sprintf("工作流节点 %s", req.NodeID)
	if req.IterationIndex >= 0 {
		originLabel += fmt.Sprintf(" · 第 %d 项", req.IterationIndex+1)
	}
	lifecycle := newTaskLifecycle(r.deps)
	t, submitErr := lifecycle.submit(ctx, createTaskArgs{
		ProjectID: r.projectID,
		Type:      taskTypeForTool(req.Tool),
		Tool:      req.Tool,
		Target:    req.Target,
		Source:    "workflow",
		Ports:     req.Ports,
		Config:    string(cfg),
		Origin: storage.TaskOriginRow{
			Channel:   "workflow",
			RootRef:   req.RunID,
			ParentRef: req.NodeID,
			ItemRef:   stepID,
			Label:     originLabel,
		},
		Purpose: "在工作流里使用",
		// 归档项目那句用"运行工作流"：工作流这条路上，使用者看到的动作是"跑流程"，
		// 不是"建任务"（建任务是它的副产物）。
		ArchivePurpose: "运行工作流",
	})
	if submitErr != nil {
		// 未登记 / 已禁用 / 项目已归档 —— **原话带上来**，不吞成"执行失败"。
		return workflow.ToolOutcome{}, workflow.Errorf(workflow.CodeRuntime, "%s", submitErr.Message)
	}
	publishTaskEvent(r.deps, t.ProjectID, t.ID, t.Status, t.Progress, "")
	taskID = t.ID
	if r.onTask != nil {
		r.onTask(req, t.ID)
	}

	// ② 起任务。执行器内部会**再校验一次**工具（纵深防御），并做自己的审计三段式 ——
	//    工作流这边不重复审计（同一件事不记两条）。
	started, startErr := lifecycle.start(ctx, t.ID)
	if startErr != nil {
		return workflow.ToolOutcome{}, workflow.Errorf(
			workflow.CodeRuntime, "%s（任务编号 %s）", startErr.Message, t.ID)
	}
	publishTaskEvent(r.deps, started.ProjectID, started.ID, started.Status, started.Progress, "")

	// ③ 等终态（**以库为唯一真值**，见文件头第 3 条边界）
	final, werr := r.waitTask(ctx, started.ID)
	if werr != nil {
		return workflow.ToolOutcome{}, werr
	}

	// ④ 读回产出（只从库里读）
	out := r.toolOutput(ctx, final)
	switch final.Status {
	case task.StatusSucceeded:
		return workflow.ToolOutcome{TaskID: final.ID, Status: "succeeded",
			Summary: final.ResultSummary, Output: out}, nil
	case task.StatusCancelled:
		return workflow.ToolOutcome{TaskID: final.ID, Status: "cancelled",
			Summary: final.ResultSummary, Output: out, Error: "任务被取消"}, nil
	default:
		reason := final.Error
		if reason == "" {
			reason = fmt.Sprintf("任务终态是 %s", final.Status)
		}
		return workflow.ToolOutcome{TaskID: final.ID, Status: "failed",
			Summary: final.ResultSummary, Output: out, Error: reason}, nil
	}
}

// waitTask 轮询等任务到终态。
//
// ⚠️ **不走事件**：实测慢订阅方的事件会被直接丢掉，而成功事件恰是被丢的那一类；
// 等一个可能永远不来的事件，表现为"工作流卡在这一步不动"。
func (r *workflowToolRunner) waitTask(ctx context.Context, id string) (storage.TaskRow, *workflow.Error) {
	ticker := time.NewTicker(toolPollInterval)
	defer ticker.Stop()
	for {
		cur, err := r.deps.Store.GetTask(ctx, id)
		if err != nil {
			if ctx.Err() != nil {
				return storage.TaskRow{}, workflow.Errorf(workflow.CodeRuntime,
					"等待任务结果时运行已中断（任务 %s 仍会自己跑完）", id)
			}
			return storage.TaskRow{}, workflow.Errorf(workflow.CodeRuntime, "%s", err.Message)
		}
		if task.IsTerminal(cur.Status) {
			return cur, nil
		}
		select {
		case <-ctx.Done():
			return storage.TaskRow{}, workflow.Errorf(workflow.CodeRuntime,
				"等待任务结果超时或被取消（任务 %s 仍会自己跑完）", id)
		case <-ticker.C:
		}
	}
}

// toolOutput 把任务产出折成节点输出信封。
//
// 输出的字段是**下游引用的契约**（`{{n2.output.ports}}` 这种），契约的
// **唯一出处是工具注册表的字段表**（`tools.Spec.Output`，见 schema.go）。
// 这里负责把库里读回的产出折成那份表登记的形状；运行期会拿实际信封
// 逐字段对照 —— 多字段 / 缺必填 / 类型不对，节点当场失败。所以这里的
// 折装逻辑与登记表不符时**藏不住**，这正是登记的目的。
//
// ## 三类产出都要折（漏一类就是静默误判）
//
// 不同工具的产出落在**不同的表**：端口类写 scan_results、探测类写 findings、
// 漏洞扫描写 vulns。三类都必须折进信封 —— 少折一类的话，那类工具的
// `count` 永远是 0，下游的 `{{…output.count}} > 0` 就**永远为假**
// （不报错、静默判假 —— Schema 这批要消灭的正是它）。
//
// ## 读不到产出时不编
//
// 摘要与任务编号照给，明细为空数组 —— 下游引 `{{…output.ports}}` 会拿到
// 空列表，"有没有扫到东西"如实得到 false。空列表是**真实状态**，不是编造。
func (r *workflowToolRunner) toolOutput(ctx context.Context, t storage.TaskRow) map[string]any {
	out := map[string]any{
		"tool":    t.Tool,
		"target":  t.Target,
		"task_id": t.ID,
		"status":  t.Status,
		"ports":   []any{},
		"hosts":   []any{},
		"results": []any{},
		"count":   0,
	}
	if t.ResultSummary != "" {
		out["summary"] = t.ResultSummary
	}
	count := 0

	// ── ① 端口类产出（scan_results；内置端口扫描与外部 nmap）────────────
	results, err := r.deps.Store.ListScanResults(ctx, t.ID)
	if err == nil && len(results) > 0 {
		hosts := map[string]bool{}
		ports := map[int]bool{}
		rows := []any{}
		open := 0
		for _, row := range results {
			if row.State != "open" {
				continue
			}
			open++
			hosts[row.Host] = true
			ports[row.Port] = true
			rows = append(rows, map[string]any{
				"host": row.Host, "port": row.Port, "state": row.State,
			})
		}
		out["hosts"] = toAnyList(keysOf(hosts))
		out["ports"] = toAnyList(keysOf(ports))
		out["results"] = rows
		out["open_count"] = open
		count += open
	}

	// ── ② 探测类产出（findings；子域名 / DNS / HTTP 探测 / 存活 / 指纹 /
	//      内容发现，以及外部 subfinder / httpx）─────────────────────────
	// ⚠️ 明细最多带 200 条进信封（ListFindings 的页上限）；**count 用总数**
	// （total），不受这个截断影响 —— 少带明细只是"引用列表时看到前 200 条"，
	// 少算 count 则是"明明发现了 300 条、count 说 200"，那才是谎言。
	if findings, total, ferr := r.deps.Store.ListFindings(ctx, "", t.ID, "", 200, 0); ferr == nil && total > 0 {
		hosts := map[string]bool{}
		if h, ok := out["hosts"].([]any); ok {
			for _, v := range h {
				if s, ok := v.(string); ok {
					hosts[s] = true
				}
			}
		}
		rows, _ := out["results"].([]any)
		for _, f := range findings {
			if f.Value != "" {
				hosts[f.Value] = true
			}
			rows = append(rows, map[string]any{
				"value": f.Value, "type": f.FindingType, "state": f.IngestState,
			})
		}
		out["hosts"] = toAnyList(keysOf(hosts))
		out["results"] = rows
		count += int(total)
	}

	// ── ③ 漏洞产出（vulns；内置漏洞扫描与外部 nuclei）───────────────────
	// 溯源列 task_id 是 0018 才加的：那之前的历史漏洞回查不到，不猜 ——
	// 意味着"旧任务"折出来的 count 可能偏小（如实，不编）。
	if n, verr := r.deps.Store.CountVulnsByTask(ctx, t.ID); verr == nil && n > 0 {
		count += int(n)
	}
	out["count"] = count

	// ── ④ 通用 JSON 产出（tasks.result_json，HTTP/API 批 2026-10-11）──────
	// HTTP 响应这类没有专属落点表的结构化产出走 result_json 列；这里按原样
	// 并进信封 —— 字段对不对得上登记表，由运行期 Schema 校验逐字段点名
	//（e2e 实测：忘了并进来，产出缺登记字段，节点当场失败 —— 登记表在干活）。
	if strings.TrimSpace(t.ResultJSON) != "" {
		var extra map[string]any
		if err := json.Unmarshal([]byte(t.ResultJSON), &extra); err == nil {
			for k, v := range extra {
				out[k] = v
			}
		}
	}
	return out
}

// keysOf 取 map 的键列表（调用方要稳定顺序时先 sort）。
func keysOf[T comparable](m map[T]bool) []T {
	out := make([]T, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	return out
}

// toAnyList 把同类列表折成 []any（信封里的列表字段统一形状）。
func toAnyList[T any](in []T) []any {
	out := make([]any, len(in))
	for i, v := range in {
		out[i] = v
	}
	return out
}

// taskTypeForTool 决定工作流产生的任务记成什么类型。
//
// 为什么不在这里"猜能力"：类型只影响**任务中心列表上那一列**与按类型筛选，
// 而工具本身的能力类别（`tools.Spec.Kind`）才是判据 —— 所以按 Kind 折，
// 不按工具名写死一串表（写死的表会随着新增工具慢慢变成假话）。
//
// ⚠️ 与界面上的能力→类型（`specs/recon.py` 与 `mapping.RECON_TYPE_BY_TOOL`）
// 是同一条语义的两种落点：那边是"用户在哪个表单里点的"，这边是"工作流节点调的"。
// 两边都只有这一处分派，没有第三处。
func taskTypeForTool(toolName string) string {
	switch {
	case toolName == tools.BuiltinVulnScan:
		return "vuln_scan"
	case toolName == tools.BuiltinPortScan || toolName == tools.FullPortScan:
		return "port_scan"
	default:
		// 其余内置能力（子域 / DNS / HTTP 探测 / 存活 / 指纹 / 内容发现）
		// 与外部工具统一记 `recon`（信息探测）—— 它们是同一个环节的能力。
		return "recon"
	}
}

// ----------------------------------------------------------------------------
// RPC
// ----------------------------------------------------------------------------

// RunWorkflow 跑一次。
//
// 五步，顺序不能换（每一步都在防一件具体的事）：
//
//  1. **运行前再校验一次**（设计 §5.6.5 明文要求）：工具可用性与注册表内容
//     都可能与保存时不同。不通过就**不建运行记录** —— 别在库留一条"注定跑不动"的记录。
//  2. **定义快照取自库里的那份**（不是客户端传来的）：谁都不能偷换要跑的定义。
//  3. 建运行记录 + 审计预写（预写失败就不开跑，同三条写路径的规矩）。
//  4. 起后台调度（**独立 ctx**：不能挂在这次 RPC 的 ctx 上，
//     RPC 一返回它就被取消了）。
//  5. 立即返回运行记录 —— 进度靠事件与执行记录页看（**不做专用事件流**，见 proto 注释）。
func (s *workflowServer) RunWorkflow(
	ctx context.Context, req *pb.RunWorkflowRequest,
) (*pb.RunWorkflowResponse, error) {
	id := trimEmpty(req.GetWorkflowId())
	if id == "" {
		return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.RunWorkflowResponse{Status: ToPB(pserr)}, nil
	}

	w, gerr := s.deps.Store.GetWorkflow(ctx, id)
	if gerr != nil {
		return &pb.RunWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	if w.Status != storage.WorkflowStatusEnabled {
		return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"只有已启用的工作流可以正式运行；草稿和停用状态请先启用"))}, nil
	}
	def, derr := parseDefinition(w.Definition)
	if derr != nil {
		return &pb.RunWorkflowResponse{Status: ToPB(derr)}, nil
	}
	if rep := workflow.Validate(def, s.toolChecker(ctx), s.skillChecker(ctx)); !rep.OK() {
		first := rep.FirstError()
		return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"这张图现在跑不起来：%s", first.Message))}, nil
	}

	// ★ 分批续跑的清单覆盖（§5.6.4②，2026-10-26）：节点必须存在且是循环
	// 节点、清单必须是合法 JSON 数组 —— 有一样不满足就**不建运行记录**
	// （与其他校验同一纪律：别在库里留一条注定跑不动 / 跑错清单的记录）。
	loopOverrides := map[string][]any{}
	for _, ov := range req.GetLoopOverrides() {
		nodeID := trimEmpty(ov.GetNodeId())
		var node *workflow.Node
		for i := range def.Nodes {
			if def.Nodes[i].ID == nodeID {
				node = &def.Nodes[i]
				break
			}
		}
		if node == nil || node.Type != workflow.NodeLoop {
			return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument(
				"续跑覆盖指定的节点「%s」不是这张图里的循环节点", nodeID))}, nil
		}
		var items []any
		if err := json.Unmarshal([]byte(ov.GetItemsJson()), &items); err != nil || items == nil {
			return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument(
				"续跑覆盖的清单（节点「%s」）不是合法的 JSON 数组", nodeID))}, nil
		}
		if len(items) == 0 {
			return &pb.RunWorkflowResponse{Status: ToPB(status.InvalidArgument(
				"续跑覆盖的清单（节点「%s」）是空的 —— 没有剩余项可跑", nodeID))}, nil
		}
		loopOverrides[nodeID] = items
	}

	inputs, ierr := s.normalizeRunInputs(ctx, w, def, projectID,
		req.GetInputJson(), req.GetTarget(), req.GetPorts())
	if ierr != nil {
		return &pb.RunWorkflowResponse{Status: ToPB(ierr)}, nil
	}
	inputJSON, _ := json.Marshal(inputs)

	triggerType := s.runTrigger
	if triggerType == "" {
		triggerType = storage.WorkflowTriggerManual
	}
	run, serr := storage.NewWorkflowRun(w.ID, w.Definition, projectID,
		triggerType, string(inputJSON))
	if serr != nil {
		return &pb.RunWorkflowResponse{Status: ToPB(serr)}, nil
	}
	allowedTools := workflowRunAllowedTools(ctx, s.deps, def)
	auth, aerr := issueExecutionAuthorization(ctx, s.deps, executionauth.IssueRequest{
		Kind: executionauth.KindWorkflowRun, ProjectID: projectID, RunID: run.ID,
		Caller: "workflow", Tools: allowedTools,
	})
	if aerr != nil {
		s.deps.ExecAuth.Revoke(auth.Token)
		return &pb.RunWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"run_id": run.ID, "workflow_id": w.ID, "workflow_name": w.Name,
		"project_id": projectID, "target": inputs["target"],
		// 续跑的痕迹（§5.6.4②）：审计链上答得出"这是一次分批续跑"。
		"loop_override_nodes": len(loopOverrides),
	})
	actor := s.runActor
	if actor == "" {
		actor = audit.ActorUser
	}
	source := s.runSource
	if source == "" {
		source = "workflow"
	}
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_run_intent",
		Actor:     actor,
		Source:    source,
		ProjectID: projectID,
		Target:    w.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		s.deps.ExecAuth.Revoke(auth.Token)
		return &pb.RunWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.deps.Store.CreateWorkflowRunTx(ctx, tx, run); err != nil {
			return err
		}
		return s.saveInitialSteps(ctx, tx, buildInitialRunSteps(def, run.ID))
	})
	if werr != nil {
		s.deps.ExecAuth.Revoke(auth.Token)
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.RunWorkflowResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, run.ID); err != nil {
		s.publishAuditDegraded("工作流运行的 committed 标记失败，将由启动自愈补记")
	}

	s.startWorkflowRun(w, run, inputs, loopOverrides, nil, auth.Token)

	return &pb.RunWorkflowResponse{Run: toPBWorkflowRun(run, 0, 0), Status: OK()}, nil
}

func (s *workflowServer) startWorkflowRun(
	w storage.WorkflowRow, run storage.WorkflowRunRow, inputs map[string]any,
	loopOverrides map[string][]any, resume *workflow.ResumePlan, authToken string,
) {
	runCtx, cancel := context.WithCancelCause(context.Background())
	stopCh := make(chan struct{})
	s.runs.addWorkflow(run.ID, cancel, stopCh)
	s.publishRunEvent(event.WorkflowStarted, run, "", run.Status, "")
	go func() {
		defer s.runs.remove(run.ID)
		defer cancel(nil)
		defer s.deps.ExecAuth.Revoke(authToken)
		s.executeRun(runCtx, w, run, inputs, loopOverrides, stopCh, resume, authToken)
	}()
}

func workflowRunAllowedTools(
	ctx context.Context, deps Deps, def *workflow.Definition,
) []string {
	if def == nil {
		return nil
	}
	seen := map[string]bool{}
	add := func(name string) {
		if name = strings.TrimSpace(name); name != "" {
			seen[name] = true
		}
	}
	for _, node := range def.Nodes {
		switch node.Type {
		case workflow.NodeTool, workflow.NodeLoop:
			add(node.ConfigString("tool"))
		case workflow.NodeHTTP:
			add(tools.BuiltinHTTPRequest)
		case workflow.NodeSkill:
			if skill, err := deps.Store.GetSkill(ctx, node.ConfigString("skill")); err == nil {
				add(skill.Tool)
			}
		}
	}
	out := make([]string, 0, len(seen))
	for name := range seen {
		out = append(out, name)
	}
	return out
}

// executeRun 是后台的调度入口（**运行的所有副作用都在这里收尾**）。
func (s *workflowServer) executeRun(
	ctx context.Context, w storage.WorkflowRow, run storage.WorkflowRunRow,
	inputs map[string]any, loopOverrides map[string][]any,
	stopCh <-chan struct{}, resume *workflow.ResumePlan, authToken string,
) {
	// 只读**定义快照**（设计 §5.6.6）：运行期间有人改工作流，这次运行也不受影响。
	def, issues := workflow.ParseDefinition(run.WorkflowDef)
	if def == nil {
		msg := "运行用的定义快照读不出来"
		if len(issues) > 0 {
			msg = issues[0].Message
		}
		s.finishRun(run, workflow.RunResult{
			Status: workflow.RunFailed, ErrCode: workflow.CodeInvalid, ErrText: msg,
		})
		return
	}
	st := workflow.NewRunState(run.ID, run.ProjectID, inputs)
	engineCtx := runLifecycleContext(run.ProjectID)
	engine := workflow.NewEngine(workflow.Deps{
		Tools:  s.toolChecker(engineCtx),
		Skills: s.skillChecker(engineCtx),
		Runner: &workflowToolRunner{
			deps: s.deps, projectID: run.ProjectID, authToken: authToken,
			onTask: s.linkRunTask, onResult: s.finishRunTask,
		},
		BeforeNode: func(_ context.Context, _ workflow.Node) error {
			if _, _, serr := validateExecutionAuthorization(
				runLifecycleContext(run.ProjectID), s.deps, authToken,
				executionauth.KindWorkflowRun, run.ID,
			); serr != nil {
				return fmt.Errorf("项目执行授权已失效，停止后续节点派发：%s", serr.Message)
			}
			return nil
		},
		// 分批续跑的清单覆盖（§5.6.4②）：随引擎走，循环节点渲染完 over 后替换。
		Options: workflow.Options{
			LoopOverrides: loopOverrides, Stop: stopCh, Resume: resume,
		},
	})
	hooks := workflow.Hooks{
		OnNodeStarted: func(ns workflow.NodeState) {
			s.persistStepFromNode(run.ID, def, ns, true)
			if projectStillActive(s.deps, run.ProjectID) {
				s.publishRunEvent(event.WorkflowNodeSettled, run, ns.NodeID, ns.Status, "")
			}
		},
		OnNodeSettled: func(ns workflow.NodeState, all []workflow.NodeState) {
			s.persistStepFromNode(run.ID, def, ns, false)
			if projectStillActive(s.deps, run.ProjectID) {
				s.publishRunEvent(event.WorkflowNodeSettled, run, ns.NodeID, ns.Status, ns.Error)
			}
		},
	}
	res := engine.Run(ctx, def, st, hooks)
	s.finishRun(run, res)
}

// finishRun 收尾：终态 + 汇总输出 + 逐节点痕迹**同一事务**写成，然后发事件。
//
// ⚠️ 审计在这里**不动**：这次运行的 intent 在"运行记录落地 + 调度已接管"那一刻
// 就已经 Commit 了（见 RunWorkflow 第 3 步），与执行器的口径一致 ——
// 「状态转入进行中就算入账」。若改成"跑完再结账"，一次长运行会让审计链上
// 挂着一条几分钟不结账的 intent，而链的完整性校验（启动自愈）会把它当成异常。
func (s *workflowServer) finishRun(run storage.WorkflowRunRow, res workflow.RunResult) {
	if def, _ := workflow.ParseDefinition(run.WorkflowDef); def != nil {
		for _, ns := range res.Nodes {
			s.persistStepFromNode(run.ID, def, ns, false)
		}
		s.persistJoinDecisions(run.ID, def)
	}
	outputJSON := ""
	if res.Status == workflow.RunSucceeded {
		if b, err := json.Marshal(res.Output); err == nil {
			outputJSON = string(b)
		}
	}
	errJSON := ""
	if res.ErrText != "" {
		if b, err := json.Marshal(map[string]any{
			"code": res.ErrCode, "message": res.ErrText,
		}); err == nil {
			errJSON = string(b)
		}
	}
	ctx := context.Background()
	if cur, err := s.deps.Store.GetWorkflowRun(ctx, run.ID); err == nil {
		if cur.Status == workflow.RunCancelling {
			return
		}
		if workflow.RunIsTerminal(cur.Status) {
			return
		}
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, err := s.deps.Store.FinishWorkflowRunWithStepsTx(
			ctx, tx, run.ID, res.Status, outputJSON, errJSON)
		return err
	})
	if werr != nil {
		// 收尾写不进去：这是**必须让人知道的**失败（运行会停在"运行中"）——
		// 发一条关键事件，别让它静默躺着。
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
			ProjectID: run.ProjectID,
			Payload: `{"reason":` + strconv.Quote(
				"工作流运行收尾写入失败（运行会停在运行中）："+fmt.Sprint(werr)) + `}`,
		})
		return
	}
	if projectStillActive(s.deps, run.ProjectID) {
		s.publishRunEvent(eventTypeForRunStatus(res.Status), run, "", res.Status, res.ErrText)
	}
}

// publishRunEvent 发运行相关事件。
//
// payload 带上 run_id / workflow_id / node_id / status / error：界面现在只用它
// "触发刷新"（事件桥只发"有变化"，不告诉是什么变化），但**载荷仍然写全** ——
// 将来若有按运行过滤的订阅方（或排障时要翻事件），缺字段就是缺证据。
func (s *workflowServer) publishRunEvent(
	evType string, run storage.WorkflowRunRow, nodeID, nodeStatus, errText string,
) {
	payload, _ := json.Marshal(map[string]any{
		"run_id": run.ID, "workflow_id": run.WorkflowID,
		"node_id": nodeID, "status": nodeStatus, "error": errText,
	})
	s.deps.Bus.Publish(event.Event{
		Type: evType, Source: "workflow", Actor: audit.ActorSystem,
		ProjectID: run.ProjectID, Payload: string(payload),
	})
}

func eventTypeForRunStatus(runStatus string) string {
	if runStatus == workflow.RunFailed {
		return event.WorkflowFailed
	}
	return event.WorkflowFinished
}

// GetWorkflowRun 读一次运行的逐节点明细（执行记录点「详情」）。
func (s *workflowServer) GetWorkflowRun(
	ctx context.Context, req *pb.GetWorkflowRunRequest,
) (*pb.GetWorkflowRunResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.GetWorkflowRunResponse{Status: ToPB(status.InvalidArgument("执行编号不能为空"))}, nil
	}
	r, err := s.deps.Store.GetWorkflowRun(ctx, id)
	if err != nil {
		return &pb.GetWorkflowRunResponse{Status: ToPB(err)}, nil
	}
	steps, serr := s.deps.Store.ListWorkflowRunSteps(ctx, id)
	links, _ := s.deps.Store.ListWorkflowRunStepTasks(ctx, id)
	active, _ := activeTasksForRun(ctx, s.deps.Store, id)
	detail := &pb.WorkflowRunDetail{
		Output: r.Output, Error: r.Error, ActiveTaskCount: active,
		AllowedActions: allowedRunActions(r),
	}
	settled, total := runProgress(r.NodeStates)
	if serr == nil && len(steps) > 0 {
		detail.Output = compatibilityOutputFromSteps(steps)
		for _, step := range steps {
			detail.Steps = append(detail.Steps, stepToPB(step, links))
		}
		states := nodeStatesFromSteps(steps)
		settled, total = 0, 0
		for _, ns := range states {
			total++
			if workflow.NodeIsTerminal(ns.Status) {
				settled++
			}
			for _, link := range links {
				if link.Relation == storage.StepTaskExecuted {
					for _, step := range steps {
						if step.ID == link.StepID && step.NodeID == ns.NodeID && step.IterationIndex == nil {
							ns.TaskID = link.TaskID
						}
					}
				}
			}
			detail.Nodes = append(detail.Nodes, nodeStateToPB(ns))
		}
	} else {
		for _, ns := range workflow.DecodeNodeStates(r.NodeStates) {
			detail.Nodes = append(detail.Nodes, nodeStateToPB(ns))
		}
	}
	runPB := toPBWorkflowRun(r, settled, total)
	runPB.ActiveTaskCount = active
	return &pb.GetWorkflowRunResponse{
		Run:    runPB,
		Detail: detail,
		Status: OK(),
	}, nil
}

// nodeStateToPB 把一个节点痕迹折成协议形状（运行明细与试运行**共用** ——
// 两处各写一份就会漂移，漂移的症状是"试运行看到的字段比明细少一个"）。
func nodeStateToPB(ns workflow.NodeState) *pb.WorkflowNodeState {
	outJSON := ""
	if ns.Output != nil {
		if b, jerr := json.Marshal(ns.Output); jerr == nil {
			outJSON = string(b)
		}
	}
	return &pb.WorkflowNodeState{
		NodeId: ns.NodeID, Type: ns.Type, Title: ns.Title, Status: ns.Status,
		StartedAt: ns.StartedAt, FinishedAt: ns.FinishedAt, DurationMs: ns.DurationMS,
		ErrorCode: ns.ErrorCode, Error: ns.Error, Reason: ns.Reason,
		TaskId: ns.TaskID, Output: outJSON, Simulated: ns.Simulated,
	}
}

// CancelWorkflowRun 是兼容入口，等价于停止并取消本轮任务。
func (s *workflowServer) CancelWorkflowRun(
	ctx context.Context, req *pb.CancelWorkflowRunRequest,
) (*pb.CancelWorkflowRunResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.CancelWorkflowRunResponse{Status: ToPB(status.InvalidArgument("执行编号不能为空"))}, nil
	}
	run, err := s.stopRun(ctx, id, true, audit.ActorUser, audit.SourceUI)
	if err != nil {
		return &pb.CancelWorkflowRunResponse{Status: ToPB(err)}, nil
	}
	steps, _ := s.deps.Store.ListWorkflowRunSteps(ctx, id)
	settled, total := runProgressFromSteps(steps)
	return &pb.CancelWorkflowRunResponse{
		Run: toPBWorkflowRun(run, settled, total), Status: OK()}, nil
}

// DryRunWorkflow 试运行一张图（**同步**、**零副作用**）。
//
// 与 RunWorkflow 的五个差别，每条都是"零副作用"承诺的一部分：
//
//  1. **不要求项目** —— 不建任务，就没有"任务挂哪个项目"的问题；
//  2. **不建运行记录** —— 执行记录页不会多出一条，试运行不是一次运行；
//  3. **引擎不接工具通道** —— 工具节点在引擎里就被占位分支拦下（引擎层的
//     结构保证，见 nodes.go），这里连 Runner 都不给：不接通道 = 结构上建不了
//     任务，比"接了但答应不调"硬；
//  4. **不发事件** —— 事件桥的订阅方刷新的是"数据变了"，试运行什么都没变；
//  5. **审计留一条 workflow_dry_run**（intent → commit）—— "谁在什么时候
//     试运行了哪张图、填了什么目标"可回溯，但它不是一次运行，不进执行记录。
//
// 校验与 RunWorkflow 用**同一份本体**：图跑不起来的图，试运行也直接拒 ——
// "先试着跑一遍"验的是数据流，不是替保存校验放行。
func (s *workflowServer) DryRunWorkflow(
	ctx context.Context, req *pb.DryRunWorkflowRequest,
) (*pb.DryRunWorkflowResponse, error) {
	id := trimEmpty(req.GetWorkflowId())
	if id == "" {
		return &pb.DryRunWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	w, gerr := s.deps.Store.GetWorkflow(ctx, id)
	if gerr != nil {
		return &pb.DryRunWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	def, derr := parseDefinition(w.Definition)
	if derr != nil {
		return &pb.DryRunWorkflowResponse{Status: ToPB(derr)}, nil
	}
	if rep := workflow.Validate(def, s.toolChecker(ctx), s.skillChecker(ctx)); !rep.OK() {
		first := rep.FirstError()
		return &pb.DryRunWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"这张图现在跑不起来：%s", first.Message))}, nil
	}

	rawInputs, ierr := decodeRunInputs(req.GetInputJson(), req.GetTarget(), req.GetPorts())
	if ierr != nil {
		return &pb.DryRunWorkflowResponse{Status: ToPB(ierr)}, nil
	}
	inputs, nerr := workflow.NormalizeRunInputs(def, rawInputs)
	if nerr != nil {
		return &pb.DryRunWorkflowResponse{Status: ToPB(status.InvalidArgument("%s", nerr.Message))}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"workflow_id": w.ID, "workflow_name": w.Name, "target": inputs["target"],
	})
	dryProjectID, _ := projectIDFromContext(ctx)
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_dry_run",
		Actor:     audit.ActorUser,
		Source:    "workflow",
		ProjectID: dryProjectID,
		Target:    w.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DryRunWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	st := workflow.NewRunState("dry-run", "", inputs)
	engine := workflow.NewEngine(workflow.Deps{
		Tools:   s.toolChecker(ctx),
		Skills:  s.skillChecker(ctx),
		Options: workflow.Options{DryRun: true},
	})
	res := engine.Run(ctx, def, st, workflow.Hooks{})

	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, w.ID); err != nil {
		s.publishAuditDegraded("工作流试运行的 committed 标记失败，将由启动自愈补记")
	}

	resp := &pb.DryRunWorkflowResponse{
		RunStatus: res.Status,
		Error:     res.ErrText,
		Status:    OK(),
	}
	if res.Status == workflow.RunSucceeded {
		if b, jerr := json.Marshal(res.Output); jerr == nil {
			resp.Output = string(b)
		}
	}
	for _, ns := range res.Nodes {
		resp.Nodes = append(resp.Nodes, nodeStateToPB(ns))
	}
	return resp, nil
}

// toPBWorkflowRun 把一条运行记录折成协议形状。
//
// settled/total 由调用方从 node_states 算好（0/0 = 读不出来，界面显示「—」）。
func toPBWorkflowRun(r storage.WorkflowRunRow, settled, total int) *pb.WorkflowRun {
	return &pb.WorkflowRun{
		Id: r.ID, WorkflowId: r.WorkflowID, WorkflowName: r.WorkflowName,
		TriggerType: r.TriggerType, Status: r.Status,
		SettledNodes: int32(settled), TotalNodes: int32(total),
		Error: r.Error, CreatedAt: r.CreatedAt, FinishedAt: r.FinishedAt,
		// 项目与入参是**运行期的事实**（工作流本身不绑项目）：界面靠它们
		// 支撑「重跑此流程」（照上次的项目与目标再来一次）。
		ProjectId: r.ProjectID, Input: r.Input,
		ResumedFromRunId:   r.ResumedFromRunID,
		ResumedFromStepId:  r.ResumedFromStepID,
		ResumeTargetNodeId: r.ResumeTargetNodeID,
	}
}
