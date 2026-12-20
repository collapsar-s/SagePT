// ============================================================================
// plans.go · 计划任务（定时扫描）的存储层
//
// 表：scheduled_plans（迁移 0034）。口径的落点见迁移文件头与
// docs/development/需求_计划任务_双栏清单_V1.0.md。
//
// 本层只管行：校验字段形状、CRUD、到期清单。**时间怎么算、到期触发什么**
// 都不在这里 —— 周期语义与触发动作在 server 层（scheduler.go 单点持有）。
// ============================================================================

package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"

	"github.com/sagept/sagept/core/internal/status"
)

// PlanScheduleKind 是周期的两种简单档（口径 §102①：不做完整档）。
const (
	PlanScheduleDaily         = "daily"          // 每天定点，schedule_value = "HH:MM"（本机时区）
	PlanScheduleIntervalHours = "interval_hours" // 每隔 N 小时，schedule_value = "N"
)

// PlanIntervalHoursMax 是"每隔 N 小时"的上限（一周）。
// 再大的周期用"每天定点"表达不了的部分，说明该上完整档了 —— 那是另一次裁定。
const PlanIntervalHoursMax = 168

var planDailyValueRe = regexp.MustCompile(`^([01]\d|2[0-3]):[0-5]\d$`)

// PlanRow 是一行计划任务。
type PlanRow struct {
	ID             string
	Name           string
	ProjectID      string
	Tool           string
	Target         string
	Ports          []int
	ScheduleKind   string
	ScheduleValue  string
	Enabled        bool
	NextRunAt      string // RFC 3339 UTC；保存时由 server 层算好落库
	LastRunAt      string // RFC 3339 UTC；"" = 从未触发
	LastTaskID     string
	LastSkipReason string
	RunCount       int
	CreatedAt      string
	UpdatedAt      string
}

// NewPlan 造一条新计划（id / 时间戳在这里生成；NextRunAt 由 server 层算好再给）。
func NewPlan(name, projectID, tool, target string, ports []int, kind, value string) PlanRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return PlanRow{
		ID:            uuid.NewString(),
		Name:          strings.TrimSpace(name),
		ProjectID:     strings.TrimSpace(projectID),
		Tool:          strings.TrimSpace(tool),
		Target:        strings.TrimSpace(target),
		Ports:         ports,
		ScheduleKind:  strings.TrimSpace(kind),
		ScheduleValue: strings.TrimSpace(value),
		Enabled:       true,
		CreatedAt:     now,
		UpdatedAt:     now,
	}
}

// checkPlanRow 是计划行的入参校验单点（照 checkAgentRow 的定位）。
// 周期代号的形状在这里挡住 —— server 层只管"什么时候跑"，"长什么样"这里说了算。
func checkPlanRow(p PlanRow) *status.Error {
	if strings.TrimSpace(p.Name) == "" {
		return status.InvalidArgument("计划名不能为空")
	}
	if strings.TrimSpace(p.ProjectID) == "" {
		return status.InvalidArgument("计划必须挂在项目下 —— 到期建的任务没有项目挂不住")
	}
	if strings.TrimSpace(p.Tool) == "" {
		return status.InvalidArgument("计划的工具不能为空")
	}
	if strings.TrimSpace(p.Target) == "" {
		return status.InvalidArgument("计划的目标不能为空 —— 没有目标它到点不知道扫谁")
	}
	switch p.ScheduleKind {
	case PlanScheduleDaily:
		if !planDailyValueRe.MatchString(p.ScheduleValue) {
			return status.InvalidArgument("每天定点的时刻必须是 HH:MM（24 小时制）：%q", p.ScheduleValue)
		}
	case PlanScheduleIntervalHours:
		n, err := strconv.Atoi(p.ScheduleValue)
		if err != nil || n < 1 || n > PlanIntervalHoursMax {
			return status.InvalidArgument("每隔 N 小时的 N 必须是 1..%d 的整数：%q", PlanIntervalHoursMax, p.ScheduleValue)
		}
	default:
		return status.InvalidArgument("不认识的周期类型：%s（当前支持 daily / interval_hours）", p.ScheduleKind)
	}
	return nil
}

const planSelect = `SELECT id, name, project_id, tool, target,
	COALESCE(ports,''), schedule_kind, schedule_value, enabled,
	next_run_at, COALESCE(last_run_at,''), COALESCE(last_task_id,''),
	COALESCE(last_skip_reason,''), run_count, created_at, updated_at
	FROM scheduled_plans`

func scanPlan(row interface{ Scan(...any) error }) (PlanRow, error) {
	var (
		p         PlanRow
		portsJSON string
		enabled   int
		runCount  int64
	)
	err := row.Scan(&p.ID, &p.Name, &p.ProjectID, &p.Tool, &p.Target,
		&portsJSON, &p.ScheduleKind, &p.ScheduleValue, &enabled,
		&p.NextRunAt, &p.LastRunAt, &p.LastTaskID,
		&p.LastSkipReason, &runCount, &p.CreatedAt, &p.UpdatedAt)
	if err != nil {
		return PlanRow{}, err
	}
	p.Enabled = enabled != 0
	p.RunCount = int(runCount)
	if portsJSON != "" {
		ports, perr := unmarshalPorts(portsJSON)
		if perr != nil {
			return PlanRow{}, fmt.Errorf("解析计划端口失败: %w", perr)
		}
		p.Ports = ports
	}
	return p, nil
}

// CreatePlanTx 在事务里写入一条计划。
func (s *Store) CreatePlanTx(ctx context.Context, tx *sql.Tx, p PlanRow) error {
	projectID, serr := scopeProjectID(ctx, p.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		p.ProjectID = projectID
	}
	if err := checkPlanRow(p); err != nil {
		return err
	}
	portsJSON, err := marshalPorts(p.Ports)
	if err != nil {
		return status.InvalidArgument("端口写法不对：%v", err)
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO scheduled_plans
		  (id, name, project_id, tool, target, ports,
		   schedule_kind, schedule_value, enabled, next_run_at,
		   last_run_at, last_task_id, last_skip_reason, run_count,
		   created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		p.ID, p.Name, p.ProjectID, p.Tool, p.Target, portsJSON,
		p.ScheduleKind, p.ScheduleValue, boolToInt(p.Enabled), p.NextRunAt,
		p.LastRunAt, p.LastTaskID, p.LastSkipReason, p.RunCount,
		p.CreatedAt, p.UpdatedAt); err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("计划名已存在：%s（名字是它被选中时的唯一标识，不能重名）", p.Name)
		}
		return fmt.Errorf("写入计划失败: %w", err)
	}
	return nil
}

// CreatePlan 自己开事务（仅供内部/测试使用；对外一律走 CreatePlanTx + 三段式）。
func (s *Store) CreatePlan(ctx context.Context, p PlanRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreatePlanTx(ctx, tx, p) })
}

// UpdatePlanTx 在事务里改一条计划的**定义字段**（含启停与重算好的 next_run_at），
// 不动运行记账（last_run_at / last_task_id / last_skip_reason / run_count ——
// 改个名字不能把它跑过几次的账清零）。
//
// 返回影响的行数：0 表示计划不存在（调用方据此报 NOT_FOUND，而不是"改好了"）。
func (s *Store) UpdatePlanTx(ctx context.Context, tx *sql.Tx, p PlanRow) (int64, error) {
	projectID, serr := scopeProjectID(ctx, p.ProjectID)
	if serr != nil {
		return 0, serr
	}
	if projectID != "" {
		p.ProjectID = projectID
	}
	if err := checkPlanRow(p); err != nil {
		return 0, err
	}
	portsJSON, err := marshalPorts(p.Ports)
	if err != nil {
		return 0, status.InvalidArgument("端口写法不对：%v", err)
	}
	query := `
		UPDATE scheduled_plans SET name = ?, tool = ?, target = ?,
		  ports = ?, schedule_kind = ?, schedule_value = ?, enabled = ?,
		  next_run_at = ?, updated_at = ?
		WHERE id = ? AND project_id = ?`
	args := []any{p.Name, p.Tool, p.Target,
		portsJSON, p.ScheduleKind, p.ScheduleValue, boolToInt(p.Enabled),
		p.NextRunAt, time.Now().UTC().Format(time.RFC3339), p.ID, p.ProjectID}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		if isUniqueViolation(err) {
			return 0, status.AlreadyExists("计划名已存在：%s（名字是它被选中时的唯一标识，不能重名）", p.Name)
		}
		return 0, fmt.Errorf("更新计划失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取更新影响行数失败: %w", err)
	}
	if n == 0 && projectID != "" {
		return 0, status.ProjectObjectNotFound("当前项目内不存在")
	}
	return n, nil
}

// DeletePlanTx 在事务里删掉一条计划行，返回删掉的行数（0 = 不存在）。
//
// ⚠️ **历史任务（tasks）一条都不动**（口径 §102①-6）：删的是"以后不再自动发"，
// 不是抹掉发过的任务 —— tasks 是别人的表，不碰。
func (s *Store) DeletePlanTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `DELETE FROM scheduled_plans WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("删除计划失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	if n == 0 && projectID != "" {
		return 0, status.ProjectObjectNotFound("当前项目内不存在")
	}
	return n, nil
}

// GetPlan 按 id 读取。不存在时返回 NOT_FOUND ——「没有」和「共 0 条」是两件事。
func (s *Store) GetPlan(ctx context.Context, id string) (PlanRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return PlanRow{}, serr
	}
	query := planSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row := s.reader.QueryRowContext(ctx, query, args...)
	p, err := scanPlan(row)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return PlanRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return PlanRow{}, status.NotFound("计划不存在：%s", id)
	}
	if err != nil {
		return PlanRow{}, status.Internal("读取计划失败: %v", err)
	}
	return p, nil
}

// ListPlans 列计划（keyword 匹配名称与目标），按 next_run_at 升序 ——
// 最近要跑的排最前，这是计划列表使用者最关心的一列。
func (s *Store) ListPlans(ctx context.Context, keyword string, limit, offset int) ([]PlanRow, int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	cond := "1=1"
	var args []any
	if projectID != "" {
		cond += " AND project_id = ?"
		args = append(args, projectID)
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		cond += " AND (name LIKE ? OR target LIKE ?)"
		args = append(args, "%"+kw+"%", "%"+kw+"%")
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM scheduled_plans WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计计划失败: %v", err)
	}
	if limit <= 0 || limit > 500 {
		limit = 200
	}
	if offset < 0 {
		offset = 0
	}
	rows, err := s.reader.QueryContext(ctx, planSelect+` WHERE `+cond+`
		ORDER BY next_run_at ASC, created_at ASC LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("读取计划列表失败: %v", err)
	}
	defer rows.Close()
	var out []PlanRow
	for rows.Next() {
		p, err := scanPlan(rows)
		if err != nil {
			return nil, 0, status.Internal("扫描计划行失败: %v", err)
		}
		out = append(out, p)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历计划列表失败: %v", err)
	}
	return out, total, nil
}

// ListEnabledPlans 列**启用中**的计划（调度循环每分钟读的那份）。
// 不分页 —— 计划总量就是使用者亲手建的那么几条，全量读。
func (s *Store) ListEnabledPlans(ctx context.Context) ([]PlanRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, serr
	}
	query := planSelect + ` WHERE enabled = 1`
	args := []any{}
	// P1 keeps scheduled triggers offline. This query remains internal-only for
	// startup diagnostics/tests; a public project context never activates it.
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	query += ` ORDER BY next_run_at ASC`
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, status.Internal("读取到期清单失败: %v", err)
	}
	defer rows.Close()
	var out []PlanRow
	for rows.Next() {
		p, err := scanPlan(rows)
		if err != nil {
			return nil, status.Internal("扫描计划行失败: %v", err)
		}
		out = append(out, p)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历到期清单失败: %v", err)
	}
	return out, nil
}

// UpdatePlanRunStateTx 由调度循环记账：这次到底跑没跑成、下次什么时候。
// 独立于 UpdatePlanTx —— 触发记账不能碰定义字段，改定义也不能清触发账。
func (s *Store) UpdatePlanRunStateTx(ctx context.Context, tx *sql.Tx, id string,
	lastRunAt, lastTaskID, nextRunAt, skipReason string, fired bool) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	query := `
		UPDATE scheduled_plans SET last_run_at = ?, last_task_id = ?,
		  next_run_at = ?, last_skip_reason = ?,
		  run_count = run_count + ?, updated_at = ?
		WHERE id = ?`
	args := []any{lastRunAt, lastTaskID, nextRunAt, skipReason,
		boolToInt(fired), time.Now().UTC().Format(time.RFC3339), id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("更新计划触发记账失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("读取触发记账影响行数失败: %w", err)
	}
	if n == 0 {
		if projectID != "" {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		return status.NotFound("计划不存在：%s", id)
	}
	return nil
}

// PlanProjectNames 批量查项目名（ListPlans 的派生列，读时现查 —— 引用不复制）。
func (s *Store) PlanProjectNames(ctx context.Context, ids []string) (map[string]string, *status.Error) {
	out := map[string]string{}
	if len(ids) == 0 {
		return out, nil
	}
	args := argsOf(ids)
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, name FROM projects WHERE id IN (`+inPlaceholders(ids)+`)`, args...)
	if err != nil {
		return nil, status.Internal("读取计划所属项目失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var id, name string
		if err := rows.Scan(&id, &name); err != nil {
			return nil, status.Internal("扫描项目行失败: %v", err)
		}
		out[id] = name
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历项目失败: %v", err)
	}
	return out, nil
}

// PlanTaskStatuses 批量查任务当前状态（"上次结果"列 —— 库是唯一真值，
// 计划行上不留第二份状态快照）。查不到的任务如实缺席，不编状态。
func (s *Store) PlanTaskStatuses(ctx context.Context, ids []string) (map[string]string, *status.Error) {
	out := map[string]string{}
	if len(ids) == 0 {
		return out, nil
	}
	args := argsOf(ids)
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, status FROM tasks WHERE id IN (`+inPlaceholders(ids)+`)`, args...)
	if err != nil {
		return nil, status.Internal("读取计划上次任务状态失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var id, st string
		if err := rows.Scan(&id, &st); err != nil {
			return nil, status.Internal("扫描任务行失败: %v", err)
		}
		out[id] = st
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历任务失败: %v", err)
	}
	return out, nil
}
