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
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// SkillRow 对应 skills 表（migrations/sqlite/0023，逐字段对应设计方案 V6.2 §7.3.8）。
//
// ⚠️ **本结构里没有风险级别、没有产出结构** —— 它们是**派生**的，不是存的：
// 风险级别取绑定工具的风险级别（`tools.Spec.RiskLevel`，§6.3.3 关键约束第 1 条），
// 产出字段表复用 `tools.Spec.Output` 那一份。存副本就会在改工具时漂移。
// 也没有 `Command` —— 技能的执行只能是"绑定工具 + 参数"，见迁移 0023 的文件头。
type SkillRow struct {
	ID          string
	OwnerKind   string
	ProjectID   string
	Name        string
	Category    string
	Description string
	Version     string
	Status      string
	// Tool 是**绑定工具的标识**：内置落库代号，或外部登记的 id。
	// 本包不解析它（那是 `tools.Resolve` 的事，唯一入口不在这里）。
	Tool string
	// InputSchema 是参数约定的 JSON 文本。本包只保证它**是合法 JSON 且带
	// `additionalProperties: false`**（设计 §6.3.3「参数严格校验」），
	// 不解释里面的语义。
	InputSchema string
	// TimeoutSeconds 为 0 表示"用绑定工具的默认超时"（不是"超时为 0 秒"）。
	TimeoutSeconds int64
	MaxConcurrency int64
	CreatedAt      string
	UpdatedAt      string
}

// 技能的两种状态。**落库代号唯一出处就是这里**（迁移 0023 的注释与它对齐）。
//
// ⚠️ **只有两态**：设计 §8.1 给 SkillService 的方法里，"启停"就是
// `SetSkillEnabled` 一个开关，没有第三档。界面外壳曾自造一个「草稿」并做成筛选项
// —— 那会是一个永远筛不出结果的选项，落地时按真相源去掉（见设计 §7.3.8）。
const (
	SkillStatusEnabled  = "enabled"
	SkillStatusDisabled = "disabled"
)

var skillStatuses = map[string]bool{
	SkillStatusEnabled:  true,
	SkillStatusDisabled: true,
}

// ValidSkillStatus 供服务层在入口处校验（单点强制，调用方传什么不算数）。
func ValidSkillStatus(code string) bool { return skillStatuses[code] }

// SkillStatuses 列出全部合法状态（顺序固定，供断言与展示用）。
func SkillStatuses() []string {
	return []string{SkillStatusEnabled, SkillStatusDisabled}
}

// 技能分类（设计 §6.3.3「典型技能」归纳出的五类）。**落库代号唯一出处就是这里**；
// 中文名在界面侧翻译（`mapping.SKILL_CATEGORY_NAME`）—— 与风险级别同一套做法。
const (
	SkillCategoryRecon    = "recon"    // 信息收集
	SkillCategoryVuln     = "vuln"     // 漏洞检测
	SkillCategoryQuery    = "query"    // 数据查询
	SkillCategoryAnalysis = "analysis" // AI 分析
	SkillCategoryOutput   = "output"   // 结果输出
)

var skillCategories = map[string]bool{
	SkillCategoryRecon:    true,
	SkillCategoryVuln:     true,
	SkillCategoryQuery:    true,
	SkillCategoryAnalysis: true,
	SkillCategoryOutput:   true,
}

// ValidSkillCategory 供服务层在入口处校验。
func ValidSkillCategory(code string) bool { return skillCategories[code] }

// SkillCategories 列出全部分类（顺序固定，供断言与展示用）。
func SkillCategories() []string {
	return []string{
		SkillCategoryRecon, SkillCategoryVuln, SkillCategoryQuery,
		SkillCategoryAnalysis, SkillCategoryOutput,
	}
}

// ValidateSkillInputSchema 校验"参数约定"满足设计 §6.3.3 的参数严格校验。
//
// 判据（设计原文）：`input_schema` 是 JSON Schema，且**必须带
// `additionalProperties: false`** —— 未知参数一律拒绝。
//
// 为什么校验落在**存储层**（唯一写者）：写在服务层就是"多一个可能被绕过的判断点"，
// 而写不进去的坏 schema 才是真正拦得住的 schema（fail-closed）。
func ValidateSkillInputSchema(raw string) *status.Error {
	s := strings.TrimSpace(raw)
	if s == "" {
		return status.InvalidArgument(
			"技能的参数约定（input_schema）不能为空：至少要写出这个技能接受哪些参数，" +
				"否则模型可以往里塞任意参数")
	}
	var obj map[string]any
	if err := json.Unmarshal([]byte(s), &obj); err != nil {
		return status.InvalidArgument("技能的参数约定不是合法 JSON 对象：%v", err)
	}
	ap, ok := obj["additionalProperties"]
	if !ok {
		return status.InvalidArgument(
			"技能的参数约定缺少 additionalProperties: false —— 设计 §6.3.3 要求未知参数一律拒绝，" +
				"缺了它等于允许模型传任意参数")
	}
	if b, isBool := ap.(bool); !isBool || b {
		return status.InvalidArgument(
			"技能的参数约定里 additionalProperties 必须是 false（未知参数一律拒绝），实际是 %v", ap)
	}
	return nil
}

// NewSkill 构造一个待建的技能。id 与时间戳在这里生成。
//
// ⚠️ **状态必须由调用方显式给出**，不给默认值 —— 初始状态是按绑定工具的
// **风险级别派生**的（destructive → 停用，其余 → 启用，§7.3.8 派生表），
// 而风险级别只有 `tools.Resolve` 知道（本包不认识工具领域模型）。
// 让调用方必须想一次，好过给一个会被忘记覆盖的默认值。
func NewSkill(name, category, tool, inputSchema, status string) SkillRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return SkillRow{
		ID:             uuid.NewString(),
		OwnerKind:      "platform",
		Name:           strings.TrimSpace(name),
		Category:       strings.TrimSpace(category),
		Tool:           strings.TrimSpace(tool),
		InputSchema:    strings.TrimSpace(inputSchema),
		Status:         strings.TrimSpace(status),
		Version:        "1.0.0",
		MaxConcurrency: 1,
		CreatedAt:      now,
		UpdatedAt:      now,
	}
}

func NewProjectSkill(
	projectID, name, category, tool, inputSchema, status string,
) SkillRow {
	skill := NewSkill(name, category, tool, inputSchema, status)
	skill.OwnerKind = "project"
	skill.ProjectID = strings.TrimSpace(projectID)
	return skill
}

const skillSelect = `SELECT id, owner_kind, COALESCE(project_id,''),
	name, COALESCE(category,''), COALESCE(description,''),
	COALESCE(version,''), COALESCE(status,''), tool, input_schema,
	COALESCE(timeout_seconds,0), COALESCE(max_concurrency,1),
	created_at, updated_at FROM skills`

// CreateSkillTx 在事务里写入技能（供服务层把业务写入与审计三段式放进同一事务）。
func (s *Store) CreateSkillTx(ctx context.Context, tx *sql.Tx, sk SkillRow) error {
	ownerKind, projectID, serr := catalogOwnership(ctx, sk.OwnerKind, sk.ProjectID)
	if serr != nil {
		return serr
	}
	sk.OwnerKind = ownerKind
	sk.ProjectID = projectID
	if err := checkSkillRow(sk); err != nil {
		return err
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO skills
		  (id, owner_kind, project_id, name, category, description, version, status,
		   tool, input_schema, timeout_seconds, max_concurrency, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		sk.ID, sk.OwnerKind, nullable(sk.ProjectID), sk.Name, sk.Category,
		nullable(sk.Description), sk.Version, sk.Status,
		sk.Tool, sk.InputSchema, nullableInt(sk.TimeoutSeconds), sk.MaxConcurrency,
		sk.CreatedAt, sk.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("技能名已存在：%s（技能名是它被选中时的唯一标识，不能重名）", sk.Name)
		}
		return fmt.Errorf("写入技能失败: %w", err)
	}
	return nil
}

// CreateSkill 自己开事务（仅供内部/测试使用；对外一律走 CreateSkillTx + 三段式）。
func (s *Store) CreateSkill(ctx context.Context, sk SkillRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateSkillTx(ctx, tx, sk) })
}

// UpdateSkillTx 在事务里改一个技能的可编辑字段（不改 id / created_at）。
//
// 返回影响的行数：0 表示技能不存在（调用方据此报 NOT_FOUND，而不是"改好了"）。
func (s *Store) UpdateSkillTx(ctx context.Context, tx *sql.Tx, sk SkillRow) (int64, error) {
	if err := checkSkillRow(sk); err != nil {
		return 0, err
	}
	query := `
		UPDATE skills SET name = ?, category = ?, description = ?, version = ?,
		  status = ?, tool = ?, input_schema = ?, timeout_seconds = ?,
		  max_concurrency = ?, updated_at = ?
		WHERE id = ?`
	args := []any{sk.Name, sk.Category, nullable(sk.Description), sk.Version, sk.Status,
		sk.Tool, sk.InputSchema, nullableInt(sk.TimeoutSeconds), sk.MaxConcurrency,
		time.Now().UTC().Format(time.RFC3339), sk.ID}
	condition, scopeArgs, serr := skillWriteCondition(ctx)
	if serr != nil {
		return 0, serr
	}
	query += condition
	args = append(args, scopeArgs...)
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		if isUniqueViolation(err) {
			return 0, status.AlreadyExists("技能名已存在：%s（技能名是它被选中时的唯一标识，不能重名）", sk.Name)
		}
		return 0, fmt.Errorf("更新技能失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取更新影响行数失败: %w", err)
	}
	return n, nil
}

// SetSkillStatusTx 只改状态（启用 / 停用 / 草稿），并把 updated_at 前移。
//
// 单独一个方法而不是"读出来改一个字段再整体写回"：状态是使用者最常动的一格，
// 整体写回会把别人刚改过的参数一起覆盖掉。
// 返回影响的行数：0 表示技能不存在。
func (s *Store) SetSkillStatusTx(ctx context.Context, tx *sql.Tx, id, st string) (int64, error) {
	if !ValidSkillStatus(st) {
		return 0, status.InvalidArgument("技能状态必须是 %v 之一，收到「%s」", SkillStatuses(), st)
	}
	condition, args, serr := skillWriteCondition(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `UPDATE skills SET status = ?, updated_at = ? WHERE id = ?` + condition
	queryArgs := append([]any{st, time.Now().UTC().Format(time.RFC3339), id}, args...)
	res, err := tx.ExecContext(ctx, query, queryArgs...)
	if err != nil {
		return 0, fmt.Errorf("更新技能状态失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取状态变更影响行数失败: %w", err)
	}
	return n, nil
}

// DeleteSkillTx 在事务里删掉一个技能，返回删掉的行数（0 = 不存在）。
func (s *Store) DeleteSkillTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	condition, args, serr := skillWriteCondition(ctx)
	if serr != nil {
		return 0, serr
	}
	res, err := tx.ExecContext(ctx, `DELETE FROM skills WHERE id = ?`+condition,
		append([]any{id}, args...)...)
	if err != nil {
		return 0, fmt.Errorf("删除技能失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	return n, nil
}

// SkillNameExists 按名字查技能在不在（预置导入的幂等判据）。
//
// 为什么按名判：`skills.name` 上有 UNIQUE 约束，而技能名是它在四处
// （AI 助手 / 智能体 / 工作流 / 人工任务）被选中时的唯一人话标识 ——
// 预置导入用"名字"当判重键，与使用者在界面上看到的是同一个东西。
//
// ⚠️ 它是**预检**，不是判据的终点：两个并发导入仍可能同时查到"不存在"，
// 真正兜底的是数据库上的唯一约束（`CreateSkillTx` 会报 ALREADY_EXISTS）。
func (s *Store) SkillNameExists(ctx context.Context, name string) (bool, *status.Error) {
	ownerKind, projectID, serr := scopeSkillRead(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT COUNT(1) FROM skills WHERE name = ?`
	args := []any{strings.TrimSpace(name)}
	if ownerKind != "" {
		query += ` AND owner_kind = ?`
		args = append(args, ownerKind)
	}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var n int64
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(&n)
	if err != nil {
		return false, status.Internal("按名字查技能失败: %v", err)
	}
	return n > 0, nil
}

// GetSkill 按 id 读取。不存在时返回 NOT_FOUND —— **「没有」和「共 0 条」是两件事**。
func (s *Store) GetSkill(ctx context.Context, id string) (SkillRow, *status.Error) {
	query, args, serr := skillReadFilter(ctx)
	if serr != nil {
		return SkillRow{}, serr
	}
	query = skillSelect + ` WHERE id = ?` + query
	args = append([]any{id}, args...)
	row := s.reader.QueryRowContext(ctx, query, args...)
	sk, err := scanSkill(row)
	if errors.Is(err, sql.ErrNoRows) {
		if _, ok := projectscope.FromContext(ctx); ok {
			return SkillRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return SkillRow{}, status.NotFound("技能不存在：%s", id)
	}
	if err != nil {
		return SkillRow{}, status.Internal("读取技能失败: %v", err)
	}
	return sk, nil
}

// ListSkills 列技能，可按分类 / 状态过滤，keyword 同时匹配技能名与绑定工具。
//
// 排序按技能名：技能是"一份能力清单"，按名字排最好找（不像会话按时间倒序）。
func (s *Store) ListSkills(ctx context.Context, keyword, category, statusFilter string, limit, offset int) ([]SkillRow, int64, *status.Error) {
	cond, args, err := skillFilter(keyword, category, statusFilter)
	if err != nil {
		return nil, 0, err
	}
	scopeCond, scopeArgs, serr := skillReadFilter(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	cond += scopeCond
	args = append(args, scopeArgs...)

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM skills WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计技能失败: %v", err)
	}

	if limit <= 0 || limit > 500 {
		limit = 200
	}
	// ⚠️ 这里不能写 `rows, err :=` —— `err` 已被上面 skillFilter 的返回值占成
	// `*status.Error`，复用会编译不过（同名的两个 err 语义不同，别省这个变量名）。
	dbRows, qerr := s.reader.QueryContext(ctx,
		skillSelect+" WHERE "+cond+" ORDER BY name, id LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if qerr != nil {
		return nil, 0, status.Internal("查询技能失败: %v", qerr)
	}
	defer dbRows.Close()

	var out []SkillRow
	for dbRows.Next() {
		sk, serr := scanSkill(dbRows)
		if serr != nil {
			return nil, 0, status.Internal("解析技能行失败: %v", serr)
		}
		out = append(out, sk)
	}
	if serr := dbRows.Err(); serr != nil {
		return nil, 0, status.Internal("遍历技能失败: %v", serr)
	}
	return out, total, nil
}

// ListEnabledSkills 列出**已启用**的技能（按技能名）。
//
// 这是"AI 这一轮能用哪些能力"的取数口（技能中心生效链路的输入）。
// 只返回 enabled —— 停用与草稿都不该出现在给模型的清单里。
func (s *Store) ListEnabledSkills(ctx context.Context) ([]SkillRow, *status.Error) {
	scopeCond, scopeArgs, serr := skillReadFilter(ctx)
	if serr != nil {
		return nil, serr
	}
	query := skillSelect + ` WHERE status = ?` + scopeCond + ` ORDER BY name, id`
	rows, err := s.reader.QueryContext(ctx,
		query, append([]any{SkillStatusEnabled}, scopeArgs...)...)
	if err != nil {
		return nil, status.Internal("查询已启用技能失败: %v", err)
	}
	defer rows.Close()

	var out []SkillRow
	for rows.Next() {
		sk, err := scanSkill(rows)
		if err != nil {
			return nil, status.Internal("解析技能行失败: %v", err)
		}
		out = append(out, sk)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历技能失败: %v", err)
	}
	return out, nil
}

// CountSkillsByStatus 一次分组算出各状态的技能条数（避免逐行问一次库）。
//
// 返回的 map 一定含全部合法状态键（没有的记 0）—— 界面统计卡不该因为
// "某一档恰好没有"就少一格，那看起来像坏了。
func (s *Store) CountSkillsByStatus(ctx context.Context) (map[string]int64, *status.Error) {
	out := map[string]int64{}
	for _, st := range SkillStatuses() {
		out[st] = 0
	}
	scopeCond, scopeArgs, serr := skillReadFilter(ctx)
	if serr != nil {
		return nil, serr
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT status, COUNT(*) FROM skills WHERE 1=1`+scopeCond+
			` GROUP BY status`, scopeArgs...)
	if err != nil {
		return nil, status.Internal("统计技能状态失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var st string
		var n int64
		if err := rows.Scan(&st, &n); err != nil {
			return nil, status.Internal("解析技能状态统计失败: %v", err)
		}
		out[st] = n
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历技能状态统计失败: %v", err)
	}
	return out, nil
}

// ---------------------------------------------------------------- 内部

// skillFilter 拼过滤条件。分类 / 状态不认识就当场拒 —— 静默返回空列表
// 会让使用者以为"真的没有"，而其实是筛错了（本项目"死筛选项"的形态之一）。
// ⚠️ 形参不能叫 `status` —— 会把 `status` 包名遮住，后面 `status.Internal` 全编译不过
// （本文件第一版就踩了：7 处报错，全因一个参数名）。
func skillFilter(keyword, category, statusFilter string) (string, []any, *status.Error) {
	cond := "1=1"
	args := []any{}
	if kw := strings.TrimSpace(keyword); kw != "" {
		cond += " AND (name LIKE ? OR tool LIKE ?)"
		args = append(args, "%"+kw+"%", "%"+kw+"%")
	}
	if c := strings.TrimSpace(category); c != "" {
		if !ValidSkillCategory(c) {
			return "", nil, status.InvalidArgument("技能分类必须是 %v 之一，收到「%s」", SkillCategories(), c)
		}
		cond += " AND category = ?"
		args = append(args, c)
	}
	if st := strings.TrimSpace(statusFilter); st != "" {
		if !ValidSkillStatus(st) {
			return "", nil, status.InvalidArgument("技能状态必须是 %v 之一，收到「%s」", SkillStatuses(), st)
		}
		cond += " AND status = ?"
		args = append(args, st)
	}
	return cond, args, nil
}

// checkSkillRow 是写入前的统一校验（新增与更新共用同一份判据，避免两处漂移）。
func checkSkillRow(sk SkillRow) *status.Error {
	if strings.TrimSpace(sk.Name) == "" {
		return status.InvalidArgument("技能名不能为空")
	}
	if !ValidSkillCategory(sk.Category) {
		return status.InvalidArgument("技能分类必须是 %v 之一，收到「%s」", SkillCategories(), sk.Category)
	}
	if !ValidSkillStatus(sk.Status) {
		return status.InvalidArgument("技能状态必须是 %v 之一，收到「%s」", SkillStatuses(), sk.Status)
	}
	if strings.TrimSpace(sk.Tool) == "" {
		return status.InvalidArgument("技能必须绑定一个工具（绑定哪个已登记工具是它唯一能做事的途径）")
	}
	if sk.MaxConcurrency < 1 {
		return status.InvalidArgument("技能并发数至少为 1，收到 %d", sk.MaxConcurrency)
	}
	return ValidateSkillInputSchema(sk.InputSchema)
}

func scanSkill(r rowScanner) (SkillRow, error) {
	var sk SkillRow
	if err := r.Scan(&sk.ID, &sk.OwnerKind, &sk.ProjectID,
		&sk.Name, &sk.Category, &sk.Description, &sk.Version,
		&sk.Status, &sk.Tool, &sk.InputSchema, &sk.TimeoutSeconds,
		&sk.MaxConcurrency, &sk.CreatedAt, &sk.UpdatedAt); err != nil {
		return SkillRow{}, err
	}
	return sk, nil
}

func skillReadFilter(ctx context.Context) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return " AND owner_kind <> 'unassigned'", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return " AND owner_kind = 'platform'", nil, nil
	case projectscope.ClassProject:
		return ` AND (owner_kind = 'platform'
			OR (owner_kind = 'project' AND project_id = ?))`,
			[]any{resolved.ProjectID}, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效技能访问作用域")
	}
}

func scopeSkillRead(ctx context.Context) (string, string, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return "platform", "", nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return "platform", "", nil
	case projectscope.ClassProject:
		return "project", resolved.ProjectID, nil
	default:
		return "", "", status.ProjectScopeRequired("缺少有效技能访问作用域")
	}
}

func skillWriteCondition(ctx context.Context) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return "", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return " AND owner_kind = 'platform'", nil, nil
	case projectscope.ClassProject:
		return " AND owner_kind = 'project' AND project_id = ?",
			[]any{resolved.ProjectID}, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效技能写入作用域")
	}
}
