package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/executor"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

const (
	authorizationDecisionTTL  = 24 * time.Hour
	localOperator             = audit.ActorUser
	authorizationDefaultPorts = "22,80,443,8080,8443"
)

// authorizationGuard 是 Core 内唯一授权裁决职责。
// 它不修改高层授权基线（除授权服务自身版本化操作），只读取事实、生成决定、
// 校验审批绑定并在与任务状态迁移相同的事务里消费审批。
type authorizationGuard struct {
	store *storage.Store
	audit *audit.Log
	bus   *event.Bus
}

func NewAuthorizationGuard(
	store *storage.Store, auditLog *audit.Log, bus *event.Bus,
) *authorizationGuard {
	return &authorizationGuard{store: store, audit: auditLog, bus: bus}
}

func newAuthorizationGuard(deps Deps) *authorizationGuard {
	return NewAuthorizationGuard(deps.Store, deps.Audit, deps.Bus)
}

func resolveToolSpecTx(
	ctx context.Context, store *storage.Store, tx *sql.Tx, name, purpose string,
) (tools.Spec, tools.ExternalEntry, *status.Error) {
	raw, _, err := store.SettingValueTx(ctx, tx, tools.ExternalSettingKey)
	if err != nil {
		return tools.Spec{}, tools.ExternalEntry{}, status.Internal("读取工具登记失败: %v", err)
	}
	spec, entry, verdict := tools.Resolve(raw, name)
	switch verdict {
	case tools.VerdictOK:
		return spec, entry, nil
	case tools.VerdictDisabled:
		return tools.Spec{}, entry, status.InvalidArgument(
			"外部工具%s，才能%s", toolUnusableReason(name, entry, verdict), purpose)
	case tools.VerdictBadKind:
		return tools.Spec{}, entry, status.InvalidArgument(
			"外部工具%s", toolUnusableReason(name, entry, verdict))
	default:
		return tools.Spec{}, tools.ExternalEntry{}, status.InvalidArgument(
			"未登记的工具「%s」：工具必须先在注册表登记才能%s", name, purpose)
	}
}

type authorizationEvaluation struct {
	Decision       storage.AuthorizationDecisionRow
	Approval       *storage.ApprovalRequestRow
	Baseline       *storage.AuthorizationBaselineRow
	Plan           *storage.ExecutionPlanRow
	PlanStep       *storage.ExecutionPlanStepRow
	ToolSpec       tools.Spec
	ToolEntry      tools.ExternalEntry
	DecisionResult string
	Err            *status.Error
}

func (g *authorizationGuard) now() time.Time {
	return time.Now().UTC()
}

func authorizationExpiresAt(baseline storage.AuthorizationBaselineRow, now time.Time) string {
	expiry := now.Add(authorizationDecisionTTL)
	if text := strings.TrimSpace(baseline.ExpiresAt); text != "" {
		if parsed, err := time.Parse(time.RFC3339Nano, text); err == nil && parsed.Before(expiry) {
			expiry = parsed
		}
	}
	return expiry.UTC().Format(time.RFC3339)
}

func normalizedTarget(raw string) string {
	text := strings.TrimSpace(raw)
	if text == "" {
		return ""
	}
	if strings.Contains(text, "://") {
		if parsed, err := url.Parse(text); err == nil {
			host := parsed.Hostname()
			if host != "" {
				return strings.TrimSuffix(strings.ToLower(host), ".")
			}
		}
	}
	// host:port 形式只在明确可解析时剥端口；IPv6 保留方括号内地址。
	if host, _, err := net.SplitHostPort(text); err == nil && host != "" {
		text = host
	}
	text = strings.Trim(text, "[]")
	return strings.TrimSuffix(strings.ToLower(strings.TrimSpace(text)), ".")
}

func targetInScope(rawTarget string, allowedTargets []string) bool {
	target := normalizedTarget(rawTarget)
	if target == "" {
		return false
	}
	targetIP := net.ParseIP(target)
	var targetNet *net.IPNet
	if _, parsedNet, err := net.ParseCIDR(target); err == nil {
		targetNet = parsedNet
	}
	for _, rawAllowed := range allowedTargets {
		allowed := strings.TrimSpace(strings.ToLower(rawAllowed))
		if allowed == "" {
			continue
		}
		if allowed == "*" {
			return true
		}
		if _, allowedNet, err := net.ParseCIDR(allowed); err == nil {
			if targetIP != nil && allowedNet.Contains(targetIP) {
				return true
			}
			if targetNet != nil {
				onesAllowed, bitsAllowed := allowedNet.Mask.Size()
				onesTarget, bitsTarget := targetNet.Mask.Size()
				if bitsAllowed == bitsTarget && onesAllowed <= onesTarget &&
					allowedNet.Contains(targetNet.IP) {
					return true
				}
			}
			continue
		}
		allowedHost := normalizedTarget(allowed)
		if allowedHost == "" {
			continue
		}
		if allowedHost == target || allowedHost == rawTarget {
			return true
		}
		if strings.HasPrefix(allowedHost, "*.") {
			suffix := strings.TrimPrefix(allowedHost, "*")
			if strings.HasSuffix(target, suffix) && target != strings.TrimPrefix(suffix, ".") {
				return true
			}
		}
	}
	return false
}

type portScope struct {
	unrestricted bool
	allowed      map[int]bool
}

func parsePortScope(raw string) (portScope, error) {
	text := strings.TrimSpace(raw)
	if text == "" || text == "*" {
		return portScope{unrestricted: true}, nil
	}
	ports, err := executor.ParsePortSpec(text)
	if err != nil {
		return portScope{}, fmt.Errorf("允许端口写法不合法: %w", err)
	}
	if len(ports) == 0 {
		return portScope{unrestricted: true}, nil
	}
	set := make(map[int]bool, len(ports))
	for _, p := range ports {
		set[p] = true
	}
	return portScope{allowed: set}, nil
}

func effectivePortsForScope(
	ctx context.Context, store *storage.Store, tx *sql.Tx,
	spec tools.Spec, rawPorts []int, rawTarget string,
) ([]int, error) {
	if spec.FullPorts {
		all := make([]int, 65535)
		for i := range all {
			all[i] = i + 1
		}
		return all, nil
	}
	if len(rawPorts) > 0 {
		return rawPorts, nil
	}
	switch spec.Kind {
	case tools.KindPortScan:
		raw, _, err := store.SettingValueTx(ctx, tx, executor.SettingKeyPortsDefault)
		if err != nil {
			return nil, err
		}
		text := strings.TrimSpace(raw)
		if text == "" {
			text = executor.DefaultPortsSpec
		}
		ports, perr := executor.ParsePortSpec(text)
		if perr != nil {
			text = executor.DefaultPortsSpec
			ports, _ = executor.ParsePortSpec(text)
		}
		return ports, nil
	case tools.KindHTTPRequest:
		// HTTP 目标 URL 的端口由 URL 自身决定；未写端口按协议默认 80/443 校验。
		if parsed, err := url.Parse(strings.TrimSpace(rawTarget)); err == nil && parsed.Host != "" {
			if portText := parsed.Port(); portText != "" {
				if port, convErr := strconv.Atoi(portText); convErr == nil {
					return []int{port}, nil
				}
			}
			if strings.EqualFold(parsed.Scheme, "https") {
				return []int{443}, nil
			}
			return []int{80}, nil
		}
		return []int{}, nil
	case tools.KindHttpProbe, tools.KindFingerprint, tools.KindContentDiscover, tools.KindVulnScan:
		return []int{80, 443}, nil
	default:
		return []int{}, nil
	}
}

func portsInScope(ports []int, scope portScope) bool {
	if scope.unrestricted {
		return true
	}
	for _, p := range ports {
		if !scope.allowed[p] {
			return false
		}
	}
	return true
}

func safeScopeTarget(raw string) string {
	text := strings.TrimSpace(raw)
	if strings.Contains(text, "://") {
		if parsed, err := url.Parse(text); err == nil {
			parsed.User = nil
			parsed.RawQuery = ""
			parsed.Fragment = ""
			return parsed.String()
		}
	}
	return clipText(text, 200)
}

func decisionOriginSummary(origin storage.TaskOriginRow) string {
	if origin.Channel == "" {
		return "{}"
	}
	raw, _ := json.Marshal(map[string]string{
		"channel":    origin.Channel,
		"root_ref":   origin.RootRef,
		"parent_ref": origin.ParentRef,
		"item_ref":   origin.ItemRef,
		"label":      clipText(origin.Label, 120),
	})
	return string(raw)
}

func approvalScopeSnapshot(
	baseline storage.AuthorizationBaselineRow, spec tools.Spec,
	t storage.TaskRow, action, toolVersion, expiresAt string,
	plan *storage.ExecutionPlanRow, step *storage.ExecutionPlanStepRow,
) string {
	payload := map[string]any{
		"action":           action,
		"target":           safeScopeTarget(t.Target),
		"ports":            t.Ports,
		"tool_id":          t.Tool,
		"tool_name":        spec.DisplayName,
		"tool_version":     toolVersion,
		"risk_level":       spec.RiskLevel,
		"spec_hash":        t.SpecHash,
		"baseline_version": baseline.Version,
		"budget_json":      baseline.BudgetJSON,
		"approval_expires": expiresAt,
	}
	if plan != nil && step != nil {
		payload["plan_version_id"] = plan.ID
		payload["plan_key"] = plan.PlanKey
		payload["plan_version"] = plan.Version
		payload["plan_content_hash"] = plan.ContentHash
		payload["plan_step_id"] = step.ID
		payload["step_key"] = step.StepKey
		payload["step_no"] = step.StepNo
		payload["plan_step_spec_hash"] = step.SpecHash
	}
	raw, _ := json.Marshal(payload)
	return string(raw)
}

func nonEmptyTime(value string) (time.Time, bool) {
	text := strings.TrimSpace(value)
	if text == "" {
		return time.Time{}, false
	}
	parsed, err := time.Parse(time.RFC3339Nano, text)
	if err != nil {
		return time.Time{}, false
	}
	return parsed.UTC(), true
}

func checkBaselineWindow(
	base storage.AuthorizationBaselineRow, now time.Time,
) (string, string) {
	if raw := strings.TrimSpace(base.NotBefore); raw != "" {
		notBefore, ok := nonEmptyTime(raw)
		if !ok {
			return "baseline_invalid_time", "授权基线生效时间不可解析"
		}
		if now.Before(notBefore) {
			return "baseline_not_yet_valid",
				fmt.Sprintf("项目授权基线 v%d 尚未生效", base.Version)
		}
	}
	if raw := strings.TrimSpace(base.ExpiresAt); raw != "" {
		expiresAt, ok := nonEmptyTime(raw)
		if !ok {
			return "baseline_invalid_time", "授权基线到期时间不可解析"
		}
		if !now.Before(expiresAt) {
			return "baseline_expired",
				fmt.Sprintf("项目授权基线 v%d 已过期", base.Version)
		}
	}
	return "", ""
}

func checkDecisionExpiry(
	decision storage.AuthorizationDecisionRow, now time.Time,
) (string, string) {
	if raw := strings.TrimSpace(decision.ExpiresAt); raw != "" {
		expiresAt, ok := nonEmptyTime(raw)
		if !ok {
			return "decision_invalid_time", "授权决定有效期不可解析"
		}
		if !now.Before(expiresAt) {
			return "decision_expired", "授权决定已过期，请派生新尝试重新授权"
		}
	}
	return "", ""
}

func dedupeStrings(values []string) []string {
	seen := map[string]bool{}
	out := make([]string, 0, len(values))
	for _, value := range values {
		trimmed := strings.TrimSpace(value)
		if trimmed == "" || seen[trimmed] {
			continue
		}
		seen[trimmed] = true
		out = append(out, trimmed)
	}
	sort.Strings(out)
	return out
}

func containsFold(items []string, wanted string) bool {
	for _, item := range items {
		if strings.EqualFold(strings.TrimSpace(item), strings.TrimSpace(wanted)) {
			return true
		}
	}
	return false
}

func buildDecisionRow(
	candidate storage.TaskRow, action, actor, specHash string,
	baseline *storage.AuthorizationBaselineRow, spec tools.Spec, entry tools.ExternalEntry,
	decisionValue, reasonCode, reasonMessage, expiresAt string, now time.Time,
) storage.AuthorizationDecisionRow {
	groupID := candidate.AttemptGroupID
	if groupID == "" {
		groupID = candidate.ID
	}
	attemptNo := candidate.AttemptNo
	if attemptNo <= 0 {
		attemptNo = 1
	}
	row := storage.AuthorizationDecisionRow{
		ID:             uuid.NewString(),
		ProjectID:      candidate.ProjectID,
		TaskID:         candidate.ID,
		AttemptGroupID: groupID,
		AttemptNo:      attemptNo,
		Action:         action,
		TriggerKind:    candidate.TriggerKind,
		ToolID:         candidate.Tool,
		RiskLevel:      spec.RiskLevel,
		Target:         safeScopeTarget(candidate.Target),
		Ports:          append([]int{}, candidate.Ports...),
		SpecHash:       specHash,
		OriginSummary:  decisionOriginSummary(candidate.Origin),
		Decision:       decisionValue,
		ReasonCode:     reasonCode,
		ReasonMessage:  reasonMessage,
		ExpiresAt:      expiresAt,
		CreatedBy:      actor,
		CreatedAt:      now.UTC().Format(time.RFC3339),
		PlanRef:        candidate.PlanVersionID,
		StepRef:        candidate.PlanStepID,
	}
	if baseline != nil {
		row.BaselineID = baseline.ID
		row.BaselineVersion = baseline.Version
	}
	if spec.Name != "" {
		row.ToolVersion = tools.Version(spec, entry)
		row.ToolFingerprint = tools.Fingerprint(spec, entry)
	}
	return row
}

// evaluateNewAttemptTx 在调用方写事务内评估新尝试（首次提交/重试/重新执行/自动重试）。
// 只读策略与计数，不落库；调用方根据 Decision 决定是否建任务并写决定/审批。
func (g *authorizationGuard) evaluateNewAttemptTx(
	ctx context.Context, tx *sql.Tx, candidate storage.TaskRow,
	action, actor string, now time.Time,
) authorizationEvaluation {
	var eval authorizationEvaluation
	eval.DecisionResult = storage.DecisionDenied
	specHash := candidate.SpecHash
	if specHash == "" {
		specHash = task.SpecHash(
			candidate.ProjectID, candidate.Type, candidate.Tool,
			candidate.Target, candidate.Ports, candidate.Config,
		)
	}
	deny := func(
		baseline *storage.AuthorizationBaselineRow, spec tools.Spec, entry tools.ExternalEntry,
		code, message string, err *status.Error,
	) authorizationEvaluation {
		eval.Decision = buildDecisionRow(
			candidate, action, actor, specHash, baseline, spec, entry,
			storage.DecisionDenied, code, message,
			now.UTC().Format(time.RFC3339), now,
		)
		eval.Baseline = baseline
		eval.ToolSpec = spec
		eval.ToolEntry = entry
		eval.Err = err
		return eval
	}

	projectStatus, perr := g.store.ProjectStatusTx(ctx, tx, candidate.ProjectID)
	if perr != nil {
		eval.Err = status.Internal("读取项目状态失败: %v", perr)
		return eval
	}
	if projectStatus == "archived" {
		return deny(nil, tools.Spec{}, tools.ExternalEntry{},
			"project_archived", "项目已归档，不能执行任务",
			status.ProjectArchived(candidate.ProjectID, "创建任务"))
	}

	spec, entry, terr := resolveToolSpecTx(ctx, g.store, tx, candidate.Tool, "创建任务")
	if terr != nil {
		return deny(nil, tools.Spec{}, tools.ExternalEntry{},
			"tool_unavailable", terr.Message, terr)
	}

	baseline, berr := g.store.GetActiveAuthorizationBaselineTx(ctx, tx, candidate.ProjectID)
	if berr != nil {
		code := "missing_baseline"
		message := "项目没有有效授权基线，请先在任务中心配置项目授权基线"
		if latest, lerr := g.store.GetLatestAuthorizationBaselineTx(ctx, tx, candidate.ProjectID); lerr == nil {
			switch latest.Status {
			case storage.BaselineStatusRevoked:
				code = "baseline_revoked"
				message = fmt.Sprintf("项目授权基线 v%d 已撤销，请重新配置授权基线", latest.Version)
			case storage.BaselineStatusExpired:
				code = "baseline_expired"
				message = fmt.Sprintf("项目授权基线 v%d 已过期，请重新配置授权基线", latest.Version)
			case storage.BaselineStatusSuperseded:
				code = "baseline_superseded"
				message = "项目授权基线已被替代，请确认当前有效基线"
			}
		}
		return deny(nil, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}

	if effective := storage.EffectiveBaselineStatus(baseline, now); effective != storage.BaselineStatusActive {
		code := "baseline_" + effective
		message := fmt.Sprintf("项目授权基线 v%d 当前状态为 %s，不能执行", baseline.Version, effective)
		return deny(&baseline, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}
	if code, message := checkBaselineWindow(baseline, now); code != "" {
		return deny(&baseline, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}
	planRow, planStep, planCode, planMessage := g.validatePlanBindingTx(
		ctx, tx, candidate.ProjectID,
		candidate.PlanVersionID, candidate.PlanStepID,
		candidate.Tool, candidate.Target, candidate.Ports,
		candidate.Type, specHash, baseline, now,
	)
	if planCode != "" {
		return deny(&baseline, spec, entry, planCode, planMessage,
			status.AuthorizationDenied(planCode, "%s", planMessage))
	}
	eval.Plan = planRow
	eval.PlanStep = planStep
	if !containsFold(baseline.AllowedActions, action) {
		code := "action_not_allowed"
		message := fmt.Sprintf("授权基线 v%d 不允许执行动作「%s」", baseline.Version, action)
		return deny(&baseline, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}
	if !targetInScope(candidate.Target, baseline.AllowedTargets) {
		code := "target_out_of_scope"
		message := fmt.Sprintf("目标「%s」不在授权基线 v%d 的允许范围内", safeScopeTarget(candidate.Target), baseline.Version)
		return deny(&baseline, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}

	portScope, perr := parsePortScope(baseline.AllowedPorts)
	if perr != nil {
		code := "invalid_port_policy"
		return deny(&baseline, spec, entry, code, perr.Error(),
			status.AuthorizationDenied(code, "授权基线端口范围不可用：%v", perr))
	}
	effectivePorts, eperr := effectivePortsForScope(
		ctx, g.store, tx, spec, candidate.Ports, candidate.Target,
	)
	if eperr != nil {
		eval.Err = status.Internal("解析任务授权端口失败: %v", eperr)
		return eval
	}
	if !portsInScope(effectivePorts, portScope) {
		code := "port_out_of_scope"
		message := fmt.Sprintf("任务端口超出授权基线 v%d 的允许端口范围", baseline.Version)
		return deny(&baseline, spec, entry, code, message,
			status.AuthorizationDenied(code, "%s", message))
	}

	budget, budgetErr := storage.ParseAuthorizationBudget(baseline.BudgetJSON)
	if budgetErr != nil {
		code := "invalid_budget_policy"
		return deny(&baseline, spec, entry, code, budgetErr.Error(),
			status.AuthorizationDenied(code, "%s", budgetErr.Error()))
	}
	if budget.MaxTasks > 0 {
		count, cerr := g.store.CountAcceptedDecisionsForBaselineTx(ctx, tx, baseline.ID)
		if cerr != nil {
			eval.Err = status.Internal("统计授权预算失败: %v", cerr)
			return eval
		}
		if count >= budget.MaxTasks {
			code := "budget_exceeded"
			message := fmt.Sprintf("已达到授权基线 v%d 的任务预算上限（%d）", baseline.Version, budget.MaxTasks)
			return deny(&baseline, spec, entry, code, message,
				status.AuthorizationDenied(code, "%s", message))
		}
	}
	if action != storage.AuthorizationActionStart && budget.MaxAttempts > 0 {
		groupID := candidate.AttemptGroupID
		if groupID == "" {
			groupID = candidate.ID
		}
		count, cerr := g.store.CountAttemptsForGroupTx(ctx, tx, groupID)
		if cerr != nil {
			eval.Err = status.Internal("统计尝试预算失败: %v", cerr)
			return eval
		}
		if count >= budget.MaxAttempts {
			code := "budget_exceeded"
			message := fmt.Sprintf("已达到授权基线 v%d 的同组尝试预算上限（%d）", baseline.Version, budget.MaxAttempts)
			return deny(&baseline, spec, entry, code, message,
				status.AuthorizationDenied(code, "%s", message))
		}
	}

	decisionValue := storage.DecisionAllowed
	reasonCode := "allowed"
	reasonMessage := fmt.Sprintf("在项目授权基线 v%d 范围内", baseline.Version)
	if containsFold(baseline.ApprovalRequiredRisks, spec.RiskLevel) {
		decisionValue = storage.DecisionApprovalRequired
		reasonCode = "risk_approval_required"
		reasonMessage = fmt.Sprintf("工具风险等级「%s」需要人工审批", spec.RiskLevel)
	}
	expiresAt := authorizationExpiresAt(baseline, now)
	row := buildDecisionRow(
		candidate, action, actor, specHash, &baseline, spec, entry,
		decisionValue, reasonCode, reasonMessage, expiresAt, now,
	)
	eval.Decision = row
	eval.Baseline = &baseline
	eval.ToolSpec = spec
	eval.ToolEntry = entry
	eval.DecisionResult = decisionValue
	if decisionValue == storage.DecisionApprovalRequired {
		approval := &storage.ApprovalRequestRow{
			ID:             uuid.NewString(),
			ProjectID:      candidate.ProjectID,
			DecisionID:     row.ID,
			TaskID:         candidate.ID,
			AttemptGroupID: row.AttemptGroupID,
			AttemptNo:      row.AttemptNo,
			SpecHash:       row.SpecHash,
			ScopeSnapshot: approvalScopeSnapshot(
				baseline, spec, candidate, action, row.ToolVersion, expiresAt,
				planRow, planStep,
			),
			Status:      storage.ApprovalPending,
			RequestedBy: actor,
			RequestedAt: row.CreatedAt,
			ExpiresAt:   expiresAt,
		}
		eval.Approval = approval
	}
	return eval
}

func authorizationStaleError(code, message string) *status.Error {
	return status.AuthorizationStale(code, "%s", message)
}

func (g *authorizationGuard) effectiveSpecHash(t storage.TaskRow) string {
	return effectiveTaskSpecHash(t)
}

func effectiveTaskSpecHash(t storage.TaskRow) string {
	if strings.TrimSpace(t.SpecHash) != "" {
		return t.SpecHash
	}
	return task.SpecHash(t.ProjectID, t.Type, t.Tool, t.Target, t.Ports, t.Config)
}

func (g *authorizationGuard) readExternalToolsSetting(
	ctx context.Context, tx *sql.Tx,
) (string, error) {
	if tx != nil {
		raw, _, err := g.store.SettingValueTx(ctx, tx, tools.ExternalSettingKey)
		return raw, err
	}
	value, serr := g.store.GetSetting(ctx, tools.ExternalSettingKey)
	if serr != nil {
		if serr.Code == status.CodeNotFound {
			return "", nil
		}
		return "", serr
	}
	return value.Value, nil
}

// AuthorizeStartTx 实现 executor.ExecutionAuthorizationGuard：
// 在任务转 running 的同一写事务中完成授权复核、审批一次性消费与状态迁移。
func (g *authorizationGuard) AuthorizeStartTx(
	ctx context.Context, tx *sql.Tx, taskID string,
) (bool, *status.Error) {
	now := g.now()
	fresh, gerr := g.store.GetTaskTx(ctx, tx, taskID)
	if gerr != nil {
		return false, gerr
	}
	if !task.Can(fresh.Status, task.ActionStart) {
		return false, status.InvalidArgument(
			"当前状态「%s」不支持「start」；可用操作：%s",
			fresh.Status, availableNames(task.AvailableActions(fresh.Status)))
	}
	projectStatus, perr := g.store.ProjectStatusTx(ctx, tx, fresh.ProjectID)
	if perr != nil {
		return false, status.Internal("读取项目状态失败: %v", perr)
	}
	if projectStatus == "archived" {
		return false, status.ProjectArchived(fresh.ProjectID, "开始执行任务")
	}

	spec, entry, terr := resolveToolSpecTx(ctx, g.store, tx, fresh.Tool, "开始执行任务")
	if terr != nil {
		return false, status.InvalidArgument(
			"工具「%s」不可用（未登记 / 已禁用 / 类型不支持），不能开始执行：%s",
			fresh.Tool, terr.Message,
		)
	}
	effectiveHash := g.effectiveSpecHash(fresh)
	currentFingerprint := tools.Fingerprint(spec, entry)
	startActor, _ := authorizationActorOf(fresh.Source)
	if startActor == "" {
		startActor = audit.ActorUser
	}

	// 历史 pending 任务升级前没有授权决定：在启动前重新生成新决定，而不是默认放行。
	if fresh.AuthorizationDecisionID == "" {
		eval := g.evaluateNewAttemptTx(
			ctx, tx, fresh, storage.AuthorizationActionStart, startActor, now,
		)
		if eval.Err != nil && eval.Decision.ID == "" {
			return false, eval.Err
		}
		if err := g.store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); err != nil {
			return false, status.Internal("写入授权决定失败: %v", err)
		}
		if eval.DecisionResult == storage.DecisionDenied {
			return true, eval.Err
		}
		if eval.Approval != nil {
			if err := g.store.CreateApprovalRequestTx(ctx, tx, *eval.Approval); err != nil {
				return false, status.Internal("写入审批单失败: %v", err)
			}
			if err := g.store.SetTaskAuthorizationLinksTx(
				ctx, tx, fresh.ID, eval.Decision.ID, eval.Approval.ID,
			); err != nil {
				return false, status.Internal("%s", err.Error())
			}
			return true, status.ApprovalRequired(
				"任务需要人工审批后才能开始执行；请在任务中心审批后重试开始")
		}
		if err := g.store.SetTaskAuthorizationLinksTx(
			ctx, tx, fresh.ID, eval.Decision.ID, "",
		); err != nil {
			return false, status.Internal("%s", err.Error())
		}
		ok, uerr := g.store.UpdateTaskStatusTx(
			ctx, tx, fresh.ID, fresh.Status, task.StatusRunning,
		)
		if uerr != nil {
			return false, status.Internal("更新任务状态失败: %v", uerr)
		}
		if !ok {
			return false, status.Conflict("任务状态刚被并发修改，请刷新后重试")
		}
		return false, nil
	}

	decision, derr := g.store.GetAuthorizationDecisionTx(
		ctx, tx, fresh.AuthorizationDecisionID,
	)
	if derr != nil {
		return false, authorizationStaleError(
			"decision_missing",
			"任务绑定的授权决定不存在，请派生新尝试重新授权",
		)
	}
	groupID := fresh.AttemptGroupID
	if groupID == "" {
		groupID = fresh.ID
	}
	switch {
	case decision.TaskID != fresh.ID:
		return false, authorizationStaleError(
			"decision_task_mismatch", "授权决定绑定的是其他任务，拒绝启动")
	case decision.AttemptGroupID != groupID:
		return false, authorizationStaleError(
			"decision_group_mismatch", "授权决定与当前尝试分组不一致，拒绝启动")
	case decision.AttemptNo != fresh.AttemptNo:
		return false, authorizationStaleError(
			"decision_attempt_mismatch", "授权决定与当前尝试序号不一致，拒绝启动")
	case decision.SpecHash == "" || decision.SpecHash != effectiveHash:
		return false, authorizationStaleError(
			"spec_hash_mismatch", "任务参数与授权决定摘要不一致，请派生新尝试重新授权")
	case decision.Target != "" && decision.Target != safeScopeTarget(fresh.Target):
		return false, authorizationStaleError(
			"target_mismatch", "任务目标与授权决定记录不一致，请派生新尝试重新授权")
	case decision.ToolID != "" && decision.ToolID != fresh.Tool:
		return false, authorizationStaleError(
			"tool_mismatch", "任务工具与授权决定不一致，拒绝启动")
	case decision.ToolFingerprint == "" || decision.ToolFingerprint != currentFingerprint:
		return false, authorizationStaleError(
			"tool_fingerprint_changed",
			"工具版本或能力指纹已变化，原授权决定失效，请派生新尝试重新授权",
		)
	}
	if code, message := checkDecisionExpiry(decision, now); code != "" {
		return false, authorizationStaleError(code, message)
	}
	if decision.Decision == storage.DecisionDenied {
		return false, status.AuthorizationDenied(
			decision.ReasonCode, "%s", firstNonEmptyText(decision.ReasonMessage, "授权决定为拒绝"))
	}

	activeBaseline, berr := g.store.GetActiveAuthorizationBaselineTx(
		ctx, tx, fresh.ProjectID,
	)
	if berr != nil {
		return false, authorizationStaleError(
			"baseline_missing", "项目当前没有有效授权基线，请重新配置后派生新尝试")
	}
	if decision.BaselineID == "" || activeBaseline.ID != decision.BaselineID {
		return false, authorizationStaleError(
			"baseline_superseded", "授权基线已被新版本替代或撤销，请派生新尝试重新授权")
	}
	if effective := storage.EffectiveBaselineStatus(activeBaseline, now); effective != storage.BaselineStatusActive {
		return false, authorizationStaleError(
			"baseline_"+effective,
			fmt.Sprintf("授权基线当前状态为「%s」，不能开始执行", effective),
		)
	}
	if code, message := checkBaselineWindow(activeBaseline, now); code != "" {
		return false, authorizationStaleError(code, message)
	}
	if decision.PlanRef != fresh.PlanVersionID || decision.StepRef != fresh.PlanStepID {
		return false, authorizationStaleError(
			"plan_binding_mismatch", "任务计划绑定与授权决定不一致，拒绝启动")
	}
	planRow, planStep, planCode, planMessage := g.validatePlanBindingTx(
		ctx, tx, fresh.ProjectID, fresh.PlanVersionID, fresh.PlanStepID,
		fresh.Tool, fresh.Target, fresh.Ports, fresh.Type, effectiveHash,
		activeBaseline, now,
	)
	if planCode != "" {
		return false, authorizationStaleError(planCode, planMessage)
	}

	if decision.Decision == storage.DecisionApprovalRequired {
		if fresh.ApprovalRequestID == "" {
			return false, status.ApprovalInvalid(
				"需要审批的授权决定未绑定审批单，拒绝启动")
		}
		approval, aerr := g.store.GetApprovalRequestTx(ctx, tx, fresh.ApprovalRequestID)
		if aerr != nil {
			return false, status.ApprovalInvalid("审批单不存在，拒绝启动")
		}
		if approval.DecisionID != decision.ID || approval.TaskID != fresh.ID ||
			approval.AttemptGroupID != groupID || approval.AttemptNo != fresh.AttemptNo ||
			approval.SpecHash != effectiveHash {
			return false, status.ApprovalInvalid(
				"审批单绑定的任务、尝试或参数摘要与当前尝试不一致，拒绝启动")
		}
		if planRow != nil && planStep != nil &&
			!approvalScopeMatchesPlan(
				approval.ScopeSnapshot, *planRow, *planStep, activeBaseline.Version,
			) {
			return false, status.ApprovalInvalid(
				"审批单绑定的执行计划版本/步骤/摘要快照与当前计划不一致，拒绝启动")
		}
		statusValue := storage.EffectiveApprovalStatus(approval, now)
		switch statusValue {
		case storage.ApprovalPending:
			return false, status.ApprovalRequired("任务正在等待人工审批，审批通过后再开始执行")
		case storage.ApprovalApproved:
			consumed, cerr := g.store.ConsumeApprovalRequestTx(
				ctx, tx, approval.ID, startActor, now,
			)
			if cerr != nil {
				return false, status.Internal("消费审批单失败: %v", cerr)
			}
			if !consumed {
				return false, status.ApprovalInvalid(
					"审批单已被其他请求使用，请刷新后重试")
			}
		case storage.ApprovalRejected:
			return false, status.ApprovalInvalid("审批已被拒绝，不能开始执行")
		case storage.ApprovalExpired:
			return false, status.ApprovalInvalid("审批已过期，请派生新尝试重新授权")
		case storage.ApprovalRevoked:
			return false, status.ApprovalInvalid("审批已失效，请派生新尝试重新授权")
		case storage.ApprovalConsumed:
			return false, status.ApprovalInvalid("审批已使用，不可复用；请派生新尝试")
		default:
			return false, status.ApprovalInvalid("审批状态不可用：%s", statusValue)
		}
	}

	ok, uerr := g.store.UpdateTaskStatusTx(ctx, tx, fresh.ID, fresh.Status, task.StatusRunning)
	if uerr != nil {
		return false, status.Internal("更新任务状态失败: %v", uerr)
	}
	if !ok {
		return false, status.Conflict(
			"任务 %s 的状态刚刚被改成了别的（你看到的是 %s），请刷新后重试",
			fresh.ID, fresh.Status)
	}
	return false, nil
}

func firstNonEmptyText(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return value
		}
	}
	return ""
}

func authorizationActorOf(source string) (actor, from string) {
	switch source {
	case audit.SourceMCP:
		return audit.ActorMCPClient, audit.SourceMCP
	case audit.SourceAI:
		return audit.ActorAIAgent, audit.SourceAI
	case audit.SourceWorkflow:
		return audit.ActorUser, audit.SourceWorkflow
	case audit.SourceScheduler:
		return audit.ActorSystem, audit.SourceScheduler
	case audit.SourceUI:
		return audit.ActorUser, audit.SourceUI
	default:
		return audit.ActorUser, source
	}
}

// ValidateRuntime 在开始执行与进入新批次/循环项前复核授权仍然有效。
// 授权/审批/工具/基线任一事实变化都返回错误，由执行器记录 stop_requested 并取消。
func (g *authorizationGuard) ValidateRuntime(
	ctx context.Context, t storage.TaskRow,
) *status.Error {
	if t.AuthorizationDecisionID == "" {
		return authorizationStaleError("decision_missing", "任务缺少授权决定，拒绝继续派发")
	}
	now := g.now()
	decision, derr := g.store.GetAuthorizationDecision(ctx, t.AuthorizationDecisionID)
	if derr != nil {
		return authorizationStaleError("decision_missing", "授权决定不存在，停止后续派发")
	}
	groupID := t.AttemptGroupID
	if groupID == "" {
		groupID = t.ID
	}
	effectiveHash := g.effectiveSpecHash(t)
	if decision.TaskID != t.ID || decision.AttemptGroupID != groupID ||
		decision.AttemptNo != t.AttemptNo || decision.SpecHash == "" ||
		decision.SpecHash != effectiveHash ||
		(decision.Target != "" && decision.Target != safeScopeTarget(t.Target)) {
		return authorizationStaleError("decision_mismatch", "授权决定与当前尝试不一致，停止后续派发")
	}
	if code, message := checkDecisionExpiry(decision, now); code != "" {
		return authorizationStaleError(code, message)
	}
	if decision.Decision == storage.DecisionDenied {
		return status.AuthorizationDenied(decision.ReasonCode, "%s",
			firstNonEmptyText(decision.ReasonMessage, "授权决定为拒绝"))
	}
	base, berr := g.store.GetActiveAuthorizationBaseline(ctx, t.ProjectID)
	if berr != nil || base.ID != decision.BaselineID {
		return authorizationStaleError("baseline_superseded", "授权基线已失效或被替代，停止后续派发")
	}
	if effective := storage.EffectiveBaselineStatus(base, now); effective != storage.BaselineStatusActive {
		return authorizationStaleError("baseline_"+effective, "授权基线已失效，停止后续派发")
	}
	if code, message := checkBaselineWindow(base, now); code != "" {
		return authorizationStaleError(code, message)
	}
	if planErr := g.validateRuntimePlan(ctx, t, decision, base, now); planErr != nil {
		return planErr
	}
	proj, perr := g.store.GetProject(ctx, t.ProjectID)
	if perr != nil {
		return authorizationStaleError("project_unavailable", "项目状态不可读取，停止后续派发")
	}
	if proj.Status == "archived" {
		return authorizationStaleError("project_archived", "项目已归档，停止后续派发")
	}
	raw, rerr := g.readExternalToolsSetting(ctx, nil)
	if rerr != nil {
		return authorizationStaleError("tool_policy_unreadable", "读取工具策略失败，停止后续派发")
	}
	spec, entry, verdict := tools.Resolve(raw, t.Tool)
	if verdict != tools.VerdictOK {
		return authorizationStaleError("tool_unavailable", "工具已不可用，停止后续派发")
	}
	if decision.ToolFingerprint == "" ||
		decision.ToolFingerprint != tools.Fingerprint(spec, entry) {
		return authorizationStaleError("tool_fingerprint_changed", "工具版本或能力指纹已变化，停止后续派发")
	}
	if t.ApprovalRequestID != "" {
		approval, aerr := g.store.GetApprovalRequest(ctx, t.ApprovalRequestID)
		if aerr != nil {
			return status.ApprovalInvalid("审批单不存在，停止后续派发")
		}
		if decision.Decision == storage.DecisionApprovalRequired &&
			approval.Status != storage.ApprovalConsumed {
			return status.ApprovalInvalid("审批未处于已消费状态，停止后续派发")
		}
		switch storage.EffectiveApprovalStatus(approval, now) {
		case storage.ApprovalRevoked, storage.ApprovalRejected, storage.ApprovalExpired:
			return status.ApprovalInvalid("审批已失效，停止后续派发")
		}
	}
	return nil
}

func (g *authorizationGuard) RecordStopRequested(
	ctx context.Context, taskID, reason string,
) error {
	return g.store.WithWriteTx(context.WithoutCancel(ctx), func(tx *sql.Tx) error {
		_, err := g.store.MarkTaskStopRequestedTx(
			context.WithoutCancel(ctx), tx, taskID, clipText(reason, 300), g.now(),
		)
		return err
	})
}

func (g *authorizationGuard) RecordStopUnconfirmed(
	ctx context.Context, taskID, reason string,
) error {
	return g.store.WithWriteTx(context.WithoutCancel(ctx), func(tx *sql.Tx) error {
		return g.store.MarkTaskStopUnconfirmedTx(
			context.WithoutCancel(ctx), tx, taskID, clipText(reason, 300), g.now(),
		)
	})
}
