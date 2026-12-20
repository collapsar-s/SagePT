package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"sort"
	"strconv"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
	"github.com/sagept/sagept/core/internal/workflow"
)

// workflowServer 实现工作流服务（设计方案 V6.2 §5.6 + §7.3.5）。
//
// 三批各自的边界见 `proto/core/v1/workflow.proto` 的文件头。本文件里的入口：
//
//	第一批：新建 / 保存 / 读回 / 校验 / 列表 / 执行记录
//	第二批：运行编排（在 workflow_run.go）
//	第三批：改名启停 / 删除 / 清理运行记录（**解禁 T-17**）
//
// **仍然没有**：`WatchWorkflowRun`（全局订阅已覆盖，再加一条就是第二个重复通道）。
//
// ── 两条不许破的边界 ─────────────────────────────────────────────────────
//
//  1. **工具判定不在本服务里重写**：校验节点引用的工具时，走的是与建任务、
//     与执行器**同一个**唯一入口 `tools.Resolve`（E-1 收口）。这里只做
//     "把结论翻成人话"这一件本层该做的事。⚠️ 同类漏洞本项目已出过两次。
//  2. **图的解析与校验不在本服务里重写**：全部调 `internal/workflow`（纯逻辑包）。
//     本层只负责读设置、开事务、写审计、翻协议 —— 这也是 `SaveWorkflow`
//     与 `ValidateWorkflow` 两份入口能共用同一份校验本体的原因。
//
// ── 事件边界 ─────────────────────────────────────────────────────────────
//
// 第一批的写入**没有任何订阅方**（界面保存后自己重取；首页不显示工作流），
// 所以当时刻意**不新增事件总线类型**。第二批的**运行**必须发（进度靠它驱动）。
// 第三批的改名 / 删除 / 清理仍由发起页面自己重取。AI 能力生成草稿不同：
// 动作发生在对话页，工作流列表需要 `workflow_changed` 才能及时重取；该事件
// 由 `capability_workflow.go` 在业务写入成功后发布。⛔ 别在普通 CRUD 里
// "顺手补事件"—— 每加一个类型都必须同步 `mapping.EVENT_NAME` 与
// `_EVENT_STYLE`，漏一处就是界面上的静默失效。
type workflowServer struct {
	pb.UnimplementedWorkflowServiceServer
	deps Deps
	// runs 是本进程里"正在跑的运行"的取消句柄（见 workflow_run.go 的 runRegistry）。
	// ⚠️ 它是**内存态**：进程重启后表是空的，那些运行由启动时的
	// `FailStaleRuns` 收成 failed —— 两条路径合起来保证"运行不会永远挂在运行中"。
	runs *runRegistry
	// 可选入口身份：AI 能力复用 RunWorkflow 时把真实 Actor/Source/Trigger
	// 传下来；界面入口保持零值，走既有的 user / workflow / manual。
	runActor   string
	runSource  string
	runTrigger string
}

func toPBWorkflow(w storage.WorkflowRow, nodeCount int, stat storage.WorkflowRunStat) *pb.Workflow {
	out := &pb.Workflow{
		Id:          w.ID,
		ProjectId:   w.ProjectID,
		Name:        w.Name,
		Description: w.Description,
		TriggerType: w.TriggerType,
		Definition:  w.Definition,
		Version:     int32(w.Version),
		Status:      w.Status,
		CreatedAt:   w.CreatedAt,
		UpdatedAt:   w.UpdatedAt,
		NodeCount:   int32(nodeCount),
		RunCount:    stat.Runs,
		LastRunAt:   stat.LastAt,
	}
	if def, issues := workflow.ParseDefinition(w.Definition); def != nil && len(issues) == 0 {
		out.InputsDeclared = def.InputsDeclared()
		out.RequiresProject = def.RequiresProject()
		for _, in := range def.InputDeclarations() {
			item := &pb.WorkflowInput{
				Name: in.Name, Type: in.Type, Required: in.Required, Description: in.Description,
			}
			if in.Default != nil {
				if raw, err := json.Marshal(in.Default); err == nil {
					item.DefaultJson = string(raw)
				}
			}
			out.Inputs = append(out.Inputs, item)
		}
	}
	return out
}

func toPBWorkflowNode(n workflow.Node, fields []*pb.OutputFieldInfo) *pb.WorkflowNode {
	// config 以 JSON 字符串过协议：它的结构由节点类型自己定，加一类节点不必改契约。
	cfg := "{}"
	if len(n.Config) > 0 {
		if b, err := json.Marshal(n.Config); err == nil {
			cfg = string(b)
		}
	}
	// 摆放坐标（自由画布批③）：旧图没有 → 消息缺席（界面据此自动排布），
	// **不能**填 (0,0) —— 那会被当成"真的摆在左上角"。
	var pos *pb.NodePosition
	if n.Position != nil {
		pos = &pb.NodePosition{X: int32(n.Position.X), Y: int32(n.Position.Y)}
	}
	return &pb.WorkflowNode{
		Id: n.ID, Type: n.Type, Title: n.Title, Config: cfg,
		// 可引用的产出字段（Output Schema）：空表也有含义 —— "相关工具没登记"。
		OutputFields: fields,
		Position:     pos,
		// 节点宽度（2026-10-12）：0 = 界面按内容自适应（消息里照实给 0，
		// 界面以 0 为"没设过"的判据 —— 与 Position 的"缺席=旧图"同口径）。
		Width: int32(n.Width),
	}
}

// parseDefinition 解析一段定义；解析失败时**带出原因**（不吞）。
//
// 本批的三处调用方（列表算节点数、读节点、保存校验）用的都是这一个函数 ——
// "能不能解析"的判据只有一份。
func parseDefinition(raw string) (*workflow.Definition, *status.Error) {
	def, issues := workflow.ParseDefinition(raw)
	if def == nil {
		msg := "工作流定义读不出来"
		if len(issues) > 0 {
			msg = issues[0].Message
		}
		return nil, status.Internal("%s", msg)
	}
	return def, nil
}

// nodeCount 算节点数。返回 -1 表示"定义坏了、数不出来" —— 界面按「—」显示，
// **不显示 0**（0 是"真的一张空画布"，与"读不出来"是两件事）。
func nodeCount(defRaw string) int {
	def, err := parseDefinition(defRaw)
	if err != nil {
		return -1
	}
	return len(def.Nodes)
}

// toolChecker 把"这个工具能不能用"交给唯一入口判定，只做本层的翻译。
//
// ⚠️ raw（外部工具登记原文）**读一次**给整个校验过程用 —— 逐节点读会变成 N 次
// 数据库查询，而且同一张图里"两次读到的登记不一样"是可能发生的（有人正在改）。
func (s *workflowServer) toolChecker(ctx context.Context) workflow.ToolChecker {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	return func(ident string) workflow.ToolVerdict {
		spec, entry, verdict := tools.Resolve(raw, ident)
		switch verdict {
		case tools.VerdictOK:
			return workflow.ToolVerdict{Usable: true, RiskLevel: spec.RiskLevel}
		case tools.VerdictDisabled, tools.VerdictBadKind:
			return workflow.ToolVerdict{Usable: false,
				Reason: toolUnusableReason(ident, entry, verdict)}
		default:
			return workflow.ToolVerdict{Usable: false, Reason: "没有登记"}
		}
	}
}

// skillChecker 把"这个技能能不能用、它绑的是哪个工具"交给判据判定，只做本层的搬运。
//
// 判据三步（每步都是**别人已有的**唯一判据，这里不新写任何一条）：
//  1. 技能存在吗（storage.GetSkill）；
//  2. 启用了没（skills.status —— 与 AI 能力清单同一口径：停用的技能谁都不能调）；
//  3. 绑定的工具可用吗（`tools.Resolve` —— **唯一工具解析入口**，E-1；
//     技能不豁免：绑定工具被禁用/未登记，技能就是不可用）。
//
// ⚠️ raw（外部工具登记原文）**读一次**给整个校验过程用 —— 与 toolChecker 同一条纪律。
func (s *workflowServer) skillChecker(ctx context.Context) workflow.SkillChecker {
	raw := s.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	return func(ident string) workflow.SkillVerdict {
		ident = strings.TrimSpace(ident)
		if ident == "" {
			return workflow.SkillVerdict{Usable: false, Reason: "没有选技能"}
		}
		sk, err := s.deps.Store.GetSkill(ctx, ident)
		if err != nil {
			return workflow.SkillVerdict{Usable: false, Reason: "没有登记（可能已被删除）"}
		}
		if sk.Status != storage.SkillStatusEnabled {
			return workflow.SkillVerdict{Usable: false, Name: sk.Name, Reason: "已在技能中心停用"}
		}
		_, entry, verdict := tools.Resolve(raw, sk.Tool)
		switch verdict {
		case tools.VerdictOK:
			return workflow.SkillVerdict{Usable: true, Name: sk.Name, Tool: sk.Tool}
		case tools.VerdictDisabled, tools.VerdictBadKind:
			return workflow.SkillVerdict{Usable: false, Name: sk.Name,
				Reason: "绑定的工具「" + sk.Tool + "」" + toolUnusableReason(sk.Tool, entry, verdict)}
		default:
			return workflow.SkillVerdict{Usable: false, Name: sk.Name,
				Reason: "绑定的工具「" + sk.Tool + "」没有登记"}
		}
	}
}

func toPBReport(rep workflow.Report) *pb.ValidationReport {
	out := &pb.ValidationReport{
		NodeCount:        int32(rep.NodeCount),
		EdgeCount:        int32(rep.EdgeCount),
		RiskLevel:        rep.RiskLevel,
		DestructiveTools: rep.DestructiveTools,
		Ok:               rep.OK(),
	}
	for _, it := range rep.Issues {
		out.Issues = append(out.Issues, &pb.ValidationIssue{
			Code: it.Code, Level: it.Level, NodeId: it.NodeID, Message: it.Message,
		})
	}
	return out
}

// validateDefinition 是保存与预检**共用的**那一次校验（不是两份实现）。
func (s *workflowServer) validateDefinition(
	ctx context.Context, defRaw string,
) (workflow.Report, *workflow.Definition, *status.Error) {
	def, perr := parseDefinition(defRaw)
	if perr != nil {
		return workflow.Report{
			Issues: []workflow.Issue{{
				Code: workflow.CodeInvalid, Level: workflow.LevelError, Message: perr.Message,
			}},
		}, nil, nil
	}
	return workflow.Validate(def, s.toolChecker(ctx), s.skillChecker(ctx)), def, nil
}

func (s *workflowServer) ListWorkflows(
	ctx context.Context, req *pb.ListWorkflowsRequest,
) (*pb.ListWorkflowsResponse, error) {
	statusCode := strings.TrimSpace(req.GetStatus())
	if statusCode != "" && !containsStr(storage.ValidWorkflowStatuses, statusCode) {
		return &pb.ListWorkflowsResponse{Status: ToPB(status.InvalidArgument(
			"工作流状态必须是 %s 之一，收到「%s」",
			strings.Join(storage.ValidWorkflowStatuses, " / "), statusCode))}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListWorkflows(ctx, storage.WorkflowFilter{
		Status:  statusCode,
		Keyword: req.GetKeyword(),
		Limit:   limit,
		Offset:  cursorOffset(page.GetCursor()),
	})
	if err != nil {
		return &pb.ListWorkflowsResponse{Status: ToPB(err)}, nil
	}
	// 「跑过几次 / 最后一次」一次聚合取回，逐行查就是 N+1。
	stats, serr := s.deps.Store.WorkflowRunStats(ctx)
	if serr != nil {
		return &pb.ListWorkflowsResponse{Status: ToPB(serr)}, nil
	}

	out := &pb.ListWorkflowsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, w := range rows {
		out.Workflows = append(out.Workflows, toPBWorkflow(w, nodeCount(w.Definition), stats[w.ID]))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

func (s *workflowServer) GetWorkflow(
	ctx context.Context, req *pb.GetWorkflowRequest,
) (*pb.GetWorkflowResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.GetWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	w, err := s.deps.Store.GetWorkflow(ctx, id)
	if err != nil {
		return &pb.GetWorkflowResponse{Status: ToPB(err)}, nil
	}
	stats, serr := s.deps.Store.WorkflowRunStats(ctx)
	if serr != nil {
		return &pb.GetWorkflowResponse{Status: ToPB(serr)}, nil
	}
	return &pb.GetWorkflowResponse{
		Workflow: toPBWorkflow(w, nodeCount(w.Definition), stats[w.ID]),
		Status:   OK(),
	}, nil
}

// ListWorkflowNodes 读画布节点。**顺序就是定义里的顺序**（界面按它渲染流程）。
func (s *workflowServer) ListWorkflowNodes(
	ctx context.Context, req *pb.ListWorkflowNodesRequest,
) (*pb.ListWorkflowNodesResponse, error) {
	id := trimEmpty(req.GetWorkflowId())
	if id == "" {
		return &pb.ListWorkflowNodesResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	w, err := s.deps.Store.GetWorkflow(ctx, id)
	if err != nil {
		return &pb.ListWorkflowNodesResponse{Status: ToPB(err)}, nil
	}
	def, perr := parseDefinition(w.Definition)
	if perr != nil {
		return &pb.ListWorkflowNodesResponse{Status: ToPB(perr)}, nil
	}
	out := &pb.ListWorkflowNodesResponse{Status: OK()}
	g := def.Index()
	// 技能节点的"可引用产出字段" = 绑定工具的字段表 —— 解析结果记在图上
	// （与校验 / 调度同一个 AnnotateSkills，不在这里各解析一遍）。
	g.AnnotateSkills(s.skillChecker(ctx))
	for _, n := range def.Nodes {
		out.Nodes = append(out.Nodes, toPBWorkflowNode(n, nodeOutputFieldsFor(g, n)))
	}
	// 边随节点一起回（真分支 P0-③ 批①）：画布要用它认出"带岔路的图"
	// （这类图在画布上只读，保存会被拦，防拍平）。标签回**规范值**——
	// 库里存的可能是 true/false 这类变体，界面只该见到「是 / 否」。
	for _, e := range def.Edges {
		if len(e) < 2 {
			continue
		}
		label := ""
		if len(e) >= 3 {
			if v, ok := workflow.NormalizeBranchLabel(e[2]); ok {
				label = v
			} else {
				label = e[2] // 认不得的原样带回：库里有什么就说什么是库里的事
			}
		}
		out.Edges = append(out.Edges, &pb.WorkflowEdge{From: e[0], To: e[1], Label: label})
	}
	return out, nil
}

// nodeOutputFieldsFor 算一个节点"可引用的产出字段"：**本节点自己的产出**
// 加**全部上游节点**的产出（沿连线反向走到底 —— 垂直画布里就是它上面所有节点）。
//
// 给谁用：右栏配置表达式时"照着填，不用猜"（设计 §5.6.4 ①的界面落点）。
// 字段表本体在工具注册表（`tools.OutputOf`，唯一出处）—— 这里只做
// "按节点取表 + 标注来源节点"，不复制登记。
//
// 排序按（来源节点 id，字段名）：同一张图每次给出的顺序一致，
// 界面列表与验收断言才不会"自己跳"。
func nodeOutputFieldsFor(g *workflow.Graph, n workflow.Node) []*pb.OutputFieldInfo {
	type key struct{ node, name string }
	seen := map[key]bool{}
	var out []*pb.OutputFieldInfo

	add := func(nodeID string) {
		fields, ok := nodeFieldsOf(g, nodeID)
		if !ok {
			return
		}
		for _, f := range fields {
			k := key{nodeID, f.Name}
			if seen[k] {
				continue
			}
			seen[k] = true
			tool := ""
			if gn, ok := g.Nodes[nodeID]; ok {
				switch gn.Type {
				case workflow.NodeTool:
					tool = strings.TrimSpace(gn.ConfigString("tool"))
				case workflow.NodeSkill:
					// 技能节点的产出字段来自**绑定的工具**（字段表经它查登记），
					// 来源列也照实写它 —— 界面"可引用字段"清单里看到的工具名
					// 才是产出真正的出处。
					tool = g.SkillTools[nodeID]
				}
			}
			out = append(out, &pb.OutputFieldInfo{
				NodeId: nodeID, Tool: tool,
				Name: f.Name, Type: f.Type, Desc: f.Desc,
			})
		}
	}

	// 上游（含传递闭包）：反向沿边走。
	ancestors := map[string]bool{}
	var walk func(id string)
	walk = func(id string) {
		for _, prev := range g.In[id] {
			if ancestors[prev] {
				continue
			}
			ancestors[prev] = true
			walk(prev)
		}
	}
	walk(n.ID)
	ids := make([]string, 0, len(ancestors))
	for id := range ancestors {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		add(id)
	}
	add(n.ID) // 本节点自己的产出排在最后（下游引它）

	sort.SliceStable(out, func(i, j int) bool {
		if out[i].NodeId != out[j].NodeId {
			return out[i].NodeId < out[j].NodeId
		}
		return out[i].Name < out[j].Name
	})
	return out
}

// nodeFieldsOf 取一个节点自己的产出字段表（非工具节点的形状在
// workflow.nodeOutputFields 里有唯一说明；这里经它取，不另写一份）。
func nodeFieldsOf(g *workflow.Graph, nodeID string) ([]tools.OutputField, bool) {
	fields, ok := workflow.NodeOutputFields(g, nodeID)
	if !ok {
		return nil, false
	}
	out := make([]tools.OutputField, 0, len(fields))
	for _, f := range fields {
		out = append(out, tools.OutputField{
			Name: f.Name, Type: f.Type, Desc: f.Desc, Optional: f.Optional,
		})
	}
	return out, true
}

// CreateWorkflow 新建一个**空画布**（草稿态）。
//
// 走审计三段式：工作流是"平台会照着它去动手"的东西，谁在什么时候建了它
// 必须能从审计链回答（与 POC 登记同一条纪律 —— 写入与留痕同时成立）。
func (s *workflowServer) CreateWorkflow(
	ctx context.Context, req *pb.CreateWorkflowRequest,
) (*pb.CreateWorkflowResponse, error) {
	name := strings.TrimSpace(req.GetName())
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateWorkflowResponse{Status: ToPB(pserr)}, nil
	}

	w, nerr := storage.NewProjectWorkflow(projectID, name, strings.TrimSpace(req.GetDescription()),
		storage.WorkflowTriggerManual, "{}")
	if nerr != nil {
		return &pb.CreateWorkflowResponse{Status: ToPB(nerr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"workflow_id":  w.ID,
		"project_id":   projectID,
		"name":         w.Name,
		"status":       w.Status,
		"trigger_type": w.TriggerType,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_created_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: projectID,
		Target:    w.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.CreateWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateWorkflowTx(ctx, tx, w)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.CreateWorkflowResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, w.ID); err != nil {
		s.publishAuditDegraded("工作流创建的 committed 标记失败，将由启动自愈补记")
	}

	// 回读一次再返回：给界面的是"真的存下去的那条"。
	stored, gerr := s.deps.Store.GetWorkflow(ctx, w.ID)
	if gerr != nil {
		return &pb.CreateWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.CreateWorkflowResponse{
		Workflow: toPBWorkflow(stored, 0, storage.WorkflowRunStat{}),
		Status:   OK(),
	}, nil
}

func (s *workflowServer) ValidateWorkflow(
	ctx context.Context, req *pb.ValidateWorkflowRequest,
) (*pb.ValidateWorkflowResponse, error) {
	rep, _, err := s.validateDefinition(ctx, req.GetDefinition())
	if err != nil {
		return &pb.ValidateWorkflowResponse{Status: ToPB(err)}, nil
	}
	return &pb.ValidateWorkflowResponse{Report: toPBReport(rep), Status: OK()}, nil
}

// SaveWorkflow 保存画布上的定义。
//
// 四步，顺序不能换：
//  1. 读工作流（不存在要如实报 NOT_FOUND，不能"保存成功"却没存进任何东西）；
//  2. **校验**（与 ValidateWorkflow 同一份本体）—— 有 error 就**不落库**，
//     并把完整问题清单带回去。这道门不能靠调用方记得先问一遍。
//  3. 乐观并发写（version 不符 → 报冲突，不静默覆盖）；
//  4. 审计三段式 + 回读。
//
// ⚠️ 保存**只动 definition**：改名、启用停用走各自的路（本批还没做）。
func (s *workflowServer) SaveWorkflow(
	ctx context.Context, req *pb.SaveWorkflowRequest,
) (*pb.SaveWorkflowResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.SaveWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetWorkflow(ctx, id)
	if gerr != nil {
		return &pb.SaveWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	// ⚠️ 期望版本**必须来自请求**（客户端读到的那一版），**不能**用刚读出来的
	// `before.Version` —— 那等于"用现读的值去比现读的值"，永远相等，
	// 于是版本冲突**永远不会被发现**（本批写这条时第一版就是这么错的，
	// 被 `TestWorkflowSaveDetectsVersionConflict` 当场抓住）。
	if req.GetVersion() <= 0 {
		return &pb.SaveWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"保存必须带上你读到的版本号（version）—— 否则无法判断这张图在别处有没有被改过"))}, nil
	}

	rep, def, verr := s.validateDefinition(ctx, req.GetDefinition())
	if verr != nil {
		return &pb.SaveWorkflowResponse{Status: ToPB(verr)}, nil
	}
	if !rep.OK() {
		// 不通过 → **不落库**。Status 用既有的 INVALID_ARGUMENT（不新增错误码），
		// 具体问题在 report 里逐条给全 —— 界面据此说清"哪里不行、怎么改"。
		first := rep.FirstError()
		extra := 0
		for _, it := range rep.Issues {
			if it.Level == workflow.LevelError {
				extra++
			}
		}
		msg := first.Message
		if extra > 1 {
			msg = msg + "（另有 " + itoa(extra-1) + " 处问题，详见校验清单）"
		}
		return &pb.SaveWorkflowResponse{Report: toPBReport(rep),
			Status: ToPB(status.InvalidArgument("%s", msg))}, nil
	}

	// 定义规范化后再存：把解析出来的图重新序列化，去掉客户端多传的字段
	// （例如界面把 props 一起发上来）。**规范化只做这一步** —— 不做"顺手排序"
	// 之类的小优化：那会让"存下去的和发上来的不一样"变得难以解释。
	normalized, merr := json.Marshal(def)
	if merr != nil {
		return &pb.SaveWorkflowResponse{Report: toPBReport(rep),
			Status: ToPB(status.Internal("工作流定义序列化失败: %v", merr))}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"workflow_id": id,
		"name":        before.Name,
		"version":     before.Version,
		"node_count":  rep.NodeCount,
		"risk_level":  rep.RiskLevel,
	})
	projectID, _ := projectIDFromContext(ctx)
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_saved_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: projectID,
		Target:    before.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.SaveWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	var affected bool
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var werr error
		affected, werr = s.deps.Store.SaveWorkflowDefinitionTx(
			ctx, tx, id, string(normalized), int(req.GetVersion()))
		return werr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.SaveWorkflowResponse{Status: ToPB(status.As(werr))}, nil
	}
	if !affected {
		// 读与写之间有人改过（单操作者场景下少见，但**绝不能报"保存成功"**）。
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "版本冲突：期间有别人改过")
		return &pb.SaveWorkflowResponse{Report: toPBReport(rep), Status: ToPB(status.Conflict(
			"这张图在别处被改过（你手上的版本 %d，库里已是 %d）—— 请重新打开它再保存，否则会把别人的改动盖掉",
			req.GetVersion(), before.Version))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.publishAuditDegraded("工作流保存的 committed 标记失败，将由启动自愈补记")
	}

	stored, rerr := s.deps.Store.GetWorkflow(ctx, id)
	if rerr != nil {
		return &pb.SaveWorkflowResponse{Report: toPBReport(rep), Status: ToPB(rerr)}, nil
	}
	return &pb.SaveWorkflowResponse{
		Workflow: toPBWorkflow(stored, rep.NodeCount, storage.WorkflowRunStat{}),
		Report:   toPBReport(rep),
		Status:   OK(),
	}, nil
}

func (s *workflowServer) ListWorkflowRuns(
	ctx context.Context, req *pb.ListWorkflowRunsRequest,
) (*pb.ListWorkflowRunsResponse, error) {
	statusCode := strings.TrimSpace(req.GetStatus())
	if statusCode != "" && !containsStr(storage.ValidWorkflowRunStatuses, statusCode) {
		return &pb.ListWorkflowRunsResponse{Status: ToPB(status.InvalidArgument(
			"运行状态必须是 %s 之一，收到「%s」",
			strings.Join(storage.ValidWorkflowRunStatuses, " / "), statusCode))}, nil
	}
	trigger := strings.TrimSpace(req.GetTrigger())
	if trigger != "" && !containsStr(storage.ValidWorkflowTriggers, trigger) {
		return &pb.ListWorkflowRunsResponse{Status: ToPB(status.InvalidArgument(
			"触发方式必须是 %s 之一，收到「%s」",
			strings.Join(storage.ValidWorkflowTriggers, " / "), trigger))}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListWorkflowRuns(ctx, storage.WorkflowRunFilter{
		WorkflowID: trimEmpty(req.GetWorkflowId()),
		Status:     statusCode,
		Trigger:    trigger,
		Keyword:    req.GetKeyword(),
		Limit:      limit,
		Offset:     cursorOffset(page.GetCursor()),
	})
	if err != nil {
		return &pb.ListWorkflowRunsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListWorkflowRunsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, r := range rows {
		settled, total := runProgress(r.NodeStates)
		if steps, serr := s.deps.Store.ListWorkflowRunSteps(ctx, r.ID); serr == nil && len(steps) > 0 {
			settled, total = runProgressFromSteps(steps)
		}
		item := toPBWorkflowRun(r, settled, total)
		active, _ := activeTasksForRun(ctx, s.deps.Store, r.ID)
		item.ActiveTaskCount = active
		out.Runs = append(out.Runs, item)
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// runProgress 从 node_states 算"跑完几个 / 一共几个"。
//
// 判据只有一份（`workflow.SettledNodes`）：服务端算进度、界面显示进度 ——
// 如果两边各自"数一数"，就会出现"列表说 2/3、详情页说 1/3"这种自相矛盾。
//
// ⚠️ `total == 0` 表示"这份痕迹读不出来"（**不是"一张空图"**）：
// 界面在 0/0 时显示「—」，不显示 0%（全站"查不到显示—"同一口径）。
func runProgress(nodeStates string) (settled, total int) {
	states := workflow.DecodeNodeStates(nodeStates)
	if len(states) == 0 {
		return 0, 0
	}
	return workflow.SettledNodes(states)
}

// publishAuditDegraded 是"committed 标记失败"的统一上报。
//
// ⚠️ 措辞与其它写路径（project / poc / vuln / task）**逐字同款**，
// 因为这是同一个缺陷信号：审计链的这次"结账"没成，要靠启动自愈补记。
func (s *workflowServer) publishAuditDegraded(reason string) {
	s.deps.Bus.Publish(event.Event{
		Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
		Payload: `{"reason":` + strconv.Quote(reason) + `}`,
	})
}

// ============================================================================
// 第三批：能管起来（改名启停 / 删除 / 清理运行记录）
//
// 这一批的三个入口各自只有一件事要做对，写在各自的方法上。三条共同的纪律：
//
//  1. **走审计三段式**（与新建 / 保存同款）：改名、启用、删除、清记录都是
//     "谁在什么时候动了什么"，必须能从审计链回答。删除还**记下删除前的样子**。
//  2. **判据不在本层重写**：状态取值清单来自 `storage.ValidWorkflowStatuses`，
//     "图里有几个节点"用本文件已有的 `nodeCount()`，
//     "哪些算已结束"来自 `workflow.TerminalRunStatuses()`。
//  3. **不许"顺手"多做**：删工作流不清它的记录、清记录不动在跑的、
//     改名不碰图 —— 每一条都是可解释的边界，而"顺手"就是把边界磨掉。
// ============================================================================

// UpdateWorkflow 改一条工作流的**信息**（名字 / 状态），不动它的图。
//
// 三个决定：
//  1. **不动 version**（理由见 proto 文件头）：改名不是改图。
//     在这里 +1 会让另一个窗口的保存报一次**假冲突**，而那张图一个字都没变 ——
//     假冲突会让人不再信任版本检查，比不检查更糟。
//  2. **改成"已启用"要求图里有节点**：一条空画布标成"已启用"是在说一件
//     不成立的事（"这条能用"）。⚠️ 这里**不做完整重校验**（工具会不会已经
//     没登记）：那是"运行前校验"的职责，运行那条路已经做了；在启用时再判一次
//     就会变成**第三处判据**，而三处判据必然漂移。
//  3. **同名同状态当没改**：不写 `updated_at`。列表是按它倒序排的，
//     一次空写会让这条工作流突然跳到列表最前面 —— 一个看不见的副作用。
func (s *workflowServer) UpdateWorkflow(
	ctx context.Context, req *pb.UpdateWorkflowRequest,
) (*pb.UpdateWorkflowResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	name := strings.TrimSpace(req.GetName())
	statusCode := strings.TrimSpace(req.GetStatus())
	if name == "" && statusCode == "" {
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"没有要修改的内容（名字与状态都是空的）"))}, nil
	}
	if statusCode != "" && !containsStr(storage.ValidWorkflowStatuses, statusCode) {
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"工作流状态必须是 %s 之一，收到「%s」",
			strings.Join(storage.ValidWorkflowStatuses, " / "), statusCode))}, nil
	}

	before, gerr := s.deps.Store.GetWorkflow(ctx, id)
	if gerr != nil {
		return &pb.UpdateWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	if statusCode == storage.WorkflowStatusEnabled &&
		before.Status != storage.WorkflowStatusEnabled &&
		nodeCount(before.Definition) == 0 {
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.InvalidArgument(
			"这条工作流还没有任何节点 —— 先把流程画出来再启用（空画布启用不了）"))}, nil
	}

	// 与现值相同的那一项不发下去：见上面第 3 条决定。
	nextName, nextStatus := "", ""
	if name != "" && name != before.Name {
		nextName = name
	}
	if statusCode != "" && statusCode != before.Status {
		nextStatus = statusCode
	}
	if nextName == "" && nextStatus == "" {
		return &pb.UpdateWorkflowResponse{
			Workflow: toPBWorkflow(before, nodeCount(before.Definition), storage.WorkflowRunStat{}),
			Status:   OK(),
		}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"workflow_id": id,
		"name":        before.Name,
		"new_name":    nextName,
		"from_status": before.Status,
		"to_status":   nextStatus,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_updated_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: before.ProjectID,
		Target:    before.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.UpdateWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	hit := false
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var werr error
		hit, werr = s.deps.Store.UpdateWorkflowMetaTx(ctx, tx, id, nextName, nextStatus)
		return werr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.As(werr))}, nil
	}
	if !hit {
		// 读与写之间被删了 —— 如实报"不存在"，不报"更新成功"。
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "目标不存在（期间被删除）")
		return &pb.UpdateWorkflowResponse{Status: ToPB(status.NotFound("工作流不存在：%s", id))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.publishAuditDegraded("工作流信息更新的 committed 标记失败，将由启动自愈补记")
	}

	stored, rerr := s.deps.Store.GetWorkflow(ctx, id)
	if rerr != nil {
		return &pb.UpdateWorkflowResponse{Status: ToPB(rerr)}, nil
	}
	stats, serr := s.deps.Store.WorkflowRunStats(ctx)
	if serr != nil {
		return &pb.UpdateWorkflowResponse{Status: ToPB(serr)}, nil
	}
	return &pb.UpdateWorkflowResponse{
		Workflow: toPBWorkflow(stored, nodeCount(stored.Definition), stats[stored.ID]),
		Status:   OK(),
	}, nil
}

// DeleteWorkflow 删掉一条工作流（**不连带删它的运行记录**，裁定 ②B）。
//
// 顺序不能换：先读（要拿到删除前的样子进审计）→ 再查有没有在跑的 →
// 再预写审计 → 再删 → 再结账。
//
// ⚠️ **有运行还在跑就拒绝**（用 CONFLICT，不新增错误码）：删了之后它跑完
// 没处收尾（调度器要往一条不存在的行上写终态），而已经发出去的流量也没人再管。
// 这里**不"顺手帮你取消"** —— 取消是另一个动作，它会留下"已取消"的记录，
// 那是使用者的决定，不该替他做。
func (s *workflowServer) DeleteWorkflow(
	ctx context.Context, req *pb.DeleteWorkflowRequest,
) (*pb.DeleteWorkflowResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeleteWorkflowResponse{Status: ToPB(status.InvalidArgument("工作流编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetWorkflow(ctx, id)
	if gerr != nil {
		return &pb.DeleteWorkflowResponse{Status: ToPB(gerr)}, nil
	}
	running, cerr := s.deps.Store.CountRunningRuns(ctx, id)
	if cerr != nil {
		return &pb.DeleteWorkflowResponse{Status: ToPB(cerr)}, nil
	}
	if running > 0 {
		return &pb.DeleteWorkflowResponse{Status: ToPB(status.Conflict(
			"这条工作流还有 %d 次运行正在进行 —— 先到「执行记录」里取消它们再删"+
				"（删掉之后它们跑完就没处收尾了）", running))}, nil
	}
	// 删完会**留下**多少条运行记录：如实报数，免得使用者以为"连记录一起清了"。
	// 用已经存在的聚合（一次 GROUP BY）而不新开一个计数方法 —— 删除是低频动作，
	// 为此多一个存储层方法是更大的代价。
	runStats, serr := s.deps.Store.WorkflowRunStats(ctx)
	if serr != nil {
		return &pb.DeleteWorkflowResponse{Status: ToPB(serr)}, nil
	}
	kept := runStats[id].Runs

	detail, _ := json.Marshal(map[string]any{
		"workflow_id": id,
		"name":        before.Name,
		"status":      before.Status,
		"version":     before.Version,
		"node_count":  nodeCount(before.Definition),
		"kept_runs":   kept,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_deleted_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: before.ProjectID,
		Target:    before.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.DeleteWorkflowResponse{Status: ToPB(aerr)}, nil
	}

	var n int64
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var werr error
		n, werr = s.deps.Store.DeleteWorkflowTx(ctx, tx, id)
		return werr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeleteWorkflowResponse{Status: ToPB(status.As(werr))}, nil
	}
	if n == 0 {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "目标不存在（期间被删除）")
		return &pb.DeleteWorkflowResponse{Status: ToPB(status.NotFound("工作流不存在：%s", id))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.publishAuditDegraded("工作流删除的 committed 标记失败，将由启动自愈补记")
	}

	return &pb.DeleteWorkflowResponse{
		Workflow: toPBWorkflow(before, nodeCount(before.Definition), runStats[id]),
		KeptRuns: kept,
		Status:   OK(),
	}, nil
}

// PurgeWorkflowRuns 清理**已结束**的运行记录（在跑的一条都不动）。
//
// ⚠️ **不要求这条工作流还在**：删掉的工作流留下的记录正是最该清的那一批
// （列表上它们的来源显示「该工作流已删除」）。要求"工作流必须存在"会让
// 那批记录**永远清不掉** —— 而它们已经没有任何入口能选中了。
//
// **没有"清某一条"的入口**：这一批要解决的是"列表只增不减"，
// 而单条删除是另一个动作（要一行一行点），等真有这个需要再加。
// 加的时候注意：清理按筛选条件做时，**必须服务端算**，不能让界面先把
// 当前页的 id 列表发上来（那只能清掉看得见的一页，是最容易骗过验收的形态）。
func (s *workflowServer) PurgeWorkflowRuns(
	ctx context.Context, req *pb.PurgeWorkflowRunsRequest,
) (*pb.PurgeWorkflowRunsResponse, error) {
	workflowID := trimEmpty(req.GetWorkflowId())

	skipped, cerr := s.deps.Store.CountRunningRuns(ctx, workflowID)
	if cerr != nil {
		return &pb.PurgeWorkflowRunsResponse{Status: ToPB(cerr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"workflow_id":     workflowID,
		"scope":           purgeScopeText(workflowID),
		"skipped_running": skipped,
	})
	purgeProjectID, _ := projectIDFromContext(ctx)
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "workflow_runs_purged_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: purgeProjectID,
		Target:    purgeScopeText(workflowID),
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.PurgeWorkflowRunsResponse{Status: ToPB(aerr)}, nil
	}

	var deleted int64
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var werr error
		deleted, werr = s.deps.Store.DeleteFinishedRunsTx(ctx, tx, workflowID)
		return werr
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.PurgeWorkflowRunsResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, workflowID); err != nil {
		s.publishAuditDegraded("运行记录清理的 committed 标记失败，将由启动自愈补记")
	}

	// ⚠️ 一条都没删、也没有在跑的 —— **照样报成功**（"清理"的结论就是"已经是干净的"）。
	// 报错会让人以为点错了；这不是错误，是"没有可清的东西"。
	return &pb.PurgeWorkflowRunsResponse{
		Deleted:        deleted,
		SkippedRunning: skipped,
		Status:         OK(),
	}, nil
}

// purgeScopeText 是清理范围的**人话**（写进审计的 Target / detail）。
// 空 workflow_id 的含义必须说出来：那是"全平台的记录"，比"某一条的"严重得多，
// 审计上不能让两种范围长得一样。
func purgeScopeText(workflowID string) string {
	if workflowID == "" {
		return "全部工作流的执行记录"
	}
	return "工作流 " + workflowID + " 的执行记录"
}

// containsStr 判断取值是否在清单里。
//
// 这里的清单**一律来自 storage 的常量表**（`ValidWorkflowStatuses` 等），
// 不写死 —— 写死过一次的教训见 `task.go` 的 VerdictBadKind 分支
// （白名单加了新类型，而拒绝文案还在念旧的三项，成了假话）。
func containsStr(list []string, v string) bool {
	for _, item := range list {
		if item == v {
			return true
		}
	}
	return false
}
