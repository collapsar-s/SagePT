package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

type executionPlanServer struct {
	pb.UnimplementedExecutionPlanServiceServer
	deps Deps
}

func toPBExecutionPlan(
	plan storage.ExecutionPlanRow,
	activeBaseline *storage.AuthorizationBaselineRow,
	steps []storage.ExecutionPlanStepRow,
	now time.Time,
) *pb.ExecutionPlan {
	effective := storage.EffectiveExecutionPlanStatus(plan, now)
	baselineCurrent := activeBaseline != nil &&
		plan.BaselineID != "" &&
		plan.BaselineID == activeBaseline.ID &&
		plan.BaselineVersion == activeBaseline.Version
	effectiveValid := effective == storage.PlanStatusApproved && baselineCurrent
	invalidReason := ""
	if !effectiveValid {
		if effective != storage.PlanStatusApproved {
			invalidReason = planInvalidReason(plan, now)
		} else if !baselineCurrent {
			invalidReason = "执行计划绑定的授权基线已变化，需要新建计划版本并重新批准"
		}
	}
	if len(steps) > 0 {
		if err := storage.VerifyExecutionPlanIntegrity(plan, steps); err != nil {
			effectiveValid = false
			invalidReason = "执行计划内容摘要校验失败：" + err.Error()
		}
	}
	return &pb.ExecutionPlan{
		Id:              plan.ID,
		PlanKey:         plan.PlanKey,
		ProjectId:       plan.ProjectID,
		Version:         int32(plan.Version),
		Status:          effective,
		Title:           plan.Title,
		Goal:            plan.Goal,
		Description:     plan.Description,
		BaselineId:      plan.BaselineID,
		BaselineVersion: int32(plan.BaselineVersion),
		ContentHash:     plan.ContentHash,
		BudgetJson:      plan.BudgetJSON,
		CreatedBy:       plan.CreatedBy,
		CreatedAt:       plan.CreatedAt,
		SubmittedBy:     plan.SubmittedBy,
		SubmittedAt:     plan.SubmittedAt,
		DecidedBy:       plan.DecidedBy,
		DecidedAt:       plan.DecidedAt,
		DecisionReason:  plan.DecisionReason,
		ExpiresAt:       plan.ExpiresAt,
		SupersededBy:    plan.SupersededBy,
		RevokedBy:       plan.RevokedBy,
		RevokedAt:       plan.RevokedAt,
		RevokeReason:    plan.RevokeReason,
		StepCount:       int32(plan.StepCount),
		BaselineCurrent: baselineCurrent,
		EffectiveValid:  effectiveValid,
		InvalidReason:   invalidReason,
	}
}

func toPBExecutionPlanStep(step storage.ExecutionPlanStepRow) *pb.ExecutionPlanStep {
	ports := make([]int32, 0, len(step.Ports))
	for _, p := range step.Ports {
		ports = append(ports, int32(p))
	}
	return &pb.ExecutionPlanStep{
		Id:              step.ID,
		PlanId:          step.PlanID,
		StepKey:         step.StepKey,
		StepNo:          int32(step.StepNo),
		Title:           step.Title,
		Action:          step.Action,
		ToolId:          step.ToolID,
		Target:          step.Target,
		Ports:           ports,
		ParamsJson:      step.ParamsJSON,
		SpecHash:        step.SpecHash,
		RiskLevel:       step.RiskLevel,
		ExpectedOutputs: step.ExpectedOutputs,
		DependsOn:       step.DependsOn,
		StopCondition:   step.StopCondition,
		ContentHash:     step.ContentHash,
		CreatedAt:       step.CreatedAt,
	}
}

func toPBExecutionPlanReview(row storage.ExecutionPlanReviewRow) *pb.ExecutionPlanReview {
	return &pb.ExecutionPlanReview{
		Id:        row.ID,
		PlanId:    row.PlanID,
		Action:    row.Action,
		Actor:     row.Actor,
		Reason:    row.Reason,
		CreatedAt: row.CreatedAt,
	}
}

func activeBaselinePtr(
	ctx context.Context, deps Deps, projectID string,
) *storage.AuthorizationBaselineRow {
	row, err := deps.Store.GetActiveAuthorizationBaseline(ctx, projectID)
	if err != nil {
		return nil
	}
	return &row
}

func validatePlanJSON(raw string, wantObject bool, label string) (string, *status.Error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		if wantObject {
			return "{}", nil
		}
		return "[]", nil
	}
	if len(trimmed) > 16*1024 {
		return "", status.InvalidArgument("%s 超过 16KB 上限", label)
	}
	var value any
	decoder := json.NewDecoder(strings.NewReader(trimmed))
	decoder.UseNumber()
	if err := decoder.Decode(&value); err != nil {
		return "", status.InvalidArgument("%s 不是合法 JSON：%v", label, err)
	}
	switch wantObject {
	case true:
		obj, ok := value.(map[string]any)
		if !ok {
			return "", status.InvalidArgument("%s 必须是 JSON 对象", label)
		}
		if key := firstSensitiveJSONKey(obj); key != "" {
			return "", status.InvalidArgument(
				"%s 不得包含密钥/凭据字段「%s」", label, key)
		}
	default:
		if _, ok := value.([]any); !ok {
			return "", status.InvalidArgument("%s 必须是 JSON 数组", label)
		}
	}
	canonical, err := task.CanonicalJSON(trimmed, nil)
	if err != nil {
		return "", status.InvalidArgument("%s 无法规范化：%v", label, err)
	}
	return canonical, nil
}

func firstSensitiveJSONKey(value any) string {
	switch typed := value.(type) {
	case map[string]any:
		for key, item := range typed {
			if sensitiveAuditKey(key) {
				return key
			}
			if nested := firstSensitiveJSONKey(item); nested != "" {
				return nested
			}
		}
	case []any:
		for _, item := range typed {
			if nested := firstSensitiveJSONKey(item); nested != "" {
				return nested
			}
		}
	}
	return ""
}

func normalizedPlanExpiry(raw string) (string, *status.Error) {
	text := strings.TrimSpace(raw)
	if text == "" {
		return "", nil
	}
	parsed, ok := nonEmptyTime(text)
	if !ok {
		return "", status.InvalidArgument("计划到期时间必须是 RFC 3339 格式（含时区）")
	}
	if !parsed.After(time.Now().UTC()) {
		return "", status.InvalidArgument("计划到期时间必须晚于当前时间")
	}
	return parsed.UTC().Format(time.RFC3339), nil
}

func (s *executionPlanServer) CreateExecutionPlan(
	ctx context.Context, req *pb.CreateExecutionPlanRequest,
) (*pb.CreateExecutionPlanResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateExecutionPlanResponse{Status: ToPB(pserr)}, nil
	}
	title := trimEmpty(req.GetTitle())
	if title == "" {
		return &pb.CreateExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划标题不能为空")),
		}, nil
	}
	if len(req.GetSteps()) == 0 {
		return &pb.CreateExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划至少需要一个步骤")),
		}, nil
	}
	if len(req.GetSteps()) > 100 {
		return &pb.CreateExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划步骤不能超过 100 个")),
		}, nil
	}
	budgetJSON, bserr := validatePlanJSON(req.GetBudgetJson(), true, "计划预算")
	if bserr != nil {
		return &pb.CreateExecutionPlanResponse{Status: ToPB(bserr)}, nil
	}
	expiresAt, eerr := normalizedPlanExpiry(req.GetExpiresAt())
	if eerr != nil {
		return &pb.CreateExecutionPlanResponse{Status: ToPB(eerr)}, nil
	}
	planKey := trimEmpty(req.GetPlanKey())
	now := time.Now().UTC()
	detail, _ := json.Marshal(map[string]any{
		"project_id": projectID, "plan_key": planKey, "title": clipText(title, 120),
		"step_count": len(req.GetSteps()),
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "execution_plan_created_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: projectID,
		Target:    clipText(title, 120),
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.CreateExecutionPlanResponse{Status: ToPB(aerr)}, nil
	}

	var (
		created        storage.ExecutionPlanRow
		steps          []storage.ExecutionPlanStepRow
		activeBaseline storage.AuthorizationBaselineRow
		blocked        *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		projectStatus, perr := s.deps.Store.ProjectStatusTx(ctx, tx, projectID)
		if perr != nil {
			blocked = status.Internal("读取项目状态失败: %v", perr)
			return nil
		}
		if projectStatus == "archived" {
			blocked = status.ProjectArchived(projectID, "创建执行计划")
			return nil
		}
		baseline, berr := s.deps.Store.GetActiveAuthorizationBaselineTx(ctx, tx, projectID)
		if berr != nil {
			blocked = status.AuthorizationDenied(
				"missing_baseline", "项目没有有效授权基线，不能创建执行计划")
			return nil
		}
		if storage.EffectiveBaselineStatus(baseline, now) != storage.BaselineStatusActive {
			blocked = status.AuthorizationStale(
				"baseline_inactive", "项目授权基线当前不可用，不能创建执行计划")
			return nil
		}
		if code, message := checkBaselineWindow(baseline, now); code != "" {
			blocked = status.AuthorizationStale(code, "%s", message)
			return nil
		}
		if wanted := trimEmpty(req.GetBaselineId()); wanted != "" && wanted != baseline.ID {
			blocked = status.AuthorizationStale(
				"plan_baseline_mismatch",
				"指定的授权基线不是项目当前有效基线，请刷新后重试")
			return nil
		}
		activeBaseline = baseline

		seenKeys := map[string]bool{}
		seenNos := map[int]bool{}
		dependsByKey := map[string][]string{}
		inputSteps := make([]storage.ExecutionPlanStepRow, 0, len(req.GetSteps()))
		for i, item := range req.GetSteps() {
			stepKey := trimEmpty(item.GetStepKey())
			if stepKey == "" {
				blocked = status.InvalidArgument("第 %d 个步骤缺少 step_key", i+1)
				return nil
			}
			if seenKeys[stepKey] {
				blocked = status.InvalidArgument("步骤标识重复：%s", stepKey)
				return nil
			}
			seenKeys[stepKey] = true
			toolID := trimEmpty(item.GetToolId())
			if toolID == "" {
				blocked = status.InvalidArgument("步骤 %s 缺少 tool_id", stepKey)
				return nil
			}
			spec, entry, terr := resolveToolSpecTx(
				ctx, s.deps.Store, tx, toolID, "声明执行计划步骤")
			if terr != nil {
				blocked = terr
				return nil
			}
			action := strings.ToLower(trimEmpty(item.GetAction()))
			expectedAction := taskTypeForTool(spec.Name)
			if action == "" {
				action = expectedAction
			}
			if action != expectedAction {
				blocked = status.InvalidArgument(
					"步骤 %s 的 action「%s」与工具能力「%s」不一致",
					stepKey, action, expectedAction)
				return nil
			}
			target := trimEmpty(item.GetTarget())
			if target == "" || strings.ContainsAny(target, " \t\r\n") {
				blocked = status.InvalidArgument("步骤 %s 的目标不能为空且不能含空白", stepKey)
				return nil
			}
			ports := make([]int, 0, len(item.GetPorts()))
			for _, p := range item.GetPorts() {
				if p <= 0 || p > 65535 {
					blocked = status.InvalidArgument("步骤 %s 的端口 %d 不合法", stepKey, p)
					return nil
				}
				ports = append(ports, int(p))
			}
			if spec.Kind == tools.KindExternal && entry.Kind == "nmap" && len(ports) == 0 {
				blocked = status.InvalidArgument("步骤 %s 的外部 nmap 必须显式指定端口集", stepKey)
				return nil
			}
			paramsJSON, perr := validatePlanJSON(
				item.GetParamsJson(), true, fmt.Sprintf("步骤 %s 参数", stepKey))
			if perr != nil {
				blocked = perr
				return nil
			}
			expected, eerr := validatePlanJSON(
				item.GetExpectedOutputs(), false, fmt.Sprintf("步骤 %s 预期产出", stepKey))
			if eerr != nil {
				blocked = eerr
				return nil
			}
			depends, derr := validatePlanJSON(
				item.GetDependsOn(), false, fmt.Sprintf("步骤 %s 依赖", stepKey))
			if derr != nil {
				blocked = derr
				return nil
			}
			risk := strings.ToLower(trimEmpty(item.GetRiskLevel()))
			if risk == "" {
				risk = spec.RiskLevel
			}
			if !containsString(storage.ValidApprovalRisks, risk) {
				blocked = status.InvalidArgument(
					"步骤 %s 的风险等级「%s」不合法（可选 low / high / destructive）", stepKey, risk)
				return nil
			}
			stepNo := int(item.GetStepNo())
			if stepNo <= 0 {
				stepNo = i + 1
			}
			if seenNos[stepNo] {
				blocked = status.InvalidArgument("步骤序号重复：%d", stepNo)
				return nil
			}
			seenNos[stepNo] = true
			row := storage.ExecutionPlanStepRow{
				StepKey:         stepKey,
				StepNo:          stepNo,
				Title:           clipText(trimEmpty(item.GetTitle()), 200),
				Action:          action,
				ToolID:          toolID,
				Target:          clipText(target, 500),
				Ports:           ports,
				ParamsJSON:      paramsJSON,
				RiskLevel:       risk,
				ExpectedOutputs: expected,
				DependsOn:       depends,
				StopCondition:   clipText(trimEmpty(item.GetStopCondition()), 500),
			}
			if row.Title == "" {
				row.Title = stepKey
			}
			var dependsList []string
			if err := json.Unmarshal([]byte(depends), &dependsList); err != nil {
				blocked = status.InvalidArgument("步骤 %s 的依赖必须是 step_key 字符串数组", stepKey)
				return nil
			}
			dependsByKey[stepKey] = dependsList
			inputSteps = append(inputSteps, row)
		}
		for key, deps := range dependsByKey {
			for _, dep := range deps {
				if !seenKeys[dep] {
					blocked = status.InvalidArgument(
						"步骤 %s 依赖了不存在的步骤「%s」", key, dep)
					return nil
				}
				if dep == key {
					blocked = status.InvalidArgument("步骤 %s 不能依赖自身", key)
					return nil
				}
			}
		}
		plan := storage.ExecutionPlanRow{
			PlanKey:         planKey,
			ProjectID:       projectID,
			Status:          storage.PlanStatusDraft,
			Title:           clipText(title, 200),
			Goal:            clipText(trimEmpty(req.GetGoal()), 1000),
			Description:     clipText(trimEmpty(req.GetDescription()), 2000),
			BaselineID:      baseline.ID,
			BaselineVersion: baseline.Version,
			BudgetJSON:      budgetJSON,
			CreatedBy:       audit.ActorUser,
			CreatedAt:       now.UTC().Format(time.RFC3339),
			ExpiresAt:       expiresAt,
		}
		var cerr error
		created, steps, cerr = s.deps.Store.CreateExecutionPlanTx(ctx, tx, plan, inputSteps)
		return cerr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "执行计划业务写入失败")
		return &pb.CreateExecutionPlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.CreateExecutionPlanResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, created.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: projectID, Payload: `{"reason":"执行计划创建 committed 失败"}`,
		})
	}
	return &pb.CreateExecutionPlanResponse{
		Plan:   toPBExecutionPlan(created, &activeBaseline, steps, now),
		Steps:  toPBExecutionPlanSteps(steps),
		Status: OK(),
	}, nil
}

func toPBExecutionPlanSteps(steps []storage.ExecutionPlanStepRow) []*pb.ExecutionPlanStep {
	out := make([]*pb.ExecutionPlanStep, 0, len(steps))
	for _, step := range steps {
		out = append(out, toPBExecutionPlanStep(step))
	}
	return out
}

func (s *executionPlanServer) GetExecutionPlan(
	ctx context.Context, req *pb.GetExecutionPlanRequest,
) (*pb.GetExecutionPlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.GetExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	plan, serr := s.deps.Store.GetExecutionPlan(ctx, id)
	if serr != nil {
		return &pb.GetExecutionPlanResponse{Status: ToPB(serr)}, nil
	}
	steps, serr := s.deps.Store.ListExecutionPlanSteps(ctx, plan.ID)
	if serr != nil {
		return &pb.GetExecutionPlanResponse{Status: ToPB(serr)}, nil
	}
	reviews, serr := s.deps.Store.ListExecutionPlanReviews(ctx, plan.ID)
	if serr != nil {
		return &pb.GetExecutionPlanResponse{Status: ToPB(serr)}, nil
	}
	var active *storage.AuthorizationBaselineRow
	if current, cerr := s.deps.Store.GetActiveAuthorizationBaseline(
		ctx, plan.ProjectID,
	); cerr == nil {
		active = &current
	}
	out := &pb.GetExecutionPlanResponse{
		Plan:   toPBExecutionPlan(plan, active, steps, time.Now().UTC()),
		Steps:  toPBExecutionPlanSteps(steps),
		Status: OK(),
	}
	for _, review := range reviews {
		out.Reviews = append(out.Reviews, toPBExecutionPlanReview(review))
	}
	return out, nil
}

func (s *executionPlanServer) ListExecutionPlans(
	ctx context.Context, req *pb.ListExecutionPlansRequest,
) (*pb.ListExecutionPlansResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListExecutionPlansResponse{Status: ToPB(pserr)}, nil
	}
	plans, serr := s.deps.Store.ListExecutionPlans(ctx, storage.ExecutionPlanFilter{
		ProjectID: projectID,
		PlanKey:   trimEmpty(req.GetPlanKey()),
		Status:    trimEmpty(req.GetStatus()),
		Keyword:   trimEmpty(req.GetKeyword()),
	})
	if serr != nil {
		return &pb.ListExecutionPlansResponse{Status: ToPB(serr)}, nil
	}
	now := time.Now().UTC()
	activeByProject := map[string]*storage.AuthorizationBaselineRow{}
	out := &pb.ListExecutionPlansResponse{Status: OK()}
	for _, plan := range plans {
		active, ok := activeByProject[plan.ProjectID]
		if !ok {
			if current, cerr := s.deps.Store.GetActiveAuthorizationBaseline(
				ctx, plan.ProjectID,
			); cerr == nil {
				copyRow := current
				active = &copyRow
			}
			activeByProject[plan.ProjectID] = active
		}
		out.Plans = append(out.Plans, toPBExecutionPlan(plan, active, nil, now))
	}
	return out, nil
}

func (s *executionPlanServer) ListExecutionPlanSteps(
	ctx context.Context, req *pb.ListExecutionPlanStepsRequest,
) (*pb.ListExecutionPlanStepsResponse, error) {
	planID := trimEmpty(req.GetPlanId())
	if planID == "" {
		return &pb.ListExecutionPlanStepsResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	if _, serr := s.deps.Store.GetExecutionPlan(ctx, planID); serr != nil {
		return &pb.ListExecutionPlanStepsResponse{Status: ToPB(serr)}, nil
	}
	steps, serr := s.deps.Store.ListExecutionPlanSteps(ctx, planID)
	if serr != nil {
		return &pb.ListExecutionPlanStepsResponse{Status: ToPB(serr)}, nil
	}
	return &pb.ListExecutionPlanStepsResponse{
		Steps:  toPBExecutionPlanSteps(steps),
		Status: OK(),
	}, nil
}

func (s *executionPlanServer) ListExecutionPlanReviews(
	ctx context.Context, req *pb.ListExecutionPlanReviewsRequest,
) (*pb.ListExecutionPlanReviewsResponse, error) {
	planID := trimEmpty(req.GetPlanId())
	if planID == "" {
		return &pb.ListExecutionPlanReviewsResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	if _, serr := s.deps.Store.GetExecutionPlan(ctx, planID); serr != nil {
		return &pb.ListExecutionPlanReviewsResponse{Status: ToPB(serr)}, nil
	}
	reviews, serr := s.deps.Store.ListExecutionPlanReviews(ctx, planID)
	if serr != nil {
		return &pb.ListExecutionPlanReviewsResponse{Status: ToPB(serr)}, nil
	}
	out := &pb.ListExecutionPlanReviewsResponse{Status: OK()}
	for _, row := range reviews {
		out.Reviews = append(out.Reviews, toPBExecutionPlanReview(row))
	}
	return out, nil
}

func (s *executionPlanServer) SubmitExecutionPlan(
	ctx context.Context, req *pb.SubmitExecutionPlanRequest,
) (*pb.SubmitExecutionPlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.SubmitExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetExecutionPlan(ctx, id)
	if gerr != nil {
		return &pb.SubmitExecutionPlanResponse{Status: ToPB(gerr)}, nil
	}
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "execution_plan_submitted_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    clipText(current.Title, 120),
		Detail:    fmt.Sprintf(`{"plan_version_id":%q}`, id),
	})
	if aerr != nil {
		return &pb.SubmitExecutionPlanResponse{Status: ToPB(aerr)}, nil
	}
	now := time.Now().UTC()
	var (
		submitted      storage.ExecutionPlanRow
		activeBaseline storage.AuthorizationBaselineRow
		blocked        *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		plan, serr := s.deps.Store.GetExecutionPlanTx(ctx, tx, id)
		if serr != nil {
			return serr
		}
		if storage.EffectiveExecutionPlanStatus(plan, now) == storage.PlanStatusExpired {
			blocked = status.Conflict("执行计划已过期，不能提交审批")
			return nil
		}
		if plan.Status != storage.PlanStatusDraft {
			blocked = status.Conflict(
				"执行计划当前状态为「%s」，只有 draft 可以提交审批", plan.Status)
			return nil
		}
		projectStatus, perr := s.deps.Store.ProjectStatusTx(ctx, tx, plan.ProjectID)
		if perr != nil {
			return perr
		}
		if projectStatus == "archived" {
			blocked = status.ProjectArchived(plan.ProjectID, "提交执行计划审批")
			return nil
		}
		baseline, berr := s.deps.Store.GetActiveAuthorizationBaselineTx(
			ctx, tx, plan.ProjectID,
		)
		if berr != nil ||
			storage.EffectiveBaselineStatus(baseline, now) != storage.BaselineStatusActive {
			blocked = status.AuthorizationStale(
				"baseline_inactive", "项目没有有效授权基线，不能提交执行计划审批")
			return nil
		}
		if code, message := checkBaselineWindow(baseline, now); code != "" {
			blocked = status.AuthorizationStale(code, "%s", message)
			return nil
		}
		if plan.BaselineID == "" || plan.BaselineID != baseline.ID ||
			plan.BaselineVersion != baseline.Version {
			blocked = status.AuthorizationStale(
				"plan_baseline_mismatch",
				"执行计划绑定的授权基线已不是当前有效版本，请创建新计划版本")
			return nil
		}
		activeBaseline = baseline
		steps, lerr := s.deps.Store.ListExecutionPlanStepsTx(ctx, tx, plan.ID)
		if lerr != nil {
			return lerr
		}
		if ierr := storage.VerifyExecutionPlanIntegrity(plan, steps); ierr != nil {
			blocked = status.AuthorizationStale(
				"plan_content_tampered", "执行计划内容摘要校验失败：%v", ierr)
			return nil
		}
		var serr2 *status.Error
		submitted, serr2 = s.deps.Store.SubmitExecutionPlanTx(
			ctx, tx, id, audit.ActorUser, now,
		)
		if serr2 != nil {
			blocked = serr2
			return nil
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "提交执行计划失败")
		return &pb.SubmitExecutionPlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.SubmitExecutionPlanResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, submitted.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: submitted.ProjectID, Payload: `{"reason":"执行计划提交 committed 失败"}`,
		})
	}
	return &pb.SubmitExecutionPlanResponse{
		Plan:   toPBExecutionPlan(submitted, &activeBaseline, nil, now),
		Status: OK(),
	}, nil
}

func (s *executionPlanServer) ApproveExecutionPlan(
	ctx context.Context, req *pb.ApproveExecutionPlanRequest,
) (*pb.ApproveExecutionPlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.ApproveExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetExecutionPlan(ctx, id)
	if gerr != nil {
		return &pb.ApproveExecutionPlanResponse{Status: ToPB(gerr)}, nil
	}
	reason := clipText(trimEmpty(req.GetReason()), 200)
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "execution_plan_approved_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    clipText(current.Title, 120),
		Detail: fmt.Sprintf(`{"plan_version_id":%q,"plan_key":%q,"version":%d}`,
			id, current.PlanKey, current.Version),
	})
	if aerr != nil {
		return &pb.ApproveExecutionPlanResponse{Status: ToPB(aerr)}, nil
	}
	now := time.Now().UTC()
	var (
		approved       storage.ExecutionPlanRow
		supersededIDs  []string
		stoppedTaskIDs []string
		activeBaseline storage.AuthorizationBaselineRow
		blocked        *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		plan, serr := s.deps.Store.GetExecutionPlanTx(ctx, tx, id)
		if serr != nil {
			return serr
		}
		if storage.EffectiveExecutionPlanStatus(plan, now) == storage.PlanStatusExpired {
			blocked = status.Conflict("执行计划已过期，不能批准")
			return nil
		}
		if plan.Status != storage.PlanStatusPendingApproval {
			blocked = status.Conflict(
				"执行计划当前状态为「%s」，只有 pending_approval 可以批准", plan.Status)
			return nil
		}
		projectStatus, perr := s.deps.Store.ProjectStatusTx(ctx, tx, plan.ProjectID)
		if perr != nil {
			return perr
		}
		if projectStatus == "archived" {
			blocked = status.ProjectArchived(plan.ProjectID, "批准执行计划")
			return nil
		}
		baseline, berr := s.deps.Store.GetActiveAuthorizationBaselineTx(
			ctx, tx, plan.ProjectID,
		)
		if berr != nil ||
			storage.EffectiveBaselineStatus(baseline, now) != storage.BaselineStatusActive {
			blocked = status.AuthorizationStale(
				"baseline_inactive", "项目没有有效授权基线，不能批准执行计划")
			return nil
		}
		if code, message := checkBaselineWindow(baseline, now); code != "" {
			blocked = status.AuthorizationStale(code, "%s", message)
			return nil
		}
		if plan.BaselineID == "" || plan.BaselineID != baseline.ID ||
			plan.BaselineVersion != baseline.Version {
			blocked = status.AuthorizationStale(
				"plan_baseline_mismatch",
				"执行计划绑定的授权基线已变化，不能批准；请创建并提交新计划版本")
			return nil
		}
		activeBaseline = baseline
		steps, lerr := s.deps.Store.ListExecutionPlanStepsTx(ctx, tx, plan.ID)
		if lerr != nil {
			return lerr
		}
		if ierr := storage.VerifyExecutionPlanIntegrity(plan, steps); ierr != nil {
			blocked = status.AuthorizationStale(
				"plan_content_tampered", "执行计划内容摘要校验失败：%v", ierr)
			return nil
		}
		var serr2 *status.Error
		approved, supersededIDs, stoppedTaskIDs, serr2 =
			s.deps.Store.ApproveExecutionPlanTx(
				ctx, tx, id, audit.ActorUser, reason, now,
			)
		if serr2 != nil {
			blocked = serr2
			return nil
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "批准执行计划失败")
		return &pb.ApproveExecutionPlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.ApproveExecutionPlanResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, approved.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: approved.ProjectID, Payload: `{"reason":"执行计划批准 committed 失败"}`,
		})
	}
	if len(stoppedTaskIDs) > 0 {
		requestAuthorizationStops(ctx, s.deps, approved.ProjectID, stoppedTaskIDs,
			"执行计划已被新版本替代")
	}
	return &pb.ApproveExecutionPlanResponse{
		Plan:               toPBExecutionPlan(approved, &activeBaseline, nil, now),
		Status:             OK(),
		SupersededVersions: int32(len(supersededIDs)),
		StoppedTasks:       int32(len(stoppedTaskIDs)),
	}, nil
}

func (s *executionPlanServer) RejectExecutionPlan(
	ctx context.Context, req *pb.RejectExecutionPlanRequest,
) (*pb.RejectExecutionPlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.RejectExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetExecutionPlan(ctx, id)
	if gerr != nil {
		return &pb.RejectExecutionPlanResponse{Status: ToPB(gerr)}, nil
	}
	reason := clipText(trimEmpty(req.GetReason()), 200)
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "execution_plan_rejected_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    clipText(current.Title, 120),
		Detail:    fmt.Sprintf(`{"plan_version_id":%q,"reason":%q}`, id, reason),
	})
	if aerr != nil {
		return &pb.RejectExecutionPlanResponse{Status: ToPB(aerr)}, nil
	}
	now := time.Now().UTC()
	var (
		rejected storage.ExecutionPlanRow
		blocked  *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr *status.Error
		rejected, serr = s.deps.Store.RejectExecutionPlanTx(
			ctx, tx, id, audit.ActorUser, reason, now,
		)
		if serr != nil {
			blocked = serr
			return nil
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "拒绝执行计划失败")
		return &pb.RejectExecutionPlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.RejectExecutionPlanResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, rejected.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: rejected.ProjectID, Payload: `{"reason":"执行计划拒绝 committed 失败"}`,
		})
	}
	return &pb.RejectExecutionPlanResponse{
		Plan:   toPBExecutionPlan(rejected, activeBaselinePtr(ctx, s.deps, rejected.ProjectID), nil, now),
		Status: OK(),
	}, nil
}

func (s *executionPlanServer) RevokeExecutionPlan(
	ctx context.Context, req *pb.RevokeExecutionPlanRequest,
) (*pb.RevokeExecutionPlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.RevokeExecutionPlanResponse{
			Status: ToPB(status.InvalidArgument("执行计划 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetExecutionPlan(ctx, id)
	if gerr != nil {
		return &pb.RevokeExecutionPlanResponse{Status: ToPB(gerr)}, nil
	}
	reason := clipText(trimEmpty(req.GetReason()), 200)
	if reason == "" {
		reason = "界面撤销执行计划"
	}
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "execution_plan_revoked_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    clipText(current.Title, 120),
		Detail:    fmt.Sprintf(`{"plan_version_id":%q,"reason":%q}`, id, reason),
	})
	if aerr != nil {
		return &pb.RevokeExecutionPlanResponse{Status: ToPB(aerr)}, nil
	}
	now := time.Now().UTC()
	var (
		revoked        storage.ExecutionPlanRow
		stoppedTaskIDs []string
		blocked        *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr *status.Error
		revoked, stoppedTaskIDs, serr = s.deps.Store.RevokeExecutionPlanTx(
			ctx, tx, id, audit.ActorUser, reason, now,
		)
		if serr != nil {
			blocked = serr
			return nil
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "撤销执行计划失败")
		return &pb.RevokeExecutionPlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.RevokeExecutionPlanResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, revoked.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: revoked.ProjectID, Payload: `{"reason":"执行计划撤销 committed 失败"}`,
		})
	}
	if len(stoppedTaskIDs) > 0 {
		requestAuthorizationStops(ctx, s.deps, revoked.ProjectID, stoppedTaskIDs,
			"执行计划已撤销："+reason)
	}
	return &pb.RevokeExecutionPlanResponse{
		Plan:         toPBExecutionPlan(revoked, activeBaselinePtr(ctx, s.deps, revoked.ProjectID), nil, now),
		Status:       OK(),
		StoppedTasks: int32(len(stoppedTaskIDs)),
	}, nil
}
