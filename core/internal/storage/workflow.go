package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/workflow"
)

// WorkflowRow 对应 workflows 表（migrations/sqlite/0016，逐字段对应设计 §7.3.5）。
//
// 本文件只管**存**：`definition` 是一整段 JSON 文本，这里**不解析它** ——
// 图的解析与校验在 `core/internal/workflow`（纯逻辑包）。
// 这一分工是整个工作流模块的边界：存储层不认识"节点""边"这些概念。
type WorkflowRow struct {
	ID          string
	OwnerKind   string
	ProjectID   string
	Name        string
	Description string
	TriggerType string // manual / schedule / event / ai
	Definition  string // JSON：nodes / edges / variables（整图，不拆表）
	Version     int
	Status      string // draft / enabled / disabled
	CreatedAt   string
	UpdatedAt   string
}

// WorkflowRunRow 对应 workflow_runs 表。
type WorkflowRunRow struct {
	ID                 string
	WorkflowID         string
	WorkflowDef        string // ★ 定义快照：运行期只读这份，不回读 workflows.definition
	ProjectID          string
	TriggerType        string
	Status             string
	Input              string
	Output             string
	NodeStates         string
	Error              string
	CreatedAt          string
	FinishedAt         string
	ResumedFromRunID   string
	ResumedFromStepID  string
	ResumeTargetNodeID string

	// WorkflowName **不是 workflow_runs 的列**：它来自读取时的连表
	// （执行记录页要显示"哪个工作流跑的"，逐行再查一次工作流名就是 N+1）。
	//
	// ⚠️ 工作流被删掉之后这里是**空串**（读取侧是 LEFT JOIN，见 workflowRunFrom）——
	// 界面据此显示「该工作流已删除」。**不要**在这里编人话：措辞属于界面层，
	// 而且"空"与"名字真的就叫空"在存储层是同一件事，本层分不出来。
	WorkflowName string
}

// 工作流的三种状态。**落库代号唯一出处就是这里**（migrations/0016 的注释与它对齐）。
//
// ⚠️ 界面用的是中文显示名（`specs/workflows.py` 的 `WORKFLOW_STATUS_TONE`，键为
// 已启用 / 已停用 / 草稿）。两边靠 `app/infrastructure/rpc/mapping.py` 的映射表
// 对齐 —— **键必须全小写**（Python 侧会先 `.lower()` 再查表）。
const (
	WorkflowStatusDraft    = "draft"
	WorkflowStatusEnabled  = "enabled"
	WorkflowStatusDisabled = "disabled"
)

// ValidWorkflowStatuses 三种状态，顺序固定（供界面下拉与静态断言取用）。
var ValidWorkflowStatuses = []string{
	WorkflowStatusDraft, WorkflowStatusEnabled, WorkflowStatusDisabled,
}

// 工作流的触发方式。**取值以设计方案 §7.3.5 为准（4 值）**，不是界面上那份 5 项清单
// ——2026-09-22 所有者裁定：库里按设计的 4 值落，界面把「任务触发 / 项目触发」
// 合并显示为「事件触发」，映射表是唯一的翻译处。
//
// ⚠️ 本批**只记录取值，没有"谁来触发"的实现**：定时 / 事件触发的调度器属后续批次。
//
//	所以这一列现在反映的是"这次是怎么被发起的"，而平台目前只有 `manual` 这一条真路。
const (
	WorkflowTriggerManual   = "manual"
	WorkflowTriggerSchedule = "schedule"
	WorkflowTriggerEvent    = "event"
	WorkflowTriggerAI       = "ai"
)

// ValidWorkflowTriggers 四种触发方式，顺序与设计 §7.3.5 的注释一致。
var ValidWorkflowTriggers = []string{
	WorkflowTriggerManual, WorkflowTriggerSchedule,
	WorkflowTriggerEvent, WorkflowTriggerAI,
}

// 工作流的运行状态。**取值不在这里定义** —— 唯一出处是
// `internal/workflow/statemachine.go`（调度器与存储层必须认同一套取值，
// 两处各写一份的结果是"调度器写进去的、存储层筛不出来"）。
//
// ⚠️ 界面按**中文**查色调（`specs/workflows.py` 的 `RUN_STATUS_TONE`），
//
//	所以这几个值必须经 `mapping.py` 翻成中文再给界面 ——
//	原样透出会让执行记录整列变灰底（且不报错，属静默失效）。
const (
	WorkflowRunPending    = workflow.RunPending
	WorkflowRunRunning    = workflow.RunRunning
	WorkflowRunSucceeded  = workflow.RunSucceeded
	WorkflowRunFailed     = workflow.RunFailed
	WorkflowRunCancelled  = workflow.RunCancelled
	WorkflowRunCancelling = workflow.RunCancelling
	WorkflowRunStopped    = workflow.RunStopped
)

// ValidWorkflowRunStatuses 运行状态全集。**由状态机派生**，不手抄一份：
// 这份清单直接决定"执行记录页的筛选项能不能筛到"，
// 手抄一份就会出现"运行记录是 succeeded、筛选里只有旧的五个值"这类静默失效。
var ValidWorkflowRunStatuses = workflow.AllRunStatuses()

// NewWorkflow 构造一条待入库的工作流。
//
// ⚠️ 新工作流的初始状态是 `draft`（草稿）——**不是"已启用"**。
// 理由：刚建出来的是一个空画布，说它"已启用"是在替使用者下一个他没做的决定；
// 而"草稿"本来就是这个产品里真实存在的一态（画了但没画完）。
// 启用 / 停用走 `UpdateWorkflowMetaTx`（第三批起界面有入口了：列表的「更多」菜单）。
func NewWorkflow(name, description, triggerType, definition string) (WorkflowRow, *status.Error) {
	if strings.TrimSpace(name) == "" {
		return WorkflowRow{}, status.InvalidArgument("工作流名称不能为空")
	}
	if strings.TrimSpace(definition) == "" {
		// 空定义也要是一段合法 JSON（`{}`），不能是空串：读取端按 JSON 解析，
		// 空串会让 `workflow_nodes` 直接报错 —— 那正是"存进去容易、读出来炸"。
		return WorkflowRow{}, status.InvalidArgument("工作流定义不能为空（空图请传 \"{}\"）")
	}
	if !contains(ValidWorkflowTriggers, triggerType) {
		return WorkflowRow{}, status.InvalidArgument("触发方式不合法：%s（可选 %s）",
			triggerType, strings.Join(ValidWorkflowTriggers, " / "))
	}
	now := time.Now().UTC().Format(time.RFC3339)
	return WorkflowRow{
		ID:          uuid.NewString(),
		OwnerKind:   "platform",
		Name:        name,
		Description: description,
		TriggerType: triggerType,
		Definition:  definition,
		Version:     1,
		Status:      WorkflowStatusDraft,
		CreatedAt:   now,
		UpdatedAt:   now,
	}, nil
}

func NewProjectWorkflow(
	projectID, name, description, triggerType, definition string,
) (WorkflowRow, *status.Error) {
	row, serr := NewWorkflow(name, description, triggerType, definition)
	if serr != nil {
		return WorkflowRow{}, serr
	}
	row.OwnerKind = "project"
	row.ProjectID = strings.TrimSpace(projectID)
	return row, nil
}

// CreateWorkflowTx 在事务里写入一条工作流。
func (s *Store) CreateWorkflowTx(ctx context.Context, tx *sql.Tx, w WorkflowRow) error {
	ownerKind, projectID, serr := catalogOwnership(ctx, w.OwnerKind, w.ProjectID)
	if serr != nil {
		return serr
	}
	w.OwnerKind = ownerKind
	w.ProjectID = projectID
	_, err := tx.ExecContext(ctx, `
		INSERT INTO workflows
		  (id, owner_kind, project_id, name, description, trigger_type, definition, version,
		   status, created_at, updated_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		w.ID, w.OwnerKind, nullable(w.ProjectID), w.Name, nullable(w.Description),
		w.TriggerType, w.Definition, w.Version, w.Status, w.CreatedAt, w.UpdatedAt)
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("工作流已存在：%s", w.ID)
		}
		return fmt.Errorf("写入工作流失败: %w", err)
	}
	return nil
}

// SaveWorkflowDefinitionTx 保存画布上的新定义，**用版本号做乐观并发**。
//
// `WHERE id = ? AND version = ?` 里的 expectedVersion 不是保险，是判据：
// 两个窗口同时改同一张图时，后到的会覆盖先到的 —— 没有它就会出现
// "保存成功了，但存下去的是别人画的那张图"。返回 affected=false 表示
// "版本已经不是我读到的那个了"，调用方必须如实报冲突，**不许静默覆盖**
// （同 `UpdateTaskStatusTx` 的 CAS 手法，一处写、一处读，判据一致）。
//
// 每次保存 version + 1：这就是 §5.6.6 的"版本递增"。⚠️ 本批**不做版本历史与回滚**
// （设计 §5.6.6 列了，但属后续批次）—— version 现在只用来防并发覆盖。
func (s *Store) SaveWorkflowDefinitionTx(
	ctx context.Context, tx *sql.Tx, id, definition string, expectedVersion int,
) (bool, error) {
	condition, scopeArgs, serr := workflowWriteCondition(ctx)
	if serr != nil {
		return false, serr
	}
	now := time.Now().UTC().Format(time.RFC3339)
	res, err := tx.ExecContext(ctx, `
		UPDATE workflows
		   SET definition = ?, version = version + 1, updated_at = ?
		 WHERE id = ? AND version = ?`+condition,
		append([]any{definition, now, id, expectedVersion}, scopeArgs...)...)
	if err != nil {
		return false, fmt.Errorf("保存工作流定义失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认工作流定义保存失败: %w", err)
	}
	return n > 0, nil
}

const workflowSelect = `SELECT id, owner_kind, COALESCE(project_id,''), name, COALESCE(description,''),
	trigger_type, definition, version, status, created_at, updated_at
	FROM workflows`

// GetWorkflow 按 id 读取。
func (s *Store) GetWorkflow(ctx context.Context, id string) (WorkflowRow, *status.Error) {
	condition, args, serr := workflowReadCondition(ctx)
	if serr != nil {
		return WorkflowRow{}, serr
	}
	w, err := scanWorkflow(s.reader.QueryRowContext(ctx,
		workflowSelect+` WHERE id = ?`+condition, append([]any{id}, args...)...))
	if errors.Is(err, sql.ErrNoRows) {
		if _, ok := projectscope.FromContext(ctx); ok {
			return WorkflowRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return WorkflowRow{}, status.NotFound("工作流不存在：%s", id)
	}
	if err != nil {
		return WorkflowRow{}, status.Internal("读取工作流失败: %v", err)
	}
	return w, nil
}

// WorkflowFilter 是列表查询条件。
//
// ⚠️ `Status` 收的是**落库代号**（draft/enabled/disabled），不是界面显示名：
// 界面那三个中文词由 `mapping.py` 反查成代号再下推 —— 翻译只有一处。
type WorkflowFilter struct {
	ProjectID string
	// IncludeGlobal 为 true 且 ProjectID 非空时，同时返回全局模板
	// （project_id 为 NULL / 空串）。AI 能力按“当前项目 + 全局模板”查询时使用。
	IncludeGlobal bool
	Status        string
	Keyword       string
	Limit         int
	Offset        int
}

// ListWorkflows 返回符合条件的工作流与总数。
func (s *Store) ListWorkflows(ctx context.Context, f WorkflowFilter) ([]WorkflowRow, int64, *status.Error) {
	where := []string{"1=1"}
	args := []any{}
	resolved, scoped := projectscope.FromContext(ctx)
	if scoped {
		switch resolved.Class {
		case projectscope.ClassProject:
			if f.ProjectID != "" && f.ProjectID != resolved.ProjectID {
				return nil, 0, status.ProjectObjectNotFound("当前项目内不存在")
			}
			where = append(where, `(owner_kind = 'platform'
				OR (owner_kind = 'project' AND project_id = ?))`)
			args = append(args, resolved.ProjectID)
		case projectscope.ClassPlatform:
			where = append(where, "owner_kind = 'platform'")
		default:
			return nil, 0, status.ProjectScopeRequired("缺少有效工作流访问作用域")
		}
	} else if f.ProjectID != "" {
		if f.IncludeGlobal {
			where = append(where, `(owner_kind = 'platform'
				OR (owner_kind = 'project' AND project_id = ?))`)
			args = append(args, f.ProjectID)
		} else {
			where = append(where, "owner_kind = 'project' AND project_id = ?")
			args = append(args, f.ProjectID)
		}
	} else {
		where = append(where, "owner_kind <> 'unassigned'")
	}
	if f.Status != "" {
		where = append(where, "status = ?")
		args = append(args, f.Status)
	}
	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(name LIKE ? OR COALESCE(description,'') LIKE ? OR id LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like, like)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM workflows WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计工作流数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		workflowSelect+" WHERE "+cond+" ORDER BY updated_at DESC LIMIT ? OFFSET ?",
		append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询工作流列表失败: %v", err)
	}
	defer rows.Close()

	var out []WorkflowRow
	for rows.Next() {
		w, err := scanWorkflow(rows)
		if err != nil {
			return nil, 0, status.Internal("解析工作流行失败: %v", err)
		}
		out = append(out, w)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历工作流列表失败: %v", err)
	}
	return out, total, nil
}

// WorkflowRunStat 是"这个工作流跑过几次、最后一次什么时候"的聚合结果。
//
// 为什么要一次聚合：列表页有「执行次数」与「最近执行」两列，逐行查就是 N+1。
//
// ⚠️ 聚合只按 `workflow_id` 分组 —— **删掉工作流不清运行记录**（裁定 ②B），
// 所以这里可能出现"某个 id 在 workflows 里已经没有对应行"的分组。它不会被任何
// 列表用到（列表是按 workflows 的行去取统计的），属于**预期内的余量**，不是脏数据。
type WorkflowRunStat struct {
	Runs     int64
	LastAt   string // 最近一次运行的 created_at；没有则为空 → 界面显示「—」
	LastSeen string // 最近一次运行的状态（落库代号）
}

// WorkflowRunStats 按工作流批量取"跑过几次 / 最后一次"，避免逐行查询。
func (s *Store) WorkflowRunStats(ctx context.Context) (map[string]WorkflowRunStat, *status.Error) {
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return nil, serr
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT workflow_id, COUNT(*), MAX(created_at)
		  FROM workflow_runs
		 WHERE 1=1`+scopeCond+`
		 GROUP BY workflow_id`, scopeArgs...)
	if err != nil {
		return nil, status.Internal("统计工作流运行次数失败: %v", err)
	}
	defer rows.Close()

	out := map[string]WorkflowRunStat{}
	for rows.Next() {
		var id, last string
		var n int64
		if err := rows.Scan(&id, &n, &last); err != nil {
			return nil, status.Internal("解析运行统计失败: %v", err)
		}
		out[id] = WorkflowRunStat{Runs: n, LastAt: last}
	}
	if err := rows.Err(); err != nil {
		return nil, status.Internal("遍历运行统计失败: %v", err)
	}
	return out, nil
}

// WorkflowRunFilter 是执行记录的查询条件。
type WorkflowRunFilter struct {
	WorkflowID string
	ProjectID  string
	Status     string
	Trigger    string
	Keyword    string
	Limit      int
	Offset     int
}

// workflowRunFrom 是执行记录查询的 **FROM 子句唯一出处**（列表的 SELECT 与
// COUNT 共用它）—— 两处各写一份的结果是"列表能筛到、总数对不上"这类静默不一致。
//
// ⚠️ 必须是 **LEFT JOIN**（第三批改）：工作流可以被删掉，而它的运行记录
// **按裁定 ②B 保留**（"删掉一把尺子，量过的结果不跟着消失" —— 与
// `pocs` 删除后漏洞仍在、来源变空是同一条先例）。
// 用 INNER JOIN 的话，删掉工作流会让它的执行记录**从界面上整体消失**，
// 而库里明明还在 —— 那是"数据在、看不见"，比"记录没了"更难排查。
const workflowRunFrom = ` FROM workflow_runs r
	LEFT JOIN workflows w
	  ON w.id = r.workflow_id
	 AND (w.owner_kind = 'platform'
	      OR (w.owner_kind = 'project' AND w.project_id = r.project_id))`

// 选中列与 workflowRunFrom 成对。名字取 `COALESCE(w.name,”)`：工作流没了就是空串，
// 由界面把空串显示成「该工作流已删除」（**不在这里编人话** —— 措辞属于界面层）。
const workflowRunColumns = `r.id, r.workflow_id, r.workflow_def, COALESCE(r.project_id,''), r.trigger_type,
	r.status, COALESCE(r.input,''), COALESCE(r.output,''), COALESCE(r.node_states,''),
	COALESCE(r.error,''), r.created_at, COALESCE(r.finished_at,''), COALESCE(w.name,''),
	COALESCE(r.resumed_from_run_id,''), COALESCE(r.resumed_from_step_id,''),
	COALESCE(r.resume_target_node_id,'')`

const workflowRunSelect = `SELECT ` + workflowRunColumns + workflowRunFrom

// ListWorkflowRuns 返回符合条件的运行记录与总数。
func (s *Store) ListWorkflowRuns(
	ctx context.Context, f WorkflowRunFilter,
) ([]WorkflowRunRow, int64, *status.Error) {
	where := []string{"1=1"}
	args := []any{}
	if f.WorkflowID != "" {
		where = append(where, "r.workflow_id = ?")
		args = append(args, f.WorkflowID)
	}
	projectID, serr := scopeProjectID(ctx, f.ProjectID)
	if serr != nil {
		return nil, 0, serr
	}
	if projectID != "" {
		where = append(where, "r.project_id = ?")
		args = append(args, projectID)
	}
	if f.Status != "" {
		where = append(where, "r.status = ?")
		args = append(args, f.Status)
	}
	if f.Trigger != "" {
		where = append(where, "r.trigger_type = ?")
		args = append(args, f.Trigger)
	}
	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(r.id LIKE ? OR w.name LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*)"+workflowRunFrom+" WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计执行记录数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		workflowRunSelect+" WHERE "+cond+" ORDER BY r.created_at DESC LIMIT ? OFFSET ?",
		append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询执行记录失败: %v", err)
	}
	defer rows.Close()

	var out []WorkflowRunRow
	for rows.Next() {
		r, err := scanWorkflowRun(rows)
		if err != nil {
			return nil, 0, status.Internal("解析执行记录行失败: %v", err)
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历执行记录失败: %v", err)
	}
	return out, total, nil
}

func scanWorkflow(r rowScanner) (WorkflowRow, error) {
	var w WorkflowRow
	err := r.Scan(&w.ID, &w.OwnerKind, &w.ProjectID, &w.Name, &w.Description, &w.TriggerType,
		&w.Definition, &w.Version, &w.Status, &w.CreatedAt, &w.UpdatedAt)
	return w, err
}

func scanWorkflowRun(r rowScanner) (WorkflowRunRow, error) {
	var wr WorkflowRunRow
	err := r.Scan(&wr.ID, &wr.WorkflowID, &wr.WorkflowDef, &wr.ProjectID, &wr.TriggerType,
		&wr.Status, &wr.Input, &wr.Output, &wr.NodeStates, &wr.Error,
		&wr.CreatedAt, &wr.FinishedAt, &wr.WorkflowName,
		&wr.ResumedFromRunID, &wr.ResumedFromStepID, &wr.ResumeTargetNodeID)
	return wr, err
}

// ============================================================================
// 运行记录（第二批：调度器落地之后才有人写它）
//
// 分工（与 task.go / execution.go 同款）：
//   · 本文件只做"**Tx 内的单步读写**"；
//   · 审计三段式、事件、把定义快照取下来 —— 全在 `internal/server` 编排。
//
// ⚠️ 运行记录**只按定义快照跑**：`workflow_def` 在创建那一刻就定死，
// 后面所有节点执行只读它，绝不回读 `workflows.definition`
// （设计 §5.6.6：历史运行不因定义变更而漂移）。
// ============================================================================

// NewWorkflowRun 构造一条待入库的运行记录。
//
// 初始状态是 `running`（不是 pending）：调用方**先建记录再立刻开跑**，
// 中间没有"等人来启动"的环节 —— 用一个永远不会停留的 pending 只是自欺。
// （pending 仍留在取值集合里：将来定时触发/人工确认节点会让它有意义。）
func NewWorkflowRun(workflowID, defSnapshot, projectID, triggerType, input string) (WorkflowRunRow, *status.Error) {
	if strings.TrimSpace(workflowID) == "" {
		return WorkflowRunRow{}, status.InvalidArgument("工作流编号不能为空")
	}
	if !contains(ValidWorkflowTriggers, triggerType) {
		return WorkflowRunRow{}, status.InvalidArgument("触发方式不合法：%s（可选 %s）",
			triggerType, strings.Join(ValidWorkflowTriggers, " / "))
	}
	return WorkflowRunRow{
		ID:          uuid.NewString(),
		WorkflowID:  workflowID,
		WorkflowDef: defSnapshot,
		ProjectID:   projectID,
		TriggerType: triggerType,
		Status:      WorkflowRunRunning,
		Input:       input,
		CreatedAt:   time.Now().UTC().Format(time.RFC3339),
	}, nil
}

// CreateWorkflowRunTx 在事务里写入一条运行记录。
func (s *Store) CreateWorkflowRunTx(ctx context.Context, tx *sql.Tx, r WorkflowRunRow) error {
	projectID, serr := scopeProjectID(ctx, r.ProjectID)
	if serr != nil {
		return serr
	}
	if strings.TrimSpace(projectID) == "" {
		return status.ProjectScopeRequired("工作流运行必须绑定项目")
	}
	r.ProjectID = projectID
	_, err := tx.ExecContext(ctx, `
		INSERT INTO workflow_runs
		  (id, workflow_id, workflow_def, project_id, trigger_type, status,
		   input, output, node_states, error, created_at, finished_at,
		   resumed_from_run_id, resumed_from_step_id, resume_target_node_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)`,
		r.ID, r.WorkflowID, r.WorkflowDef, nullable(r.ProjectID), r.TriggerType, r.Status,
		nullable(r.Input), nullable(r.Output), nullable(r.NodeStates),
		nullable(r.Error), r.CreatedAt, nullable(r.ResumedFromRunID),
		nullable(r.ResumedFromStepID), nullable(r.ResumeTargetNodeID))
	if err != nil {
		if isUniqueViolation(err) {
			return status.AlreadyExists("运行记录已存在：%s", r.ID)
		}
		return fmt.Errorf("写入运行记录失败: %w", err)
	}
	return nil
}

// GetWorkflowRun 按 id 读一条运行记录（连表带出工作流名）。
func (s *Store) GetWorkflowRun(ctx context.Context, id string) (WorkflowRunRow, *status.Error) {
	projectID, serr := scopeProjectID(ctx, "")
	if serr != nil {
		return WorkflowRunRow{}, serr
	}
	condition := ""
	args := []any{id}
	if projectID != "" {
		condition = ` AND r.project_id = ?`
		args = append(args, projectID)
	}
	r, err := scanWorkflowRun(s.reader.QueryRowContext(ctx,
		workflowRunSelect+` WHERE r.id = ?`+condition, args...))
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return WorkflowRunRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return WorkflowRunRow{}, status.NotFound("执行记录不存在：%s", id)
	}
	if err != nil {
		return WorkflowRunRow{}, status.Internal("读取执行记录失败: %v", err)
	}
	return r, nil
}

// SaveRunNodeStatesTx 只更新逐节点痕迹（运行进行中就要能看见进度）。
//
// 为什么允许"运行中途单独写这一列"：进度是**过程**，而状态与结论是**结果** ——
// 两者写在一起的话，每次节点落定都要重写一遍终态列，那才是真的危险。
// 状态与结论由 `FinishWorkflowRunTx` 一次性原子写成。
func (s *Store) SaveRunNodeStatesTx(ctx context.Context, tx *sql.Tx, id, nodeStates string) error {
	condition, args, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return serr
	}
	res, err := tx.ExecContext(ctx,
		"UPDATE workflow_runs SET node_states = ? WHERE id = ?"+condition,
		append([]any{nodeStates, id}, args...)...)
	if err != nil {
		return fmt.Errorf("更新运行痕迹失败: %w", err)
	}
	// 记录可能刚被别的路径收尾（或不存在）：写不进去就算了 ——
	// 痕迹是过程数据，**不抢**终态的裁决（同 UpdateTaskProgressTx 的口径）。
	if n, err := res.RowsAffected(); err == nil && n == 0 {
		return nil
	}
	return nil
}

// FinishWorkflowRunTx 运行收尾：状态 + 汇总输出 + 逐节点痕迹 + 错误一次写成（原子）。
//
// `WHERE status IN ('pending','running')`：只收尾"还没结论的"运行 ——
// 若已被取消抢先改了状态，这里返回 false，由调用方如实说明（不覆盖别人的结论）。
func (s *Store) FinishWorkflowRunTx(
	ctx context.Context, tx *sql.Tx, id, to, output, nodeStates, errText string,
) (bool, error) {
	if !workflow.RunIsTerminal(to) {
		return false, fmt.Errorf("运行收尾必须是终态，收到 %s", to)
	}
	now := time.Now().UTC().Format(time.RFC3339)
	condition, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return false, serr
	}
	res, err := tx.ExecContext(ctx, `
		UPDATE workflow_runs
		   SET status = ?, output = ?, node_states = ?, error = ?,
		       finished_at = COALESCE(finished_at, ?)
		 WHERE id = ? AND status IN ('pending','running','cancelling')`+condition,
		append([]any{to, nullable(output), nullable(nodeStates), nullable(errText), now, id}, scopeArgs...)...)
	if err != nil {
		return false, fmt.Errorf("收尾运行记录失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认运行收尾失败: %w", err)
	}
	return n > 0, nil
}

// FailStaleRuns 把**上一次进程留下的**运行记录收成 failed（启动时调一次）。
//
// 为什么必须做这件事：运行是在内存里跑的，进程一退出就没人接着跑了 ——
// 而那些记录会永远停在"运行中"，界面上看着像"还在跑"，点取消也没人应。
// 这不是"顺手加的清理"，是"终态必须真的到得了"这条规矩的启动侧落实。
//
// 返回收掉的条数（供启动日志如实报数）。
func (s *Store) FailStaleRuns(ctx context.Context) (int64, *status.Error) {
	now := time.Now().UTC().Format(time.RFC3339)
	var n int64
	werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `
			UPDATE workflow_run_steps
			   SET status = 'skipped',
			       reason = '核心重启后不再调度；已启动任务的真实状态请到任务中心查看',
			       finished_at = COALESCE(finished_at, ?), updated_at = ?
			 WHERE status IN ('pending','running')
			   AND run_id IN (
			     SELECT id FROM workflow_runs WHERE status IN ('pending','running','cancelling')
			   )`, now, now); err != nil {
			return fmt.Errorf("收尾中断运行的步骤失败: %w", err)
		}
		res, err := tx.ExecContext(ctx, `
			UPDATE workflow_runs
			   SET status = CASE WHEN status = 'cancelling' THEN 'stopped' ELSE 'failed' END,
			       error = ?, finished_at = COALESCE(finished_at, ?)
			 WHERE status IN ('pending','running','cancelling')`,
			`{"code":"WORKFLOW_RUNTIME","message":"核心在本次运行期间重启过，这次运行已中断"}`,
			now)
		if err != nil {
			return fmt.Errorf("收尾中断的运行记录失败: %w", err)
		}
		n, _ = res.RowsAffected()
		return nil
	})
	if werr != nil {
		return 0, status.As(werr)
	}
	return n, nil
}

// ============================================================================
// 第三批：能管起来（删除工作流 / 清理运行记录 / 改名启停）
//
// 这一批解决的是同一件事：**前两批只让"建"和"跑"通了，没有让"收拾"通** ——
// 建错的工作流、跑废的运行都留在列表里，只增不减。
//
// 三条口径（都写在这里，免得下一个人各自理解）：
//  1. 删工作流 **不连坐**它的运行记录（裁定 ②B，理由见 DeleteWorkflowTx）；
//  2. 清运行记录**只清已结束的**（在跑的删了会"删掉一个还在写的行"）；
//  3. 改名 / 启停 **不动 version**（version 是"这张图"的版本）。
// ============================================================================

// DeleteWorkflowTx 在事务里删掉一条工作流。
//
// ⚠️ **只删 `workflows` 这一行，不碰它的运行记录**（所有者 2026-09-22 裁定 ②B）。
// 与 `pocs` 那条先例同一条道理：**删掉一把尺子，量过的结果不跟着消失**。
// 运行记录回答的是"什么时候对谁跑过、结论是什么"，那是发生过的事实；
// 工作流只是"照哪张图跑的"。所以要留的是记录。
//
// 于是执行记录页必须能显示"来源工作流已删除"（读取侧用 LEFT JOIN，见 workflowRunFrom）。
// 记录真要清掉时走 `DeleteFinishedRunsTx` —— **是另一个动作、另一次确认**，
// 不能"删工作流"顺手把历史也清了。
//
// 返回删掉的行数：0 = 这条不存在（调用方据此报 NOT_FOUND，而不是"删除成功"）。
func (s *Store) DeleteWorkflowTx(ctx context.Context, tx *sql.Tx, id string) (int64, error) {
	condition, args, serr := workflowWriteCondition(ctx)
	if serr != nil {
		return 0, serr
	}
	res, err := tx.ExecContext(ctx,
		`DELETE FROM workflows WHERE id = ?`+condition, append([]any{id}, args...)...)
	if err != nil {
		return 0, fmt.Errorf("删除工作流失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取删除影响行数失败: %w", err)
	}
	return n, nil
}

// UpdateWorkflowMetaTx 改名 / 改状态；两者都可以只改一个（空串 = 这一项不改）。
//
// ⚠️ **不动 `version`**：version 的语义是"**这张图**的版本"（保存定义时才 +1，
// 用来发现并发覆盖）。改名与启停改的是"这条工作流叫什么、还能不能用"，
// 跟图没有关系。若在这里也 +1，就会变成"有人在列表里改了个名字，
// 另一个人画布上的保存突然报版本冲突"——而那张图一个字都没变。
// 那种假冲突会让人开始不信任版本检查，比不检查更糟。
//
// 返回是否命中：false = 这条工作流不存在。
func (s *Store) UpdateWorkflowMetaTx(
	ctx context.Context, tx *sql.Tx, id, name, status string,
) (bool, error) {
	sets := []string{"updated_at = ?"}
	args := []any{time.Now().UTC().Format(time.RFC3339)}
	if name != "" {
		sets = append(sets, "name = ?")
		args = append(args, name)
	}
	if status != "" {
		sets = append(sets, "status = ?")
		args = append(args, status)
	}
	if len(sets) == 1 {
		// 什么都不改：**当没改过**返回命中，不去写一次 updated_at。
		// （写了一次就变成"没人改过但列表顺序变了"——列表是按 updated_at 排的。）
		return true, nil
	}
	args = append(args, id)
	condition, scopeArgs, serr := workflowWriteCondition(ctx)
	if serr != nil {
		return false, serr
	}
	args = append(args, scopeArgs...)
	res, err := tx.ExecContext(ctx,
		"UPDATE workflows SET "+strings.Join(sets, ", ")+" WHERE id = ?"+condition, args...)
	if err != nil {
		return false, fmt.Errorf("更新工作流信息失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("确认工作流信息更新失败: %w", err)
	}
	return n > 0, nil
}

// CountRunningRuns 数一数还有几条运行**没到终态**（pending / running）。
//
// workflowID 空 = 数全平台的。两道门要用它：
//
//	· 删工作流前 —— 有运行还在跑就不许删（删了它跑完没处收尾）；
//	· 清理运行记录时 —— 如实报"跳过了几条还在跑的"，而不是假装全清了。
func (s *Store) CountRunningRuns(ctx context.Context, workflowID string) (int64, *status.Error) {
	where := "status NOT IN (" + inPlaceholders(workflow.TerminalRunStatuses()) + ")"
	args := argsOf(workflow.TerminalRunStatuses())
	if workflowID != "" {
		where += " AND workflow_id = ?"
		args = append(args, workflowID)
	}
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return 0, serr
	}
	where += scopeCond
	args = append(args, scopeArgs...)
	var n int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM workflow_runs WHERE "+where, args...).Scan(&n); err != nil {
		return 0, status.Internal("统计进行中的运行数失败: %v", err)
	}
	return n, nil
}

// DeleteFinishedRunsTx 删掉**已结束**的运行记录（workflowID 空 = 全部工作流的）。
//
// ⚠️ **只删终态**（succeeded / failed / cancelled），判据取自
// `workflow.TerminalRunStatuses()`。理由有两层：
//
//	· 还在跑的记录删掉之后，调度器收尾时会往一条不存在的行上写 —— 静默丢结果；
//	· 更实际的是"删掉它、它还在发流量" —— 界面上查不到，任务中心却还在跑。
//
// ⚠️ **清单只有一个出处**：不写成 `status NOT IN ('pending','running')` ——
// 那种"凡是我没想起来的都当已结束"的写法，将来加一个中间态
// （人工确认的"等待确认"）就会被这条清理静默删掉。
//
// 返回删掉的行数。
func (s *Store) DeleteFinishedRunsTx(
	ctx context.Context, tx *sql.Tx, workflowID string,
) (int64, error) {
	terminal := workflow.TerminalRunStatuses()
	where := "status IN (" + inPlaceholders(terminal) + ")"
	args := argsOf(terminal)
	if workflowID != "" {
		where += " AND workflow_id = ?"
		args = append(args, workflowID)
	}
	scopeCond, scopeArgs, serr := projectColumnScope(ctx, "project_id")
	if serr != nil {
		return 0, serr
	}
	where += scopeCond
	args = append(args, scopeArgs...)
	res, err := tx.ExecContext(ctx, `DELETE FROM workflow_runs WHERE `+where, args...)
	if err != nil {
		return 0, fmt.Errorf("清理运行记录失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("读取清理影响行数失败: %w", err)
	}
	return n, nil
}

// inPlaceholders 生成 `?,?,?` 这样的占位符串。空清单返回 `”`（调用方不该传空，
// 真传了会得到一个恒不成立的 `IN ()` —— 那比删全表安全，方向是对的）。
func inPlaceholders(values []string) string {
	if len(values) == 0 {
		return "''"
	}
	return strings.TrimSuffix(strings.Repeat("?,", len(values)), ",")
}

// argsOf 把字符串清单摊成 SQL 参数。
func argsOf(values []string) []any {
	out := make([]any, 0, len(values))
	for _, v := range values {
		out = append(out, v)
	}
	return out
}

func workflowReadCondition(ctx context.Context) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return "", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return " AND owner_kind = 'platform'", nil, nil
	case projectscope.ClassProject:
		return ` AND (owner_kind = 'platform'
			OR (owner_kind = 'project' AND project_id = ?))`,
			[]any{resolved.ProjectID}, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效工作流访问作用域")
	}
}

func workflowWriteCondition(ctx context.Context) (string, []any, *status.Error) {
	resolved, ok := projectscope.FromContext(ctx)
	if !ok {
		return "", nil, nil
	}
	switch resolved.Class {
	case projectscope.ClassPlatform:
		return "", nil, status.PlatformScopeRejected("平台上下文不能修改项目工作流")
	case projectscope.ClassProject:
		return " AND owner_kind = 'project' AND project_id = ?",
			[]any{resolved.ProjectID}, nil
	default:
		return "", nil, status.ProjectScopeRequired("缺少有效工作流写入作用域")
	}
}
