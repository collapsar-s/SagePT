package server

// capability_workflow.go —— AI 按自然语言生成工作流并保存为草稿。
//
// 生成与校验复用 workflow_draft.go 的同一套实现；保存走“先建空工作流、
// 再把已校验定义写进去”的事务。只创建 draft，不启用、不运行。
// 审计由 capability.invoke 统一入口写。

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/workflow"
)

type capabilityWorkflowArgs struct {
	Description string `json:"description"`
	Name        string `json:"name"`
}

type capabilityWorkflowListArgs struct {
	Keyword string `json:"keyword"`
	Status  string `json:"status"`
	Limit   int    `json:"limit"`
}

type capabilityWorkflowIDArgs struct {
	WorkflowID string `json:"workflow_id"`
}

type capabilityWorkflowRunArgs struct {
	WorkflowID string         `json:"workflow_id"`
	Target     string         `json:"target"`
	Ports      []int          `json:"ports"`
	Inputs     map[string]any `json:"inputs"`
}

type capabilityWorkflowRunIDArgs struct {
	RunID string `json:"run_id"`
}

func capabilityWorkflowServer(deps Deps) *workflowServer {
	runs := deps.WorkflowRuns
	if runs == nil {
		runs = newRunRegistry()
	}
	return &workflowServer{
		deps: deps, runs: runs,
		runActor: audit.ActorAIAgent, runSource: audit.SourceAI,
		runTrigger: storage.WorkflowTriggerAI,
	}
}

func capabilityWorkflowAllowed(w storage.WorkflowRow, projectID string) bool {
	return strings.TrimSpace(w.ProjectID) == "" ||
		strings.TrimSpace(w.ProjectID) == strings.TrimSpace(projectID)
}

func capabilityWorkflowList(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowListArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.list 的参数不是约定形状: %v", err)
	}
	statusCode := strings.TrimSpace(args.Status)
	if statusCode != "" && !containsStr(storage.ValidWorkflowStatuses, statusCode) {
		return capabilityResult{}, status.InvalidArgument(
			"工作流状态必须是 %s 之一，收到「%s」",
			strings.Join(storage.ValidWorkflowStatuses, " / "), statusCode)
	}
	limit := args.Limit
	if limit <= 0 {
		limit = 20
	}
	rows, total, err := deps.Store.ListWorkflows(ctx, storage.WorkflowFilter{
		ProjectID:     inv.Session.ProjectID,
		IncludeGlobal: true,
		Status:        statusCode,
		Keyword:       strings.TrimSpace(args.Keyword),
		Limit:         limit,
	})
	if err != nil {
		return capabilityResult{}, err
	}
	stats, serr := deps.Store.WorkflowRunStats(ctx)
	if serr != nil {
		return capabilityResult{}, serr
	}
	items := make([]map[string]any, 0, len(rows))
	for _, w := range rows {
		pbWorkflow := toPBWorkflow(w, nodeCount(w.Definition), stats[w.ID])
		items = append(items, capabilityProtoMap(pbWorkflow))
	}
	return capabilityResult{
		Status:  "succeeded",
		Summary: fmt.Sprintf("找到工作流 %d 个，本次返回 %d 个", total, len(items)),
		Data: map[string]any{
			"items":    items,
			"total":    total,
			"returned": len(items),
			"scope":    "project_and_global",
		},
	}, nil
}

func capabilityWorkflowGet(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowIDArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.get 的参数不是约定形状: %v", err)
	}
	ws := capabilityWorkflowServer(deps)
	resp, err := ws.GetWorkflow(ctx, &pb.GetWorkflowRequest{Id: strings.TrimSpace(args.WorkflowID)})
	if err != nil {
		return capabilityResult{}, status.As(err)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	w, gerr := deps.Store.GetWorkflow(ctx, args.WorkflowID)
	if gerr != nil {
		return capabilityResult{}, gerr
	}
	if !capabilityWorkflowAllowed(w, inv.Session.ProjectID) {
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」不属于当前会话绑定项目，不能查看", w.Name)
	}
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("已读取工作流「%s」（%s）", w.Name, w.Status),
		BusinessRef: w.ID,
		Data:        capabilityProtoMap(resp.GetWorkflow()),
	}, nil
}

func capabilityWorkflowNodes(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowIDArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.nodes.list 的参数不是约定形状: %v", err)
	}
	w, err := deps.Store.GetWorkflow(ctx, strings.TrimSpace(args.WorkflowID))
	if err != nil {
		return capabilityResult{}, err
	}
	if !capabilityWorkflowAllowed(w, inv.Session.ProjectID) {
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」不属于当前会话绑定项目，不能查看节点", w.Name)
	}
	ws := capabilityWorkflowServer(deps)
	resp, gerr := ws.ListWorkflowNodes(
		ctx, &pb.ListWorkflowNodesRequest{WorkflowId: w.ID})
	if gerr != nil {
		return capabilityResult{}, status.As(gerr)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("工作流「%s」共有 %d 个节点", w.Name, len(resp.GetNodes())),
		BusinessRef: w.ID,
		Data:        capabilityProtoMap(resp),
	}, nil
}

func capabilityWorkflowRunStart(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowRunArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.run 的参数不是约定形状: %v", err)
	}
	workflowID := strings.TrimSpace(args.WorkflowID)
	w, err := deps.Store.GetWorkflow(ctx, workflowID)
	if err != nil {
		return capabilityResult{}, err
	}
	if !capabilityWorkflowAllowed(w, inv.Session.ProjectID) {
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」不属于当前会话绑定项目，不能运行", w.Name)
	}
	if w.Status != storage.WorkflowStatusEnabled {
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」当前状态是 %s；只有已启用工作流能由 AI 运行", w.Name, w.Status)
	}
	ws := capabilityWorkflowServer(deps)
	report, _, verr := ws.validateDefinition(ctx, w.Definition)
	if verr != nil {
		return capabilityResult{}, verr
	}
	if !report.OK() {
		first := report.FirstError()
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」当前不能运行：%s", w.Name, first.Message)
	}
	if report.RiskLevel != "" && report.RiskLevel != "low" {
		return capabilityResult{}, status.InvalidArgument(
			"工作流「%s」风险级别为 %s，不能由 AI 自动放行；请由使用者在工作流页面检查确认",
			w.Name, report.RiskLevel)
	}
	ports := make([]int32, 0, len(args.Ports))
	for _, p := range args.Ports {
		ports = append(ports, int32(p))
	}
	rawInputs, _ := json.Marshal(args.Inputs)
	if args.Inputs == nil {
		rawInputs = []byte("{}")
	}
	resp, gerr := ws.RunWorkflow(ctx, &pb.RunWorkflowRequest{
		WorkflowId: w.ID,
		Target:     strings.TrimSpace(args.Target),
		Ports:      ports,
		InputJson:  string(rawInputs),
	})
	if gerr != nil {
		return capabilityResult{}, status.As(gerr)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	run := resp.GetRun()
	return capabilityResult{
		Status:      "running",
		Summary:     fmt.Sprintf("工作流「%s」已开始运行（执行 %s）", w.Name, run.GetId()),
		BusinessRef: run.GetId(),
		Data:        capabilityProtoMap(run),
	}, nil
}

func capabilityWorkflowRunForProject(
	ctx context.Context, deps Deps, inv capabilityInvocation, runID string,
) (storage.WorkflowRunRow, *status.Error) {
	run, err := deps.Store.GetWorkflowRun(ctx, strings.TrimSpace(runID))
	if err != nil {
		return storage.WorkflowRunRow{}, err
	}
	if run.ProjectID != inv.Session.ProjectID {
		return storage.WorkflowRunRow{}, status.InvalidArgument(
			"工作流执行 %s 不属于当前会话绑定项目，不能操作", run.ID)
	}
	return run, nil
}

func capabilityWorkflowRunStatus(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowRunIDArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.run_status 的参数不是约定形状: %v", err)
	}
	run, err := capabilityWorkflowRunForProject(ctx, deps, inv, args.RunID)
	if err != nil {
		return capabilityResult{}, err
	}
	settled, total := runProgress(run.NodeStates)
	data := capabilityProtoMap(toPBWorkflowRun(run, settled, total))
	return capabilityResult{
		Status:      run.Status,
		Summary:     fmt.Sprintf("工作流运行 %s 当前状态：%s（%d/%d 节点）", run.ID, run.Status, settled, total),
		BusinessRef: run.ID,
		Data:        data,
	}, nil
}

func capabilityWorkflowRunResult(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowRunIDArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.run_result 的参数不是约定形状: %v", err)
	}
	if _, err := capabilityWorkflowRunForProject(ctx, deps, inv, args.RunID); err != nil {
		return capabilityResult{}, err
	}
	ws := capabilityWorkflowServer(deps)
	resp, gerr := ws.GetWorkflowRun(
		ctx, &pb.GetWorkflowRunRequest{Id: strings.TrimSpace(args.RunID)})
	if gerr != nil {
		return capabilityResult{}, status.As(gerr)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	run := resp.GetRun()
	return capabilityResult{
		Status:      run.GetStatus(),
		Summary:     fmt.Sprintf("已读取工作流执行 %s 的结果（%s）", run.GetId(), run.GetStatus()),
		BusinessRef: run.GetId(),
		Data:        capabilityProtoMap(resp),
	}, nil
}

func capabilityWorkflowRunCancel(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowRunIDArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.run_cancel 的参数不是约定形状: %v", err)
	}
	if _, err := capabilityWorkflowRunForProject(ctx, deps, inv, args.RunID); err != nil {
		return capabilityResult{}, err
	}
	ws := capabilityWorkflowServer(deps)
	resp, gerr := ws.CancelWorkflowRun(
		ctx, &pb.CancelWorkflowRunRequest{Id: strings.TrimSpace(args.RunID)})
	if gerr != nil {
		return capabilityResult{}, status.As(gerr)
	}
	if serr := capabilityPBStatusError(resp.GetStatus()); serr != nil {
		return capabilityResult{}, serr
	}
	run := resp.GetRun()
	return capabilityResult{
		Status:      run.GetStatus(),
		Summary:     fmt.Sprintf("已请求停止并取消工作流运行 %s，当前状态：%s", run.GetId(), run.GetStatus()),
		BusinessRef: run.GetId(),
		Data:        capabilityProtoMap(run),
	}, nil
}

func capabilityWorkflowDraftCreate(
	ctx context.Context, deps Deps, inv capabilityInvocation,
) (capabilityResult, *status.Error) {
	var args capabilityWorkflowArgs
	if err := json.Unmarshal(inv.Args, &args); err != nil {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.draft.create 的参数不是约定形状: %v", err)
	}
	description := strings.TrimSpace(args.Description)
	if description == "" {
		return capabilityResult{}, status.InvalidArgument(
			"workflow.draft.create 缺 description —— 请描述这个流程要做什么")
	}

	ws := &workflowServer{deps: deps}
	draft, derr := ws.draftWorkflowDefinition(ctx, description)
	if derr != nil {
		return capabilityResult{}, derr
	}
	if !draft.Report.OK() {
		msgs := errorLevelMessages(draft.Report)
		if len(msgs) == 0 {
			msgs = []string{"工作流没有通过核心校验"}
		}
		return capabilityResult{}, status.InvalidArgument(
			"AI 生成的工作流未通过校验，未保存：%s", strings.Join(msgs, "；"))
	}

	def, perr := workflow.ParseDefinition(draft.Definition)
	if perr != nil || def == nil {
		msg := "AI 返回的工作流定义无法解析"
		if len(perr) > 0 {
			msg = perr[0].Message
		}
		return capabilityResult{}, status.InvalidArgument("%s", msg)
	}
	normalized, merr := json.Marshal(def)
	if merr != nil {
		return capabilityResult{}, status.Internal("工作流定义序列化失败: %v", merr)
	}

	name := strings.TrimSpace(args.Name)
	if name == "" {
		name = strings.TrimSpace(draft.Name)
	}
	if name == "" {
		name = "AI 生成的工作流"
	}
	notes := strings.TrimSpace(draft.Notes)
	if notes == "" {
		notes = description
	}
	w, nerr := storage.NewProjectWorkflow(
		inv.Session.ProjectID, name, notes, storage.WorkflowTriggerManual, "{}",
	)
	if nerr != nil {
		return capabilityResult{}, nerr
	}
	if err := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := deps.Store.CreateWorkflowTx(ctx, tx, w); err != nil {
			return err
		}
		affected, err := deps.Store.SaveWorkflowDefinitionTx(
			ctx, tx, w.ID, string(normalized), w.Version)
		if err != nil {
			return err
		}
		if !affected {
			return fmt.Errorf("工作流草稿创建后版本意外变化，定义未保存")
		}
		return nil
	}); err != nil {
		return capabilityResult{}, status.As(err)
	}

	stored, gerr := deps.Store.GetWorkflow(ctx, w.ID)
	if gerr != nil {
		return capabilityResult{}, gerr
	}
	payload, _ := json.Marshal(map[string]any{
		"workflow_id": stored.ID,
		"project_id":  stored.ProjectID,
		"name":        stored.Name,
		"status":      stored.Status,
		"origin":      "ai",
	})
	if deps.Bus != nil {
		deps.Bus.Publish(event.Event{
			Type:      event.WorkflowChanged,
			Source:    "core",
			Actor:     audit.ActorAIAgent,
			ProjectID: stored.ProjectID,
			Payload:   string(payload),
		})
	}
	return capabilityResult{
		Status:      "succeeded",
		Summary:     fmt.Sprintf("已生成并保存工作流草稿「%s」（%d 个节点，未启用，编号 %s）", stored.Name, draft.Report.NodeCount, stored.ID),
		BusinessRef: stored.ID,
		Data: map[string]any{
			"workflow_id":  stored.ID,
			"project_id":   stored.ProjectID,
			"name":         stored.Name,
			"description":  clipText(stored.Description, 1000),
			"status":       stored.Status,
			"version":      stored.Version,
			"node_count":   draft.Report.NodeCount,
			"edge_count":   draft.Report.EdgeCount,
			"attempts":     draft.Attempts,
			"risk_level":   draft.Report.RiskLevel,
			"destructive":  draft.Report.DestructiveTools,
			"created_at":   stored.CreatedAt,
			"draft_issues": draft.Report.Issues,
		},
	}, nil
}
