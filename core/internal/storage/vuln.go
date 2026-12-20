package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/vulnerability"
)

// VulnRow 对应 vulns 表（migrations/sqlite/0008 + 0012，逐字段对应）。
//
// 扫描来源与验证记录属后续批次，到时另起新表，不改本表
// （迁移只增不改的历史纪律）。
type VulnRow struct {
	ID            string
	ProjectID     string
	Title         string
	VulnType      string // 类型显示名直接落库（代号未定稿，见 proto 文件头说明）
	Severity      string // critical / high / medium / low / info
	Status        string // 见 internal/vulnerability（唯一出处）
	CveID         string
	AffectedAsset string
	Description   string
	Source        string // manual / scan
	FoundAt       string
	CreatedAt     string
	UpdatedAt     string
	// Evidence 是证据的 JSON 文本（迁移 0012）。**保持字符串**、不在这里解析：
	// 存储层不做领域判断，解析与门槛校验都在 `internal/vulnerability`（单点）。
	Evidence string
	// TaskID（迁移 0018）：这条漏洞**是哪次任务**打出来的（0015 的溯源线延续）。
	// 人工登记的漏洞为空串（它没有任务来源）；迁移前的历史扫描漏洞也是空串
	// —— 不知道就留空，不猜（界面显示「—」）。
	TaskID string
	// PocID / PocResult（迁移 0015，T-07-B）：这条漏洞**是哪条检测规则打出来的**，
	// 以及那条规则在**这个目标上**命中的具体表现。
	// 人工登记的漏洞两列都为空（它没有规则来源）。
	PocID     string
	PocResult string
}

// 严重程度代号。来源：界面侧产品定义 specs/vulns.py 的 SEVERITY_KEY（定稿）。
const (
	VulnSeverityCritical = "critical"
	VulnSeverityHigh     = "high"
	VulnSeverityMedium   = "medium"
	VulnSeverityLow      = "low"
	VulnSeverityInfo     = "info"
)

// 状态代号**刻意不在这里定义**：唯一出处是 `internal/vulnerability` 包 ——
// 那里同时放着流转表，代号与规则放在一起才不会分叉（裁定 C-10 / C-34）。
// 曾有一份 `pending_confirmation` 之类的定义留在这里，是 V6.0 时代的派生物，已删除。

var vulnSeverities = map[string]bool{
	VulnSeverityCritical: true, VulnSeverityHigh: true, VulnSeverityMedium: true,
	VulnSeverityLow: true, VulnSeverityInfo: true,
}

// ValidVulnSeverity 供服务层在入口处校验（单点强制，界面传什么不算数）。
func ValidVulnSeverity(code string) bool { return vulnSeverities[code] }

// IsHighSeverity 判一条漏洞算不算**高风险**（严重 + 高危）。
//
// ⚠️ **「高风险」全平台只有这一份判据**，三处都用它、都不许自己再写一遍：
//   - 项目列表的「风险」筛选（高风险项目 = 名下有 ≥1 条高风险漏洞）
//   - 项目列表 / 首页统计卡的「高风险」
//   - `Project.high_risk_vuln_count`
//
// 为什么与代号放在同一个文件：**代号与规则放在一起才不会分叉** ——
// 与状态代号刻意集中在 `internal/vulnerability` 是同一条理由。
// 本项目"同一语义两处实现"的缺陷已复发多次（最近一次是 2026-09-20
// 外部工具类型清单散在五处），所以判据宁可多写两行注释，也不允许各写一份。
//
// 口径：`medium` / `low` / `info` **不算**高风险 —— "有中危漏洞"不是高风险项目，
// 否则项目只要被扫过一次就几乎必然变红，这个筛选也就没用了。
func IsHighSeverity(code string) bool {
	return code == VulnSeverityCritical || code == VulnSeverityHigh
}

// ValidVulnStatus 同上。委托给状态机包 —— 校验规则只有一份。
func ValidVulnStatus(code string) bool { return vulnerability.Valid(code) }

// NewVuln 构造一条人工登记的漏洞记录。
//
// 创建一律置 discovered（新发现）：生命周期必须从起点开始，
// 否则会造出"跳过发现直接已关闭"的无痕记录。
// source 恒为 manual；scan 来源有自己的产生路径，不允许从这里冒充。
func NewVuln(projectID, title, vulnType, severity, cveID, affectedAsset, description string) VulnRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return VulnRow{
		ID:            uuid.NewString(),
		ProjectID:     projectID,
		Title:         strings.TrimSpace(title),
		VulnType:      strings.TrimSpace(vulnType),
		Severity:      severity,
		Status:        vulnerability.StatusDiscovered,
		CveID:         strings.TrimSpace(cveID),
		AffectedAsset: strings.TrimSpace(affectedAsset),
		Description:   strings.TrimSpace(description),
		Source:        "manual",
		FoundAt:       now,
		CreatedAt:     now,
		UpdatedAt:     now,
	}
}

// NewScanVuln 构造一条**扫描命中**的漏洞（T-07-B）。
//
// 与 `NewVuln` 的两处差别，都是有意的：
//
//  1. `source` 是 `scan` 而不是 `manual` —— 两者的区别是"谁发现的"，
//     而 0008 建表时就把这两个值定下来了（人工登记不许冒充扫描结果）。
//  2. 带上 `poc_id`（哪条规则）与 `poc_result`（在这台目标上命中了什么），
//     以及**证据**（原始请求 / 响应）。
//
// ⚠️ 状态同样一律从 `discovered` 起步 —— 扫描只负责"发现"，
// **不能自己把自己确认成真漏洞**（那正是证据门槛与人工确认要拦的事）。
// 但证据**随命中一起落库**（扫描天然有请求与响应），所以它可以**直接**往
// 「待确认」推进，不用再补一次证据。
func NewScanVuln(projectID, taskID, title, vulnType, severity, cveID, affectedAsset,
	description, evidence, pocID, pocResult string) VulnRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return VulnRow{
		ID:            uuid.NewString(),
		ProjectID:     projectID,
		TaskID:        strings.TrimSpace(taskID),
		Title:         strings.TrimSpace(title),
		VulnType:      strings.TrimSpace(vulnType),
		Severity:      severity,
		Status:        vulnerability.StatusDiscovered,
		CveID:         strings.TrimSpace(cveID),
		AffectedAsset: strings.TrimSpace(affectedAsset),
		Description:   strings.TrimSpace(description),
		Source:        "scan",
		FoundAt:       now,
		CreatedAt:     now,
		UpdatedAt:     now,
		Evidence:      evidence,
		PocID:         pocID,
		PocResult:     pocResult,
	}
}

// CreateVulnTx 在事务里写入漏洞记录（供服务层把业务写入与审计三段式放进同一事务）。
func (s *Store) CreateVulnTx(ctx context.Context, tx *sql.Tx, v VulnRow) error {
	projectID, serr := scopeProjectID(ctx, v.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		v.ProjectID = projectID
	}
	if v.TaskID != "" {
		var taskProject string
		err := tx.QueryRowContext(ctx,
			`SELECT project_id FROM tasks WHERE id = ?`, v.TaskID).Scan(&taskProject)
		if errors.Is(err, sql.ErrNoRows) || (err == nil && taskProject != v.ProjectID) {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		if err != nil {
			return fmt.Errorf("校验漏洞来源任务失败: %w", err)
		}
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO vulns
		  (id, project_id, title, vuln_type, severity, status, cve_id,
		   affected_asset, description, source, found_at, created_at, updated_at, evidence,
		   poc_id, poc_result, task_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		v.ID, v.ProjectID, v.Title, nullable(v.VulnType), v.Severity, v.Status,
		nullable(v.CveID), nullable(v.AffectedAsset), nullable(v.Description),
		v.Source, v.FoundAt, v.CreatedAt, v.UpdatedAt, nullable(v.Evidence),
		nullable(v.PocID), nullable(v.PocResult), v.TaskID)
	if err != nil {
		return fmt.Errorf("写入漏洞记录失败: %w", err)
	}
	return nil
}

// CreateVuln 自己开事务（仅供内部/测试使用）。
func (s *Store) CreateVuln(ctx context.Context, v VulnRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateVulnTx(ctx, tx, v) })
}

// GetVuln 按 id 读取。
func (s *Store) GetVuln(ctx context.Context, id string) (VulnRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return VulnRow{}, serr
	}
	query := vulnSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row := s.reader.QueryRowContext(ctx, query, args...)
	v, err := scanVuln(row)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return VulnRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return VulnRow{}, status.NotFound("漏洞记录不存在：%s", id)
	}
	if err != nil {
		return VulnRow{}, status.Internal("读取漏洞记录失败: %v", err)
	}
	return v, nil
}

// CountVulnsByTask 统计某条任务命中的漏洞数。
//
// 给谁用：工作流的工具节点把产出折成信封时，漏洞扫描任务的 `count`
// 要回答"这次命中了几条漏洞"—— 漏洞写在 vulns 表（不在 scan_results），
// 没有这个查询就只能给出写死的 0，而 `{{工具节点.output.count}} > 0`
// 这类判断会**永远为假**（静默误判，正是 Schema 这批要消灭的东西）。
func (s *Store) CountVulnsByTask(ctx context.Context, taskID string) (int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `SELECT COUNT(*) FROM vulns WHERE task_id = ?`
	args := []any{taskID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		query, args...).Scan(&total); err != nil {
		return 0, status.Internal("统计任务的命中漏洞数失败: %v", err)
	}
	return total, nil
}

// ListVulns 列出漏洞，可按项目 / 严重程度 / 状态过滤，keyword 匹配标题 / CVE / 资产。
//
// 筛选条件在后端实现（此域的显示值与落库值是一对一，不存在任务状态那种
// "一个显示名对应多个落库值"的问题），排序按发现时间倒序 —— 最新发现的排最前。
func (s *Store) ListVulns(ctx context.Context, projectID, severity, vulnStatus, keyword string, limit, offset int) ([]VulnRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	cond := "1=1"
	args := []any{}
	if projectID != "" {
		cond += " AND project_id = ?"
		args = append(args, projectID)
	}
	if severity != "" {
		cond += " AND severity = ?"
		args = append(args, severity)
	}
	if vulnStatus != "" {
		cond += " AND status = ?"
		args = append(args, vulnStatus)
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		like := "%" + kw + "%"
		cond += " AND (title LIKE ? OR COALESCE(cve_id,'') LIKE ? OR COALESCE(affected_asset,'') LIKE ?)"
		args = append(args, like, like, like)
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM vulns WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计漏洞失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		vulnSelect+" WHERE "+cond+" ORDER BY found_at DESC, created_at DESC LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询漏洞失败: %v", err)
	}
	defer rows.Close()

	var out []VulnRow
	for rows.Next() {
		v, err := scanVuln(rows)
		if err != nil {
			return nil, 0, status.Internal("解析漏洞行失败: %v", err)
		}
		out = append(out, v)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历漏洞失败: %v", err)
	}
	return out, total, nil
}

// ListVulnsByTask 列出**某一次任务**打出来的漏洞（按发现时间倒序），并返回总数。
//
// 为什么单开一条（对外 MCP 批次）：`ListVulns` 的过滤维度是项目 / 严重程度 / 状态，
// 没有"任务"这一维。给外部 AI 返回明细时必须回答"**这次扫描命中了什么**"——
// 用项目维度拉一遍再在 Go 里筛，会把整个项目的漏洞都读出来，且总量口径也算错。
// 与 `CountVulnsByTask`（工作流信封用）同一条 WHERE，两处口径必须一致。
func (s *Store) ListVulnsByTask(ctx context.Context, taskID string, limit int) ([]VulnRow, int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	scopeCond := ""
	scopeArgs := []any{}
	if projectID != "" {
		scopeCond = ` AND project_id = ?`
		scopeArgs = append(scopeArgs, projectID)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM vulns WHERE task_id = ?`+scopeCond,
		append([]any{taskID}, scopeArgs...)...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计任务的命中漏洞数失败: %v", err)
	}
	if limit <= 0 {
		limit = 200
	}
	rows, err := s.reader.QueryContext(ctx,
		vulnSelect+" WHERE task_id = ?"+scopeCond+" ORDER BY found_at DESC LIMIT ?",
		append(append([]any{taskID}, scopeArgs...), limit)...)
	if err != nil {
		return nil, 0, status.Internal("查询任务漏洞失败: %v", err)
	}
	defer rows.Close()

	out := []VulnRow{}
	for rows.Next() {
		v, err := scanVuln(rows)
		if err != nil {
			return nil, 0, status.Internal("解析漏洞行失败: %v", err)
		}
		out = append(out, v)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历任务漏洞失败: %v", err)
	}
	return out, total, nil
}

// UpdateVulnStatusTx 在事务里改状态并写入证据
// （供服务层把业务写入与审计三段式放进同一事务）。
//
// `evidence` 是**整列的新值**（空串 = 置空）。"留空表示不动已有证据"这条语义
// 由调用方（服务层）负责兑现 —— 存储层只管把给它的值写进去，不猜意图。
func (s *Store) UpdateVulnStatusTx(ctx context.Context, tx *sql.Tx, id, toStatus, evidence, updatedAt string) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	query := `UPDATE vulns SET status = ?, evidence = ?, updated_at = ? WHERE id = ?`
	args := []any{toStatus, nullable(evidence), updatedAt, id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("更新漏洞状态失败: %w", err)
	}
	// 行不存在要让上层知道 —— 否则"改了个不存在的漏洞"会静默成功。
	if n, _ := res.RowsAffected(); n == 0 {
		if projectID != "" {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		return status.NotFound("漏洞记录不存在：%s", id)
	}
	return nil
}

// UpdateVulnStatus 自己开事务（仅供内部/测试使用）。
func (s *Store) UpdateVulnStatus(ctx context.Context, id, toStatus, evidence string) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateVulnStatusTx(ctx, tx, id, toStatus, evidence,
			time.Now().UTC().Format(time.RFC3339))
	})
}

// UpdateVulnTx 更新漏洞的**基本信息**（供服务层把业务写入与审计三段式放进同一事务）。
//
// ⚠️ 这条 SQL 里**没有** status / evidence / project_id —— 与 proto 的
// `UpdateVulnRequest` "结构上不放状态字段"是**同一个意图，这里再上一道锁**：
// 就算哪天有人往调用点塞了个别的状态值，这条语句也写不进去。
// 状态只能走 `UpdateVulnStatusTx`（那条带流转表校验与证据门槛）。
//
// 语义是**整体替换**（空串 = 清空该字段），与 proto 注释一致 ——
// 不是 `UpdateVulnStatusTx` 那种"留空 = 不动"。
func (s *Store) UpdateVulnTx(ctx context.Context, tx *sql.Tx, id, title, vulnType, severity,
	cveID, affectedAsset, description, updatedAt string) error {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return serr
	}
	query := `
		UPDATE vulns
		   SET title = ?, vuln_type = ?, severity = ?, cve_id = ?,
		       affected_asset = ?, description = ?, updated_at = ?
		 WHERE id = ?`
	args := []any{title, nullable(vulnType), severity, nullable(cveID),
		nullable(affectedAsset), nullable(description), updatedAt, id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("更新漏洞基本信息失败: %w", err)
	}
	// 行不存在要让上层知道 —— 否则"改了个不存在的漏洞"会静默成功。
	if n, _ := res.RowsAffected(); n == 0 {
		if projectID != "" {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		return status.NotFound("漏洞记录不存在：%s", id)
	}
	return nil
}

// UpdateVuln 自己开事务（仅供内部/测试使用）。
func (s *Store) UpdateVuln(ctx context.Context, id, title, vulnType, severity,
	cveID, affectedAsset, description string) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.UpdateVulnTx(ctx, tx, id, title, vulnType, severity, cveID,
			affectedAsset, description, time.Now().UTC().Format(time.RFC3339))
	})
}

// ------------------------------------------------------------------ 内部

const vulnSelect = `SELECT id, project_id, title, COALESCE(vuln_type,''), severity, status,
	COALESCE(cve_id,''), COALESCE(affected_asset,''), COALESCE(description,''),
	source, found_at, created_at, updated_at, COALESCE(evidence,''),
	COALESCE(poc_id,''), COALESCE(poc_result,''), COALESCE(task_id,'') FROM vulns`

func scanVuln(r rowScanner) (VulnRow, error) {
	var v VulnRow
	err := r.Scan(&v.ID, &v.ProjectID, &v.Title, &v.VulnType, &v.Severity, &v.Status,
		&v.CveID, &v.AffectedAsset, &v.Description, &v.Source, &v.FoundAt, &v.CreatedAt,
		&v.UpdatedAt, &v.Evidence, &v.PocID, &v.PocResult, &v.TaskID)
	return v, err
}
