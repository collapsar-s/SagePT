package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

func portsEqual(a, b []int) bool {
	left := append([]int(nil), a...)
	right := append([]int(nil), b...)
	sort.Ints(left)
	sort.Ints(right)
	if len(left) != len(right) {
		return false
	}
	for i := range left {
		if left[i] != right[i] {
			return false
		}
	}
	return true
}

func planInvalidReason(plan storage.ExecutionPlanRow, now time.Time) string {
	effective := storage.EffectiveExecutionPlanStatus(plan, now)
	switch effective {
	case storage.PlanStatusApproved:
		return ""
	case storage.PlanStatusDraft:
		return "执行计划仍为草稿，尚未提交审批"
	case storage.PlanStatusPendingApproval:
		return "执行计划仍在等待版本审批"
	case storage.PlanStatusRejected:
		return "执行计划版本审批已被拒绝"
	case storage.PlanStatusSuperseded:
		return "执行计划版本已被新版本替代"
	case storage.PlanStatusRevoked:
		return "执行计划版本已被撤销"
	case storage.PlanStatusExpired:
		return "执行计划版本已过期"
	default:
		return "执行计划版本状态不可用：" + effective
	}
}

// checkPlanFacts 是所有授权裁决共用的计划—步骤一致性检查。
// 返回空 code 表示通过；任何读到的计划事实不一致都 fail-closed。
func checkPlanFacts(
	plan storage.ExecutionPlanRow,
	steps []storage.ExecutionPlanStepRow,
	stepID, projectID, tool, target string, candidatePorts []int,
	actionType, specHash string,
	activeBaseline storage.AuthorizationBaselineRow,
	now time.Time,
) (storage.ExecutionPlanStepRow, string, string) {
	effective := storage.EffectiveExecutionPlanStatus(plan, now)
	if effective != storage.PlanStatusApproved {
		return storage.ExecutionPlanStepRow{}, "plan_" + effective,
			fmt.Sprintf("执行计划「%s」v%d %s，不能授权执行",
				plan.Title, plan.Version, planInvalidReason(plan, now))
	}
	if plan.ProjectID != projectID {
		return storage.ExecutionPlanStepRow{}, "plan_project_mismatch",
			"执行计划版本不属于当前项目"
	}
	if plan.BaselineID == "" ||
		plan.BaselineID != activeBaseline.ID ||
		plan.BaselineVersion != activeBaseline.Version {
		return storage.ExecutionPlanStepRow{}, "plan_baseline_mismatch",
			fmt.Sprintf("执行计划 v%d 绑定的授权基线 v%d 已不是当前有效基线 v%d，需要新建计划版本或重新批准",
				plan.Version, plan.BaselineVersion, activeBaseline.Version)
	}
	if err := storage.VerifyExecutionPlanIntegrity(plan, steps); err != nil {
		return storage.ExecutionPlanStepRow{}, "plan_content_tampered",
			"执行计划内容与摘要不一致，拒绝执行：" + err.Error()
	}
	var step storage.ExecutionPlanStepRow
	found := false
	for _, candidate := range steps {
		if candidate.ID == stepID {
			step = candidate
			found = true
			break
		}
	}
	if !found {
		return storage.ExecutionPlanStepRow{}, "plan_step_missing",
			"执行计划步骤不存在或不属于该计划版本"
	}
	if step.ToolID != tool {
		return step, "plan_step_tool_mismatch",
			fmt.Sprintf("任务工具「%s」与计划步骤声明「%s」不一致", tool, step.ToolID)
	}
	if strings.TrimSpace(step.Target) != strings.TrimSpace(target) {
		return step, "plan_step_target_mismatch",
			"任务目标与计划步骤声明不一致"
	}
	if !portsEqual(candidatePorts, step.Ports) {
		return step, "plan_step_ports_mismatch",
			"任务端口与计划步骤声明不一致"
	}
	if strings.TrimSpace(actionType) != "" && actionType != step.Action {
		return step, "plan_step_action_mismatch",
			fmt.Sprintf("任务动作「%s」与计划步骤声明「%s」不一致", actionType, step.Action)
	}
	if specHash == "" || specHash != step.SpecHash {
		return step, "plan_step_spec_mismatch",
			"任务参数摘要与计划步骤声明不一致，请按步骤声明重新创建任务"
	}
	return step, "", ""
}

func planIsCurrentApprovedTx(
	ctx context.Context, tx *sql.Tx, plan storage.ExecutionPlanRow, now time.Time,
) (bool, error) {
	if storage.EffectiveExecutionPlanStatus(plan, now) != storage.PlanStatusApproved {
		return false, nil
	}
	var others int
	if err := tx.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM execution_plans
		 WHERE plan_key = ? AND status = 'approved' AND id <> ?`,
		plan.PlanKey, plan.ID).Scan(&others); err != nil {
		return false, err
	}
	return others == 0, nil
}

func (g *authorizationGuard) validatePlanBindingTx(
	ctx context.Context, tx *sql.Tx,
	projectID, planID, stepID, tool, target string, candidatePorts []int,
	actionType, specHash string,
	activeBaseline storage.AuthorizationBaselineRow, now time.Time,
) (*storage.ExecutionPlanRow, *storage.ExecutionPlanStepRow, string, string) {
	if planID == "" && stepID == "" {
		return nil, nil, "", ""
	}
	if planID == "" || stepID == "" {
		return nil, nil, "plan_binding_incomplete",
			"绑定执行计划时 plan_version_id 与 plan_step_id 必须同时提供"
	}
	plan, serr := g.store.GetExecutionPlanTx(ctx, tx, planID)
	if serr != nil {
		return nil, nil, "plan_missing", "绑定的执行计划版本不存在"
	}
	steps, serr := g.store.ListExecutionPlanStepsTx(ctx, tx, plan.ID)
	if serr != nil {
		return nil, nil, "plan_query_failed", "读取执行计划步骤失败"
	}
	step, code, message := checkPlanFacts(
		plan, steps, stepID, projectID, tool, target, candidatePorts,
		actionType, specHash,
		activeBaseline, now,
	)
	if code != "" {
		return nil, nil, code, message
	}
	current, cerr := planIsCurrentApprovedTx(ctx, tx, plan, now)
	if cerr != nil {
		return nil, nil, "plan_query_failed", "校验执行计划当前有效版本失败"
	}
	if !current {
		return nil, nil, "plan_not_current",
			"执行计划版本不是该计划当前唯一有效的已批准版本"
	}
	return &plan, &step, "", ""
}

func (g *authorizationGuard) validatePlanBindingRead(
	ctx context.Context,
	projectID, planID, stepID, tool, target string, candidatePorts []int,
	actionType, specHash string,
	activeBaseline storage.AuthorizationBaselineRow, now time.Time,
) (*storage.ExecutionPlanRow, *storage.ExecutionPlanStepRow, string, string) {
	if planID == "" && stepID == "" {
		return nil, nil, "", ""
	}
	if planID == "" || stepID == "" {
		return nil, nil, "plan_binding_incomplete",
			"绑定执行计划时 plan_version_id 与 plan_step_id 必须同时提供"
	}
	plan, serr := g.store.GetExecutionPlan(ctx, planID)
	if serr != nil {
		return nil, nil, "plan_missing", "绑定的执行计划版本不存在"
	}
	steps, serr := g.store.ListExecutionPlanSteps(ctx, plan.ID)
	if serr != nil {
		return nil, nil, "plan_query_failed", "读取执行计划步骤失败"
	}
	step, code, message := checkPlanFacts(
		plan, steps, stepID, projectID, tool, target, candidatePorts,
		actionType, specHash,
		activeBaseline, now,
	)
	if code != "" {
		return nil, nil, code, message
	}
	plans, lerr := g.store.ListExecutionPlans(ctx, storage.ExecutionPlanFilter{
		PlanKey: plan.PlanKey, Status: storage.PlanStatusApproved, Limit: 200,
	})
	if lerr != nil {
		return nil, nil, "plan_query_failed", "校验执行计划当前有效版本失败"
	}
	for _, other := range plans {
		if other.ID != plan.ID {
			return nil, nil, "plan_not_current",
				"执行计划版本不是该计划当前唯一有效的已批准版本"
		}
	}
	return &plan, &step, "", ""
}

func approvalScopeMatchesPlan(
	scopeSnapshot string, plan storage.ExecutionPlanRow,
	step storage.ExecutionPlanStepRow, baselineVersion int,
) bool {
	if strings.TrimSpace(scopeSnapshot) == "" {
		return false
	}
	var scope map[string]any
	if err := json.Unmarshal([]byte(scopeSnapshot), &scope); err != nil {
		return false
	}
	get := func(key string) string {
		value, ok := scope[key]
		if !ok || value == nil {
			return ""
		}
		if text, ok := value.(string); ok {
			return text
		}
		return fmt.Sprint(value)
	}
	return get("plan_version_id") == plan.ID &&
		get("plan_content_hash") == plan.ContentHash &&
		get("plan_step_id") == step.ID &&
		get("plan_step_spec_hash") == step.SpecHash &&
		get("plan_version") == fmt.Sprint(plan.Version) &&
		get("step_key") == step.StepKey &&
		get("step_no") == fmt.Sprint(step.StepNo) &&
		get("baseline_version") == fmt.Sprint(baselineVersion)
}

func (g *authorizationGuard) validateRuntimePlan(
	ctx context.Context, t storage.TaskRow, decision storage.AuthorizationDecisionRow,
	activeBaseline storage.AuthorizationBaselineRow, now time.Time,
) *status.Error {
	if decision.PlanRef != t.PlanVersionID || decision.StepRef != t.PlanStepID {
		return authorizationStaleError(
			"plan_binding_mismatch", "任务计划绑定与授权决定不一致，停止后续派发")
	}
	_, _, code, message := g.validatePlanBindingRead(
		ctx, t.ProjectID, t.PlanVersionID, t.PlanStepID, t.Tool, t.Target, t.Ports,
		t.Type, g.effectiveSpecHash(t), activeBaseline, now,
	)
	if code != "" {
		return authorizationStaleError(code, message)
	}
	return nil
}
