// Package capability 定义 AI 可调用的能力清单。
//
// 这里只放**能力是什么**（稳定编号、给模型看的别名、参数表、是否依赖项目、
// 是否依赖 AI、允许哪些调用方）。能力是否放行、项目从哪来、执行结果怎么写
// 审计，统一由 server 包的唯一入口 capability.invoke 判定。
//
// 为什么把清单独立成包：模型工具清单、后续 @ 路由、界面结构化调用都要
// 认同一份稳定编号。任何一侧自己拼一份“能力表”，都会变成权限漂移的第二个
// 真相源。
package capability

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"strings"

	"github.com/google/jsonschema-go/jsonschema"
)

// Kind 是能力的副作用类型。执行型能力（execute）与只读/草稿型能力在
// 解析入口有不同策略，不能靠模型自述。
type Kind string

const (
	KindRead    Kind = "read"
	KindDraft   Kind = "draft"
	KindWrite   Kind = "write"
	KindExecute Kind = "execute"
)

// Caller 是能力调用方。当前只有 AI 对话；后续 UI / @ 路由也只能复用
// 同一个调用方枚举，不允许另写一套判断。
type Caller string

const (
	CallerAIChat Caller = "ai_chat"
	// CallerUI 预留给未来的结构化界面调用。当前七项能力只开放 AI 对话，
	// 因此 UI 通道即使复用同一入口也会被 caller_allowed 拒绝。
	CallerUI Caller = "ui"
)

// Category 是能力所属的业务域。分类只用于目录与审计，不替代 capability_id。
type Category string

const (
	CategoryKnowledge Category = "knowledge"
	CategoryProject   Category = "project"
	CategoryReport    Category = "report"
	CategoryWorkflow  Category = "workflow"
	CategorySkill     Category = "skill"
	CategoryAgent     Category = "agent"
)

// Operation 是一项能力对应的业务动作。当前每个稳定 ID 只对应一个 operation；
// 若未来同一 ID 支持多 operation，必须扩展请求协议并在 Core 内做匹配校验。
type Operation string

const (
	OperationSearch   Operation = "search"
	OperationRead     Operation = "read"
	OperationGenerate Operation = "generate"
	OperationCreate   Operation = "create"
	OperationList     Operation = "list"
	OperationStart    Operation = "start"
	OperationStatus   Operation = "status"
	OperationAnalyze  Operation = "analyze"
	OperationCancel   Operation = "cancel"
	OperationResume   Operation = "resume"
)

// RiskLevel 是 Core 对本次操作风险的结构化判断，不采用模型自报的风险。
type RiskLevel string

const (
	RiskLow    RiskLevel = "low"
	RiskMedium RiskLevel = "medium"
	RiskHigh   RiskLevel = "high"
)

// Availability 是“当前环境是否满足执行条件”的运行时结论。
type Availability string

const (
	AvailabilityReady       Availability = "ready"
	AvailabilityUnavailable Availability = "unavailable"
)

// ReasonCode 是能力不可用或调用方被拒绝的结构化原因。
type ReasonCode string

const (
	ReasonCapabilityDisabled ReasonCode = "capability_disabled"
	ReasonProjectRequired    ReasonCode = "project_required"
	ReasonProjectNotFound    ReasonCode = "project_not_found"
	ReasonProjectArchived    ReasonCode = "project_archived"
	ReasonAIUnavailable      ReasonCode = "ai_unavailable"
	ReasonCallerNotAllowed   ReasonCode = "caller_not_allowed"
)

// Environment 是判定能力 availability 所需的最小环境事实。
// 所有字段都由 Core 从会话、项目与 AI 监督者状态构造，不能来自模型参数。
type Environment struct {
	ProjectBound    bool
	ProjectFound    bool
	ProjectArchived bool
	AIReady         bool
}

// Evaluation 把 enabled、availability、caller_allowed 与 risk_level 分开表达。
// 这样“能力是否登记启用”“当前环境能不能用”“本次调用方是否允许”不会混成
// 一个布尔值，审计与后续 UI 能如实说明拒绝发生在哪一层。
type Evaluation struct {
	Enabled       bool
	Availability  Availability
	CallerAllowed bool
	RiskLevel     RiskLevel
	Reason        ReasonCode
}

// Spec 是一项能力的稳定声明。
type Spec struct {
	// ID 是稳定能力标识（例如 report.generate）。后续 @ 路由、
	// 审计与界面结构化调用都以它为准，不随模型协议改名。
	ID string `json:"id"`
	// ToolName 是给模型工具调用使用的 provider-safe 别名。模型协议对
	// 函数名有字符限制，所以不能直接使用带点的稳定标识。
	ToolName string `json:"tool_name"`
	// DisplayName 是审计与界面展示用的人话名。
	DisplayName string `json:"display_name"`
	// Description 是给模型看的能力说明。
	Description string `json:"description"`
	// Parameters 是 JSON Schema。
	Parameters json.RawMessage `json:"parameters"`
	// Category 是业务域；Operation 是这项能力唯一对应的动作。
	Category  Category  `json:"category"`
	Operation Operation `json:"operation"`
	// Kind 是副作用类型；KindExecute 必须由核心按调用方与项目统一判定。
	Kind Kind `json:"kind"`
	// Enabled 是静态注册开关。第一版不增加数据库开关，但仍要在唯一入口
	// 真实拦截，不能只在目录里隐藏。
	Enabled bool `json:"enabled"`
	// RiskLevel 是 Core 的静态风险声明，不能由模型修改。
	RiskLevel RiskLevel `json:"risk_level"`
	// RequiresProject 表示调用前必须存在会话绑定项目。
	RequiresProject bool `json:"requires_project"`
	// RequiresAI 表示能力执行依赖 AI 进程（例如工作流草稿、智能体运行）。
	RequiresAI bool `json:"requires_ai"`
	// Callers 是允许调用方白名单。
	Callers []Caller `json:"callers"`
}

// Allows 判断某个调用方是否被允许使用这项能力。
func (s Spec) Allows(caller Caller) bool {
	for _, c := range s.Callers {
		if c == caller {
			return true
		}
	}
	return false
}

// Evaluate 计算一次调用的运行时结论。它不产生副作用，也不查询数据库；
// 环境事实必须由 server 的统一入口按会话与 AI 状态构造后传入。
func (s Spec) Evaluate(caller Caller, env Environment) Evaluation {
	out := Evaluation{
		Enabled:       s.Enabled,
		Availability:  AvailabilityReady,
		CallerAllowed: s.Allows(caller),
		RiskLevel:     s.RiskLevel,
	}
	switch {
	case !s.Enabled:
		out.Availability = AvailabilityUnavailable
		out.Reason = ReasonCapabilityDisabled
	case s.RequiresProject && !env.ProjectBound:
		out.Availability = AvailabilityUnavailable
		out.Reason = ReasonProjectRequired
	case s.RequiresProject && !env.ProjectFound:
		out.Availability = AvailabilityUnavailable
		out.Reason = ReasonProjectNotFound
	case s.RequiresProject && env.ProjectArchived && s.Kind != KindRead:
		out.Availability = AvailabilityUnavailable
		out.Reason = ReasonProjectArchived
	case s.RequiresAI && !env.AIReady:
		out.Availability = AvailabilityUnavailable
		out.Reason = ReasonAIUnavailable
	}
	if !out.CallerAllowed && out.Reason == "" {
		out.Reason = ReasonCallerNotAllowed
	}
	return out
}

const (
	// KnowledgeSearch 查本机知识库（只读、按需调用）。
	KnowledgeSearch = "knowledge.search"
	// ProjectDataRead 读取会话绑定项目的项目/资产/任务/发现/漏洞/报告台账。
	ProjectDataRead = "project.data.read"
	// ReportGenerate 生成报告并落报告台账（由核心控制保存目录）。
	ReportGenerate = "report.generate"
	// WorkflowDraftCreate 按自然语言生成工作流并保存为草稿。
	WorkflowDraftCreate = "workflow.draft.create"
	// AgentList 列出可交由 AI 调用的智能体及其风险状态。
	AgentList = "agent.list"
	// AgentRunStart 启动一次后台智能体运行；高危智能体先停在人工确认。
	AgentRunStart = "agent.run_start"
	// AgentRunStatus 查询一次智能体运行的状态与结果。
	AgentRunStatus = "agent.run_status"

	// ── P2：工作流 ────────────────────────────────────────────────────────
	WorkflowList      = "workflow.list"
	WorkflowGet       = "workflow.get"
	WorkflowNodesList = "workflow.nodes.list"
	WorkflowRun       = "workflow.run"
	WorkflowRunStatus = "workflow.run_status"
	WorkflowRunResult = "workflow.run_result"
	WorkflowRunCancel = "workflow.run_cancel"

	// ── P2：知识库 ────────────────────────────────────────────────────────
	KnowledgeList         = "knowledge.list"
	KnowledgeDocsList     = "knowledge.docs.list"
	KnowledgeDocGet       = "knowledge.doc.get"
	KnowledgeHybridSearch = "knowledge.hybrid_search"
	KnowledgeIndexStatus  = "knowledge.index_status"

	// ── P2：技能中心（只读；执行仍走 Agent / Workflow）────────────────────
	SkillList       = "skill.list"
	SkillGet        = "skill.get"
	SkillAnalyze    = "skill.analyze"
	SkillBoundTools = "skill.bound_tools"
	SkillRiskInfo   = "skill.risk_info"

	// ── P2：智能体补充 ────────────────────────────────────────────────────
	AgentGet       = "agent.get"
	AgentConfig    = "agent.config"
	AgentRunResult = "agent.run_result"
	AgentRunResume = "agent.run_resume"
	AgentRunCancel = "agent.run_cancel"
)

var specs = []Spec{
	{
		ID:          KnowledgeSearch,
		ToolName:    "knowledge_search",
		DisplayName: "检索知识库",
		Description: "按使用者明确给出的主题检索当前项目允许的知识集合（当前系统版本、项目明确选择的平台发布版本与本项目知识），返回可引用的资料片段与出处。" +
			"只有使用者明确要求查知识库时才调用；不要为了补充背景自行检索，系统不会自动检索。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"query":{"type":"string","minLength":1,"maxLength":2000,"pattern":"\\S","description":"要检索的主题或关键词"},
				"top_k":{"type":"integer","minimum":1,"maximum":50,"description":"返回条数，默认 5"}
			},
			"required":["query"],
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationSearch,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          ProjectDataRead,
		ToolName:    "project_data_read",
		DisplayName: "读取项目数据",
		Description: "读取当前会话绑定项目的项目概况、资产、任务、发现、漏洞与报告台账。" +
			"项目编号由核心按会话注入，模型不能选择其他项目。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"sections":{
					"type":"array",
					"items":{"type":"string","enum":["project","assets","tasks","findings","vulns","reports"]},
					"maxItems":6,
					"uniqueItems":true,
					"description":"要读取的数据域，缺省为全部"
				},
				"keyword":{"type":"string","maxLength":500,"description":"可选的资产/任务/漏洞关键词过滤"},
				"limit":{"type":"integer","minimum":1,"maximum":100,"description":"每个数据域最多返回多少条，默认 30"}
			},
			"additionalProperties":false
		}`),
		Category:        CategoryProject,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          ReportGenerate,
		ToolName:    "report_generate",
		DisplayName: "生成报告",
		Description: "把已整理好的报告正文保存为当前项目下的 AI 报告，并写入报告台账与完整性签名。" +
			"生成报告前必须先调用 project_data_read 核对当前项目数据；项目与保存目录由核心控制。" +
			"授权编号和测试时间窗只在使用者明确提供时填写，绝不编造；未提供时核心写「未填写」。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"title":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"报告标题"},
				"format":{"type":"string","enum":["md","html"],"description":"报告格式，默认 md"},
				"content":{"type":"string","minLength":1,"maxLength":4000000,"description":"完整报告正文"},
				"file_name":{"type":"string","maxLength":120,"description":"可选文件名（不含目录）；核心仍会做安全清洗"},
				"scope_no":{"type":"string","maxLength":200,"description":"授权书编号；仅当使用者明确提供时填写，未提供不要编造"},
				"test_window":{"type":"string","maxLength":200,"description":"测试时间窗；仅当使用者明确提供时填写，未提供不要编造"}
			},
			"required":["title","content"],
			"additionalProperties":false
		}`),
		Category:        CategoryReport,
		Operation:       OperationGenerate,
		Kind:            KindWrite,
		Enabled:         true,
		RiskLevel:       RiskMedium,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowDraftCreate,
		ToolName:    "workflow_draft_create",
		DisplayName: "生成工作流草稿",
		Description: "按自然语言描述生成工作流，复用平台的工作流校验并保存为当前项目下的草稿。" +
			"只创建草稿，不启用、不运行。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"description":{"type":"string","minLength":1,"maxLength":8000,"pattern":"\\S","description":"用自然语言描述这个流程要做什么"},
				"name":{"type":"string","maxLength":160,"description":"可选的工作流名称"}
			},
			"required":["description"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationCreate,
		Kind:            KindDraft,
		Enabled:         true,
		RiskLevel:       RiskMedium,
		RequiresProject: true,
		RequiresAI:      true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentList,
		ToolName:    "agent_list",
		DisplayName: "列出智能体",
		Description: "列出本机已保存的智能体、已启用技能、最高风险等级，以及启动前是否需要人工确认。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"keyword":{"type":"string","maxLength":200,"description":"可选名称关键词"},
				"limit":{"type":"integer","minimum":1,"maximum":100,"description":"最多返回多少条，默认 20"}
			},
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentRunStart,
		ToolName:    "agent_run_start",
		DisplayName: "启动智能体",
		Description: "在当前会话绑定项目下启动一次智能体运行。低风险智能体会由核心在后台启动并立即返回 run_id；" +
			"含高危或破坏性技能的智能体不会直接启动，而是返回 confirmation_required，必须由使用者确认。" +
			"启动后轮询 agent.run_status，不要假设已经完成。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"agent":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"智能体名称或编号"},
				"goal":{"type":"string","minLength":1,"maxLength":8000,"pattern":"\\S","description":"交给这个智能体的明确目标"}
			},
			"required":["agent","goal"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationStart,
		Kind:            KindExecute,
		Enabled:         true,
		RiskLevel:       RiskHigh,
		RequiresProject: true,
		RequiresAI:      true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentRunStatus,
		ToolName:    "agent_run_status",
		DisplayName: "查询智能体运行",
		Description: "按 run_id 查询当前会话绑定项目内的一次智能体运行；返回真实状态、结果摘要与是否需要人工确认。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"agent_run_start 返回的运行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowList,
		ToolName:    "workflow_list",
		DisplayName: "查询工作流列表",
		Description: "查询当前会话绑定项目内的工作流，以及平台全局工作流模板。" +
			"只有使用者明确要求查看、列出或搜索工作流时才调用；介绍工作流概念时不要调用。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"keyword":{"type":"string","maxLength":200,"description":"可选名称/描述/编号关键词"},
				"status":{"type":"string","enum":["draft","enabled","disabled"],"description":"可选工作流状态"},
				"limit":{"type":"integer","minimum":1,"maximum":100,"description":"最多返回多少条，默认 20"}
			},
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowGet,
		ToolName:    "workflow_get",
		DisplayName: "查询工作流详情",
		Description: "按工作流编号读取当前项目可访问的工作流详情。不得查询其他项目的私有工作流。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"workflow_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"工作流编号"}
			},
			"required":["workflow_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowNodesList,
		ToolName:    "workflow_nodes_list",
		DisplayName: "查询工作流节点",
		Description: "读取当前项目可访问工作流的节点、边与产出字段，用于解释流程或准备运行参数。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"workflow_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"工作流编号"}
			},
			"required":["workflow_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowRun,
		ToolName:    "workflow_run",
		DisplayName: "运行工作流",
		Description: "在当前会话绑定项目下运行一个已启用、真实存在且风险为低风险的现有工作流。" +
			"只有使用者明确要求运行指定工作流时才调用；草稿、停用或高风险工作流会被核心拒绝。" +
			"不要从查询意图推断执行授权。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"workflow_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"要运行的工作流编号"},
				"target":{"type":"string","maxLength":500,"description":"可选运行目标；工作流节点已写目标时以节点为准"},
				"ports":{"type":"array","items":{"type":"integer","minimum":1,"maximum":65535},"maxItems":100,"uniqueItems":true,"description":"可选端口列表"},
				"inputs":{"type":"object","description":"工作流声明的运行输入；键名和类型由工作流定义的 inputs 声明决定"}
			},
			"required":["workflow_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationStart,
		Kind:            KindExecute,
		Enabled:         true,
		RiskLevel:       RiskHigh,
		RequiresProject: true,
		RequiresAI:      false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowRunStatus,
		ToolName:    "workflow_run_status",
		DisplayName: "查询工作流运行状态",
		Description: "按执行编号查询当前项目内一次真实工作流运行的状态、节点进度和最终结论。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"工作流执行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowRunResult,
		ToolName:    "workflow_run_result",
		DisplayName: "查询工作流执行结果",
		Description: "按执行编号读取当前项目内一次工作流运行的汇总输出、错误以及逐节点结果。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"工作流执行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          WorkflowRunCancel,
		ToolName:    "workflow_run_cancel",
		DisplayName: "取消工作流运行",
		Description: "取消当前项目内一次仍在运行的工作流。必须复用核心现有取消接口；" +
			"已完成或已终止的运行会如实拒绝。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"工作流执行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryWorkflow,
		Operation:       OperationCancel,
		Kind:            KindExecute,
		Enabled:         true,
		RiskLevel:       RiskMedium,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          KnowledgeList,
		ToolName:    "knowledge_list",
		DisplayName: "查询知识库",
		Description: "列出当前会话可访问的知识库集合及文档/切片数量：包含全局知识，" +
			"绑定项目时还包含当前项目知识，不包含其他项目私有知识。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{},
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          KnowledgeDocsList,
		ToolName:    "knowledge_docs_list",
		DisplayName: "查询知识文档",
		Description: "列出当前项目允许集合内的知识文档：当前系统版本、项目明确选择的平台发布版本与本项目知识。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"keyword":{"type":"string","maxLength":500,"description":"可选标题关键词"},
				"file_type":{"type":"string","enum":["md","txt","html"],"description":"可选文档格式"},
				"limit":{"type":"integer","minimum":1,"maximum":100,"description":"最多返回多少条，默认 20"},
				"offset":{"type":"integer","minimum":0,"maximum":10000,"description":"分页偏移，默认 0"}
			},
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          KnowledgeDocGet,
		ToolName:    "knowledge_doc_get",
		DisplayName: "查询知识文档详情",
		Description: "按文档编号读取当前会话可访问的知识文档与切片原文；其他项目私有文档会被拒绝。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"doc_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"知识文档编号"},
				"chunk_limit":{"type":"integer","minimum":1,"maximum":100,"description":"最多返回多少切片，默认 20"}
			},
			"required":["doc_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          KnowledgeHybridSearch,
		ToolName:    "knowledge_hybrid_search",
		DisplayName: "混合检索知识库",
		Description: "在当前项目允许知识集合内做关键词与语义混合检索；仅包含当前系统版本、项目明确选择的平台发布版本与本项目知识。" +
			"语义路不可用时会由核心如实降级关键词检索并在结果中注明。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"query":{"type":"string","minLength":1,"maxLength":2000,"pattern":"\\S","description":"检索主题或问题"},
				"top_k":{"type":"integer","minimum":1,"maximum":50,"description":"返回条数，默认 5"}
			},
			"required":["query"],
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationSearch,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          KnowledgeIndexStatus,
		ToolName:    "knowledge_index_status",
		DisplayName: "查询知识库索引状态",
		Description: "查询当前知识范围内的文档向量索引状态与向量集合登记信息；只读，不触发重建。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{},
			"additionalProperties":false
		}`),
		Category:        CategoryKnowledge,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          SkillList,
		ToolName:    "skill_list",
		DisplayName: "查询技能列表",
		Description: "查询技能中心已有技能、状态、分类、绑定工具与派生风险；只读，不执行技能。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"keyword":{"type":"string","maxLength":200,"description":"可选技能名或工具关键词"},
				"category":{"type":"string","enum":["recon","vuln","query","analysis","output"],"description":"可选分类"},
				"status":{"type":"string","enum":["enabled","disabled"],"description":"可选状态"},
				"limit":{"type":"integer","minimum":1,"maximum":100,"description":"最多返回多少条，默认 20"}
			},
			"additionalProperties":false
		}`),
		Category:        CategorySkill,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          SkillGet,
		ToolName:    "skill_get",
		DisplayName: "查询技能详情",
		Description: "按技能编号或精确名称读取技能详情。它只回答技能是什么，不执行绑定工具。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"skill":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"技能编号或精确名称"}
			},
			"required":["skill"],
			"additionalProperties":false
		}`),
		Category:        CategorySkill,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          SkillAnalyze,
		ToolName:    "skill_analyze",
		DisplayName: "分析技能能力",
		Description: "分析一个技能能做什么：参数约定、输出字段、绑定工具、可用性与风险。" +
			"分析结果不构成执行授权。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"skill":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"技能编号或精确名称"}
			},
			"required":["skill"],
			"additionalProperties":false
		}`),
		Category:        CategorySkill,
		Operation:       OperationAnalyze,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          SkillBoundTools,
		ToolName:    "skill_bound_tools",
		DisplayName: "查询技能绑定工具",
		Description: "列出技能绑定的工具、解析状态、风险与哪些技能引用它；不调用任何工具。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"skill":{"type":"string","maxLength":200,"description":"可选技能编号或精确名称，用于只看一个技能"},
				"limit":{"type":"integer","minimum":1,"maximum":200,"description":"最多返回多少条绑定，默认 100"}
			},
			"additionalProperties":false
		}`),
		Category:        CategorySkill,
		Operation:       OperationList,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          SkillRiskInfo,
		ToolName:    "skill_risk_info",
		DisplayName: "查询技能风险信息",
		Description: "查询技能及其绑定工具的风险级别、可用性和需要人工确认的原因；只读。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"skill":{"type":"string","maxLength":200,"description":"可选技能编号或精确名称"}
			},
			"additionalProperties":false
		}`),
		Category:        CategorySkill,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: false,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentGet,
		ToolName:    "agent_get",
		DisplayName: "查询智能体详情",
		Description: "按智能体编号或精确名称读取配置摘要、绑定技能、可用性与风险；只读。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"agent":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"智能体编号或精确名称"}
			},
			"required":["agent"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentConfig,
		ToolName:    "agent_config",
		DisplayName: "查询智能体配置",
		Description: "读取智能体当前运行配置：通道、迭代/工具/超时上限、重试次数、知识库开关和系统提示。只读。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"agent":{"type":"string","minLength":1,"maxLength":200,"pattern":"\\S","description":"智能体编号或精确名称"}
			},
			"required":["agent"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationRead,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentRunResult,
		ToolName:    "agent_run_result",
		DisplayName: "查询智能体运行结果",
		Description: "按 run_id 读取当前项目内智能体运行的真实结果、最终文本、错误与工具轨迹。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"智能体运行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationStatus,
		Kind:            KindRead,
		Enabled:         true,
		RiskLevel:       RiskLow,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentRunResume,
		ToolName:    "agent_run_resume",
		DisplayName: "续跑智能体运行",
		Description: "续跑当前项目内一条因预算或单步失败而 waiting_confirmation 的运行。" +
			"高危预检确认只能由使用者在界面点击，AI 不得代确认。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"等待继续的智能体运行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationResume,
		Kind:            KindExecute,
		Enabled:         true,
		RiskLevel:       RiskHigh,
		RequiresProject: true,
		RequiresAI:      true,
		Callers:         []Caller{CallerAIChat},
	},
	{
		ID:          AgentRunCancel,
		ToolName:    "agent_run_cancel",
		DisplayName: "取消智能体运行",
		Description: "取消当前项目内一次仍在运行或等待确认的智能体运行，复用现有 Agent 中止状态机。",
		Parameters: json.RawMessage(`{
			"type":"object",
			"properties":{
				"run_id":{"type":"string","minLength":1,"maxLength":128,"pattern":"\\S","description":"智能体运行编号"}
			},
			"required":["run_id"],
			"additionalProperties":false
		}`),
		Category:        CategoryAgent,
		Operation:       OperationCancel,
		Kind:            KindExecute,
		Enabled:         true,
		RiskLevel:       RiskMedium,
		RequiresProject: true,
		Callers:         []Caller{CallerAIChat},
	},
}

// All 返回全部能力声明（副本，按 ID 稳定排序）。
func All() []Spec {
	out := make([]Spec, len(specs))
	copy(out, specs)
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// Get 按稳定标识查能力。
func Get(id string) (Spec, bool) {
	for _, spec := range specs {
		if spec.ID == id {
			return spec, true
		}
	}
	return Spec{}, false
}

// GetByToolName 按模型工具别名查能力（仅用于目录组装，不是权限判断）。
func GetByToolName(name string) (Spec, bool) {
	for _, spec := range specs {
		if spec.ToolName == name {
			return spec, true
		}
	}
	return Spec{}, false
}

// ValidateArguments 用能力登记的 JSON Schema 校验一次真实请求。
// 空参数按 {} 处理，随后仍会因缺必填字段被拒；null、数组、未知字段与类型
// 不匹配都不会被“解析成功”掩盖。
func (s Spec) ValidateArguments(raw json.RawMessage) error {
	if len(bytes.TrimSpace(raw)) == 0 {
		raw = json.RawMessage(`{}`)
	}
	resolved, err := compileSchema(s.Parameters)
	if err != nil {
		return fmt.Errorf("能力 %s 的注册参数表不可用: %w", s.ID, err)
	}

	dec := json.NewDecoder(bytes.NewReader(raw))
	var value any
	if err := dec.Decode(&value); err != nil {
		return fmt.Errorf("参数不是合法 JSON: %w", err)
	}
	var extra any
	if err := dec.Decode(&extra); err != io.EOF {
		if err == nil {
			return fmt.Errorf("参数只能包含一个 JSON 值")
		}
		return fmt.Errorf("参数末尾存在多余内容: %w", err)
	}
	if err := resolved.Validate(value); err != nil {
		return fmt.Errorf("参数不符合 %s 的 Schema: %w", s.ID, err)
	}
	return nil
}

// ValidateRegistry 在核心启动时校验唯一注册表的结构完整性。
// 它把“登记了但没有可执行参数表/稳定编号/合法调用方”之类的问题挡在启动前，
// 而不是等到一次真实调用才静默退化。
func ValidateRegistry() error {
	ids := make(map[string]bool, len(specs))
	toolNames := make(map[string]bool, len(specs))
	for _, spec := range specs {
		if strings.TrimSpace(spec.ID) == "" {
			return fmt.Errorf("能力注册表存在空 capability_id")
		}
		if strings.TrimSpace(spec.ToolName) == "" {
			return fmt.Errorf("能力 %q 缺工具别名", spec.ID)
		}
		if strings.TrimSpace(spec.DisplayName) == "" {
			return fmt.Errorf("能力 %q 缺显示名", spec.ID)
		}
		if strings.TrimSpace(spec.Description) == "" {
			return fmt.Errorf("能力 %q 缺模型说明", spec.ID)
		}
		if ids[spec.ID] {
			return fmt.Errorf("能力注册表重复登记 capability_id %q", spec.ID)
		}
		if toolNames[spec.ToolName] {
			return fmt.Errorf("能力注册表重复登记工具别名 %q", spec.ToolName)
		}
		ids[spec.ID] = true
		toolNames[spec.ToolName] = true
		if !validKind(spec.Kind) {
			return fmt.Errorf("能力 %q 的 kind %q 不合法", spec.ID, spec.Kind)
		}
		if !validCategory(spec.Category) {
			return fmt.Errorf("能力 %q 的 category %q 不合法", spec.ID, spec.Category)
		}
		if !validOperation(spec.Operation) {
			return fmt.Errorf("能力 %q 的 operation %q 不合法", spec.ID, spec.Operation)
		}
		if !validRisk(spec.RiskLevel) {
			return fmt.Errorf("能力 %q 的 risk_level %q 不合法", spec.ID, spec.RiskLevel)
		}
		if len(spec.Callers) == 0 {
			return fmt.Errorf("能力 %q 没有登记允许调用方", spec.ID)
		}
		callerSeen := make(map[Caller]bool, len(spec.Callers))
		for _, caller := range spec.Callers {
			if !validCaller(caller) {
				return fmt.Errorf("能力 %q 的调用方 %q 不合法", spec.ID, caller)
			}
			if callerSeen[caller] {
				return fmt.Errorf("能力 %q 重复登记调用方 %q", spec.ID, caller)
			}
			callerSeen[caller] = true
		}
		if _, err := compileSchema(spec.Parameters); err != nil {
			return fmt.Errorf("能力 %q 的 JSON Schema 不合法: %w", spec.ID, err)
		}
	}
	return nil
}

func compileSchema(raw json.RawMessage) (*jsonschema.Resolved, error) {
	var schema jsonschema.Schema
	if err := json.Unmarshal(raw, &schema); err != nil {
		return nil, err
	}
	if schema.Type != "object" {
		return nil, fmt.Errorf("能力参数 Schema 的根类型必须是 object")
	}
	return schema.Resolve(nil)
}

func validKind(k Kind) bool {
	switch k {
	case KindRead, KindDraft, KindWrite, KindExecute:
		return true
	default:
		return false
	}
}

func validCategory(c Category) bool {
	switch c {
	case CategoryKnowledge, CategoryProject, CategoryReport,
		CategoryWorkflow, CategorySkill, CategoryAgent:
		return true
	default:
		return false
	}
}

func validOperation(o Operation) bool {
	switch o {
	case OperationSearch, OperationRead, OperationGenerate, OperationCreate,
		OperationList, OperationStart, OperationStatus, OperationAnalyze,
		OperationCancel, OperationResume:
		return true
	default:
		return false
	}
}

func validRisk(r RiskLevel) bool {
	switch r {
	case RiskLow, RiskMedium, RiskHigh:
		return true
	default:
		return false
	}
}

func validCaller(c Caller) bool {
	switch c {
	case CallerAIChat, CallerUI:
		return true
	default:
		return false
	}
}
