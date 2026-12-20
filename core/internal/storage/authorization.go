package storage

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

const (
	BaselineStatusActive     = "active"
	BaselineStatusSuperseded = "superseded"
	BaselineStatusRevoked    = "revoked"
	BaselineStatusExpired    = "expired"
)

const (
	DecisionAllowed          = "allowed"
	DecisionDenied           = "denied"
	DecisionApprovalRequired = "approval_required"
)

const (
	ApprovalPending  = "pending"
	ApprovalApproved = "approved"
	ApprovalRejected = "rejected"
	ApprovalExpired  = "expired"
	ApprovalRevoked  = "revoked"
	ApprovalConsumed = "consumed"
)

const (
	AuthorizationActionInitial     = "initial"
	AuthorizationActionManualRetry = "manual_retry"
	AuthorizationActionAutoRetry   = "auto_retry"
	AuthorizationActionReExecute   = "re_execute"
	AuthorizationActionStart       = "start"
)

var ValidAuthorizationActions = []string{
	AuthorizationActionInitial,
	AuthorizationActionManualRetry,
	AuthorizationActionAutoRetry,
	AuthorizationActionReExecute,
	AuthorizationActionStart,
}

var ValidApprovalRisks = []string{"low", "high", "destructive"}

type AuthorizationBaselineRow struct {
	ID                    string
	ProjectID             string
	Version               int
	Status                string
	AllowedActions        []string
	AllowedTargets        []string
	AllowedPorts          string
	ApprovalRequiredRisks []string
	NotBefore             string
	ExpiresAt             string
	BudgetJSON            string
	CreatedBy             string
	CreatedAt             string
	SupersededBy          string
	RevokedBy             string
	RevokedAt             string
	RevokeReason          string
}

// AuthorizationBudget 是授权基线中的预算口径。0 / 缺省 = 不限。
// 自动重试上限继续沿用现有 task.retry.auto 设置，不在这里造第二份。
type AuthorizationBudget struct {
	MaxTasks    int `json:"max_tasks,omitempty"`
	MaxAttempts int `json:"max_attempts,omitempty"`
}

type AuthorizationDecisionRow struct {
	ID              string
	ProjectID       string
	BaselineID      string
	BaselineVersion int
	TaskID          string
	AttemptGroupID  string
	AttemptNo       int
	Action          string
	TriggerKind     string
	ToolID          string
	ToolVersion     string
	ToolFingerprint string
	RiskLevel       string
	Target          string
	Ports           []int
	SpecHash        string
	OriginSummary   string
	Decision        string
	ReasonCode      string
	ReasonMessage   string
	ExpiresAt       string
	CreatedBy       string
	CreatedAt       string
	PlanRef         string
	StepRef         string
}

type ApprovalRequestRow struct {
	ID             string
	ProjectID      string
	DecisionID     string
	TaskID         string
	AttemptGroupID string
	AttemptNo      int
	SpecHash       string
	ScopeSnapshot  string
	Status         string
	RequestedBy    string
	RequestedAt    string
	DecidedBy      string
	DecidedAt      string
	DecisionReason string
	ExpiresAt      string
	ConsumedAt     string
	ConsumedBy     string
}

func parseStoredTime(value string) (time.Time, bool) {
	text := strings.TrimSpace(value)
	if text == "" {
		return time.Time{}, false
	}
	if parsed, err := time.Parse(time.RFC3339Nano, text); err == nil {
		return parsed, true
	}
	return time.Time{}, false
}

func EffectiveBaselineStatus(row AuthorizationBaselineRow, now time.Time) string {
	if row.Status != BaselineStatusActive {
		return row.Status
	}
	if strings.TrimSpace(row.ExpiresAt) != "" {
		expires, ok := parseStoredTime(row.ExpiresAt)
		if !ok || !now.Before(expires) {
			return BaselineStatusExpired
		}
	}
	return row.Status
}

func EffectiveApprovalStatus(row ApprovalRequestRow, now time.Time) string {
	if row.Status != ApprovalPending && row.Status != ApprovalApproved {
		return row.Status
	}
	if strings.TrimSpace(row.ExpiresAt) != "" {
		expires, ok := parseStoredTime(row.ExpiresAt)
		if !ok || !now.Before(expires) {
			return ApprovalExpired
		}
	}
	return row.Status
}

func ParseAuthorizationBudget(raw string) (AuthorizationBudget, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return AuthorizationBudget{}, nil
	}
	var budget AuthorizationBudget
	decoder := json.NewDecoder(strings.NewReader(trimmed))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&budget); err != nil {
		return AuthorizationBudget{}, fmt.Errorf("授权预算不是合法 JSON: %w", err)
	}
	if budget.MaxTasks < 0 || budget.MaxAttempts < 0 {
		return AuthorizationBudget{}, fmt.Errorf("授权预算不能为负数")
	}
	return budget, nil
}

func decodeStringSlice(raw string) ([]string, error) {
	if strings.TrimSpace(raw) == "" {
		return []string{}, nil
	}
	var out []string
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return nil, err
	}
	if out == nil {
		out = []string{}
	}
	return out, nil
}

func encodeStringSlice(values []string) string {
	if values == nil {
		values = []string{}
	}
	raw, _ := json.Marshal(values)
	return string(raw)
}

const authorizationBaselineSelect = `SELECT id, project_id, version, status,
	allowed_actions, allowed_targets, allowed_ports, approval_required_risks,
	not_before, expires_at, budget_json, created_by, created_at,
	superseded_by, revoked_by, revoked_at, revoke_reason
	FROM authorization_baselines`

func scanAuthorizationBaseline(r rowScanner) (AuthorizationBaselineRow, error) {
	var (
		row                        AuthorizationBaselineRow
		actions, targets, risksRaw string
	)
	if err := r.Scan(
		&row.ID, &row.ProjectID, &row.Version, &row.Status,
		&actions, &targets, &row.AllowedPorts, &risksRaw,
		&row.NotBefore, &row.ExpiresAt, &row.BudgetJSON,
		&row.CreatedBy, &row.CreatedAt, &row.SupersededBy,
		&row.RevokedBy, &row.RevokedAt, &row.RevokeReason,
	); err != nil {
		return AuthorizationBaselineRow{}, err
	}
	row.AllowedActions, _ = decodeStringSlice(actions)
	row.AllowedTargets, _ = decodeStringSlice(targets)
	row.ApprovalRequiredRisks, _ = decodeStringSlice(risksRaw)
	return row, nil
}

func (s *Store) GetAuthorizationBaseline(ctx context.Context, id string) (AuthorizationBaselineRow, *status.Error) {
	return s.getAuthorizationBaselineFrom(s.reader, ctx, id)
}

func (s *Store) getAuthorizationBaselineFrom(
	q interface {
		QueryRowContext(context.Context, string, ...any) *sql.Row
	},
	ctx context.Context, id string,
) (AuthorizationBaselineRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AuthorizationBaselineRow{}, serr
	}
	query := authorizationBaselineSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row, err := scanAuthorizationBaseline(q.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AuthorizationBaselineRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AuthorizationBaselineRow{}, status.NotFound("授权基线不存在：%s", id)
	}
	if err != nil {
		return AuthorizationBaselineRow{}, status.Internal("读取授权基线失败: %v", err)
	}
	return row, nil
}

func (s *Store) GetAuthorizationBaselineTx(
	ctx context.Context, tx *sql.Tx, id string,
) (AuthorizationBaselineRow, *status.Error) {
	return s.getAuthorizationBaselineFrom(tx, ctx, id)
}

func (s *Store) getActiveBaselineFrom(
	q interface {
		QueryRowContext(context.Context, string, ...any) *sql.Row
	},
	ctx context.Context, projectID string,
) (AuthorizationBaselineRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return AuthorizationBaselineRow{}, serr
	}
	row, err := scanAuthorizationBaseline(q.QueryRowContext(ctx,
		authorizationBaselineSelect+
			` WHERE project_id = ? AND status = 'active' ORDER BY version DESC LIMIT 1`,
		projectID))
	if errors.Is(err, sql.ErrNoRows) {
		return AuthorizationBaselineRow{}, status.NotFound("项目没有有效授权基线")
	}
	if err != nil {
		return AuthorizationBaselineRow{}, status.Internal("读取当前授权基线失败: %v", err)
	}
	return row, nil
}

func (s *Store) GetActiveAuthorizationBaseline(
	ctx context.Context, projectID string,
) (AuthorizationBaselineRow, *status.Error) {
	return s.getActiveBaselineFrom(s.reader, ctx, projectID)
}

func (s *Store) GetActiveAuthorizationBaselineTx(
	ctx context.Context, tx *sql.Tx, projectID string,
) (AuthorizationBaselineRow, *status.Error) {
	return s.getActiveBaselineFrom(tx, ctx, projectID)
}

func (s *Store) GetLatestAuthorizationBaselineTx(
	ctx context.Context, tx *sql.Tx, projectID string,
) (AuthorizationBaselineRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return AuthorizationBaselineRow{}, serr
	}
	row, err := scanAuthorizationBaseline(tx.QueryRowContext(ctx,
		authorizationBaselineSelect+
			` WHERE project_id = ? ORDER BY version DESC LIMIT 1`, projectID))
	if errors.Is(err, sql.ErrNoRows) {
		return AuthorizationBaselineRow{}, status.NotFound("项目没有授权基线")
	}
	if err != nil {
		return AuthorizationBaselineRow{}, status.Internal("读取最近授权基线失败: %v", err)
	}
	return row, nil
}

func (s *Store) ListAuthorizationBaselines(
	ctx context.Context, projectID string,
) ([]AuthorizationBaselineRow, *status.Error) {
	var serr *status.Error
	projectID, serr = scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	query := authorizationBaselineSelect
	args := []any{}
	if strings.TrimSpace(projectID) != "" {
		query += ` WHERE project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY created_at DESC, version DESC LIMIT 200`
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.Internal("读取授权基线列表失败: %v", err)
	}
	defer rows.Close()
	out := []AuthorizationBaselineRow{}
	for rows.Next() {
		row, serr := scanAuthorizationBaseline(rows)
		if serr != nil {
			return nil, status.Internal("解析授权基线失败: %v", serr)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历授权基线失败: %v", err)
	}
	return out, nil
}

func (s *Store) CreateAuthorizationBaselineTx(
	ctx context.Context, tx *sql.Tx, row AuthorizationBaselineRow,
) (AuthorizationBaselineRow, error) {
	projectID, serr := scopeProjectID(ctx, row.ProjectID)
	if serr != nil {
		return AuthorizationBaselineRow{}, serr
	}
	if projectID != "" {
		row.ProjectID = projectID
	}
	if strings.TrimSpace(row.ID) == "" {
		row.ID = uuid.NewString()
	}
	if row.Status == "" {
		row.Status = BaselineStatusActive
	}
	if row.Status != BaselineStatusActive {
		return AuthorizationBaselineRow{}, fmt.Errorf("新授权基线只能是 active")
	}
	if row.CreatedAt == "" {
		row.CreatedAt = time.Now().UTC().Format(time.RFC3339)
	}
	if strings.TrimSpace(row.BudgetJSON) == "" {
		row.BudgetJSON = "{}"
	}
	var maxVersion int
	if err := tx.QueryRowContext(ctx,
		`SELECT COALESCE(MAX(version), 0) FROM authorization_baselines WHERE project_id = ?`,
		row.ProjectID,
	).Scan(&maxVersion); err != nil {
		return AuthorizationBaselineRow{}, fmt.Errorf("读取授权基线版本失败: %w", err)
	}
	row.Version = maxVersion + 1

	now := time.Now().UTC()
	expired := false
	if current, serr := s.getActiveBaselineFrom(tx, ctx, row.ProjectID); serr == nil {
		expired = EffectiveBaselineStatus(current, now) == BaselineStatusExpired
	}
	nextStatus := BaselineStatusSuperseded
	supersededBy := row.ID
	if expired {
		nextStatus = BaselineStatusExpired
		supersededBy = ""
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE authorization_baselines
		   SET status = ?, superseded_by = ?
		 WHERE project_id = ? AND status = 'active'`,
		nextStatus, supersededBy, row.ProjectID,
	); err != nil {
		return AuthorizationBaselineRow{}, fmt.Errorf("更新旧授权基线状态失败: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO authorization_baselines
		  (id, project_id, version, status, allowed_actions, allowed_targets,
		   allowed_ports, approval_required_risks, not_before, expires_at,
		   budget_json, created_by, created_at, superseded_by, revoked_by,
		   revoked_at, revoke_reason)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '')`,
		row.ID, row.ProjectID, row.Version, row.Status,
		encodeStringSlice(row.AllowedActions), encodeStringSlice(row.AllowedTargets),
		row.AllowedPorts, encodeStringSlice(row.ApprovalRequiredRisks),
		row.NotBefore, row.ExpiresAt, row.BudgetJSON,
		row.CreatedBy, row.CreatedAt,
	); err != nil {
		return AuthorizationBaselineRow{}, fmt.Errorf("写入授权基线失败: %w", err)
	}
	return row, nil
}

func (s *Store) RevokeAuthorizationBaselineTx(
	ctx context.Context, tx *sql.Tx, id, by, reason string, now time.Time,
) (AuthorizationBaselineRow, *status.Error) {
	current, gerr := s.GetAuthorizationBaselineTx(ctx, tx, id)
	if gerr != nil {
		return AuthorizationBaselineRow{}, gerr
	}
	if current.Status != BaselineStatusActive {
		return current, status.Conflict(
			"授权基线 v%d 当前状态为 %s，不能再撤销", current.Version, current.Status)
	}
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return AuthorizationBaselineRow{}, serr
	}
	args := append([]any{by, nowText, reason, id}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE authorization_baselines
		   SET status = 'revoked', revoked_by = ?, revoked_at = ?, revoke_reason = ?
		 WHERE id = ? AND status = 'active'`+scopeCond, args...)
	if err != nil {
		return AuthorizationBaselineRow{}, status.Internal("撤销授权基线失败: %v", err)
	}
	if n, _ := res.RowsAffected(); n == 0 {
		return AuthorizationBaselineRow{}, status.Conflict(
			"授权基线 v%d 状态刚刚被改变，请刷新后重试", current.Version)
	}
	current.Status = BaselineStatusRevoked
	current.RevokedBy = by
	current.RevokedAt = nowText
	current.RevokeReason = reason
	return current, nil
}

func (s *Store) ExpireAuthorizationBaselinesTx(
	ctx context.Context, tx *sql.Tx, now time.Time,
) ([]string, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := `
		SELECT id, expires_at FROM authorization_baselines
		 WHERE status = 'active' AND expires_at <> ''`
	args := []any{}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("读取到期授权基线失败: %w", err)
	}
	var expired []string
	for rows.Next() {
		var id, expiresAt string
		if err := rows.Scan(&id, &expiresAt); err != nil {
			rows.Close()
			return nil, fmt.Errorf("读取到期授权基线行失败: %w", err)
		}
		if parsed, ok := parseStoredTime(expiresAt); ok && !now.Before(parsed) {
			expired = append(expired, id)
		}
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}
	for _, id := range expired {
		update := `
			UPDATE authorization_baselines
			   SET status = 'expired', revoked_at = ?, revoke_reason = '授权基线到期'
			 WHERE id = ? AND status = 'active'`
		updateArgs := []any{now.UTC().Format(time.RFC3339), id}
		if projectID != "" {
			update += ` AND project_id = ?`
			updateArgs = append(updateArgs, projectID)
		}
		if _, err := tx.ExecContext(ctx, update, updateArgs...); err != nil {
			return nil, fmt.Errorf("标记到期授权基线失败: %w", err)
		}
	}
	return expired, nil
}

const authorizationDecisionSelect = `SELECT id, project_id, baseline_id,
	baseline_version, task_id, attempt_group_id, attempt_no, action, trigger_kind,
	tool_id, tool_version, tool_fingerprint, risk_level, target, ports_json,
	spec_hash, origin_summary, decision, reason_code, reason_message, expires_at,
	created_by, created_at, plan_ref, step_ref
	FROM authorization_decisions`

func scanAuthorizationDecision(r rowScanner) (AuthorizationDecisionRow, error) {
	var (
		row       AuthorizationDecisionRow
		portsJSON string
	)
	if err := r.Scan(
		&row.ID, &row.ProjectID, &row.BaselineID, &row.BaselineVersion,
		&row.TaskID, &row.AttemptGroupID, &row.AttemptNo, &row.Action,
		&row.TriggerKind, &row.ToolID, &row.ToolVersion, &row.ToolFingerprint,
		&row.RiskLevel, &row.Target, &portsJSON, &row.SpecHash,
		&row.OriginSummary, &row.Decision, &row.ReasonCode, &row.ReasonMessage,
		&row.ExpiresAt, &row.CreatedBy, &row.CreatedAt, &row.PlanRef, &row.StepRef,
	); err != nil {
		return AuthorizationDecisionRow{}, err
	}
	if strings.TrimSpace(portsJSON) != "" {
		_ = json.Unmarshal([]byte(portsJSON), &row.Ports)
	}
	if row.Ports == nil {
		row.Ports = []int{}
	}
	return row, nil
}

func (s *Store) CreateAuthorizationDecisionTx(
	ctx context.Context, tx *sql.Tx, row AuthorizationDecisionRow,
) error {
	projectID, serr := scopeProjectID(ctx, row.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		row.ProjectID = projectID
	}
	if strings.TrimSpace(row.ID) == "" {
		row.ID = uuid.NewString()
	}
	if row.CreatedAt == "" {
		row.CreatedAt = time.Now().UTC().Format(time.RFC3339)
	}
	if row.Ports == nil {
		row.Ports = []int{}
	}
	portsJSON, _ := json.Marshal(row.Ports)
	_, err := tx.ExecContext(ctx, `
		INSERT INTO authorization_decisions
		  (id, project_id, baseline_id, baseline_version, task_id,
		   attempt_group_id, attempt_no, action, trigger_kind, tool_id,
		   tool_version, tool_fingerprint, risk_level, target, ports_json,
		   spec_hash, origin_summary, decision, reason_code, reason_message,
		   expires_at, created_by, created_at, plan_ref, step_ref)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		row.ID, row.ProjectID, row.BaselineID, row.BaselineVersion,
		row.TaskID, row.AttemptGroupID, row.AttemptNo, row.Action,
		row.TriggerKind, row.ToolID, row.ToolVersion, row.ToolFingerprint,
		row.RiskLevel, row.Target, string(portsJSON), row.SpecHash,
		row.OriginSummary, row.Decision, row.ReasonCode, row.ReasonMessage,
		row.ExpiresAt, row.CreatedBy, row.CreatedAt, row.PlanRef, row.StepRef,
	)
	if err != nil {
		return fmt.Errorf("写入授权决定失败: %w", err)
	}
	return nil
}

func (s *Store) getAuthorizationDecisionFrom(
	q interface {
		QueryRowContext(context.Context, string, ...any) *sql.Row
	},
	ctx context.Context, id string,
) (AuthorizationDecisionRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AuthorizationDecisionRow{}, serr
	}
	query := authorizationDecisionSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row, err := scanAuthorizationDecision(q.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AuthorizationDecisionRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AuthorizationDecisionRow{}, status.NotFound("授权决定不存在：%s", id)
	}
	if err != nil {
		return AuthorizationDecisionRow{}, status.Internal("读取授权决定失败: %v", err)
	}
	return row, nil
}

func (s *Store) GetAuthorizationDecision(
	ctx context.Context, id string,
) (AuthorizationDecisionRow, *status.Error) {
	return s.getAuthorizationDecisionFrom(s.reader, ctx, id)
}

func (s *Store) GetAuthorizationDecisionTx(
	ctx context.Context, tx *sql.Tx, id string,
) (AuthorizationDecisionRow, *status.Error) {
	return s.getAuthorizationDecisionFrom(tx, ctx, id)
}

func (s *Store) CountAcceptedDecisionsForBaselineTx(
	ctx context.Context, tx *sql.Tx, baselineID string,
) (int, error) {
	var count int
	err := tx.QueryRowContext(ctx, `
		SELECT COUNT(*) FROM authorization_decisions
		 WHERE baseline_id = ? AND decision IN ('allowed', 'approval_required')`,
		baselineID,
	).Scan(&count)
	return count, err
}

func (s *Store) CountAttemptsForGroupTx(
	ctx context.Context, tx *sql.Tx, groupID string,
) (int, error) {
	var count int
	err := tx.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM tasks WHERE attempt_group_id = ?`, groupID,
	).Scan(&count)
	return count, err
}

const approvalRequestSelect = `SELECT id, project_id, decision_id, task_id,
	attempt_group_id, attempt_no, spec_hash, scope_snapshot, status,
	requested_by, requested_at, COALESCE(decided_by,''), COALESCE(decided_at,''),
	COALESCE(decision_reason,''), expires_at, COALESCE(consumed_at,''),
	COALESCE(consumed_by,'')
	FROM approval_requests`

func scanApprovalRequest(r rowScanner) (ApprovalRequestRow, error) {
	var row ApprovalRequestRow
	err := r.Scan(
		&row.ID, &row.ProjectID, &row.DecisionID, &row.TaskID,
		&row.AttemptGroupID, &row.AttemptNo, &row.SpecHash,
		&row.ScopeSnapshot, &row.Status, &row.RequestedBy, &row.RequestedAt,
		&row.DecidedBy, &row.DecidedAt, &row.DecisionReason,
		&row.ExpiresAt, &row.ConsumedAt, &row.ConsumedBy,
	)
	return row, err
}

func (s *Store) CreateApprovalRequestTx(
	ctx context.Context, tx *sql.Tx, row ApprovalRequestRow,
) error {
	projectID, serr := scopeProjectID(ctx, row.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		row.ProjectID = projectID
	}
	if strings.TrimSpace(row.ID) == "" {
		row.ID = uuid.NewString()
	}
	if row.Status == "" {
		row.Status = ApprovalPending
	}
	if row.RequestedAt == "" {
		row.RequestedAt = time.Now().UTC().Format(time.RFC3339)
	}
	if strings.TrimSpace(row.ScopeSnapshot) == "" {
		row.ScopeSnapshot = "{}"
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO approval_requests
		  (id, project_id, decision_id, task_id, attempt_group_id, attempt_no,
		   spec_hash, scope_snapshot, status, requested_by, requested_at,
		   decided_by, decided_at, decision_reason, expires_at, consumed_at,
		   consumed_by)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', ?, '', '')`,
		row.ID, row.ProjectID, row.DecisionID, row.TaskID,
		row.AttemptGroupID, row.AttemptNo, row.SpecHash,
		row.ScopeSnapshot, row.Status, row.RequestedBy, row.RequestedAt,
		row.ExpiresAt,
	)
	if err != nil {
		return fmt.Errorf("写入审批单失败: %w", err)
	}
	return nil
}

func (s *Store) getApprovalRequestFrom(
	q interface {
		QueryRowContext(context.Context, string, ...any) *sql.Row
	},
	ctx context.Context, id string,
) (ApprovalRequestRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return ApprovalRequestRow{}, serr
	}
	query := approvalRequestSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row, err := scanApprovalRequest(q.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return ApprovalRequestRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return ApprovalRequestRow{}, status.NotFound("审批单不存在：%s", id)
	}
	if err != nil {
		return ApprovalRequestRow{}, status.Internal("读取审批单失败: %v", err)
	}
	return row, nil
}

func (s *Store) GetApprovalRequest(
	ctx context.Context, id string,
) (ApprovalRequestRow, *status.Error) {
	return s.getApprovalRequestFrom(s.reader, ctx, id)
}

func (s *Store) GetApprovalRequestTx(
	ctx context.Context, tx *sql.Tx, id string,
) (ApprovalRequestRow, *status.Error) {
	return s.getApprovalRequestFrom(tx, ctx, id)
}

func (s *Store) GetApprovalRequestByDecisionTx(
	ctx context.Context, tx *sql.Tx, decisionID string,
) (ApprovalRequestRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return ApprovalRequestRow{}, serr
	}
	query := approvalRequestSelect + ` WHERE decision_id = ?`
	args := []any{decisionID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row, err := scanApprovalRequest(tx.QueryRowContext(ctx, query, args...))
	if errors.Is(err, sql.ErrNoRows) {
		return ApprovalRequestRow{}, status.NotFound("该授权决定没有关联审批单")
	}
	if err != nil {
		return ApprovalRequestRow{}, status.Internal("读取审批单失败: %v", err)
	}
	return row, nil
}

func (s *Store) ListApprovalRequests(
	ctx context.Context, projectID, taskID, statusValue string,
) ([]ApprovalRequestRow, *status.Error) {
	var serr *status.Error
	projectID, serr = scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, serr
	}
	where := []string{"1=1"}
	args := []any{}
	if strings.TrimSpace(projectID) != "" {
		where = append(where, "project_id = ?")
		args = append(args, projectID)
	}
	if strings.TrimSpace(taskID) != "" {
		where = append(where, "task_id = ?")
		args = append(args, taskID)
	}
	if strings.TrimSpace(statusValue) != "" {
		where = append(where, "status = ?")
		args = append(args, statusValue)
	}
	rows, err := s.reader.QueryContext(ctx,
		approvalRequestSelect+` WHERE `+strings.Join(where, " AND ")+
			` ORDER BY requested_at DESC, id DESC LIMIT 200`, args...)
	if err != nil {
		return nil, status.Internal("读取审批单列表失败: %v", err)
	}
	defer rows.Close()
	out := []ApprovalRequestRow{}
	for rows.Next() {
		row, serr := scanApprovalRequest(rows)
		if serr != nil {
			return nil, status.Internal("解析审批单失败: %v", serr)
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历审批单失败: %v", err)
	}
	return out, nil
}

func (s *Store) DecideApprovalRequestTx(
	ctx context.Context, tx *sql.Tx, id string, approve bool, by, reason string, now time.Time,
) (ApprovalRequestRow, *status.Error) {
	current, gerr := s.GetApprovalRequestTx(ctx, tx, id)
	if gerr != nil {
		return ApprovalRequestRow{}, gerr
	}
	if current.Status != ApprovalPending {
		return current, status.Conflict(
			"审批单当前状态为「%s」，不能再审批", current.Status)
	}
	if EffectiveApprovalStatus(current, now) == ApprovalExpired {
		scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
		if serr != nil {
			return current, serr
		}
		if _, err := tx.ExecContext(ctx,
			`UPDATE approval_requests SET status = 'expired' WHERE id = ? AND status = 'pending'`+scopeCond,
			append([]any{id}, scopeArgs...)...,
		); err != nil {
			return current, status.Internal("标记过期审批单失败: %v", err)
		}
		return current, status.Conflict("审批单已过期，不能审批")
	}
	nextStatus := ApprovalRejected
	if approve {
		nextStatus = ApprovalApproved
	}
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return current, serr
	}
	args := append([]any{nextStatus, by, nowText, reason, id}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = ?, decided_by = ?, decided_at = ?, decision_reason = ?
		 WHERE id = ? AND status = 'pending'`+scopeCond,
		args...,
	)
	if err != nil {
		return current, status.Internal("更新审批单失败: %v", err)
	}
	n, _ := res.RowsAffected()
	if n == 0 {
		return current, status.Conflict("审批单已被其他操作处理，请刷新后重试")
	}
	current.Status = nextStatus
	current.DecidedBy = by
	current.DecidedAt = nowText
	current.DecisionReason = reason
	return current, nil
}

func (s *Store) ExpireApprovalRequestTx(
	ctx context.Context, tx *sql.Tx, id string,
) (bool, error) {
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	args := append([]any{id}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = 'expired'
		 WHERE id = ? AND status IN ('pending', 'approved')`+scopeCond, args...,
	)
	if err != nil {
		return false, fmt.Errorf("标记过期审批单失败: %w", err)
	}
	n, _ := res.RowsAffected()
	return n > 0, nil
}

func (s *Store) ConsumeApprovalRequestTx(
	ctx context.Context, tx *sql.Tx, id, by string, now time.Time,
) (bool, error) {
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	args := append([]any{nowText, by, id}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = 'consumed', consumed_at = ?, consumed_by = ?
		 WHERE id = ? AND status = 'approved'`+scopeCond,
		args...,
	)
	if err != nil {
		return false, fmt.Errorf("消费审批单失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认审批单消费失败: %w", err)
	}
	return n > 0, nil
}

func (s *Store) RevokeUnusedApprovalsForBaselineTx(
	ctx context.Context, tx *sql.Tx, baselineID, newStatus string,
) ([]string, error) {
	if newStatus != ApprovalRevoked && newStatus != ApprovalExpired {
		return nil, fmt.Errorf("审批失效状态只能是 revoked 或 expired")
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	selectCond := ""
	selectArgs := []any{baselineID}
	updateCond := ""
	updateArgs := []any{newStatus, baselineID}
	if projectID != "" {
		selectCond = ` AND a.project_id = ?`
		selectArgs = append(selectArgs, projectID)
		updateCond = ` AND project_id = ?`
		updateArgs = append(updateArgs, projectID)
	}
	rows, err := tx.QueryContext(ctx, `
		SELECT a.task_id FROM approval_requests a
		  JOIN authorization_decisions d
		    ON d.id = a.decision_id AND d.project_id = a.project_id
		 WHERE d.baseline_id = ? AND a.status IN ('pending', 'approved')`+selectCond,
		selectArgs...,
	)
	if err != nil {
		return nil, fmt.Errorf("查询待失效审批失败: %w", err)
	}
	var taskIDs []string
	for rows.Next() {
		var taskID string
		if err := rows.Scan(&taskID); err != nil {
			rows.Close()
			return nil, err
		}
		taskIDs = append(taskIDs, taskID)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if _, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = ?
		 WHERE status IN ('pending', 'approved')
		   AND decision_id IN (
		     SELECT id FROM authorization_decisions WHERE baseline_id = ?
		   )`+updateCond, updateArgs...,
	); err != nil {
		return nil, fmt.Errorf("失效旧审批单失败: %w", err)
	}
	return taskIDs, nil
}

// RevokeUnusedApprovalsForTaskTx 在等待中的任务被取消时关闭其未消费审批单，
// 避免审批列表里留下已不可能执行的 pending/approved 请求。
func (s *Store) RevokeUnusedApprovalsForTaskTx(
	ctx context.Context, tx *sql.Tx, taskID string,
) error {
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	args := append([]any{taskID}, scopeArgs...)
	if _, err := tx.ExecContext(ctx, `
		UPDATE approval_requests
		   SET status = 'revoked'
		 WHERE task_id = ? AND status IN ('pending', 'approved')`+scopeCond, args...,
	); err != nil {
		return fmt.Errorf("取消任务时失效审批单失败: %w", err)
	}
	return nil
}

func (s *Store) SetTaskAuthorizationLinksTx(
	ctx context.Context, tx *sql.Tx, taskID, decisionID, approvalID string,
) error {
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	args := append([]any{decisionID, approvalID, taskID}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE tasks
		   SET authorization_decision_id = ?, approval_request_id = ?
		 WHERE id = ?`+scopeCond,
		args...,
	)
	if err != nil {
		return fmt.Errorf("更新任务授权关联失败: %w", err)
	}
	n, _ := res.RowsAffected()
	if n == 0 {
		return fmt.Errorf("任务不存在：%s", taskID)
	}
	return nil
}

func (s *Store) MarkTaskStopRequestedTx(
	ctx context.Context, tx *sql.Tx, taskID, reason string, now time.Time,
) (bool, error) {
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	args := append([]any{nowText, reason, taskID}, scopeArgs...)
	res, err := tx.ExecContext(ctx, `
		UPDATE tasks
		   SET stop_requested_at = CASE WHEN stop_requested_at = '' THEN ? ELSE stop_requested_at END,
		       stop_reason = CASE WHEN stop_reason = '' THEN ? ELSE stop_reason END
		 WHERE id = ? AND status = 'running' AND stop_confirmed_at = ''`+scopeCond,
		args...,
	)
	if err != nil {
		return false, fmt.Errorf("记录停止请求失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认停止请求记录失败: %w", err)
	}
	return n > 0, nil
}

func (s *Store) MarkTaskStopConfirmedTx(
	ctx context.Context, tx *sql.Tx, taskID string, now time.Time,
) error {
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	args := append([]any{nowText, taskID}, scopeArgs...)
	if _, err := tx.ExecContext(ctx, `
		UPDATE tasks
		   SET stop_confirmed_at = CASE WHEN stop_confirmed_at = '' THEN ? ELSE stop_confirmed_at END
		 WHERE id = ? AND stop_requested_at <> '' AND stop_confirmed_at = ''`+scopeCond,
		args...,
	); err != nil {
		return fmt.Errorf("记录停止确认失败: %w", err)
	}
	return nil
}

func (s *Store) MarkTaskStopUnconfirmedTx(
	ctx context.Context, tx *sql.Tx, taskID, reason string, now time.Time,
) error {
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	args := append([]any{nowText, reason, taskID}, scopeArgs...)
	if _, err := tx.ExecContext(ctx, `
		UPDATE tasks
		   SET stop_unconfirmed_at = CASE WHEN stop_unconfirmed_at = '' THEN ? ELSE stop_unconfirmed_at END,
		       stop_reason = CASE WHEN stop_reason = '' THEN ? ELSE stop_reason END
		 WHERE id = ? AND stop_requested_at <> '' AND stop_confirmed_at = ''`+scopeCond,
		args...,
	); err != nil {
		return fmt.Errorf("记录停止无法确认失败: %w", err)
	}
	return nil
}

func (s *Store) MarkTaskStoppedWithoutExecutorTx(
	ctx context.Context, tx *sql.Tx, taskID, reason string, now time.Time,
) error {
	nowText := now.UTC().Format(time.RFC3339)
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	args := append([]any{nowText, nowText, reason, taskID}, scopeArgs...)
	if _, err := tx.ExecContext(ctx, `
		UPDATE tasks
		   SET stop_requested_at = CASE WHEN stop_requested_at = '' THEN ? ELSE stop_requested_at END,
		       stop_confirmed_at = CASE WHEN stop_confirmed_at = '' THEN ? ELSE stop_confirmed_at END,
		       stop_reason = CASE WHEN stop_reason = '' THEN ? ELSE stop_reason END
		 WHERE id = ?`+scopeCond,
		args...,
	); err != nil {
		return fmt.Errorf("记录未启动任务停止状态失败: %w", err)
	}
	return nil
}

func (s *Store) MarkRunningTasksStopRequestedForBaselinesTx(
	ctx context.Context, tx *sql.Tx, baselineIDs []string, reason string, now time.Time,
) ([]string, error) {
	if len(baselineIDs) == 0 {
		return nil, nil
	}
	placeholders := make([]string, 0, len(baselineIDs))
	args := []any{}
	for _, id := range baselineIDs {
		placeholders = append(placeholders, "?")
		args = append(args, id)
	}
	rows, err := tx.QueryContext(ctx, `
		SELECT DISTINCT t.id
		  FROM tasks t
		  JOIN authorization_decisions d
		    ON d.id = t.authorization_decision_id AND d.project_id = t.project_id
		 WHERE t.status = 'running' AND t.stop_confirmed_at = ''
		   AND d.baseline_id IN (`+strings.Join(placeholders, ",")+`)`, args...)
	if err != nil {
		return nil, fmt.Errorf("查询待停止任务失败: %w", err)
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

func (s *Store) MarkRunningTasksStopRequestedForExpiredDecisionsTx(
	ctx context.Context, tx *sql.Tx, now time.Time, reason string,
) ([]string, error) {
	rows, err := tx.QueryContext(ctx, `
		SELECT t.id, d.expires_at
		  FROM tasks t
		  JOIN authorization_decisions d
		    ON d.id = t.authorization_decision_id AND d.project_id = t.project_id
		 WHERE t.status = 'running' AND t.stop_confirmed_at = ''
		   AND d.expires_at <> ''`)
	if err != nil {
		return nil, fmt.Errorf("查询过期授权任务失败: %w", err)
	}
	var taskIDs []string
	for rows.Next() {
		var id, expiresAt string
		if err := rows.Scan(&id, &expiresAt); err != nil {
			rows.Close()
			return nil, err
		}
		if parsed, ok := parseStoredTime(expiresAt); ok && !now.Before(parsed) {
			taskIDs = append(taskIDs, id)
		}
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

func deriveTaskStopState(t TaskRow) string {
	switch {
	case t.StopConfirmedAt != "":
		return "stop_confirmed"
	case t.StopUnconfirmedAt != "":
		return "stop_unconfirmed"
	case t.StopRequestedAt != "":
		return "stop_requested"
	default:
		return ""
	}
}

func firstNonEmpty(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return value
		}
	}
	return ""
}

// deriveTaskAuthorizationState 将任务、决定、基线与审批的当前事实折算成展示状态。
// 授权状态不写回 tasks.status，避免把审批等待伪装成执行状态。
func deriveTaskAuthorizationState(t *TaskRow, now time.Time) {
	if t.AuthorizationDecisionID == "" {
		t.AuthorizationState = "unrecorded"
		t.AuthorizationReason = "历史任务未记录授权依据"
		return
	}
	if t.PlanVersionID != "" {
		if t.PlanStatus == "" {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "任务绑定的执行计划版本不存在"
			return
		}
		effective := EffectiveExecutionPlanStatusFromFields(
			t.PlanStatus, t.PlanExpiresAt, now,
		)
		switch effective {
		case PlanStatusApproved:
		case PlanStatusRevoked, PlanStatusSuperseded, PlanStatusExpired:
			t.AuthorizationState = effective
			switch effective {
			case PlanStatusRevoked:
				t.AuthorizationReason = "执行计划版本已撤销"
			case PlanStatusSuperseded:
				t.AuthorizationReason = "执行计划版本已被新版本替代"
			case PlanStatusExpired:
				t.AuthorizationReason = "执行计划版本已过期"
			}
			return
		default:
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "执行计划版本当前状态为「" + effective + "」，不能授权执行"
			return
		}
		if t.PlanStepID == "" || t.PlanStepExists == "" {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "执行计划步骤不存在或不属于该计划版本"
			return
		}
		if t.PlanBaselineID != t.authDecisionBaselineID ||
			t.PlanBaselineVersion != t.authDecisionBaselineVer {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "执行计划绑定的授权基线与任务决定不一致"
			return
		}
		if t.CurrentBaselineID == "" {
			switch t.baselineStatus {
			case BaselineStatusRevoked:
				t.AuthorizationState = BaselineStatusRevoked
				t.AuthorizationReason = "执行计划绑定的授权基线已撤销"
			case BaselineStatusExpired:
				t.AuthorizationState = BaselineStatusExpired
				t.AuthorizationReason = "执行计划绑定的授权基线已过期"
			case BaselineStatusSuperseded:
				t.AuthorizationState = BaselineStatusSuperseded
				t.AuthorizationReason = "执行计划绑定的授权基线已被替代"
			default:
				t.AuthorizationState = "denied"
				t.AuthorizationReason = "项目当前没有有效授权基线"
			}
			return
		}
		if t.CurrentBaselineID != t.PlanBaselineID ||
			t.CurrentBaselineVersion != t.PlanBaselineVersion {
			t.AuthorizationState = "superseded"
			t.AuthorizationReason = "执行计划绑定的授权基线已变化，需要新计划版本或重新授权"
			return
		}
	}
	if t.authDecisionValue == DecisionDenied {
		t.AuthorizationState = "denied"
		t.AuthorizationReason = firstNonEmpty(t.authReasonMessage, "授权被拒绝")
		return
	}
	if t.baselineStatus == "" {
		t.AuthorizationState = "denied"
		t.AuthorizationReason = "授权基线不存在"
		return
	}
	if t.baselineStatus != BaselineStatusActive {
		t.AuthorizationState = t.baselineStatus
		switch t.baselineStatus {
		case BaselineStatusRevoked:
			t.AuthorizationReason = "授权基线已撤销"
		case BaselineStatusSuperseded:
			t.AuthorizationReason = "授权基线已被新版本替代"
		case BaselineStatusExpired:
			t.AuthorizationReason = "授权已过期"
		default:
			t.AuthorizationReason = "授权基线状态不可用：" + t.baselineStatus
		}
		return
	}
	if strings.TrimSpace(t.baselineNotBefore) != "" {
		notBefore, ok := parseStoredTime(t.baselineNotBefore)
		if !ok {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "授权基线生效时间不可解析"
			return
		}
		if now.Before(notBefore) {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "授权基线尚未生效"
			return
		}
	}
	if strings.TrimSpace(t.baselineExpiresAt) != "" {
		expiresAt, ok := parseStoredTime(t.baselineExpiresAt)
		if !ok || !now.Before(expiresAt) {
			t.AuthorizationState = "expired"
			t.AuthorizationReason = "授权已过期"
			return
		}
	}
	if strings.TrimSpace(t.authDecisionExpiresAt) != "" {
		decisionExpires, ok := parseStoredTime(t.authDecisionExpiresAt)
		if !ok || !now.Before(decisionExpires) {
			t.AuthorizationState = "expired"
			t.AuthorizationReason = "授权决定已过期，需派生新尝试重新授权"
			return
		}
	}
	switch t.authDecisionValue {
	case DecisionAllowed:
		t.AuthorizationState = "allowed"
		t.AuthorizationReason = firstNonEmpty(t.authReasonMessage, "在项目授权基线范围内")
	case DecisionApprovalRequired:
		if t.ApprovalRequestID == "" {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "需要审批但未绑定审批单"
			return
		}
		if t.approvalTaskID != "" && t.approvalTaskID != t.ID {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "审批单绑定的是其他任务"
			return
		}
		if t.authDecisionSpecHash != "" && t.approvalSpecHash != "" &&
			t.authDecisionSpecHash != t.approvalSpecHash {
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "审批单与当前尝试参数摘要不一致"
			return
		}
		approval := ApprovalRequestRow{
			ID: t.ApprovalRequestID, TaskID: t.approvalTaskID,
			Status: t.approvalStatus, ExpiresAt: t.approvalExpiresAt,
		}
		effective := EffectiveApprovalStatus(approval, now)
		switch effective {
		case ApprovalPending:
			t.AuthorizationState = "approval_required"
			t.AuthorizationReason = "等待人工审批"
		case ApprovalApproved:
			t.AuthorizationState = "approved"
			t.AuthorizationReason = "审批已通过，等待开始执行"
		case ApprovalRejected:
			t.AuthorizationState = "rejected"
			t.AuthorizationReason = "审批已被拒绝"
		case ApprovalExpired:
			t.AuthorizationState = "expired"
			t.AuthorizationReason = "审批已过期"
		case ApprovalRevoked:
			t.AuthorizationState = "revoked"
			t.AuthorizationReason = "审批已失效"
		case ApprovalConsumed:
			t.AuthorizationState = "consumed"
			t.AuthorizationReason = "审批已使用，不可复用"
		default:
			t.AuthorizationState = "denied"
			t.AuthorizationReason = "审批状态不可用：" + effective
		}
	default:
		t.AuthorizationState = "denied"
		t.AuthorizationReason = firstNonEmpty(t.authReasonMessage, "无有效授权决定")
	}
}
