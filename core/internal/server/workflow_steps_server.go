package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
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

var workflowRefPattern = regexp.MustCompile(`\{\{\s*([^}]+?)\s*\}\}`)

func stepInstanceKey(nodeID string, iteration int) string {
	if iteration < 0 {
		return nodeID
	}
	return fmt.Sprintf("%s:iter:%d", nodeID, iteration)
}

func buildInitialRunSteps(def *workflow.Definition, runID string) []storage.WorkflowRunStep {
	if def == nil {
		return nil
	}
	g := def.Index()
	steps := make([]storage.WorkflowRunStep, 0, len(g.Order))
	for _, id := range g.Order {
		node := g.Nodes[id]
		step := storage.NewWorkflowStep(runID, id, stepInstanceKey(id, -1),
			workflowNodeTitle(node), node.Type)
		step.InputSources = encodeInputSources(node)
		steps = append(steps, step)
	}
	return steps
}

func workflowNodeTitle(node workflow.Node) string {
	if strings.TrimSpace(node.Title) != "" {
		return node.Title
	}
	return node.ID
}

func encodeInputSources(node workflow.Node) string {
	refs := []string{}
	seen := map[string]bool{}
	scan := func(value string) {
		for _, match := range workflowRefPattern.FindAllStringSubmatch(value, -1) {
			ref := strings.TrimSpace(match[1])
			if ref != "" && !seen[ref] {
				seen[ref] = true
				refs = append(refs, ref)
			}
		}
	}
	scan(node.Expression())
	for _, value := range node.Config {
		if s, ok := value.(string); ok {
			scan(s)
		}
	}
	data, _ := json.Marshal(map[string]any{"refs": refs})
	return string(data)
}

func (s *workflowServer) saveInitialSteps(
	ctx context.Context, tx *sql.Tx, steps []storage.WorkflowRunStep,
) error {
	for _, step := range steps {
		if err := s.deps.Store.InsertWorkflowRunStepTx(ctx, tx, step); err != nil {
			return err
		}
	}
	return nil
}

func (s *workflowServer) stepByKey(runID, instanceKey string) (storage.WorkflowRunStep, bool) {
	step, ok, err := s.deps.Store.GetWorkflowRunStepByKey(
		context.Background(), nil, runID, instanceKey)
	if err != nil {
		return storage.WorkflowRunStep{}, false
	}
	return step, ok
}

func (s *workflowServer) persistStepFromNode(
	runID string, def *workflow.Definition, ns workflow.NodeState, startedOnly bool,
) {
	run, err := s.deps.Store.GetWorkflowRun(context.Background(), runID)
	if err == nil && workflow.RunIsTerminal(run.Status) {
		return
	}
	step, ok := s.stepByKey(runID, stepInstanceKey(ns.NodeID, -1))
	if !ok {
		step = storage.NewWorkflowStep(runID, ns.NodeID, stepInstanceKey(ns.NodeID, -1),
			ns.Title, ns.Type)
		step.Status = ns.Status
	}
	step.Title, step.Type, step.Status = ns.Title, ns.Type, ns.Status
	step.Reason, step.ErrorCode, step.Error = ns.Reason, ns.ErrorCode, ns.Error
	step.StartedAt, step.FinishedAt, step.DurationMS = ns.StartedAt, ns.FinishedAt, ns.DurationMS
	if !startedOnly && ns.Output != nil {
		if raw, err := json.Marshal(ns.Output); err == nil {
			step.OutputJSON = string(raw)
		}
		step.ResultSummary = resultSummary(ns.Output, ns.Status)
	}
	if def != nil {
		if node, exists := def.Index().Nodes[ns.NodeID]; exists {
			step.InputSources = encodeInputSources(node)
			if !startedOnly && node.Type == workflow.NodeCondition {
				matched, _ := ns.Output["matched"].(bool)
				g := def.Index()
				yesTo, noTo := g.ConditionBranches(ns.NodeID)
				active := []string{}
				if matched {
					active = append(active, yesTo...)
				} else {
					active = append(active, noTo...)
				}
				raw, _ := json.Marshal(map[string]any{
					"matched": matched, "active_to": active,
				})
				step.DecisionJSON = string(raw)
			}
		}
	}
	_ = s.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.deps.Store.UpsertWorkflowRunStepTx(context.Background(), tx, step)
	})
}

func resultSummary(output map[string]any, stepStatus string) string {
	if output != nil {
		if summary, ok := output["summary"].(string); ok && strings.TrimSpace(summary) != "" {
			return summary
		}
		if count, ok := output["count"]; ok {
			if total, exists := output["total"]; exists {
				return fmt.Sprintf("覆盖 %v / %v 项", count, total)
			}
		}
		if taskID, ok := output["task_id"].(string); ok && taskID != "" {
			return "任务 " + taskID
		}
	}
	switch stepStatus {
	case workflow.NodeSucceeded:
		return "执行成功"
	case workflow.NodeFailed:
		return "执行失败"
	case workflow.NodeSkipped:
		return "未执行"
	}
	return ""
}

func (s *workflowServer) persistJoinDecisions(runID string, def *workflow.Definition) {
	if def == nil {
		return
	}
	g := def.Index()
	steps, err := s.deps.Store.ListWorkflowRunSteps(context.Background(), runID)
	if err != nil {
		return
	}
	byNode := map[string]storage.WorkflowRunStep{}
	for _, step := range steps {
		if step.IterationIndex == nil {
			byNode[step.NodeID] = step
		}
	}
	for _, step := range steps {
		if step.IterationIndex != nil || len(g.In[step.NodeID]) <= 1 {
			continue
		}
		inputs := []map[string]any{}
		active := []string{}
		for _, from := range g.In[step.NodeID] {
			up, ok := byNode[from]
			status := "not_run"
			if ok {
				status = up.Status
				if up.Status == workflow.NodeSucceeded {
					active = append(active, from)
				}
			}
			inputs = append(inputs, map[string]any{"node_id": from, "status": status})
		}
		raw, _ := json.Marshal(map[string]any{
			"kind": "join", "strategy": workflow.JoinStrategy(g.Nodes[step.NodeID]),
			"inputs": inputs, "active_inputs": active,
		})
		step.DecisionJSON = string(raw)
		_ = s.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
			return s.deps.Store.UpsertWorkflowRunStepTx(context.Background(), tx, step)
		})
	}
}

// (join 决策落库在 finishRun 调用的 persistJoinDecisions 中完成。)

func (s *workflowServer) linkRunTask(req workflow.ToolRequest, taskID string) {
	if req.RunID == "" || req.NodeID == "" || taskID == "" {
		return
	}
	iteration := req.IterationIndex
	key := stepInstanceKey(req.NodeID, iteration)
	step, ok := s.stepByKey(req.RunID, key)
	if !ok {
		parent, found := s.stepByKey(req.RunID, stepInstanceKey(req.NodeID, -1))
		if !found {
			return
		}
		value := iteration
		step = storage.NewWorkflowStep(req.RunID, req.NodeID, key,
			fmt.Sprintf("%s · 第 %d 项", parent.Title, iteration+1), parent.Type)
		step.ParentStepID = parent.ID
		step.IterationIndex = &value
		step.Status = workflow.NodeRunning
		_ = s.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
			return s.deps.Store.InsertWorkflowRunStepTx(context.Background(), tx, step)
		})
	}
	_ = s.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.deps.Store.LinkWorkflowStepTaskTx(
			context.Background(), tx, step.ID, taskID, storage.StepTaskExecuted)
	})
}

func (s *workflowServer) finishRunTask(
	req workflow.ToolRequest, taskID string, out workflow.ToolOutcome, runErr error,
) {
	if req.IterationIndex < 0 {
		return
	}
	step, ok := s.stepByKey(req.RunID, stepInstanceKey(req.NodeID, req.IterationIndex))
	if !ok {
		return
	}
	now := time.Now().UTC().Format(time.RFC3339)
	step.Status = workflow.NodeSucceeded
	step.FinishedAt = now
	if out.Status == task.StatusCancelled {
		step.Status = workflow.NodeFailed
		step.Error = "任务被取消"
	} else if out.Status != task.StatusSucceeded || runErr != nil {
		step.Status = workflow.NodeFailed
		step.Error = out.Error
		if runErr != nil {
			step.Error = workflow.AsError(runErr).Message
		}
	}
	step.ResultSummary = out.Summary
	_ = s.deps.Store.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.deps.Store.UpsertWorkflowRunStepTx(context.Background(), tx, step)
	})
}

func decodeRunInputs(rawJSON, target string, ports []int32) (map[string]any, *status.Error) {
	values := map[string]any{}
	if strings.TrimSpace(rawJSON) != "" {
		if err := json.Unmarshal([]byte(rawJSON), &values); err != nil || values == nil {
			return nil, status.InvalidArgument("运行输入不是合法的 JSON 对象")
		}
	}
	if t := strings.TrimSpace(target); t != "" {
		if _, exists := values["target"]; !exists {
			values["target"] = t
		}
	}
	if len(ports) > 0 {
		if _, exists := values["ports"]; !exists {
			list := make([]any, 0, len(ports))
			for _, p := range ports {
				list = append(list, int(p))
			}
			values["ports"] = list
		}
	}
	return values, nil
}

func (s *workflowServer) normalizeRunInputs(
	ctx context.Context, w storage.WorkflowRow, def *workflow.Definition,
	projectID, rawInputJSON, target string, ports []int32,
) (map[string]any, *status.Error) {
	if def.RequiresProject() && strings.TrimSpace(projectID) == "" {
		return nil, status.InvalidArgument("这个流程包含可能创建任务的节点，请选择项目")
	}
	if w.ProjectID != "" && projectID != "" && w.ProjectID != projectID {
		return nil, status.InvalidArgument("这条工作流只允许在其所属项目内运行")
	}
	if strings.TrimSpace(projectID) != "" {
		project, err := s.deps.Store.GetProject(ctx, projectID)
		if err != nil {
			return nil, err
		}
		if project.Status == "archived" {
			return nil, status.ProjectArchived(project.ID, "运行工作流")
		}
	}
	raw, serr := decodeRunInputs(rawInputJSON, target, ports)
	if serr != nil {
		return nil, serr
	}
	normalized, werr := workflow.NormalizeRunInputs(def, raw)
	if werr != nil {
		return nil, status.InvalidArgument("%s", werr.Message)
	}
	return normalized, nil
}

func nodeStatesFromSteps(steps []storage.WorkflowRunStep) []workflow.NodeState {
	var states []workflow.NodeState
	for _, step := range steps {
		if step.IterationIndex != nil || step.ParentStepID != "" {
			continue
		}
		ns := workflow.NodeState{
			NodeID: step.NodeID, Type: step.Type, Title: step.Title, Status: step.Status,
			StartedAt: step.StartedAt, FinishedAt: step.FinishedAt, DurationMS: step.DurationMS,
			ErrorCode: step.ErrorCode, Error: step.Error, Reason: step.Reason,
			ResultOrigin: step.ResultOrigin, OriginRunID: step.OriginRunID,
			OriginStepID: step.OriginStepID, OriginTime: step.OriginTime,
		}
		if step.OutputJSON != "" {
			_ = json.Unmarshal([]byte(step.OutputJSON), &ns.Output)
		}
		states = append(states, ns)
	}
	return states
}

func compatibilityOutputFromSteps(steps []storage.WorkflowRunStep) string {
	states := nodeStatesFromSteps(steps)
	executed, skipped, failed := []string{}, []string{}, []string{}
	outputs := map[string]any{}
	for _, ns := range states {
		switch ns.Status {
		case workflow.NodeSucceeded:
			executed = append(executed, ns.Title)
		case workflow.NodeSkipped:
			skipped = append(skipped, ns.Title)
		case workflow.NodeFailed:
			failed = append(failed, ns.Title)
		}
		if ns.Output != nil {
			outputs[ns.NodeID] = ns.Output
		}
	}
	raw, _ := json.Marshal(map[string]any{
		"executed": executed, "skipped": skipped, "failed": failed, "outputs": outputs,
	})
	return string(raw)
}

func activeTasksForRun(ctx context.Context, store *storage.Store, runID string) (int32, []storage.WorkflowStepTask) {
	links, _ := store.ListWorkflowRunStepTasks(ctx, runID)
	count := int32(0)
	for _, link := range links {
		if link.Relation != storage.StepTaskExecuted {
			continue
		}
		t, err := store.GetTask(ctx, link.TaskID)
		if err == nil && !task.IsTerminal(t.Status) {
			count++
		}
	}
	return count, links
}

func runProgressFromSteps(steps []storage.WorkflowRunStep) (int, int) {
	settled, total := 0, 0
	for _, step := range steps {
		if step.IterationIndex != nil || step.ParentStepID != "" {
			continue
		}
		total++
		if workflow.NodeIsTerminal(step.Status) {
			settled++
		}
	}
	return settled, total
}

func allowedRunActions(run storage.WorkflowRunRow) []string {
	if run.Status == workflow.RunPending || run.Status == workflow.RunRunning {
		return []string{"stop_flow", "stop_cancel", "rerun"}
	}
	if run.Status == workflow.RunCancelling {
		return []string{"stop_flow"}
	}
	if workflow.RunIsTerminal(run.Status) {
		return []string{"rerun"}
	}
	return nil
}

func stepToPB(step storage.WorkflowRunStep, links []storage.WorkflowStepTask) *pb.WorkflowStep {
	iteration := int32(-1)
	if step.IterationIndex != nil {
		iteration = int32(*step.IterationIndex)
	}
	out := &pb.WorkflowStep{
		Id: step.ID, NodeId: step.NodeID, ParentStepId: step.ParentStepID,
		IterationIndex: iteration, Title: step.Title, Type: step.Type, Status: step.Status,
		Reason: step.Reason, ErrorCode: step.ErrorCode, Error: step.Error,
		InputSources: step.InputSources, ResultSummary: step.ResultSummary,
		Output: step.OutputJSON, Decision: step.DecisionJSON, ResultOrigin: step.ResultOrigin,
		OriginRunId: step.OriginRunID, OriginStepId: step.OriginStepID,
		OriginTime: step.OriginTime, StartedAt: step.StartedAt, FinishedAt: step.FinishedAt,
		DurationMs: step.DurationMS,
	}
	for _, link := range links {
		if link.StepID != step.ID {
			continue
		}
		out.Tasks = append(out.Tasks, &pb.WorkflowStepTask{
			TaskId: link.TaskID, Relation: link.Relation,
			CancelRequestedAt: link.CancelRequestedAt, CancelResult: link.CancelResult,
		})
	}
	return out
}

func (s *workflowServer) reconcileCancellingRun(run storage.WorkflowRunRow) (storage.WorkflowRunRow, bool) {
	ctx := context.Background()
	links, _ := s.deps.Store.ListWorkflowRunStepTasks(ctx, run.ID)
	unsupported := false
	active := 0
	for _, link := range links {
		if link.Relation != storage.StepTaskExecuted {
			continue
		}
		t, err := s.deps.Store.GetTask(ctx, link.TaskID)
		if err != nil {
			unsupported = true
			continue
		}
		if task.IsTerminal(t.Status) {
			continue
		}
		active++
		switch link.CancelResult {
		case "accepted", "requesting":
		case "unsupported", "unknown":
			unsupported = true
		default:
			if t.Status == task.StatusPending || t.Status == task.StatusQueued {
				resp, cerr := newTaskLifecycle(s.deps).controlAs(ctx, link.TaskID, task.ActionCancel,
					audit.ActorUser, audit.SourceUI)
				result := "accepted"
				if cerr != nil || resp.GetStatus().GetCode() != "" {
					result = "unsupported"
				}
				_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
					return s.deps.Store.SetWorkflowStepTaskCancelResult(ctx, tx, link.StepID, link.TaskID, result)
				})
				if result != "accepted" {
					unsupported = true
				}
			} else if t.Status == task.StatusRunning {
				if !s.deps.Executor.RequestCancel(link.TaskID) {
					unsupported = true
					_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
						return s.deps.Store.SetWorkflowStepTaskCancelResult(ctx, tx, link.StepID, link.TaskID, "unsupported")
					})
				} else {
					_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
						return s.deps.Store.SetWorkflowStepTaskCancelResult(ctx, tx, link.StepID, link.TaskID, "accepted")
					})
				}
			}
		}
	}
	updated, err := s.deps.Store.GetWorkflowRun(ctx, run.ID)
	if err == nil {
		run = updated
	}
	if run.Status != workflow.RunCancelling {
		return run, true
	}
	if unsupported {
		s.closeOpenSteps(run.ID, "停止并取消时存在无法确认停止的任务，后续步骤未执行")
		_, _ = s.deps.Store.TransitionWorkflowRunStatus(ctx, run.ID,
			workflow.RunCancelling, workflow.RunStopped,
			`{"code":"WORKFLOW_CANCEL_UNCONFIRMED","message":"存在无法取消或无法确认停止的任务"}`)
		updated, _ := s.deps.Store.GetWorkflowRun(ctx, run.ID)
		return updated, true
	}
	if active == 0 {
		s.closeOpenSteps(run.ID, "运行已取消，后续步骤未执行")
		_, _ = s.deps.Store.TransitionWorkflowRunStatus(ctx, run.ID,
			workflow.RunCancelling, workflow.RunCancelled, "")
		updated, _ := s.deps.Store.GetWorkflowRun(ctx, run.ID)
		return updated, true
	}
	return run, false
}

func (s *workflowServer) closeOpenSteps(runID, reason string) {
	ctx := context.Background()
	steps, err := s.deps.Store.ListWorkflowRunSteps(ctx, runID)
	if err != nil {
		return
	}
	now := time.Now().UTC().Format(time.RFC3339)
	_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		for _, step := range steps {
			if step.Status != workflow.NodePending && step.Status != workflow.NodeRunning {
				continue
			}
			step.Status = workflow.NodeSkipped
			step.Reason = reason
			step.FinishedAt = now
			if err := s.deps.Store.UpsertWorkflowRunStepTx(ctx, tx, step); err != nil {
				return err
			}
		}
		return nil
	})
}

func (s *workflowServer) monitorCancellingRun(runID string) {
	go func() {
		ticker := time.NewTicker(500 * time.Millisecond)
		defer ticker.Stop()
		for range ticker.C {
			run, err := s.deps.Store.GetWorkflowRun(context.Background(), runID)
			if err != nil || run.Status != workflow.RunCancelling {
				return
			}
			next, done := s.reconcileCancellingRun(run)
			if done {
				s.publishRunEvent(eventTypeForRunStatus(next.Status), next, "", next.Status, next.Error)
				return
			}
		}
	}()
}

func (s *workflowServer) stopRun(
	ctx context.Context, id string, cancelTasks bool, actor, source string,
) (storage.WorkflowRunRow, *status.Error) {
	run, err := s.deps.Store.GetWorkflowRun(ctx, id)
	if err != nil {
		return run, err
	}
	if workflow.RunIsTerminal(run.Status) {
		return run, status.InvalidArgument("这次运行已经结束，不用再停止")
	}
	if cancelTasks {
		if run.Status != workflow.RunCancelling && !s.runs.has(id) {
			return run, status.InvalidArgument(
				"这次运行的调度不在本进程里，无法确认能取消全部任务；请刷新查看并在任务中心处理")
		}
		if run.Status != workflow.RunCancelling {
			changed, terr := s.deps.Store.TransitionWorkflowRunStatus(
				ctx, id, run.Status, workflow.RunCancelling, "")
			if terr != nil {
				return run, terr
			}
			if !changed {
				run, err = s.deps.Store.GetWorkflowRun(ctx, id)
				if err != nil {
					return run, err
				}
			}
		}
		s.runs.signalStop(id)
		// 停止并取消时也结束节点等待和循环迭代，避免在取消任务期间继续
		// 启动新的循环项；任务本身由任务中心确认真正结束后运行才落终态。
		s.runs.cancelCause(id, workflow.ErrCancelTasks)
		links, _ := s.deps.Store.ListWorkflowRunStepTasks(ctx, id)
		for _, link := range links {
			if link.Relation != storage.StepTaskExecuted {
				continue
			}
			var claimed bool
			_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
				var claimErr error
				claimed, claimErr = s.deps.Store.ClaimWorkflowStepTaskCancel(ctx, tx, link.StepID, link.TaskID)
				return claimErr
			})
			if !claimed {
				continue
			}
			t, gerr := s.deps.Store.GetTask(ctx, link.TaskID)
			result := "accepted"
			if gerr != nil {
				result = "unknown"
			} else if task.IsTerminal(t.Status) {
				result = "terminal"
			} else if t.Status == task.StatusPending || t.Status == task.StatusQueued {
				resp, cerr := newTaskLifecycle(s.deps).controlAs(
					ctx, link.TaskID, task.ActionCancel, actor, source,
				)
				if cerr != nil || resp.GetStatus().GetCode() != "" {
					result = "unsupported"
				}
			} else if t.Status == task.StatusRunning {
				if !s.deps.Executor.RequestCancel(link.TaskID) {
					result = "unsupported"
				}
			} else {
				result = "unsupported"
			}
			_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
				return s.deps.Store.SetWorkflowStepTaskCancelResult(ctx, tx, link.StepID, link.TaskID, result)
			})
		}
		next, done := s.reconcileCancellingRun(run)
		if !done {
			s.monitorCancellingRun(id)
			next, _ = s.deps.Store.GetWorkflowRun(ctx, id)
		}
		s.publishRunEvent(eventTypeForRunStatus(next.Status), next, "", next.Status, next.Error)
		return next, nil
	}

	changed, terr := s.deps.Store.TransitionWorkflowRunStatus(
		ctx, id, run.Status, workflow.RunStopped, "")
	if terr != nil {
		return run, terr
	}
	if !changed {
		return s.deps.Store.GetWorkflowRun(ctx, id)
	}
	_ = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		steps, _ := s.deps.Store.ListWorkflowRunSteps(context.Background(), id)
		for _, step := range steps {
			if step.Status != workflow.NodePending && step.Status != workflow.NodeRunning {
				continue
			}
			oldStatus := step.Status
			step.Status = workflow.NodeSkipped
			step.Reason = "流程已停止，不再执行后续步骤"
			if oldStatus == workflow.NodeRunning {
				step.Reason = "流程已停止；已启动的任务仍在任务中心运行"
			}
			step.FinishedAt = time.Now().UTC().Format(time.RFC3339)
			if err := s.deps.Store.UpsertWorkflowRunStepTx(ctx, tx, step); err != nil {
				return err
			}
		}
		return nil
	})
	s.runs.signalStop(id)
	s.runs.cancelCause(id, workflow.ErrStopFlow)
	next, _ := s.deps.Store.GetWorkflowRun(ctx, id)
	s.publishRunEvent(event.WorkflowFinished, next, "", next.Status, next.Error)
	return next, nil
}

// --- 续跑 -----------------------------------------------------------------

type resumePlan struct {
	source   storage.WorkflowRunRow
	def      *workflow.Definition
	workflow storage.WorkflowRow
	target   storage.WorkflowRunStep
	execute  map[string]bool
	warnings []string
	safe     bool
}

func (s *workflowServer) buildResumePlan(
	ctx context.Context, runID, stepID string,
) (*resumePlan, *status.Error) {
	source, err := s.deps.Store.GetWorkflowRun(ctx, runID)
	if err != nil {
		return nil, err
	}
	if source.Status != workflow.RunFailed {
		return nil, status.InvalidArgument("只有失败的运行可以从步骤继续")
	}
	steps, lerr := s.deps.Store.ListWorkflowRunSteps(ctx, runID)
	if lerr != nil {
		return nil, lerr
	}
	var target *storage.WorkflowRunStep
	for i := range steps {
		if steps[i].ID == stepID {
			target = &steps[i]
			break
		}
	}
	if target == nil {
		return nil, status.NotFound("这次运行里没有该步骤")
	}
	if target.Status != workflow.NodeFailed {
		return nil, status.InvalidArgument("只能从失败的步骤继续")
	}
	if target.ParentStepID != "" || target.IterationIndex != nil {
		return nil, status.InvalidArgument("循环子步骤暂不支持直接续跑")
	}
	def, perr := parseDefinition(source.WorkflowDef)
	if perr != nil {
		return nil, perr
	}
	if _, ok := def.Index().Nodes[target.NodeID]; !ok {
		return nil, status.InvalidArgument("该步骤已不在原定义快照中")
	}
	w, werr := s.deps.Store.GetWorkflow(ctx, source.WorkflowID)
	if werr != nil {
		return nil, werr
	}
	if w.Status != storage.WorkflowStatusEnabled {
		return nil, status.InvalidArgument("工作流当前未启用，不能从历史步骤继续")
	}
	if def.RequiresProject() && strings.TrimSpace(source.ProjectID) == "" {
		return nil, status.InvalidArgument("原运行没有项目，但该流程包含会创建任务的节点")
	}
	if strings.TrimSpace(source.ProjectID) != "" {
		project, perr := s.deps.Store.GetProject(ctx, source.ProjectID)
		if perr != nil {
			return nil, perr
		}
		if project.Status == "archived" {
			return nil, status.ProjectArchived(project.ID, "继续运行工作流")
		}
	}
	links, _ := s.deps.Store.ListWorkflowRunStepTasks(ctx, runID)
	for _, link := range links {
		if link.StepID != stepID {
			continue
		}
		t, gerr := s.deps.Store.GetTask(ctx, link.TaskID)
		if gerr != nil || !task.IsTerminal(t.Status) {
			return nil, status.InvalidArgument("原任务仍在运行或无法确认已结束，不能重复发起")
		}
	}
	node := def.Index().Nodes[target.NodeID]
	if node.Type == workflow.NodeLoop {
		return nil, status.InvalidArgument(
			"循环节点暂不支持直接续跑；请查看子步骤和任务后重新运行流程")
	}
	safe, warning := s.retrySafety(ctx, node)
	execute := map[string]bool{target.NodeID: true}
	for _, id := range def.Index().Downstream(target.NodeID) {
		execute[id] = true
	}
	var warnings []string
	if !safe {
		if warning == "" {
			warning = "这个能力没有明确标记为可安全重试，继续可能重复产生副作用"
		}
		warnings = append(warnings, warning)
	}
	return &resumePlan{
		source: source, def: def, workflow: w, target: *target,
		execute: execute, warnings: warnings, safe: safe,
	}, nil
}

func (s *workflowServer) retrySafety(ctx context.Context, node workflow.Node) (bool, string) {
	switch node.Type {
	case workflow.NodeStart, workflow.NodeEnd, workflow.NodeCondition, workflow.NodeTransform:
		return true, ""
	case workflow.NodeLoop:
		return false, "循环节点暂不支持直接续跑；请重新运行整个流程"
	case workflow.NodeHTTP:
		return false, "HTTP 请求可能重复产生副作用，请确认后再继续"
	case workflow.NodeTool:
		return s.toolRetrySafety(ctx, node.ConfigString("tool"))
	case workflow.NodeSkill:
		sk, err := s.deps.Store.GetSkill(ctx, node.ConfigString("skill"))
		if err != nil {
			return false, "绑定技能已不存在，继续前需确认"
		}
		return s.toolRetrySafety(ctx, sk.Tool)
	}
	return false, ""
}

func (s *workflowServer) toolRetrySafety(ctx context.Context, ident string) (bool, string) {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	spec, _, verdict := tools.Resolve(raw, ident)
	if verdict != tools.VerdictOK {
		return false, "工具当前不可用或未登记，继续前需确认"
	}
	if spec.RetrySafe {
		return true, ""
	}
	return false, fmt.Sprintf("工具「%s」没有标记为可安全重试，继续可能重复执行", ident)
}

func (s *workflowServer) PreviewWorkflowResume(
	ctx context.Context, req *pb.PreviewWorkflowResumeRequest,
) (*pb.PreviewWorkflowResumeResponse, error) {
	plan, err := s.buildResumePlan(ctx, strings.TrimSpace(req.GetRunId()), strings.TrimSpace(req.GetStepId()))
	if err != nil {
		return &pb.PreviewWorkflowResumeResponse{Allowed: false, Reason: err.Message, Status: ToPB(err)}, nil
	}
	return &pb.PreviewWorkflowResumeResponse{
		Allowed: true, Warnings: plan.warnings, Status: OK(),
	}, nil
}

func cloneRunStepForResume(step storage.WorkflowRunStep, newRunID string, idMap map[string]string) storage.WorkflowRunStep {
	copy := storage.NewWorkflowStep(newRunID, step.NodeID, step.InstanceKey, step.Title, step.Type)
	copy.ParentStepID = idMap[step.ParentStepID]
	copy.IterationIndex = step.IterationIndex
	copy.Status, copy.Reason = step.Status, step.Reason
	copy.ErrorCode, copy.Error = step.ErrorCode, step.Error
	copy.InputSources, copy.ResultSummary = step.InputSources, step.ResultSummary
	copy.OutputJSON, copy.DecisionJSON = step.OutputJSON, step.DecisionJSON
	copy.PreviousNodeID = step.PreviousNodeID
	copy.ResultOrigin = storage.StepResultReused
	copy.OriginRunID = step.OriginRunID
	if copy.OriginRunID == "" {
		copy.OriginRunID = step.RunID
	}
	copy.OriginStepID = step.OriginStepID
	if copy.OriginStepID == "" {
		copy.OriginStepID = step.ID
	}
	copy.OriginTime = step.OriginTime
	if copy.OriginTime == "" {
		copy.OriginTime = step.FinishedAt
	}
	copy.StartedAt, copy.FinishedAt, copy.DurationMS = step.StartedAt, step.FinishedAt, step.DurationMS
	return copy
}

func (s *workflowServer) ResumeWorkflowRun(
	ctx context.Context, req *pb.ResumeWorkflowRunRequest,
) (*pb.ResumeWorkflowRunResponse, error) {
	plan, err := s.buildResumePlan(ctx, strings.TrimSpace(req.GetRunId()), strings.TrimSpace(req.GetStepId()))
	if err != nil {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(err)}, nil
	}
	if len(plan.warnings) > 0 && !req.GetConfirm() {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(status.InvalidArgument(
			"%s；请确认后再继续", strings.Join(plan.warnings, "；")))}, nil
	}
	oldSteps, serr := s.deps.Store.ListWorkflowRunSteps(ctx, plan.source.ID)
	if serr != nil {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(serr)}, nil
	}
	oldLinks, ler := s.deps.Store.ListWorkflowRunStepTasks(ctx, plan.source.ID)
	if ler != nil {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(ler)}, nil
	}
	trigger := s.runTrigger
	if trigger == "" {
		trigger = storage.WorkflowTriggerManual
	}
	newRun, nerr := storage.NewWorkflowRun(plan.source.WorkflowID, plan.source.WorkflowDef,
		plan.source.ProjectID, trigger, plan.source.Input)
	if nerr != nil {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(nerr)}, nil
	}
	newRun.ResumedFromRunID = plan.source.ID
	newRun.ResumedFromStepID = plan.target.ID
	newRun.ResumeTargetNodeID = plan.target.NodeID

	idMap := map[string]string{}
	var newSteps []storage.WorkflowRunStep
	for _, step := range oldSteps {
		if plan.execute[step.NodeID] {
			continue
		}
		if step.ParentStepID != "" {
			if _, copiedParent := idMap[step.ParentStepID]; !copiedParent {
				continue
			}
		}
		copy := cloneRunStepForResume(step, newRun.ID, idMap)
		idMap[step.ID] = copy.ID
		newSteps = append(newSteps, copy)
	}
	g := plan.def.Index()
	for _, id := range g.Order {
		if !plan.execute[id] {
			continue
		}
		node := g.Nodes[id]
		step := storage.NewWorkflowStep(newRun.ID, id, stepInstanceKey(id, -1),
			workflowNodeTitle(node), node.Type)
		step.InputSources = encodeInputSources(node)
		newSteps = append(newSteps, step)
	}
	var reusedStates []workflow.NodeState
	allReusedStates := nodeStatesFromSteps(newSteps)
	for _, ns := range allReusedStates {
		if ns.ResultOrigin == storage.StepResultReused {
			reusedStates = append(reusedStates, ns)
		}
	}
	previousByNode := map[string]string{}
	for _, step := range oldSteps {
		if step.NodeID != plan.target.NodeID || step.IterationIndex != nil || step.Status != workflow.NodeFailed {
			continue
		}
		for _, pred := range g.In[step.NodeID] {
			for _, old := range oldSteps {
				if old.NodeID == pred && old.IterationIndex == nil && old.Status == workflow.NodeSucceeded {
					previousByNode[step.NodeID] = pred
				}
			}
		}
	}
	resume := &workflow.ResumePlan{
		Execute: plan.execute, Reused: reusedStates, PreviousByNode: previousByNode,
	}
	auth, authErr := issueExecutionAuthorization(ctx, s.deps, executionauth.IssueRequest{
		Kind: executionauth.KindWorkflowRun, ProjectID: newRun.ProjectID,
		RunID: newRun.ID, Caller: "workflow_resume",
		Tools: workflowRunAllowedTools(ctx, s.deps, plan.def),
	})
	if authErr != nil {
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(authErr)}, nil
	}

	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_resume_intent", Actor: audit.ActorUser, Source: "workflow",
		ProjectID: plan.source.ProjectID, Target: plan.workflow.Name,
		Detail: fmt.Sprintf(`{"source_run_id":%q,"source_step_id":%q,"run_id":%q}`,
			plan.source.ID, plan.target.ID, newRun.ID),
	})
	if aerr != nil {
		s.deps.ExecAuth.Revoke(auth.Token)
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(aerr)}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.deps.Store.CreateWorkflowRunTx(ctx, tx, newRun); err != nil {
			return err
		}
		for _, step := range newSteps {
			if err := s.deps.Store.InsertWorkflowRunStepTx(ctx, tx, step); err != nil {
				return err
			}
		}
		for _, link := range oldLinks {
			newStepID := idMap[link.StepID]
			if newStepID == "" {
				continue
			}
			if err := s.deps.Store.LinkWorkflowStepTaskTx(
				ctx, tx, newStepID, link.TaskID, storage.StepTaskReused); err != nil {
				return err
			}
		}
		return nil
	})
	if werr != nil {
		s.deps.ExecAuth.Revoke(auth.Token)
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.ResumeWorkflowRunResponse{Status: ToPB(status.As(werr))}, nil
	}
	_ = s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, newRun.ID)

	inputs := map[string]any{}
	if plan.source.Input != "" {
		_ = json.Unmarshal([]byte(plan.source.Input), &inputs)
	}
	s.startWorkflowRun(plan.workflow, newRun, inputs, nil, resume, auth.Token)
	return &pb.ResumeWorkflowRunResponse{Run: toPBWorkflowRun(newRun, 0, 0), Status: OK()}, nil
}

func (s *workflowServer) StopWorkflowRun(
	ctx context.Context, req *pb.StopWorkflowRunRequest,
) (*pb.StopWorkflowRunResponse, error) {
	run, err := s.stopRun(ctx, strings.TrimSpace(req.GetId()), req.GetCancelTasks(),
		audit.ActorUser, audit.SourceUI)
	if err != nil {
		return &pb.StopWorkflowRunResponse{Status: ToPB(err)}, nil
	}
	active, _ := activeTasksForRun(ctx, s.deps.Store, run.ID)
	pbRun := toPBWorkflowRun(run, 0, 0)
	pbRun.ActiveTaskCount = active
	return &pb.StopWorkflowRunResponse{
		Run: pbRun, Status: OK(),
	}, nil
}
