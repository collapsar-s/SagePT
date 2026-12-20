package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/agent"
	"github.com/sagept/sagept/core/internal/status"
)

// AgentRow 对应 agents 表（migrations/sqlite/0024，逐字段对应设计方案 V6.2 §7.3.8.2）。
//
// ⚠️ **本结构里没有权限等级 / 作用范围 / 出站策略**（P0-1：那三格对应的机制已按
// C-30/C-31 整体移除，能力范围 = 技能绑定）；也**没有知识库列**（P0-3：知识库未建，
// 不放假列）。SkillIDs 从 agent_skills 关联表读出，不属于 agents 表本身的列。
type AgentRow struct {
	ID        string
	OwnerKind string
	ProjectID string
	// Name 是它被选中时的唯一人话标识（UNIQUE 约束兜底）。
	Name         string
	Description  string
	SystemPrompt string
	// ChannelID 空 = 用默认模型服务通道（配置事实源在 AI 层，核心不校验）。
	ChannelID     string
	MaxIterations int64
	// ── 失败重试 + 绑定知识库（0032，A2 批 2026-10-26）────────────────────────
	// MaxRetries 是模型调用失败的可重试次数（0..5，默认 3 = 此前的常量）。
	MaxRetries int64
	// UseKnowledge 打开后，运行开跑前把知识库相关资料挂在目标前面（与对话
	// 路径同一条注入路，ai 侧同一个函数）；默认关 = 改造前行为。
	UseKnowledge bool
	// ── 运行健壮性三格（0028，二批）──────────────────────────────────────────
	// ToolCallLimit 是单次运行的工具调用上限（默认 20，可配 1..100）：
	// 计数 = 成功 + 失败的 dispatch 总和，触顶进 waiting_confirmation。
	ToolCallLimit int64
	// StepTimeoutSeconds 是单步超时（一次模型往返或一次工具调用，默认 120s）；
	// RunTimeoutSeconds 是整跑超时（run 总时长，默认 600s，到点 failed）。
	// 两值必须是正数 —— 配 0 等于关掉刹车，存储层当场拒（红线③）。
	StepTimeoutSeconds int64
	RunTimeoutSeconds  int64
	// SkillIDs 是绑定的技能编号（agent_skills 关联表）。写路径整组替换：
	// 编辑智能体绑定关系 = 删旧插新（同一事务）。
	SkillIDs  []string
	CreatedAt string
	UpdatedAt string
}

// AgentRunRow 对应 agent_runs 表（0024，逐字段对应 §7.3.8.2）。
//
// ToolCalls 是 JSON 数组文本（照 ai_messages.tool_calls 口径）；
// Untrusted 是"本轮是否出现过不可信内容"（L3 跨轮判据的另一半）。
type AgentRunRow struct {
	ID            string
	AgentID       string
	Goal          string
	ProjectID     string
	Status        string
	FinishReason  string
	Iterations    int64
	MaxIterations int64
	// MaxToolCalls 是本次运行的生效工具调用上限（二批）：触顶 waiting_confirmation、
	// 续跑抬一轮都落在这列 —— 引用落库，不只在内存。
	MaxToolCalls int64
	Model        string
	Text         string
	Thinking     string
	ToolCalls    string
	Untrusted    bool
	PromptTokens int64
	TokenUsed    int64
	Error        string
	ElapsedMs    int64
	CreatedAt    string
	UpdatedAt    string
}

// ValidAgentRunStatus 供服务层在入口处校验（取值清单由 internal/agent 派生，
// 与合法迁移共用一个出处 —— 不手抄一份）。
func ValidAgentRunStatus(code string) bool { return agent.ValidRunStatus(code) }

// AgentRunStatuses 列出全部合法状态（顺序固定，供断言与展示用）。
func AgentRunStatuses() []string { return agent.AllRunStatuses() }

// DefaultAgentMaxIterations 是迭代上限的默认值（§6.3.4：默认 10 步）。
// 0 表示"用默认"，不是"可以迭代 0 步"。
const DefaultAgentMaxIterations int64 = 10

// MinAgentMaxIterations 是迭代上限的下限：至少给模型 1 步，否则建它做什么。
const MinAgentMaxIterations int64 = 1

// ── 二批三格的默认与合法区间（2026-10-02，智能体二批，红线③）──────────────────
//
// 默认值与设计方案 §6.3.4 一致（工具 20 / 单步 120s / 整跑 600s）。区间在
// checkAgentRow 单点强制 —— API 层的 0 在服务端解析成默认后才落库，所以存储层
// 看到的 0 一定是绕过界面的直写（或缺陷），当场拒绝：0 = 关掉刹车，不许。
const (
	// DefaultAgentToolCallLimit 单次运行的工具调用上限默认值（成功+失败计数）。
	DefaultAgentToolCallLimit int64 = 20
	// MinAgentToolCallLimit 至少给 1 次（0 次的智能体不能动手，绑技能就没意义）。
	MinAgentToolCallLimit int64 = 1
	// MaxAgentToolCallLimit 上限 100（清单口径；再大的刹车额度失去"刹车"意义）。
	MaxAgentToolCallLimit int64 = 100

	// DefaultAgentStepTimeoutSeconds 单步超时默认：一次模型往返或一次工具调用。
	DefaultAgentStepTimeoutSeconds int64 = 120
	// DefaultAgentRunTimeoutSeconds 整跑超时默认：run 总时长上限。
	DefaultAgentRunTimeoutSeconds int64 = 600
	// MaxAgentTimeoutSeconds 两级超时的共同上限（1 天/步、7 天/整跑足够宽 ——
	// 界面不需要更大的格子，数据库也不想收天文数字）。
	MaxAgentStepTimeoutSeconds int64 = 86400
	// DefaultAgentMaxRetries / 失败重试的范围（0032）：默认 3 = 改造前的常量；
	// 上限 5 与全局默认同档（重试是网络抖动的缓冲，不是无限保险）。
	DefaultAgentMaxRetries    int64 = 3
	MaxAgentMaxRetries        int64 = 5
	MaxAgentRunTimeoutSeconds int64 = 604800
)

// NewAgent 构造一个待建的智能体。id 与时间戳在这里生成。
// NewAgent constructs an unbound agent value only for upgrade/test fixtures.
// It is not writable: CreateAgentTx requires an explicit project.
func NewAgent(name, systemPrompt string) AgentRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return AgentRow{
		ID:                 uuid.NewString(),
		Name:               strings.TrimSpace(name),
		SystemPrompt:       strings.TrimSpace(systemPrompt),
		MaxIterations:      DefaultAgentMaxIterations,
		ToolCallLimit:      DefaultAgentToolCallLimit,
		StepTimeoutSeconds: DefaultAgentStepTimeoutSeconds,
		MaxRetries:         DefaultAgentMaxRetries,
		RunTimeoutSeconds:  DefaultAgentRunTimeoutSeconds,
		CreatedAt:          now,
		UpdatedAt:          now,
	}
}

func NewAgentForProject(projectID, name, systemPrompt string) AgentRow {
	ag := NewAgent(name, systemPrompt)
	ag.OwnerKind = "project"
	ag.ProjectID = strings.TrimSpace(projectID)
	return ag
}

// NewAgentRun 构造一次待跑的运行。状态固定 running：调用方**先建记录再立刻开跑**
// （照工作流运行 0016 的先例——"先建记录再跑"是跑的前提，不是事后补的账）。
// maxToolCalls 是本次运行的**生效**工具调用上限（触顶进 waiting_confirmation，
// 「继续跑」同事务再抬一轮 —— 所以落库，不只在内存）。
func NewAgentRun(agentID, goal, projectID string, maxIterations, maxToolCalls int64) AgentRunRow {
	now := time.Now().UTC().Format(time.RFC3339)
	return AgentRunRow{
		ID:            uuid.NewString(),
		AgentID:       agentID,
		Goal:          strings.TrimSpace(goal),
		ProjectID:     projectID,
		Status:        agent.RunRunning,
		MaxIterations: maxIterations,
		MaxToolCalls:  maxToolCalls,
		CreatedAt:     now,
		UpdatedAt:     now,
	}
}

const agentSelect = `SELECT id, owner_kind, project_id, name, COALESCE(description,''), system_prompt,
	COALESCE(channel_id,''), max_iterations, tool_call_limit, step_timeout_seconds,
	run_timeout_seconds, max_retries, use_knowledge, created_at, updated_at FROM agents`

const agentRunSelect = `SELECT id, agent_id, goal, project_id, status,
	COALESCE(finish_reason,''), iterations, max_iterations, max_tool_calls,
	COALESCE(model,''),
	COALESCE(text,''), COALESCE(thinking,''), COALESCE(tool_calls,''),
	untrusted, prompt_tokens, token_used, COALESCE(error,''),
	COALESCE(elapsed_ms,0), created_at, updated_at FROM agent_runs`

// CreateAgentTx 在事务里写入智能体 + 整组绑定（同一事务：绑定写一半的智能体
// 比"没写进去"更糟 —— 界面显示绑了 3 个技能，实际只有 2 个）。
func (s *Store) CreateAgentTx(ctx context.Context, tx *sql.Tx, ag AgentRow) error {
	projectID, serr := scopeProjectID(ctx, ag.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		ag.ProjectID = projectID
	}
	ag.OwnerKind = "project"
	if err := checkAgentRow(ag); err != nil {
		return err
	}
	if _, err := tx.ExecContext(ctx, `
		INSERT INTO agents
		  (id, owner_kind, project_id, name, description, system_prompt, channel_id, max_iterations,
		   tool_call_limit, step_timeout_seconds, run_timeout_seconds,
		   max_retries, use_knowledge, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		ag.ID, ag.OwnerKind, ag.ProjectID, ag.Name, nullable(ag.Description), ag.SystemPrompt,
		nullable(ag.ChannelID), ag.MaxIterations,
		ag.ToolCallLimit, ag.StepTimeoutSeconds, ag.RunTimeoutSeconds,
		ag.MaxRetries, ag.UseKnowledge,
		ag.CreatedAt, ag.UpdatedAt); err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("智能体名已存在：%s（名字是它被选中时的唯一标识，不能重名）", ag.Name)
		}
		return fmt.Errorf("写入智能体失败: %w", err)
	}
	return replaceAgentSkillsTx(ctx, tx, ag.ID, ag.SkillIDs)
}

// CreateAgent 自己开事务（仅供内部/测试使用；对外一律走 CreateAgentTx + 三段式）。
func (s *Store) CreateAgent(ctx context.Context, ag AgentRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateAgentTx(ctx, tx, ag) })
}

// UpdateAgentTx 在事务里改一个智能体的可编辑字段并**整组替换**绑定（不改 id / created_at）。
//
// 返回影响的行数：0 表示智能体不存在（调用方据此报 NOT_FOUND，而不是"改好了"）。
func (s *Store) UpdateAgentTx(ctx context.Context, tx *sql.Tx, ag AgentRow) (int64, error) {
	projectID, serr := scopeProjectID(ctx, ag.ProjectID)
	if serr != nil {
		return 0, serr
	}
	if projectID != "" {
		ag.ProjectID = projectID
	}
	if err := checkAgentRow(ag); err != nil {
		return 0, err
	}
	query := `
		UPDATE agents SET name = ?, description = ?, system_prompt = ?, channel_id = ?,
		  max_iterations = ?, tool_call_limit = ?, step_timeout_seconds = ?,
		  run_timeout_seconds = ?, max_retries = ?, use_knowledge = ?, updated_at = ?
		WHERE id = ?`
	args := []any{ag.Name, nullable(ag.Description), ag.SystemPrompt, nullable(ag.ChannelID),
		ag.MaxIterations, ag.ToolCallLimit, ag.StepTimeoutSeconds,
		ag.RunTimeoutSeconds, ag.MaxRetries, ag.UseKnowledge,
		time.Now().UTC().Format(time.RFC3339), ag.ID}
	if projectID != "" {
		query += ` AND owner_kind = 'project' AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		if isUniqueViolation(err) {
			return 0, status.AlreadyExists("智能体名已存在：%s（名字是它被选中时的唯一标识，不能重名）", ag.Name)
		}
		return 0, fmt.Errorf("更新智能体失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取更新影响行数失败: %w", err)
	}
	if n == 0 {
		return 0, nil
	}
	if err := replaceAgentSkillsTx(ctx, tx, ag.ID, ag.SkillIDs); err != nil {
		return 0, err
	}
	return n, nil
}

// replaceAgentSkillsTx 整组替换绑定。技能编号不认识的当场拒（挂一个不存在的
// 技能 = 造一个跑不起来的智能体，与"技能绑定不存在的工具"同一个理）。
func replaceAgentSkillsTx(ctx context.Context, tx *sql.Tx, agentID string, skillIDs []string) error {
	if _, err := tx.ExecContext(ctx, `DELETE FROM agent_skills WHERE agent_id = ?`, agentID); err != nil {
		return fmt.Errorf("清理旧绑定失败: %w", err)
	}
	seen := map[string]bool{}
	for _, id := range skillIDs {
		id = strings.TrimSpace(id)
		if id == "" || seen[id] {
			continue
		}
		seen[id] = true
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO agent_skills (agent_id, skill_id) VALUES (?, ?)`, agentID, id); err != nil {
			return fmt.Errorf("写入技能绑定失败: %w", err)
		}
	}
	return nil
}

// DeleteAgentTx 在事务里删掉一个智能体**连同它自己的技能绑定**，返回删掉的主体行数
// （0 = 不存在，调用方据此报 NOT_FOUND，而不是"删好了"）。
//
// ⚠️ **运行记录（agent_runs）一条都不动**（2026-10-26 所有者裁定 ①A）：
// 删的是"这个智能体以后不能再用了"，不是抹掉它干过什么 —— 轨迹是复盘与审计的
// 证据；`agent_runs.agent_id` 上没有外键，删主体不会牵动它们。
//
// 为什么绑定要跟着删：`agent_skills` 是**它自己的配置**（UpsertAgent 里本来就
// 整组替换），主体没了留着就是垃圾行；这与"删技能时别人的绑定留成 missing、
// 如实显示"是两件事 —— 那是**别人的引用**，这是**自己的配置**。
//
// 顺序：先清绑定再删主体。同一事务，任何一步失败整体回滚 ——
// 删了一半（主体没了、绑定还在 / 反过来）比"没删"更难收拾。
func (s *Store) DeleteAgentTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	if projectID != "" {
		var exists bool
		if err := tx.QueryRowContext(ctx, `
			SELECT EXISTS(
				SELECT 1 FROM agents
				 WHERE id = ? AND owner_kind = 'project' AND project_id = ?
			)`, id, projectID).Scan(&exists); err != nil {
			return 0, fmt.Errorf("确认项目内智能体失败: %w", err)
		}
		if !exists {
			return 0, status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	if _, err := tx.ExecContext(ctx,
		`DELETE FROM agent_skills WHERE agent_id = ?`, id); err != nil {
		return 0, fmt.Errorf("清理智能体技能绑定失败: %w", err)
	}
	query := `DELETE FROM agents WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND owner_kind = 'project' AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("删除智能体失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	return n, nil
}

// AgentOpenRunCount 数这个智能体还有几条**没跑完**的运行（running / waiting_confirmation）。
//
// 判据从状态机派生（`agent.TerminalRunStatuses()`）—— **不写裸的 NOT IN ('succeeded',…)**
// 手抄清单：将来加一个中间态，手抄的清单会把它当"已结束"，删除就会放行一条还在跑的运行。
func (s *Store) AgentOpenRunCount(ctx context.Context, agentID string) (int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	terminal := agent.TerminalRunStatuses()
	args := append([]any{agentID}, argsOf(terminal)...)
	query := `SELECT COUNT(1) FROM agent_runs WHERE agent_id = ? AND status NOT IN (` +
		inPlaceholders(terminal) + `)`
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var n int64
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(&n)
	if err != nil {
		return 0, status.Internal("统计智能体未完成的运行失败: %v", err)
	}
	return n, nil
}

// AgentSkillExists 查一个技能编号在不在 skills 表（UpsertAgent 前置校验用）。
func (s *Store) AgentSkillExists(ctx context.Context, skillID string) (bool, *status.Error) {
	filter, filterArgs, serr := skillReadFilter(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT COUNT(1) FROM skills WHERE id = ?` + filter
	args := append([]any{strings.TrimSpace(skillID)}, filterArgs...)
	var n int64
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(&n)
	if err != nil {
		return false, status.Internal("查技能是否存在失败: %v", err)
	}
	return n > 0, nil
}

// GetAgent 按 id 读取（含绑定）。不存在时返回 NOT_FOUND ——「没有」和「共 0 条」是两件事。
func (s *Store) GetAgent(ctx context.Context, id string) (AgentRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AgentRow{}, serr
	}
	query := agentSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND owner_kind = 'project' AND project_id = ?`
		args = append(args, projectID)
	} else {
		query += ` AND owner_kind <> 'unassigned'`
	}
	row := s.reader.QueryRowContext(ctx, query, args...)
	ag, err := scanAgent(row)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AgentRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AgentRow{}, status.NotFound("智能体不存在：%s", id)
	}
	if err != nil {
		return AgentRow{}, status.Internal("读取智能体失败: %v", err)
	}
	ids, serr := s.agentSkillIDs(ctx, id)
	if serr != nil {
		return AgentRow{}, serr
	}
	ag.SkillIDs = ids
	return ag, nil
}

// ListAgents 列智能体（keyword 匹配名称与描述），附绑定。
func (s *Store) ListAgents(ctx context.Context, keyword string, limit, offset int) ([]AgentRow, int64, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return nil, 0, serr
	}
	cond := "1=1"
	var args []any
	if projectID != "" {
		cond += " AND owner_kind = 'project' AND project_id = ?"
		args = append(args, projectID)
	} else {
		cond += " AND owner_kind <> 'unassigned'"
	}
	if kw := strings.TrimSpace(keyword); kw != "" {
		cond += " AND (name LIKE ? OR COALESCE(description,'') LIKE ?)"
		args = append(args, "%"+kw+"%", "%"+kw+"%")
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM agents WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计智能体失败: %v", err)
	}
	if limit <= 0 || limit > 500 {
		limit = 200
	}
	dbRows, qerr := s.reader.QueryContext(ctx,
		agentSelect+" WHERE "+cond+" ORDER BY name, id LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if qerr != nil {
		return nil, 0, status.Internal("查询智能体失败: %v", qerr)
	}
	defer dbRows.Close()

	var out []AgentRow
	ids := make([]string, 0, 8)
	for dbRows.Next() {
		ag, serr := scanAgent(dbRows)
		if serr != nil {
			return nil, 0, status.Internal("解析智能体行失败: %v", serr)
		}
		out = append(out, ag)
		ids = append(ids, ag.ID)
	}
	if serr := dbRows.Err(); serr != nil {
		return nil, 0, status.Internal("遍历智能体失败: %v", serr)
	}
	bindings, err := s.agentSkillsBatch(ctx, ids)
	if err != nil {
		return nil, 0, err
	}
	for i := range out {
		out[i].SkillIDs = bindings[out[i].ID]
	}
	return out, total, nil
}

// ListAgentSkillIDsBatch 一次取多个智能体的绑定（界面列表只要 id 与数量时也走它）。
func (s *Store) agentSkillsBatch(ctx context.Context, agentIDs []string) (map[string][]string, *status.Error) {
	out := make(map[string][]string, len(agentIDs))
	if len(agentIDs) == 0 {
		return out, nil
	}
	placeholders := strings.TrimRight(strings.Repeat("?,", len(agentIDs)), ",")
	args := make([]any, 0, len(agentIDs))
	for _, id := range agentIDs {
		args = append(args, id)
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT agent_id, skill_id FROM agent_skills WHERE agent_id IN (`+placeholders+`)
		 ORDER BY skill_id`, args...)
	if err != nil {
		return nil, status.Internal("查询技能绑定失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var agentID, skillID string
		if err := rows.Scan(&agentID, &skillID); err != nil {
			return nil, status.Internal("解析技能绑定失败: %v", err)
		}
		out[agentID] = append(out[agentID], skillID)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历技能绑定失败: %v", err)
	}
	return out, nil
}

func (s *Store) agentSkillIDs(ctx context.Context, agentID string) ([]string, *status.Error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT skill_id FROM agent_skills WHERE agent_id = ? ORDER BY skill_id`, agentID)
	if err != nil {
		return nil, status.Internal("查询技能绑定失败: %v", err)
	}
	defer rows.Close()
	var out []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			return nil, status.Internal("解析技能绑定失败: %v", err)
		}
		out = append(out, id)
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历技能绑定失败: %v", err)
	}
	return out, nil
}

// ------------------------------------------------------------------ 运行

// CreateRunTx 在事务里写入一次运行。正常新运行是 running；高危预检会先写
// waiting_confirmation + finish_reason=preflight_confirmation，确认前绝不执行。
func (s *Store) CreateRunTx(ctx context.Context, tx *sql.Tx, run AgentRunRow) error {
	projectID, serr := scopeProjectID(ctx, run.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		run.ProjectID = projectID
	}
	if err := checkAgentRunRow(run); err != nil {
		return err
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO agent_runs
		  (id, agent_id, goal, project_id, status, finish_reason, iterations, max_iterations,
		   max_tool_calls, model, text, thinking, tool_calls, untrusted, prompt_tokens,
		   token_used, error, elapsed_ms, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, '', '', '', '', 0, 0, 0, ?, NULL, ?, ?)`,
		run.ID, run.AgentID, run.Goal, run.ProjectID, run.Status,
		nullable(run.FinishReason), run.MaxIterations, run.MaxToolCalls,
		nullable(run.Error), run.CreatedAt, run.UpdatedAt)
	if err != nil {
		return fmt.Errorf("写入智能体运行失败: %w", err)
	}
	return nil
}

// CreateRun 自己开事务（仅供内部/测试使用；对外一律走 CreateRunTx + 三段式）。
func (s *Store) CreateRun(ctx context.Context, run AgentRunRow) error {
	return s.WithWriteTx(ctx, func(tx *sql.Tx) error { return s.CreateRunTx(ctx, tx, run) })
}

// GetRun 按 id 读取一次运行。不存在时返回 NOT_FOUND。
func (s *Store) GetRun(ctx context.Context, id string) (AgentRunRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return AgentRunRow{}, serr
	}
	query := agentRunSelect + ` WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	row := s.reader.QueryRowContext(ctx, query, args...)
	run, err := scanAgentRun(row)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return AgentRunRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return AgentRunRow{}, status.NotFound("智能体运行不存在：%s", id)
	}
	if err != nil {
		return AgentRunRow{}, status.Internal("读取智能体运行失败: %v", err)
	}
	return run, nil
}

// ListRuns 列运行，按开始时间倒序（最新在最上），可按智能体过滤。
func (s *Store) ListRuns(ctx context.Context, agentID string, limit, offset int) ([]AgentRunRow, int64, *status.Error) {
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
	if id := strings.TrimSpace(agentID); id != "" {
		cond += " AND agent_id = ?"
		args = append(args, id)
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM agent_runs WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计智能体运行失败: %v", err)
	}
	if limit <= 0 || limit > 500 {
		limit = 100
	}
	dbRows, qerr := s.reader.QueryContext(ctx,
		agentRunSelect+" WHERE "+cond+" ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
		append(args, limit, offset)...)
	if qerr != nil {
		return nil, 0, status.Internal("查询智能体运行失败: %v", qerr)
	}
	defer dbRows.Close()

	var out []AgentRunRow
	for dbRows.Next() {
		run, serr := scanAgentRun(dbRows)
		if serr != nil {
			return nil, 0, status.Internal("解析智能体运行行失败: %v", serr)
		}
		out = append(out, run)
	}
	if serr := dbRows.Err(); serr != nil {
		return nil, 0, status.Internal("遍历智能体运行失败: %v", serr)
	}
	return out, total, nil
}

// UpdateRunProgressTx 是"轨迹增量落库"：每次工具结果回来就写一次（§7.3.8.2：
// 跑几分钟的运行半路崩了，已发生的轨迹必须还在）。
//
// ⚠️ WHERE 守卫只认 `running`：终态与等待确认之后**不再有进度**——
// 那条"0 行受影响"是"运行已不在跑"的信号，调用方应丢弃滞到的旧结果，
// 而不是把 aborted 的结论盖掉。
func (s *Store) UpdateRunProgressTx(ctx context.Context, tx *sql.Tx, runID string,
	iterations int64, toolCallsJSON string, untrusted bool) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `
		UPDATE agent_runs SET iterations = ?, tool_calls = ?, untrusted = ?, updated_at = ?
		WHERE id = ? AND status = ?`
	args := []any{iterations, nullable(toolCallsJSON), boolToInt(untrusted),
		time.Now().UTC().Format(time.RFC3339), runID, agent.RunRunning}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("更新智能体运行进度失败: %w", err)
	}
	return res.RowsAffected()
}

// ResumeRunTx 是「继续跑」（P0-2）：waiting_confirmation → running，
// 并把两级上限都再抬一轮（newMaxIterations / newMaxToolCalls，同一事务 ——
// 二批：工具调用触顶与迭代触顶走同一形态，「继续跑」的抬升语义完全一致）。
// 返回受影响行数：0 = 不是等待确认（不在等待 / 已到终态 / 不存在），调用方据此如实拒绝。
func (s *Store) ResumeRunTx(ctx context.Context, tx *sql.Tx, runID string,
	newMaxIterations, newMaxToolCalls int64) (int64, error) {
	if newMaxIterations < MinAgentMaxIterations {
		return 0, status.InvalidArgument("继续跑后的迭代上限至少为 %d，收到 %d", MinAgentMaxIterations, newMaxIterations)
	}
	if newMaxToolCalls < MinAgentToolCallLimit {
		return 0, status.InvalidArgument("继续跑后的工具调用上限至少为 %d 次，收到 %d", MinAgentToolCallLimit, newMaxToolCalls)
	}
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `
		UPDATE agent_runs SET status = ?, finish_reason = NULL, error = NULL,
		  max_iterations = ?, max_tool_calls = ?, updated_at = ?
		WHERE id = ? AND status = ?`
	args := []any{agent.RunRunning, newMaxIterations, newMaxToolCalls,
		time.Now().UTC().Format(time.RFC3339), runID, agent.RunWaitingConfirmation}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("续跑智能体运行失败: %w", err)
	}
	return res.RowsAffected()
}

// FinishRunTx 落运行终态（succeeded / failed / aborted / waiting_confirmation）。
//
// ⚠️ WHERE 守卫只认"还没到终态"的两种（running / waiting_confirmation）：
// **先到的人赢** —— 人点了中止（aborted）之后，滞到的旧结果**不能**把结论改成
// succeeded；反过来循环先自然收尾，迟到的中止也改不了。判据从状态机派生
// （终态清单唯一出处 internal/agent），不手抄。
func (s *Store) FinishRunTx(ctx context.Context, tx *sql.Tx, run AgentRunRow) (int64, error) {
	if !agent.ValidRunStatus(run.Status) {
		return 0, status.InvalidArgument("运行状态必须是 %v 之一，收到「%s」", agent.AllRunStatuses(), run.Status)
	}
	if agent.RunIsTerminal(run.Status) && run.Status != agent.RunAborted {
		// 终态必须带结论列（aborted 由 AbortAgent 单独落，不在本方法管）；
		// succeeded / failed 缺 finish_reason 属编排缺陷，当场拒。
		if strings.TrimSpace(run.FinishReason) == "" {
			return 0, status.InvalidArgument("落终态 %s 必须带 finish_reason（结论不能是空的）", run.Status)
		}
	}
	projectID, serr := scopeProjectID(ctx, run.ProjectID)
	if serr != nil {
		return 0, serr
	}
	if projectID != "" {
		run.ProjectID = projectID
	}
	query := `
		UPDATE agent_runs SET status = ?, finish_reason = ?, iterations = ?, max_iterations = ?,
		  max_tool_calls = ?, model = ?, text = ?, thinking = ?, tool_calls = ?, untrusted = ?,
		  prompt_tokens = ?, token_used = ?, error = ?, elapsed_ms = ?, updated_at = ?
		WHERE id = ? AND status IN ('running','waiting_confirmation')`
	args := []any{run.Status, nullable(run.FinishReason), run.Iterations, run.MaxIterations,
		run.MaxToolCalls, nullable(run.Model), nullable(run.Text), nullable(run.Thinking),
		nullable(run.ToolCalls), boolToInt(run.Untrusted), run.PromptTokens, run.TokenUsed,
		nullable(run.Error), nullableInt(run.ElapsedMs), time.Now().UTC().Format(time.RFC3339), run.ID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("落智能体运行终态失败: %w", err)
	}
	return res.RowsAffected()
}

// AbortRunTx 专门落"人点了中止"：不管运行在跑还是在等确认，都能中止；
// 已到终态的拒绝（返回 0 行）。finish_reason 固定 aborted —— 人为什么中止
// 属于审计详情，不进这一列。
func (s *Store) AbortRunTx(ctx context.Context, tx *sql.Tx, runID string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `
		UPDATE agent_runs SET status = ?, finish_reason = ?, updated_at = ?
		WHERE id = ? AND status IN ('running','waiting_confirmation')`
	args := []any{agent.RunAborted, agent.RunAborted,
		time.Now().UTC().Format(time.RFC3339), runID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("中止智能体运行失败: %w", err)
	}
	return res.RowsAffected()
}

// AgentRunHasUntrusted 查一次运行是否出现过不可信内容（L3 权限降级的跨轮判据
// 之一，§5.10.2）。查不到的运行 = 不是智能体运行，返回 false（调用方先查
// 对话账本那半判据）。
func (s *Store) AgentRunHasUntrusted(ctx context.Context, runID string) (bool, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return false, serr
	}
	query := `SELECT COUNT(1) FROM agent_runs WHERE id = ? AND untrusted = 1`
	args := []any{runID}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	var n int64
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(&n)
	if err != nil {
		return false, status.Internal("查运行不可信标记失败: %v", err)
	}
	return n > 0, nil
}

// CountRunsByStatus 一次分组算出各状态的运行条数（照 CountSkillsByStatus 同一口径：
// 返回的 map 一定含全部合法状态键，没有的记 0 —— 界面统计卡不该少一格）。
func (s *Store) CountRunsByStatus(ctx context.Context) (map[string]int64, *status.Error) {
	out := map[string]int64{}
	for _, st := range agent.AllRunStatuses() {
		out[st] = 0
	}
	condition, args, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return nil, serr
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT status, COUNT(*) FROM agent_runs WHERE 1=1`+condition+
			` GROUP BY status`, args...)
	if err != nil {
		return nil, status.Internal("统计智能体运行状态失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var st string
		var n int64
		if err := rows.Scan(&st, &n); err != nil {
			return nil, status.Internal("解析运行状态统计失败: %v", err)
		}
		out[st] = n
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历运行状态统计失败: %v", err)
	}
	return out, nil
}

// FailStaleAgentRuns 把**上一次进程留下的**运行记录收成 failed（启动时调一次）。
//
// 循环在 Python 侧、句柄表在内存里 —— 核心一重启，那些"running / waiting_confirmation"
// 就没人能推进了。与工作流的 `FailStaleRuns` 同一条规矩：两条路径合起来保证
// "运行不会永远挂在运行中"。
func (s *Store) FailStaleAgentRuns(ctx context.Context) (int64, *status.Error) {
	now := time.Now().UTC().Format(time.RFC3339)
	var n int64
	werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		res, err := tx.ExecContext(ctx, `
			UPDATE agent_runs
			   SET status = ?, finish_reason = ?, error = ?, updated_at = ?
			 WHERE status IN ('running','waiting_confirmation')`,
			agent.RunFailed, agent.RunFailed,
			`核心在本次运行期间重启过，这次运行已中断`, now)
		if err != nil {
			return fmt.Errorf("收尾中断的智能体运行失败: %w", err)
		}
		n, _ = res.RowsAffected()
		return nil
	})
	if werr != nil {
		return 0, status.As(werr)
	}
	return n, nil
}

// ------------------------------------------------------------------ 内部

func checkAgentRow(ag AgentRow) *status.Error {
	if strings.TrimSpace(ag.ProjectID) == "" {
		return status.InvalidArgument("智能体必须绑定项目")
	}
	if strings.TrimSpace(ag.Name) == "" {
		return status.InvalidArgument("智能体名不能为空")
	}
	if strings.TrimSpace(ag.SystemPrompt) == "" {
		return status.InvalidArgument("智能体的目标与约束（System Prompt）不能为空 —— 没有目标它不知道该干什么")
	}
	if ag.MaxIterations < MinAgentMaxIterations {
		return status.InvalidArgument("迭代上限至少为 %d 步（§6.3.4 默认 10），收到 %d", MinAgentMaxIterations, ag.MaxIterations)
	}
	// ── 二批三格的范围校验（红线③的单点强制）────────────────────────────────
	// API 层的 0 在服务端解析成默认后才到这里 —— 存储层看到 0 一定是绕过
	// 界面的直写：0 = 关掉刹车（工具随便调 / 超时不设防），当场拒绝。
	if ag.ToolCallLimit < MinAgentToolCallLimit || ag.ToolCallLimit > MaxAgentToolCallLimit {
		return status.InvalidArgument("工具调用上限必须在 %d..%d 次（§6.3.4 默认 20），收到 %d",
			MinAgentToolCallLimit, MaxAgentToolCallLimit, ag.ToolCallLimit)
	}
	if ag.StepTimeoutSeconds <= 0 || ag.StepTimeoutSeconds > MaxAgentStepTimeoutSeconds {
		return status.InvalidArgument("单步超时必须是 1..%d 秒（§6.3.4 默认 %d），收到 %d —— 配 0 等于关掉刹车，不许可",
			MaxAgentStepTimeoutSeconds, DefaultAgentStepTimeoutSeconds, ag.StepTimeoutSeconds)
	}
	if ag.RunTimeoutSeconds <= 0 || ag.RunTimeoutSeconds > MaxAgentRunTimeoutSeconds {
		return status.InvalidArgument("整跑超时必须是 1..%d 秒（§6.3.4 默认 %d），收到 %d —— 配 0 等于关掉刹车，不许可",
			MaxAgentRunTimeoutSeconds, DefaultAgentRunTimeoutSeconds, ag.RunTimeoutSeconds)
	}
	// 0032：失败重试 0..5（0 = 不重试，失败就如实停 —— 合法档位，不是关刹车）。
	if ag.MaxRetries < 0 || ag.MaxRetries > MaxAgentMaxRetries {
		return status.InvalidArgument("失败重试次数必须在 0..%d（默认 %d），收到 %d",
			MaxAgentMaxRetries, DefaultAgentMaxRetries, ag.MaxRetries)
	}
	return nil
}

func checkAgentRunRow(run AgentRunRow) *status.Error {
	if strings.TrimSpace(run.AgentID) == "" {
		return status.InvalidArgument("运行必须挂在某个智能体名下")
	}
	if strings.TrimSpace(run.Goal) == "" {
		return status.InvalidArgument("运行目标不能为空 —— 没有目标它不知道该干什么")
	}
	if strings.TrimSpace(run.ProjectID) == "" {
		return status.InvalidArgument("运行必须绑定项目：Agent 要动手建任务，任务必须挂在项目里")
	}
	if run.MaxIterations < MinAgentMaxIterations {
		return status.InvalidArgument("迭代上限至少为 %d，收到 %d", MinAgentMaxIterations, run.MaxIterations)
	}
	if run.MaxToolCalls < MinAgentToolCallLimit || run.MaxToolCalls > MaxAgentToolCallLimit {
		return status.InvalidArgument("运行的工具调用上限必须在 %d..%d 次，收到 %d",
			MinAgentToolCallLimit, MaxAgentToolCallLimit, run.MaxToolCalls)
	}
	if !agent.ValidRunStatus(run.Status) {
		return status.InvalidArgument("运行初始状态必须是 %v 之一，收到「%s」", agent.AllRunStatuses(), run.Status)
	}
	return nil
}

func scanAgent(r rowScanner) (AgentRow, error) {
	var ag AgentRow
	if err := r.Scan(&ag.ID, &ag.OwnerKind, &ag.ProjectID,
		&ag.Name, &ag.Description, &ag.SystemPrompt,
		&ag.ChannelID, &ag.MaxIterations, &ag.ToolCallLimit,
		&ag.StepTimeoutSeconds, &ag.RunTimeoutSeconds,
		&ag.MaxRetries, &ag.UseKnowledge, &ag.CreatedAt, &ag.UpdatedAt); err != nil {
		return AgentRow{}, err
	}
	return ag, nil
}

func scanAgentRun(r rowScanner) (AgentRunRow, error) {
	var run AgentRunRow
	if err := r.Scan(&run.ID, &run.AgentID, &run.Goal, &run.ProjectID, &run.Status,
		&run.FinishReason, &run.Iterations, &run.MaxIterations, &run.MaxToolCalls,
		&run.Model,
		&run.Text, &run.Thinking, &run.ToolCalls, &run.Untrusted,
		&run.PromptTokens, &run.TokenUsed, &run.Error, &run.ElapsedMs,
		&run.CreatedAt, &run.UpdatedAt); err != nil {
		return AgentRunRow{}, err
	}
	return run, nil
}
