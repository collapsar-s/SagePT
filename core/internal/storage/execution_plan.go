package storage

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/task"
)

const (
	PlanStatusDraft           = "draft"
	PlanStatusPendingApproval = "pending_approval"
	PlanStatusApproved        = "approved"
	PlanStatusRejected        = "rejected"
	PlanStatusSuperseded      = "superseded"
	PlanStatusRevoked         = "revoked"
	PlanStatusExpired         = "expired"
)

const (
	PlanReviewSubmitted  = "submitted"
	PlanReviewApproved   = "approved"
	PlanReviewRejected   = "rejected"
	PlanReviewRevoked    = "revoked"
	PlanReviewExpired    = "expired"
	PlanReviewSuperseded = "superseded"
)

type ExecutionPlanRow struct {
	ID              string
	PlanKey         string
	ProjectID       string
	Version         int
	Status          string
	Title           string
	Goal            string
	Description     string
	BaselineID      string
	BaselineVersion int
	ContentHash     string
	BudgetJSON      string
	CreatedBy       string
	CreatedAt       string
	SubmittedBy     string
	SubmittedAt     string
	DecidedBy       string
	DecidedAt       string
	DecisionReason  string
	ExpiresAt       string
	SupersededBy    string
	RevokedBy       string
	RevokedAt       string
	RevokeReason    string
	StepCount       int
}

type ExecutionPlanStepRow struct {
	ID              string
	PlanID          string
	StepKey         string
	StepNo          int
	Title           string
	Action          string
	ToolID          string
	Target          string
	Ports           []int
	ParamsJSON      string
	SpecHash        string
	RiskLevel       string
	ExpectedOutputs string
	DependsOn       string
	StopCondition   string
	ContentHash     string
	CreatedAt       string
}

type ExecutionPlanReviewRow struct {
	ID        string
	PlanID    string
	Action    string
	Actor     string
	Reason    string
	CreatedAt string
}

type ExecutionPlanFilter struct {
	ProjectID string
	PlanKey   string
	Status    string
	Keyword   string
	Limit     int
}

// EffectiveExecutionPlanStatus 将到期事实折算成展示/裁决状态。
func EffectiveExecutionPlanStatus(row ExecutionPlanRow, now time.Time) string {
	return EffectiveExecutionPlanStatusFromFields(row.Status, row.ExpiresAt, now)
}

func EffectiveExecutionPlanStatusFromFields(status, expiresAt string, now time.Time) string {
	if status == PlanStatusApproved || status == PlanStatusPendingApproval {
		if strings.TrimSpace(expiresAt) != "" {
			expires, ok := parseStoredTime(expiresAt)
			if !ok || !now.Before(expires) {
				return PlanStatusExpired
			}
		}
	}
	return status
}

func sortedUniquePorts(ports []int) []int {
	out := append([]int(nil), ports...)
	sort.Ints(out)
	deduped := out[:0]
	for _, p := range out {
		if len(deduped) == 0 || deduped[len(deduped)-1] != p {
			deduped = append(deduped, p)
		}
	}
	if deduped == nil {
		return []int{}
	}
	return deduped
}

func clipPlanText(s string, max int) string {
	trimmed := strings.TrimSpace(s)
	runes := []rune(trimmed)
	if len(runes) <= max {
		return trimmed
	}
	return string(runes[:max])
}

func encodeStepPorts(ports []int) string {
	raw, _ := json.Marshal(sortedUniquePorts(ports))
	return string(raw)
}

func decodeStepPorts(raw string) ([]int, error) {
	if strings.TrimSpace(raw) == "" {
		return []int{}, nil
	}
	var ports []int
	if err := json.Unmarshal([]byte(raw), &ports); err != nil {
		return nil, fmt.Errorf("计划步骤端口不是合法 JSON 数组: %w", err)
	}
	return sortedUniquePorts(ports), nil
}

func stepCanonicalFields(step ExecutionPlanStepRow) (map[string]any, error) {
	params, err := task.CanonicalJSON(step.ParamsJSON, map[string]any{})
	if err != nil {
		return nil, fmt.Errorf("步骤参数不是合法 JSON: %w", err)
	}
	expected, err := task.CanonicalJSON(step.ExpectedOutputs, []any{})
	if err != nil {
		return nil, fmt.Errorf("步骤预期产出不是合法 JSON: %w", err)
	}
	depends, err := task.CanonicalJSON(step.DependsOn, []any{})
	if err != nil {
		return nil, fmt.Errorf("步骤依赖不是合法 JSON: %w", err)
	}
	return map[string]any{
		"step_key":         strings.TrimSpace(step.StepKey),
		"step_no":          step.StepNo,
		"title":            strings.TrimSpace(step.Title),
		"action":           strings.TrimSpace(step.Action),
		"tool_id":          strings.TrimSpace(step.ToolID),
		"target":           strings.TrimSpace(step.Target),
		"ports":            sortedUniquePorts(step.Ports),
		"params_json":      params,
		"risk_level":       strings.ToLower(strings.TrimSpace(step.RiskLevel)),
		"expected_outputs": expected,
		"depends_on":       depends,
		"stop_condition":   strings.TrimSpace(step.StopCondition),
	}, nil
}

func ExecutionPlanStepSpecHash(projectID string, step ExecutionPlanStepRow) string {
	return task.SpecHash(
		projectID, step.Action, step.ToolID, step.Target, step.Ports, step.ParamsJSON,
	)
}

func ComputeExecutionPlanStepContentHash(projectID string, step ExecutionPlanStepRow) (string, error) {
	fields, err := stepCanonicalFields(step)
	if err != nil {
		return "", err
	}
	fields["spec_hash"] = ExecutionPlanStepSpecHash(projectID, step)
	raw, err := json.Marshal(fields)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

func ComputeExecutionPlanContentHash(
	plan ExecutionPlanRow, steps []ExecutionPlanStepRow,
) (string, error) {
	budget, err := task.CanonicalJSON(plan.BudgetJSON, map[string]any{})
	if err != nil {
		return "", fmt.Errorf("计划预算不是合法 JSON: %w", err)
	}
	normalizedSteps := make([]map[string]any, 0, len(steps))
	ordered := append([]ExecutionPlanStepRow(nil), steps...)
	sort.SliceStable(ordered, func(i, j int) bool {
		if ordered[i].StepNo == ordered[j].StepNo {
			return ordered[i].StepKey < ordered[j].StepKey
		}
		return ordered[i].StepNo < ordered[j].StepNo
	})
	for _, step := range ordered {
		fields, ferr := stepCanonicalFields(step)
		if ferr != nil {
			return "", ferr
		}
		fields["spec_hash"] = ExecutionPlanStepSpecHash(plan.ProjectID, step)
		stepsHash, herr := ComputeExecutionPlanStepContentHash(plan.ProjectID, step)
		if herr != nil {
			return "", herr
		}
		fields["content_hash"] = stepsHash
		normalizedSteps = append(normalizedSteps, fields)
	}
	payload := map[string]any{
		"plan_key":         strings.TrimSpace(plan.PlanKey),
		"project_id":       strings.TrimSpace(plan.ProjectID),
		"title":            strings.TrimSpace(plan.Title),
		"goal":             strings.TrimSpace(plan.Goal),
		"description":      strings.TrimSpace(plan.Description),
		"baseline_id":      strings.TrimSpace(plan.BaselineID),
		"baseline_version": plan.BaselineVersion,
		"budget_json":      budget,
		"expires_at":       strings.TrimSpace(plan.ExpiresAt),
		"steps":            normalizedSteps,
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:]), nil
}

// VerifyExecutionPlanIntegrity 从库中字段重算步骤/计划摘要，发现篡改即报错。
func VerifyExecutionPlanIntegrity(plan ExecutionPlanRow, steps []ExecutionPlanStepRow) error {
	if len(steps) == 0 {
		return fmt.Errorf("执行计划没有步骤")
	}
	for _, step := range steps {
		if step.PlanID != plan.ID {
			return fmt.Errorf("步骤 %s 不属于计划 %s", step.ID, plan.ID)
		}
		specHash := ExecutionPlanStepSpecHash(plan.ProjectID, step)
		if specHash != step.SpecHash {
			return fmt.Errorf("步骤 %s 参数摘要与声明不一致", step.StepKey)
		}
		contentHash, err := ComputeExecutionPlanStepContentHash(plan.ProjectID, step)
		if err != nil {
			return err
		}
		if contentHash != step.ContentHash {
			return fmt.Errorf("步骤 %s 内容摘要与声明不一致", step.StepKey)
		}
	}
	planHash, err := ComputeExecutionPlanContentHash(plan, steps)
	if err != nil {
		return err
	}
	if planHash != plan.ContentHash {
		return fmt.Errorf("执行计划内容摘要与步骤声明不一致")
	}
	return nil
}

const executionPlanSelect = `SELECT id, plan_key, project_id, version, status,
	title, goal, description, baseline_id, baseline_version, content_hash,
	budget_json, created_by, created_at, submitted_by, submitted_at,
	decided_by, decided_at, decision_reason, expires_at, superseded_by,
	revoked_by, revoked_at, revoke_reason,
	(SELECT COUNT(*) FROM execution_plan_steps s WHERE s.plan_id = execution_plans.id)
	FROM execution_plans`

func scanExecutionPlan(r rowScanner) (ExecutionPlanRow, error) {
	var row ExecutionPlanRow
	err := r.Scan(
		&row.ID, &row.PlanKey, &row.ProjectID, &row.Version, &row.Status,
		&row.Title, &row.Goal, &row.Description, &row.BaselineID,
		&row.BaselineVersion, &row.ContentHash, &row.BudgetJSON,
		&row.CreatedBy, &row.CreatedAt, &row.SubmittedBy, &row.SubmittedAt,
		&row.DecidedBy, &row.DecidedAt, &row.DecisionReason, &row.ExpiresAt,
		&row.SupersededBy, &row.RevokedBy, &row.RevokedAt, &row.RevokeReason,
		&row.StepCount,
	)
	return row, err
}

func (s *Store) GetExecutionPlan(ctx context.Context, id string) (ExecutionPlanRow, *status.Error) {
	return getExecutionPlanFrom(s.reader, ctx, id)
}

func (s *Store) GetExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id string,
) (ExecutionPlanRow, *status.Error) {
	return getExecutionPlanFrom(tx, ctx, id)
}

func getExecutionPlanFrom(
	q interface {
		QueryRowContext(context.Context, string, ...any) *sql.Row
	},
	ctx context.Context, id string,
) (ExecutionPlanRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return ExecutionPlanRow{}, serr
	}
	query := executionPlanSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row, err := scanExecutionPlan(q.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return ExecutionPlanRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return ExecutionPlanRow{}, status.NotFound("执行计划版本不存在：%s", id)
	}
	if err != nil {
		return ExecutionPlanRow{}, status.Internal("读取执行计划失败: %v", err)
	}
	return row, nil
}

func (s *Store) ListExecutionPlans(
	ctx context.Context, filter ExecutionPlanFilter,
) ([]ExecutionPlanRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, filter.ProjectID)
	if serr != nil {
		return nil, serr
	}
	filter.ProjectID = projectID
	where := []string{"1=1"}
	args := []any{}
	if id := strings.TrimSpace(filter.ProjectID); id != "" {
		where = append(where, "project_id = ?")
		args = append(args, id)
	}
	if key := strings.TrimSpace(filter.PlanKey); key != "" {
		where = append(where, "plan_key = ?")
		args = append(args, key)
	}
	if st := strings.TrimSpace(filter.Status); st != "" {
		where = append(where, "status = ?")
		args = append(args, st)
	}
	if kw := strings.TrimSpace(filter.Keyword); kw != "" {
		where = append(where, "(title LIKE ? OR goal LIKE ? OR plan_key LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like, like)
	}
	limit := filter.Limit
	if limit <= 0 || limit > 200 {
		limit = 100
	}
	args = append(args, limit)
	rows, err := s.reader.QueryContext(ctx,
		executionPlanSelect+` WHERE `+strings.Join(where, " AND ")+
			` ORDER BY created_at DESC, version DESC LIMIT ?`, args...)
	if err != nil {
		return nil, status.Internal("查询执行计划失败: %v", err)
	}
	defer rows.Close()
	out := []ExecutionPlanRow{}
	for rows.Next() {
		row, serr := scanExecutionPlan(rows)
		if serr != nil {
			return nil, status.Internal("解析执行计划失败: %v", serr)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历执行计划失败: %v", err)
	}
	return out, nil
}

const executionPlanStepSelect = `SELECT id, plan_id, step_key, step_no, title,
	action, tool_id, target, ports, params_json, spec_hash, risk_level,
	expected_outputs, depends_on, stop_condition, content_hash, created_at
	FROM execution_plan_steps`

func scanExecutionPlanStep(r rowScanner) (ExecutionPlanStepRow, error) {
	var (
		row      ExecutionPlanStepRow
		portsRaw string
	)
	err := r.Scan(
		&row.ID, &row.PlanID, &row.StepKey, &row.StepNo, &row.Title,
		&row.Action, &row.ToolID, &row.Target, &portsRaw, &row.ParamsJSON,
		&row.SpecHash, &row.RiskLevel, &row.ExpectedOutputs, &row.DependsOn,
		&row.StopCondition, &row.ContentHash, &row.CreatedAt,
	)
	if err != nil {
		return ExecutionPlanStepRow{}, err
	}
	row.Ports, err = decodeStepPorts(portsRaw)
	if err != nil {
		return ExecutionPlanStepRow{}, err
	}
	return row, nil
}

func (s *Store) ListExecutionPlanSteps(
	ctx context.Context, planID string,
) ([]ExecutionPlanStepRow, *status.Error) {
	return listExecutionPlanStepsFrom(s.reader, ctx, planID)
}

func (s *Store) ListExecutionPlanStepsTx(
	ctx context.Context, tx *sql.Tx, planID string,
) ([]ExecutionPlanStepRow, *status.Error) {
	return listExecutionPlanStepsFrom(tx, ctx, planID)
}

func listExecutionPlanStepsFrom(
	q interface {
		QueryContext(context.Context, string, ...any) (*sql.Rows, error)
	},
	ctx context.Context, planID string,
) ([]ExecutionPlanStepRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := executionPlanStepSelect + ` WHERE plan_id = ?`
	args := []any{planID}
	if projectID != "" {
		query += ` AND EXISTS (
			SELECT 1 FROM execution_plans p
			 WHERE p.id = execution_plan_steps.plan_id AND p.project_id = ?
		)`
		args = append(args, projectID)
	}
	query += ` ORDER BY step_no ASC, step_key ASC`
	rows, err := q.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.Internal("查询执行计划步骤失败: %v", err)
	}
	defer rows.Close()
	out := []ExecutionPlanStepRow{}
	for rows.Next() {
		row, serr := scanExecutionPlanStep(rows)
		if serr != nil {
			return nil, status.Internal("解析执行计划步骤失败: %v", serr)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历执行计划步骤失败: %v", err)
	}
	return out, nil
}

const executionPlanReviewSelect = `SELECT id, plan_id, action, actor, reason, created_at
	FROM execution_plan_reviews`

func (s *Store) ListExecutionPlanReviews(
	ctx context.Context, planID string,
) ([]ExecutionPlanReviewRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := executionPlanReviewSelect + ` WHERE plan_id = ?`
	args := []any{planID}
	if projectID != "" {
		query += ` AND EXISTS (
			SELECT 1 FROM execution_plans p
			 WHERE p.id = execution_plan_reviews.plan_id AND p.project_id = ?
		)`
		args = append(args, projectID)
	}
	query += ` ORDER BY created_at ASC, rowid ASC`
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.Internal("查询执行计划审批记录失败: %v", err)
	}
	defer rows.Close()
	out := []ExecutionPlanReviewRow{}
	for rows.Next() {
		var row ExecutionPlanReviewRow
		if err := rows.Scan(&row.ID, &row.PlanID, &row.Action, &row.Actor,
			&row.Reason, &row.CreatedAt); err != nil {
			return nil, status.Internal("解析执行计划审批记录失败: %v", err)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历执行计划审批记录失败: %v", err)
	}
	return out, nil
}

func (s *Store) CreateExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, plan ExecutionPlanRow,
	steps []ExecutionPlanStepRow,
) (ExecutionPlanRow, []ExecutionPlanStepRow, error) {
	plan.PlanKey = strings.TrimSpace(plan.PlanKey)
	plan.ProjectID = strings.TrimSpace(plan.ProjectID)
	scopedProject, serr := scopeProjectID(ctx, plan.ProjectID)
	if serr != nil {
		return ExecutionPlanRow{}, nil, serr
	}
	if scopedProject != "" {
		plan.ProjectID = scopedProject
	}
	plan.Title = strings.TrimSpace(plan.Title)
	if plan.ProjectID == "" {
		return ExecutionPlanRow{}, nil, fmt.Errorf("执行计划缺少项目编号")
	}
	if plan.Title == "" {
		return ExecutionPlanRow{}, nil, fmt.Errorf("执行计划标题不能为空")
	}
	if len(steps) == 0 {
		return ExecutionPlanRow{}, nil, fmt.Errorf("执行计划至少包含一个步骤")
	}
	now := time.Now().UTC().Format(time.RFC3339)
	if plan.ID == "" {
		plan.ID = uuid.NewString()
	}
	if plan.PlanKey == "" {
		plan.PlanKey = plan.ID
	}
	if plan.Status == "" {
		plan.Status = PlanStatusDraft
	}
	if plan.Status != PlanStatusDraft {
		return ExecutionPlanRow{}, nil, fmt.Errorf("新执行计划版本只能从 draft 开始")
	}
	if plan.CreatedAt == "" {
		plan.CreatedAt = now
	}
	if strings.TrimSpace(plan.BudgetJSON) == "" {
		plan.BudgetJSON = "{}"
	}
	budget, err := task.CanonicalJSON(plan.BudgetJSON, map[string]any{})
	if err != nil {
		return ExecutionPlanRow{}, nil, fmt.Errorf("执行计划预算不是合法 JSON: %w", err)
	}
	plan.BudgetJSON = budget

	var maxVersion int
	if err := tx.QueryRowContext(ctx, `
		SELECT COALESCE(MAX(version), 0) FROM execution_plans
		 WHERE project_id = ? AND plan_key = ?`,
		plan.ProjectID, plan.PlanKey).Scan(&maxVersion); err != nil {
		return ExecutionPlanRow{}, nil, fmt.Errorf("读取执行计划版本号失败: %w", err)
	}
	plan.Version = maxVersion + 1

	seenKeys := map[string]bool{}
	seenNos := map[int]bool{}
	prepared := make([]ExecutionPlanStepRow, 0, len(steps))
	for i, step := range steps {
		step.StepKey = strings.TrimSpace(step.StepKey)
		step.Action = strings.TrimSpace(step.Action)
		step.ToolID = strings.TrimSpace(step.ToolID)
		step.Target = strings.TrimSpace(step.Target)
		if step.StepKey == "" {
			return ExecutionPlanRow{}, nil, fmt.Errorf("第 %d 个步骤缺少 step_key", i+1)
		}
		if step.StepNo <= 0 {
			step.StepNo = i + 1
		}
		if seenKeys[step.StepKey] {
			return ExecutionPlanRow{}, nil, fmt.Errorf("步骤标识重复：%s", step.StepKey)
		}
		if seenNos[step.StepNo] {
			return ExecutionPlanRow{}, nil, fmt.Errorf("步骤序号重复：%d", step.StepNo)
		}
		seenKeys[step.StepKey] = true
		seenNos[step.StepNo] = true
		if step.Action == "" || step.ToolID == "" || step.Target == "" {
			return ExecutionPlanRow{}, nil, fmt.Errorf(
				"步骤 %s 必须填写 action / tool_id / target", step.StepKey)
		}
		params, perr := task.CanonicalJSON(step.ParamsJSON, map[string]any{})
		if perr != nil {
			return ExecutionPlanRow{}, nil, fmt.Errorf(
				"步骤 %s 参数不是合法 JSON: %w", step.StepKey, perr)
		}
		expected, eerr := task.CanonicalJSON(step.ExpectedOutputs, []any{})
		if eerr != nil {
			return ExecutionPlanRow{}, nil, fmt.Errorf(
				"步骤 %s 预期产出不是合法 JSON: %w", step.StepKey, eerr)
		}
		depends, derr := task.CanonicalJSON(step.DependsOn, []any{})
		if derr != nil {
			return ExecutionPlanRow{}, nil, fmt.Errorf(
				"步骤 %s 依赖不是合法 JSON: %w", step.StepKey, derr)
		}
		step.ID = uuid.NewString()
		step.PlanID = plan.ID
		step.ParamsJSON = params
		step.ExpectedOutputs = expected
		step.DependsOn = depends
		step.RiskLevel = strings.ToLower(strings.TrimSpace(step.RiskLevel))
		if step.RiskLevel == "" {
			step.RiskLevel = "low"
		}
		step.Ports = sortedUniquePorts(step.Ports)
		step.SpecHash = ExecutionPlanStepSpecHash(plan.ProjectID, step)
		step.ContentHash, err = ComputeExecutionPlanStepContentHash(plan.ProjectID, step)
		if err != nil {
			return ExecutionPlanRow{}, nil, err
		}
		if step.CreatedAt == "" {
			step.CreatedAt = now
		}
		prepared = append(prepared, step)
	}

	plan.ContentHash, err = ComputeExecutionPlanContentHash(plan, prepared)
	if err != nil {
		return ExecutionPlanRow{}, nil, err
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO execution_plans
		  (id, plan_key, project_id, version, status, title, goal, description,
		   baseline_id, baseline_version, content_hash, budget_json, created_by,
		   created_at, submitted_by, submitted_at, decided_by, decided_at,
		   decision_reason, expires_at, superseded_by, revoked_by, revoked_at,
		   revoke_reason)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', '', ?, '', '', '', '')`,
		plan.ID, plan.PlanKey, plan.ProjectID, plan.Version, plan.Status,
		plan.Title, plan.Goal, plan.Description, plan.BaselineID,
		plan.BaselineVersion, plan.ContentHash, plan.BudgetJSON,
		plan.CreatedBy, plan.CreatedAt, plan.ExpiresAt,
	); err != nil {
		return ExecutionPlanRow{}, nil, fmt.Errorf("写入执行计划失败: %w", err)
	}
	for _, step := range prepared {
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO execution_plan_steps
			  (id, plan_id, step_key, step_no, title, action, tool_id, target,
			   ports, params_json, spec_hash, risk_level, expected_outputs,
			   depends_on, stop_condition, content_hash, created_at)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
			step.ID, step.PlanID, step.StepKey, step.StepNo, step.Title,
			step.Action, step.ToolID, step.Target, encodeStepPorts(step.Ports),
			step.ParamsJSON, step.SpecHash, step.RiskLevel, step.ExpectedOutputs,
			step.DependsOn, step.StopCondition, step.ContentHash, step.CreatedAt,
		); err != nil {
			return ExecutionPlanRow{}, nil, fmt.Errorf("写入执行计划步骤失败: %w", err)
		}
	}
	plan.StepCount = len(prepared)
	return plan, prepared, nil
}

func appendExecutionPlanReviewTx(
	ctx context.Context, tx *sql.Tx, planID, action, actor, reason, createdAt string,
) error {
	_, err := tx.ExecContext(ctx, `
		INSERT INTO execution_plan_reviews (id, plan_id, action, actor, reason, created_at)
		VALUES (?, ?, ?, ?, ?, ?)`,
		uuid.NewString(), planID, action, actor, clipPlanText(reason, 300), createdAt)
	if err != nil {
		return fmt.Errorf("写入执行计划审批记录失败: %w", err)
	}
	return nil
}

func (s *Store) SubmitExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id, actor string, now time.Time,
) (ExecutionPlanRow, *status.Error) {
	plan, gerr := s.GetExecutionPlanTx(ctx, tx, id)
	if gerr != nil {
		return ExecutionPlanRow{}, gerr
	}
	if EffectiveExecutionPlanStatus(plan, now) == PlanStatusExpired {
		return ExecutionPlanRow{}, status.Conflict("执行计划已过期，不能提交审批")
	}
	if plan.Status != PlanStatusDraft {
		return ExecutionPlanRow{}, status.Conflict(
			"执行计划当前状态为「%s」，只有 draft 可以提交审批", plan.Status)
	}
	nowText := now.UTC().Format(time.RFC3339)
	if _, err := tx.ExecContext(ctx, `
		UPDATE execution_plans
		   SET status = 'pending_approval', submitted_by = ?, submitted_at = ?
		 WHERE id = ? AND project_id = ? AND status = 'draft'`,
		actor, nowText, id, plan.ProjectID); err != nil {
		return ExecutionPlanRow{}, status.Internal("提交执行计划审批失败: %v", err)
	}
	if err := appendExecutionPlanReviewTx(
		ctx, tx, id, PlanReviewSubmitted, actor, "", nowText,
	); err != nil {
		return ExecutionPlanRow{}, status.Internal("%s", err.Error())
	}
	plan.Status = PlanStatusPendingApproval
	plan.SubmittedBy = actor
	plan.SubmittedAt = nowText
	return plan, nil
}

func (s *Store) ApproveExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id, actor, reason string, now time.Time,
) (ExecutionPlanRow, []string, []string, *status.Error) {
	return s.decideExecutionPlanTx(ctx, tx, id, actor, reason, now, true)
}

func (s *Store) RejectExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id, actor, reason string, now time.Time,
) (ExecutionPlanRow, *status.Error) {
	plan, _, _, serr := s.decideExecutionPlanTx(ctx, tx, id, actor, reason, now, false)
	return plan, serr
}

func (s *Store) decideExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id, actor, reason string, now time.Time, approve bool,
) (ExecutionPlanRow, []string, []string, *status.Error) {
	plan, gerr := s.GetExecutionPlanTx(ctx, tx, id)
	if gerr != nil {
		return ExecutionPlanRow{}, nil, nil, gerr
	}
	if EffectiveExecutionPlanStatus(plan, now) == PlanStatusExpired {
		return ExecutionPlanRow{}, nil, nil, status.Conflict("执行计划已过期，不能审批")
	}
	if plan.Status != PlanStatusPendingApproval {
		return ExecutionPlanRow{}, nil, nil, status.Conflict(
			"执行计划当前状态为「%s」，只有 pending_approval 可以审批", plan.Status)
	}
	nowText := now.UTC().Format(time.RFC3339)
	decidedReason := clipPlanText(strings.TrimSpace(reason), 300)
	if !approve {
		if _, err := tx.ExecContext(ctx, `
			UPDATE execution_plans
			   SET status = 'rejected', decided_by = ?, decided_at = ?,
			       decision_reason = ?
			 WHERE id = ? AND project_id = ? AND status = 'pending_approval'`,
			actor, nowText, decidedReason, id, plan.ProjectID); err != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("拒绝执行计划失败: %v", err)
		}
		if err := appendExecutionPlanReviewTx(
			ctx, tx, id, PlanReviewRejected, actor, decidedReason, nowText,
		); err != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("%s", err.Error())
		}
		plan.Status = PlanStatusRejected
		plan.DecidedBy = actor
		plan.DecidedAt = nowText
		plan.DecisionReason = decidedReason
		return plan, nil, nil, nil
	}

	rows, err := tx.QueryContext(ctx, `
		SELECT id, version FROM execution_plans
		 WHERE plan_key = ? AND project_id = ? AND status = 'approved' AND id <> ?`,
		plan.PlanKey, plan.ProjectID, id)
	if err != nil {
		return ExecutionPlanRow{}, nil, nil, status.Internal("查询旧已批准计划失败: %v", err)
	}
	var supersededIDs []string
	for rows.Next() {
		var oldID string
		var oldVersion int
		if err := rows.Scan(&oldID, &oldVersion); err != nil {
			rows.Close()
			return ExecutionPlanRow{}, nil, nil, status.Internal("解析旧已批准计划失败: %v", err)
		}
		supersededIDs = append(supersededIDs, oldID)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return ExecutionPlanRow{}, nil, nil, status.Internal("遍历旧已批准计划失败: %v", err)
	}

	var stoppedTaskIDs []string
	for _, oldID := range supersededIDs {
		if _, err := tx.ExecContext(ctx, `
			UPDATE execution_plans
			   SET status = 'superseded', superseded_by = ?,
			       revoked_at = ?, revoke_reason = ?
			 WHERE id = ? AND project_id = ? AND status = 'approved'`,
			id, nowText, "已被新版本替代", oldID, plan.ProjectID); err != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("替代旧执行计划失败: %v", err)
		}
		if err := appendExecutionPlanReviewTx(
			ctx, tx, oldID, PlanReviewSuperseded, actor,
			fmt.Sprintf("被执行计划 v%d 替代", plan.Version), nowText,
		); err != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("%s", err.Error())
		}
		if err := s.RevokeUnusedApprovalsForPlanTx(
			ctx, tx, oldID, ApprovalRevoked,
		); err != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("%s", err.Error())
		}
		stopped, serr := s.MarkRunningTasksStopRequestedForPlanTx(
			ctx, tx, oldID, "执行计划已被新版本替代", now,
		)
		if serr != nil {
			return ExecutionPlanRow{}, nil, nil, status.Internal("%s", serr.Error())
		}
		stoppedTaskIDs = append(stoppedTaskIDs, stopped...)
	}

	if _, err := tx.ExecContext(ctx, `
		UPDATE execution_plans
		   SET status = 'approved', decided_by = ?, decided_at = ?,
		       decision_reason = ?, superseded_by = '', revoked_at = '',
		       revoke_reason = ''
		 WHERE id = ? AND project_id = ? AND status = 'pending_approval'`,
		actor, nowText, decidedReason, id, plan.ProjectID); err != nil {
		return ExecutionPlanRow{}, nil, nil, status.Internal("批准执行计划失败: %v", err)
	}
	if err := appendExecutionPlanReviewTx(
		ctx, tx, id, PlanReviewApproved, actor, decidedReason, nowText,
	); err != nil {
		return ExecutionPlanRow{}, nil, nil, status.Internal("%s", err.Error())
	}
	plan.Status = PlanStatusApproved
	plan.DecidedBy = actor
	plan.DecidedAt = nowText
	plan.DecisionReason = decidedReason
	return plan, supersededIDs, stoppedTaskIDs, nil
}

func (s *Store) RevokeExecutionPlanTx(
	ctx context.Context, tx *sql.Tx, id, actor, reason string, now time.Time,
) (ExecutionPlanRow, []string, *status.Error) {
	plan, gerr := s.GetExecutionPlanTx(ctx, tx, id)
	if gerr != nil {
		return ExecutionPlanRow{}, nil, gerr
	}
	switch plan.Status {
	case PlanStatusDraft, PlanStatusPendingApproval, PlanStatusApproved:
	default:
		return ExecutionPlanRow{}, nil, status.Conflict(
			"执行计划当前状态为「%s」，不能撤销", plan.Status)
	}
	nowText := now.UTC().Format(time.RFC3339)
	revokeReason := clipPlanText(strings.TrimSpace(reason), 300)
	if revokeReason == "" {
		revokeReason = "人工撤销执行计划"
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE execution_plans
		   SET status = 'revoked', revoked_by = ?, revoked_at = ?, revoke_reason = ?
		 WHERE id = ? AND project_id = ? AND status IN ('draft', 'pending_approval', 'approved')`,
		actor, nowText, revokeReason, id, plan.ProjectID); err != nil {
		return ExecutionPlanRow{}, nil, status.Internal("撤销执行计划失败: %v", err)
	}
	if err := appendExecutionPlanReviewTx(
		ctx, tx, id, PlanReviewRevoked, actor, revokeReason, nowText,
	); err != nil {
		return ExecutionPlanRow{}, nil, status.Internal("%s", err.Error())
	}
	if err := s.RevokeUnusedApprovalsForPlanTx(
		ctx, tx, id, ApprovalRevoked,
	); err != nil {
		return ExecutionPlanRow{}, nil, status.Internal("%s", err.Error())
	}
	stopped, serr := s.MarkRunningTasksStopRequestedForPlanTx(
		ctx, tx, id, "执行计划已撤销："+revokeReason, now,
	)
	if serr != nil {
		return ExecutionPlanRow{}, nil, status.Internal("%s", serr.Error())
	}
	plan.Status = PlanStatusRevoked
	plan.RevokedBy = actor
	plan.RevokedAt = nowText
	plan.RevokeReason = revokeReason
	return plan, stopped, nil
}

// ExpireExecutionPlansTx 把到期的执行计划标记为 expired，并使计划绑定审批与
// 运行中任务进入失效流程；返回过期计划编号与已记录 stop_requested 的任务编号。
func (s *Store) ExpireExecutionPlansTx(
	ctx context.Context, tx *sql.Tx, now time.Time,
) ([]string, []string, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, nil, serr
	}
	query := `
		SELECT id, expires_at FROM execution_plans
		 WHERE status IN ('pending_approval', 'approved') AND expires_at <> ''`
	args := []any{}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, nil, fmt.Errorf("读取到期执行计划失败: %w", err)
	}
	var expiredIDs []string
	for rows.Next() {
		var id, expiresAt string
		if err := rows.Scan(&id, &expiresAt); err != nil {
			rows.Close()
			return nil, nil, fmt.Errorf("读取到期执行计划行失败: %w", err)
		}
		if parsed, ok := parseStoredTime(expiresAt); ok && !now.Before(parsed) {
			expiredIDs = append(expiredIDs, id)
		}
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, nil, err
	}
	nowText := now.UTC().Format(time.RFC3339)
	var stoppedTaskIDs []string
	for _, id := range expiredIDs {
		update := `
			UPDATE execution_plans
			   SET status = 'expired', revoked_at = ?, revoke_reason = '执行计划已到期'
			 WHERE id = ? AND status IN ('pending_approval', 'approved')`
		updateArgs := []any{nowText, id}
		if projectID != "" {
			update += ` AND project_id = ?`
			updateArgs = append(updateArgs, projectID)
		}
		if _, err := tx.ExecContext(ctx, update, updateArgs...); err != nil {
			return nil, nil, fmt.Errorf("标记到期执行计划失败: %w", err)
		}
		if err := appendExecutionPlanReviewTx(
			ctx, tx, id, PlanReviewExpired, "system", "执行计划已到期", nowText,
		); err != nil {
			return nil, nil, err
		}
		if err := s.RevokeUnusedApprovalsForPlanTx(
			ctx, tx, id, ApprovalExpired,
		); err != nil {
			return nil, nil, err
		}
		stopped, serr := s.MarkRunningTasksStopRequestedForPlanTx(
			ctx, tx, id, "执行计划已到期", now,
		)
		if serr != nil {
			return nil, nil, serr
		}
		stoppedTaskIDs = append(stoppedTaskIDs, stopped...)
	}
	return expiredIDs, stoppedTaskIDs, nil
}

// RevokeUnusedApprovalsForPlanTx 使绑定到某个执行计划版本的任务的未消费审批失效。
func (s *Store) RevokeUnusedApprovalsForPlanTx(
	ctx context.Context, tx *sql.Tx, planID, newStatus string,
) error {
	if newStatus != ApprovalRevoked && newStatus != ApprovalExpired {
		return fmt.Errorf("审批失效状态只能是 revoked 或 expired")
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	projectCond := ""
	args := []any{newStatus, planID}
	if projectID != "" {
		projectCond = " AND project_id = ?"
		args = append(args, projectID)
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = ?
		 WHERE status IN ('pending', 'approved')
		   AND task_id IN (
		     SELECT id FROM tasks WHERE plan_version_id = ?
		   )`+projectCond, args...); err != nil {
		return fmt.Errorf("失效执行计划绑定审批失败: %w", err)
	}
	return nil
}

// MarkRunningTasksStopRequestedForPlanTx 只为运行中的计划绑定任务记录停止请求；
// 不写 cancelled，不伪造 stop_confirmed。
func (s *Store) MarkRunningTasksStopRequestedForPlanTx(
	ctx context.Context, tx *sql.Tx, planID, reason string, now time.Time,
) ([]string, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := `
		SELECT id FROM tasks
		 WHERE plan_version_id = ? AND status = 'running' AND stop_confirmed_at = ''`
	args := []any{planID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("查询计划绑定运行中任务失败: %w", err)
	}
	var taskIDs []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		taskIDs = append(taskIDs, id)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}
	var marked []string
	for _, id := range taskIDs {
		ok, err := s.MarkTaskStopRequestedTx(ctx, tx, id, reason, now)
		if err != nil {
			return nil, err
		}
		if ok {
			marked = append(marked, id)
		}
	}
	return marked, nil
}
