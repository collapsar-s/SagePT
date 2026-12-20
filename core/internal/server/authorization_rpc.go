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
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

const authorizationExpirySweepInterval = 5 * time.Second

func toPBAuthorizationBaseline(
	row storage.AuthorizationBaselineRow, now time.Time,
) *pb.AuthorizationBaseline {
	return &pb.AuthorizationBaseline{
		Id:                    row.ID,
		ProjectId:             row.ProjectID,
		Version:               int32(row.Version),
		Status:                storage.EffectiveBaselineStatus(row, now),
		AllowedActions:        append([]string{}, row.AllowedActions...),
		AllowedTargets:        append([]string{}, row.AllowedTargets...),
		AllowedPorts:          row.AllowedPorts,
		ApprovalRequiredRisks: append([]string{}, row.ApprovalRequiredRisks...),
		NotBefore:             row.NotBefore,
		ExpiresAt:             row.ExpiresAt,
		BudgetJson:            row.BudgetJSON,
		CreatedBy:             row.CreatedBy,
		CreatedAt:             row.CreatedAt,
		SupersededBy:          row.SupersededBy,
		RevokedBy:             row.RevokedBy,
		RevokedAt:             row.RevokedAt,
		RevokeReason:          row.RevokeReason,
	}
}

func toPBAuthorizationDecision(row storage.AuthorizationDecisionRow) *pb.AuthorizationDecision {
	ports := make([]int32, 0, len(row.Ports))
	for _, p := range row.Ports {
		ports = append(ports, int32(p))
	}
	return &pb.AuthorizationDecision{
		Id:              row.ID,
		ProjectId:       row.ProjectID,
		BaselineId:      row.BaselineID,
		BaselineVersion: int32(row.BaselineVersion),
		TaskId:          row.TaskID,
		AttemptGroupId:  row.AttemptGroupID,
		AttemptNo:       int32(row.AttemptNo),
		Action:          row.Action,
		TriggerKind:     row.TriggerKind,
		ToolId:          row.ToolID,
		ToolVersion:     row.ToolVersion,
		ToolFingerprint: row.ToolFingerprint,
		RiskLevel:       row.RiskLevel,
		Target:          row.Target,
		Ports:           ports,
		SpecHash:        row.SpecHash,
		OriginSummary:   row.OriginSummary,
		Decision:        row.Decision,
		ReasonCode:      row.ReasonCode,
		ReasonMessage:   row.ReasonMessage,
		ExpiresAt:       row.ExpiresAt,
		CreatedBy:       row.CreatedBy,
		CreatedAt:       row.CreatedAt,
		PlanRef:         row.PlanRef,
		StepRef:         row.StepRef,
	}
}

func toPBApprovalRequest(
	row storage.ApprovalRequestRow, now time.Time,
) *pb.ApprovalRequest {
	return &pb.ApprovalRequest{
		Id:             row.ID,
		ProjectId:      row.ProjectID,
		DecisionId:     row.DecisionID,
		TaskId:         row.TaskID,
		AttemptGroupId: row.AttemptGroupID,
		AttemptNo:      int32(row.AttemptNo),
		SpecHash:       row.SpecHash,
		ScopeSnapshot:  row.ScopeSnapshot,
		Status:         storage.EffectiveApprovalStatus(row, now),
		RequestedBy:    row.RequestedBy,
		RequestedAt:    row.RequestedAt,
		DecidedBy:      row.DecidedBy,
		DecidedAt:      row.DecidedAt,
		DecisionReason: row.DecisionReason,
		ExpiresAt:      row.ExpiresAt,
		ConsumedAt:     row.ConsumedAt,
		ConsumedBy:     row.ConsumedBy,
	}
}

func normalizeBaselineActions(values []string) ([]string, *status.Error) {
	out := make([]string, 0, len(values))
	for _, raw := range values {
		value := strings.ToLower(strings.TrimSpace(raw))
		if value == "" {
			continue
		}
		if !containsString(storage.ValidAuthorizationActions, value) {
			return nil, status.InvalidArgument(
				"允许动作「%s」不合法（可选：%s）",
				value, strings.Join(storage.ValidAuthorizationActions, " / "))
		}
		out = append(out, value)
	}
	out = dedupeStrings(out)
	if len(out) == 0 {
		return nil, status.InvalidArgument("授权基线至少配置一个允许动作")
	}
	return out, nil
}

func normalizeApprovalRisks(values []string) ([]string, *status.Error) {
	out := make([]string, 0, len(values))
	for _, raw := range values {
		value := strings.ToLower(strings.TrimSpace(raw))
		if value == "" {
			continue
		}
		if !containsString(storage.ValidApprovalRisks, value) {
			return nil, status.InvalidArgument(
				"需要审批的风险等级「%s」不合法（可选：%s）",
				value, strings.Join(storage.ValidApprovalRisks, " / "))
		}
		out = append(out, value)
	}
	return dedupeStrings(out), nil
}

func normalizedBaselineTime(raw string) (string, *status.Error) {
	text := strings.TrimSpace(raw)
	if text == "" {
		return "", nil
	}
	parsed, ok := nonEmptyTime(text)
	if !ok {
		return "", status.InvalidArgument("时间「%s」必须是 RFC 3339 格式（含时区）", text)
	}
	return parsed.UTC().Format(time.RFC3339), nil
}

func (s *taskServer) GetAuthorizationBaseline(
	ctx context.Context, req *pb.GetAuthorizationBaselineRequest,
) (*pb.GetAuthorizationBaselineResponse, error) {
	_ = req
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.GetAuthorizationBaselineResponse{Status: ToPB(pserr)}, nil
	}
	rows, lerr := s.deps.Store.ListAuthorizationBaselines(ctx, projectID)
	if lerr != nil {
		return &pb.GetAuthorizationBaselineResponse{Status: ToPB(lerr)}, nil
	}
	now := time.Now().UTC()
	out := &pb.GetAuthorizationBaselineResponse{Status: OK()}
	for _, row := range rows {
		pbRow := toPBAuthorizationBaseline(row, now)
		out.History = append(out.History, pbRow)
		if pbRow.Status == storage.BaselineStatusActive && out.Active == nil {
			out.Active = pbRow
		}
	}
	return out, nil
}

func (s *taskServer) CreateAuthorizationBaseline(
	ctx context.Context, req *pb.CreateAuthorizationBaselineRequest,
) (*pb.CreateAuthorizationBaselineResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(pserr)}, nil
	}
	project, perr := s.deps.Store.GetProject(ctx, projectID)
	if perr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(perr)}, nil
	}
	if project.Status == "archived" {
		return &pb.CreateAuthorizationBaselineResponse{
			Status: ToPB(status.ProjectArchived(projectID, "配置授权基线")),
		}, nil
	}
	targets := dedupeStrings(req.GetAllowedTargets())
	if len(targets) == 0 {
		return &pb.CreateAuthorizationBaselineResponse{
			Status: ToPB(status.InvalidArgument(
				"授权基线至少配置一个允许目标（可用 * 表示该项目的全部目标）")),
		}, nil
	}
	actions, aerr := normalizeBaselineActions(req.GetAllowedActions())
	if aerr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(aerr)}, nil
	}
	risks, rerr := normalizeApprovalRisks(req.GetApprovalRequiredRisks())
	if rerr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(rerr)}, nil
	}
	allowedPorts := strings.TrimSpace(req.GetAllowedPorts())
	if allowedPorts != "" && allowedPorts != "*" {
		if _, perr := executor.ParsePortSpec(allowedPorts); perr != nil {
			return &pb.CreateAuthorizationBaselineResponse{
				Status: ToPB(status.InvalidArgument("允许端口写法不合法: %v", perr)),
			}, nil
		}
	}
	notBefore, nberr := normalizedBaselineTime(req.GetNotBefore())
	if nberr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(nberr)}, nil
	}
	expiresAt, exerr := normalizedBaselineTime(req.GetExpiresAt())
	if exerr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(exerr)}, nil
	}
	now := time.Now().UTC()
	if expiresAt != "" {
		parsed, _ := nonEmptyTime(expiresAt)
		if !parsed.After(now) {
			return &pb.CreateAuthorizationBaselineResponse{
				Status: ToPB(status.InvalidArgument("授权基线有效期必须晚于当前时间")),
			}, nil
		}
	}
	if notBefore != "" && expiresAt != "" {
		nb, _ := nonEmptyTime(notBefore)
		exp, _ := nonEmptyTime(expiresAt)
		if !exp.After(nb) {
			return &pb.CreateAuthorizationBaselineResponse{
				Status: ToPB(status.InvalidArgument("授权基线到期时间必须晚于生效时间")),
			}, nil
		}
	}
	budgetJSON := strings.TrimSpace(req.GetBudgetJson())
	if budgetJSON == "" {
		budgetJSON = "{}"
	}
	budget, berr := storage.ParseAuthorizationBudget(budgetJSON)
	if berr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(status.InvalidArgument("%v", berr))}, nil
	}
	if canonical, merr := json.Marshal(budget); merr == nil {
		budgetJSON = string(canonical)
	}

	detail, _ := json.Marshal(map[string]any{
		"project_id":              projectID,
		"allowed_actions":         actions,
		"allowed_targets":         targets,
		"allowed_ports":           allowedPorts,
		"approval_required_risks": risks,
		"not_before":              notBefore,
		"expires_at":              expiresAt,
		"budget_json":             budgetJSON,
	})
	intentSeq, auditErr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "authorization_baseline_created_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: projectID,
		Target:    project.Name,
		Detail:    string(detail),
	})
	if auditErr != nil {
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(auditErr)}, nil
	}

	var (
		created    storage.AuthorizationBaselineRow
		stoppedIDs []string
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		prev, prevErr := s.deps.Store.GetActiveAuthorizationBaselineTx(ctx, tx, projectID)
		hasPrev := prevErr == nil
		if prevErr != nil && prevErr.Code != status.CodeNotFound {
			return prevErr
		}
		row := storage.AuthorizationBaselineRow{
			ProjectID:             projectID,
			Status:                storage.BaselineStatusActive,
			AllowedActions:        actions,
			AllowedTargets:        targets,
			AllowedPorts:          allowedPorts,
			ApprovalRequiredRisks: risks,
			NotBefore:             notBefore,
			ExpiresAt:             expiresAt,
			BudgetJSON:            budgetJSON,
			CreatedBy:             audit.ActorUser,
			CreatedAt:             now.Format(time.RFC3339),
		}
		createdRow, err := s.deps.Store.CreateAuthorizationBaselineTx(ctx, tx, row)
		if err != nil {
			return err
		}
		created = createdRow
		if hasPrev {
			prevStatus := storage.EffectiveBaselineStatus(prev, now)
			approvalStatus := storage.ApprovalRevoked
			reason := "授权基线已被新版本替代"
			if prevStatus == storage.BaselineStatusExpired {
				approvalStatus = storage.ApprovalExpired
				reason = "授权基线已被新版本替代（旧版本已到期）"
			}
			if _, err := s.deps.Store.RevokeUnusedApprovalsForBaselineTx(
				ctx, tx, prev.ID, approvalStatus,
			); err != nil {
				return err
			}
			stoppedIDs, err = s.deps.Store.MarkRunningTasksStopRequestedForBaselinesTx(
				ctx, tx, []string{prev.ID}, reason, now,
			)
			if err != nil {
				return err
			}
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.CreateAuthorizationBaselineResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, created.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: projectID, Payload: `{"reason":"授权基线创建 committed 失败"}`,
		})
	}
	if len(stoppedIDs) > 0 {
		requestAuthorizationStops(ctx, s.deps, projectID, stoppedIDs, "授权基线已被新版本替代")
	}
	return &pb.CreateAuthorizationBaselineResponse{
		Baseline:     toPBAuthorizationBaseline(created, now),
		Status:       OK(),
		StoppedTasks: int32(len(stoppedIDs)),
	}, nil
}

func (s *taskServer) RevokeAuthorizationBaseline(
	ctx context.Context, req *pb.RevokeAuthorizationBaselineRequest,
) (*pb.RevokeAuthorizationBaselineResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.RevokeAuthorizationBaselineResponse{
			Status: ToPB(status.InvalidArgument("授权基线 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetAuthorizationBaseline(ctx, id)
	if gerr != nil {
		return &pb.RevokeAuthorizationBaselineResponse{Status: ToPB(gerr)}, nil
	}
	reason := clipText(trimEmpty(req.GetReason()), 200)
	if reason == "" {
		reason = "人工撤销授权基线"
	}
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "authorization_baseline_revoked_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    fmt.Sprintf("baseline v%d", current.Version),
		Detail:    fmt.Sprintf(`{"baseline_id":%q,"reason":%q}`, id, reason),
	})
	if aerr != nil {
		return &pb.RevokeAuthorizationBaselineResponse{Status: ToPB(aerr)}, nil
	}
	now := time.Now().UTC()
	var (
		updated    storage.AuthorizationBaselineRow
		stoppedIDs []string
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		row, serr := s.deps.Store.RevokeAuthorizationBaselineTx(
			ctx, tx, id, audit.ActorUser, reason, now,
		)
		if serr != nil {
			return serr
		}
		updated = row
		if _, err := s.deps.Store.RevokeUnusedApprovalsForBaselineTx(
			ctx, tx, id, storage.ApprovalRevoked,
		); err != nil {
			return err
		}
		var err error
		stoppedIDs, err = s.deps.Store.MarkRunningTasksStopRequestedForBaselinesTx(
			ctx, tx, []string{id}, "授权基线已撤销："+reason, now,
		)
		return err
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.RevokeAuthorizationBaselineResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: current.ProjectID, Payload: `{"reason":"授权基线撤销 committed 失败"}`,
		})
	}
	if len(stoppedIDs) > 0 {
		requestAuthorizationStops(ctx, s.deps, current.ProjectID, stoppedIDs,
			"授权基线已撤销："+reason)
	}
	return &pb.RevokeAuthorizationBaselineResponse{
		Baseline:     toPBAuthorizationBaseline(updated, now),
		Status:       OK(),
		StoppedTasks: int32(len(stoppedIDs)),
	}, nil
}

func requestAuthorizationStops(
	ctx context.Context, deps Deps, projectID string, taskIDs []string, reason string,
) int {
	guard := newAuthorizationGuard(deps)
	stopped := 0
	for _, taskID := range taskIDs {
		requested := deps.Executor != nil && deps.Executor.RequestCancel(taskID)
		if requested {
			stopped++
		} else {
			_ = guard.RecordStopUnconfirmed(
				context.Background(), taskID, "执行器无法确认停止："+reason)
		}
		cur, gerr := deps.Store.GetTask(ctx, taskID)
		if gerr == nil {
			appendTaskLogLine(deps, cur, "授权控制："+reason)
			publishTaskEvent(deps, cur.ProjectID, taskID, cur.Status, cur.Progress, "")
		} else if projectID != "" {
			publishTaskEvent(deps, projectID, taskID, task.StatusRunning, 0, "")
		}
	}
	return stopped
}

func (s *taskServer) GetTaskAuthorization(
	ctx context.Context, req *pb.GetTaskAuthorizationRequest,
) (*pb.GetTaskAuthorizationResponse, error) {
	taskID := trimEmpty(req.GetId())
	if taskID == "" {
		return &pb.GetTaskAuthorizationResponse{
			Status: ToPB(status.InvalidArgument("任务 id 不能为空")),
		}, nil
	}
	t, gerr := s.deps.Store.GetTask(ctx, taskID)
	if gerr != nil {
		return &pb.GetTaskAuthorizationResponse{Status: ToPB(gerr)}, nil
	}
	now := time.Now().UTC()
	resp := &pb.GetTaskAuthorizationResponse{
		AuthorizationState:  t.AuthorizationState,
		AuthorizationReason: t.AuthorizationReason,
		StopState:           t.StopState,
		StopRequestedAt:     t.StopRequestedAt,
		StopConfirmedAt:     t.StopConfirmedAt,
		StopUnconfirmedAt:   t.StopUnconfirmedAt,
		StopReason:          t.StopReason,
		PlanSupported:       true,
		Status:              OK(),
	}
	if t.AuthorizationDecisionID != "" {
		if decision, derr := s.deps.Store.GetAuthorizationDecision(
			ctx, t.AuthorizationDecisionID,
		); derr == nil {
			resp.Decision = toPBAuthorizationDecision(decision)
			if decision.BaselineID != "" {
				if base, berr := s.deps.Store.GetAuthorizationBaseline(
					ctx, decision.BaselineID,
				); berr == nil {
					resp.Baseline = toPBAuthorizationBaseline(base, now)
				}
			}
		}
	}
	if t.ApprovalRequestID != "" {
		if approval, aerr := s.deps.Store.GetApprovalRequest(
			ctx, t.ApprovalRequestID,
		); aerr == nil {
			resp.Approval = toPBApprovalRequest(approval, now)
		}
	}
	if current, cerr := s.deps.Store.GetActiveAuthorizationBaseline(
		ctx, t.ProjectID,
	); cerr == nil {
		resp.CurrentBaseline = toPBAuthorizationBaseline(current, now)
	}
	if t.PlanVersionID != "" {
		if plan, perr := s.deps.Store.GetExecutionPlan(ctx, t.PlanVersionID); perr == nil {
			var active *storage.AuthorizationBaselineRow
			if current, cerr := s.deps.Store.GetActiveAuthorizationBaseline(
				ctx, t.ProjectID,
			); cerr == nil {
				active = &current
			}
			var steps []storage.ExecutionPlanStepRow
			if rows, lerr := s.deps.Store.ListExecutionPlanSteps(ctx, plan.ID); lerr == nil {
				steps = rows
			}
			resp.Plan = toPBExecutionPlan(plan, active, steps, now)
			resp.PlanStatus = resp.Plan.Status
			for i := range steps {
				if steps[i].ID == t.PlanStepID {
					resp.PlanStep = toPBExecutionPlanStep(steps[i])
					break
				}
			}
		}
	}
	return resp, nil
}

func (s *taskServer) ListApprovalRequests(
	ctx context.Context, req *pb.ListApprovalRequestsRequest,
) (*pb.ListApprovalRequestsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListApprovalRequestsResponse{Status: ToPB(pserr)}, nil
	}
	taskID := trimEmpty(req.GetTaskId())
	if taskID != "" {
		if _, serr := s.deps.Store.GetTask(ctx, taskID); serr != nil {
			return &pb.ListApprovalRequestsResponse{Status: ToPB(serr)}, nil
		}
	}
	rows, lerr := s.deps.Store.ListApprovalRequests(
		ctx, projectID, taskID, "",
	)
	if lerr != nil {
		return &pb.ListApprovalRequestsResponse{Status: ToPB(lerr)}, nil
	}
	wanted := strings.ToLower(trimEmpty(req.GetStatus()))
	now := time.Now().UTC()
	out := &pb.ListApprovalRequestsResponse{Status: OK()}
	for _, row := range rows {
		item := toPBApprovalRequest(row, now)
		if wanted != "" && item.Status != wanted {
			continue
		}
		out.Approvals = append(out.Approvals, item)
	}
	return out, nil
}

func (s *taskServer) DecideApproval(
	ctx context.Context, req *pb.DecideApprovalRequest,
) (*pb.DecideApprovalResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DecideApprovalResponse{
			Status: ToPB(status.InvalidArgument("审批单 id 不能为空")),
		}, nil
	}
	current, gerr := s.deps.Store.GetApprovalRequest(ctx, id)
	if gerr != nil {
		return &pb.DecideApprovalResponse{Status: ToPB(gerr)}, nil
	}
	now := time.Now().UTC()
	eventType := "approval_rejected_intent"
	if req.GetApprove() {
		eventType = "approval_approved_intent"
	}
	detail, _ := json.Marshal(map[string]any{
		"approval_id": id, "task_id": current.TaskID,
		"decision_id": current.DecisionID, "approve": req.GetApprove(),
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: eventType,
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: current.ProjectID,
		Target:    clipText(trimEmpty(req.GetReason()), 120),
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DecideApprovalResponse{Status: ToPB(aerr)}, nil
	}
	reason := clipText(trimEmpty(req.GetReason()), 200)
	var (
		updated storage.ApprovalRequestRow
		blocked *status.Error
	)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		approval, aerr := s.deps.Store.GetApprovalRequestTx(ctx, tx, id)
		if aerr != nil {
			return aerr
		}
		if storage.EffectiveApprovalStatus(approval, now) == storage.ApprovalExpired {
			if _, err := s.deps.Store.ExpireApprovalRequestTx(ctx, tx, id); err != nil {
				return err
			}
			blocked = status.Conflict("审批单已过期，不能审批")
			return nil
		}
		if req.GetApprove() {
			t, terr := s.deps.Store.GetTaskTx(ctx, tx, approval.TaskID)
			if terr != nil {
				return terr
			}
			if t.Status != task.StatusPending && t.Status != task.StatusQueued {
				blocked = status.Conflict("任务已不在等待开始状态，不能再批准")
				return nil
			}
			decision, derr := s.deps.Store.GetAuthorizationDecisionTx(
				ctx, tx, approval.DecisionID,
			)
			if derr != nil {
				blocked = status.AuthorizationStale(
					"decision_missing", "授权决定不存在，无法批准；请派生新尝试重新授权")
				return nil
			}
			base, berr := s.deps.Store.GetActiveAuthorizationBaselineTx(
				ctx, tx, t.ProjectID,
			)
			if berr != nil || base.ID != decision.BaselineID ||
				storage.EffectiveBaselineStatus(base, now) != storage.BaselineStatusActive {
				blocked = status.AuthorizationStale(
					"baseline_superseded", "授权基线已失效或被替代，无法批准；请重新配置后派生新尝试")
				return nil
			}
			if code, message := checkBaselineWindow(base, now); code != "" {
				blocked = status.AuthorizationStale(code, "%s，无法批准", message)
				return nil
			}
			if code, message := checkDecisionExpiry(decision, now); code != "" {
				blocked = status.AuthorizationStale(code, "%s，无法批准", message)
				return nil
			}
			spec, entry, toolErr := resolveToolSpecTx(ctx, s.deps.Store, tx, t.Tool, "审批执行")
			if toolErr != nil ||
				decision.ToolFingerprint == "" ||
				decision.ToolFingerprint != tools.Fingerprint(spec, entry) {
				blocked = status.AuthorizationStale(
					"tool_fingerprint_changed", "工具版本或能力指纹已变化，无法批准；请派生新尝试")
				return nil
			}
			if approval.DecisionID != decision.ID || approval.TaskID != t.ID ||
				approval.SpecHash != decision.SpecHash ||
				(decision.SpecHash != "" && decision.SpecHash != effectiveTaskSpecHash(t)) {
				blocked = status.ApprovalInvalid("审批单与授权决定/任务绑定不一致，拒绝批准")
				return nil
			}
			row, serr := s.deps.Store.DecideApprovalRequestTx(
				ctx, tx, id, true, localOperator, reason, now,
			)
			if serr != nil {
				return serr
			}
			updated = row
			return nil
		}
		row, serr := s.deps.Store.DecideApprovalRequestTx(
			ctx, tx, id, false, localOperator, reason, now,
		)
		if serr != nil {
			return serr
		}
		updated = row
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "审批业务写入失败")
		return &pb.DecideApprovalResponse{Status: ToPB(status.As(werr))}, nil
	}
	if blocked != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.DecideApprovalResponse{Status: ToPB(blocked)}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, updated.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: updated.ProjectID, Payload: `{"reason":"审批决定的 committed 标记失败"}`,
		})
	}
	if t, terr := s.deps.Store.GetTask(ctx, updated.TaskID); terr == nil {
		publishTaskEvent(s.deps, t.ProjectID, t.ID, t.Status, t.Progress, "")
	}
	return &pb.DecideApprovalResponse{
		Approval: toPBApprovalRequest(updated, now),
		Status:   OK(),
	}, nil
}

// StartAuthorizationExpiryWorker 定期把到期基线收成 expired，并使相关审批/任务
// 进入失效流程；运行中任务只记录 stop_requested 并请求执行器真实取消。
func StartAuthorizationExpiryWorker(ctx context.Context, deps Deps) func() {
	done := make(chan struct{})
	go func() {
		select {
		case <-time.After(time.Second):
		case <-done:
			return
		case <-ctx.Done():
			return
		}
		_ = runAuthorizationExpirySweep(ctx, deps, time.Now().UTC())
		ticker := time.NewTicker(authorizationExpirySweepInterval)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				_ = runAuthorizationExpirySweep(ctx, deps, time.Now().UTC())
			case <-done:
				return
			case <-ctx.Done():
				return
			}
		}
	}()
	return func() { close(done) }
}

func runAuthorizationExpirySweep(ctx context.Context, deps Deps, now time.Time) error {
	var (
		expiredIDs     []string
		expiredPlanIDs []string
		runningIDs     []string
	)
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ids, err := deps.Store.ExpireAuthorizationBaselinesTx(ctx, tx, now)
		if err != nil {
			return err
		}
		expiredIDs = ids
		seen := map[string]bool{}
		for _, id := range ids {
			if _, err := deps.Store.RevokeUnusedApprovalsForBaselineTx(
				ctx, tx, id, storage.ApprovalExpired,
			); err != nil {
				return err
			}
			marked, err := deps.Store.MarkRunningTasksStopRequestedForBaselinesTx(
				ctx, tx, []string{id}, "授权基线已过期", now,
			)
			if err != nil {
				return err
			}
			for _, taskID := range marked {
				if !seen[taskID] {
					seen[taskID] = true
					runningIDs = append(runningIDs, taskID)
				}
			}
		}
		marked, err := deps.Store.MarkRunningTasksStopRequestedForExpiredDecisionsTx(
			ctx, tx, now, "授权决定已过期",
		)
		if err != nil {
			return err
		}
		for _, taskID := range marked {
			if !seen[taskID] {
				seen[taskID] = true
				runningIDs = append(runningIDs, taskID)
			}
		}
		planIDs, planStopped, perr := deps.Store.ExpireExecutionPlansTx(ctx, tx, now)
		if perr != nil {
			return perr
		}
		expiredPlanIDs = planIDs
		for _, taskID := range planStopped {
			if !seen[taskID] {
				seen[taskID] = true
				runningIDs = append(runningIDs, taskID)
			}
		}
		return nil
	})
	if werr != nil {
		return werr
	}
	if deps.Audit != nil {
		for _, id := range expiredIDs {
			_, _ = deps.Audit.Append(ctx, audit.Record{
				EventType: "authorization_baseline_expired",
				Actor:     audit.ActorSystem,
				Source:    "core",
				Detail:    fmt.Sprintf(`{"baseline_id":%q}`, id),
			})
		}
		for _, id := range expiredPlanIDs {
			_, _ = deps.Audit.Append(ctx, audit.Record{
				EventType: "execution_plan_expired",
				Actor:     audit.ActorSystem,
				Source:    "core",
				Detail:    fmt.Sprintf(`{"plan_version_id":%q}`, id),
			})
		}
	}
	if len(runningIDs) > 0 {
		requestAuthorizationStops(ctx, deps, "", runningIDs, "授权已过期")
	}
	return nil
}
