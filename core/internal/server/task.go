package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/task"
	"github.com/sagept/sagept/core/internal/tools"
)

type taskServer struct {
	pb.UnimplementedTaskServiceServer
	deps Deps
}

func toPBOut(t storage.TaskRow) *pb.Task {
	out := &pb.Task{
		Id:                      t.ID,
		ProjectId:               t.ProjectID,
		ParentTaskId:            t.ParentTaskID,
		RetryOf:                 t.RetryOf,
		Type:                    t.Type,
		Tool:                    t.Tool,
		Target:                  t.Target,
		Ports:                   toInt32(t.Ports),
		Source:                  t.Source,
		IdemKey:                 t.IdemKey,
		Status:                  t.Status,
		Progress:                int32(t.Progress),
		Config:                  t.Config,
		ResultSummary:           t.ResultSummary,
		ResultJson:              t.ResultJSON,
		CommittedBatches:        int32(t.CommittedBatches),
		ResultComplete:          t.ResultComplete,
		Error:                   t.Error,
		CreatedAt:               t.CreatedAt,
		StartedAt:               t.StartedAt,
		FinishedAt:              t.FinishedAt,
		AttemptGroupId:          t.AttemptGroupID,
		AttemptNo:               int32(t.AttemptNo),
		PreviousTaskId:          t.PreviousTaskID,
		TriggerKind:             t.TriggerKind,
		SpecHash:                t.SpecHash,
		AuthorizationDecisionId: t.AuthorizationDecisionID,
		ApprovalRequestId:       t.ApprovalRequestID,
		AuthorizationState:      t.AuthorizationState,
		StopState:               t.StopState,
		AuthorizationReason:     t.AuthorizationReason,
		StopReason:              t.StopReason,
		PlanVersionId:           t.PlanVersionID,
		PlanStepId:              t.PlanStepID,
		PlanKey:                 t.PlanKey,
		PlanVersionNo:           int32(t.PlanVersionNo),
		PlanStepNo:              int32(t.PlanStepNo),
		PlanStepKey:             t.PlanStepKey,
		PlanTitle:               t.PlanTitle,
		PlanStepTitle:           t.PlanStepTitle,
		PlanStepAction:          t.PlanStepAction,
		PlanBaselineId:          t.PlanBaselineID,
		PlanBaselineVersion:     int32(t.PlanBaselineVersion),
		PlanContentHash:         t.PlanContentHash,
		PlanStepSpecHash:        t.PlanStepSpecHash,
	}
	if t.PlanVersionID != "" {
		out.PlanStatus = storage.EffectiveExecutionPlanStatusFromFields(
			t.PlanStatus, t.PlanExpiresAt, time.Now().UTC(),
		)
	}
	if t.TotalBatches >= 0 {
		out.TotalBatches = int32(t.TotalBatches)
	}
	if t.HasOrigin {
		out.Origin = &pb.TaskOrigin{
			Channel:   t.Origin.Channel,
			RootRef:   t.Origin.RootRef,
			ParentRef: t.Origin.ParentRef,
			ItemRef:   t.Origin.ItemRef,
			Label:     t.Origin.Label,
			CreatedAt: t.Origin.CreatedAt,
		}
	}
	return out
}

// createTaskArgs 是"建一条任务"的输入。
//
// ⚠️ 它是 `createTaskCore` 的入参，而 `createTaskCore` 是**全平台唯一的
// "建任务"公共段** —— 界面入口（`CreateTask`）与工作流工具节点走的是它。
type createTaskArgs struct {
	ProjectID string
	Type      string
	Tool      string
	Target    string
	Source    string
	Ports     []int
	// ParentTaskID / IdemKey / Config 是可选的外加信息
	ParentTaskID string
	IdemKey      string
	Config       string
	// RequestID 是本次创建操作的稳定编号；无 IdemKey 时转成幂等键。
	RequestID string
	// Origin 是结构化来源引用。Channel 为空时按 Source 补齐。
	Origin storage.TaskOriginRow
	// TriggerKind 仅允许新任务 initial；派生尝试走 retryTask。
	TriggerKind string
	// PlanVersionID / PlanStepID 可选：必须同时提供或同时为空。
	PlanVersionID string
	PlanStepID    string
	// StartPolicy 是 manual（默认）或 auto；由生命周期在创建后决定是否启动。
	StartPolicy string
	// Purpose 只用于**拒绝提示的措辞**（"创建任务" / "在工作流里使用"）。
	// 判据与兜底顺序在两个入口完全共用，只有那句话按场景换。
	Purpose string
	// ArchivePurpose 是"项目已归档"那句里的动作名（"新建任务" / "运行工作流"）。
	// 单独一个字段是因为那句话的句式是「项目已归档，不能 X」，
	// 而 X 必须是一个**动作**；硬套 Purpose 会说出"不能在工作流里使用"这种
	// 见不到动作的话（空着则退回 Purpose）。
	ArchivePurpose string
	// Actor 动作发起人（`audit.Actor*` 常量）：
	//   · 界面建任务 / 工作流工具节点 → `user`（工作流的运行也是**人点出来的**）；
	//   · AI 调工具（`server/ai_dispatch.go`）→ `ai-agent` —— AI 的动作必须在
	//     审计链上与人的动作分得出来，这是 P1-3「留痕」的落点。
	// `Source` 那一栏回答的是另一个问题："这条任务从哪条通道进来"。两个字段各管
	// 一件事，不互相代替。空值按 `user` 处理（存量入口不传也能对）。
	Actor string
}

// createTaskCore 是"建一条任务"的公共段：项目检查 → 工具校验 → 幂等 → 审计 → 落库。
//
// ## 为什么必须抽出来（不是"顺手重构"）
//
// 工作流要能调工具，而工具**必须**先登记、任务**必须**留痕、项目**必须**没归档 ——
// 这三条检查如果各写一遍，就一定会出现"某一遍漏了一条"。
// 本项目**已经出过两次**同类事故（`executor.Start` 一次、`server.RetryTask` 一次，
// 都是"只查内置注册表"造成的判据漂移，后果是闸门静默失效）。
//
// 所以这里的做法与 `server/poc.go` 的 `installPocOne` 同款：**抽成一段，两处共用**。
// 这样"绕过检查"在**结构上**做不到 —— 不是靠后来人自觉。
//
// ⚠️ 它**不新增任何工具解析入口**：工具判定仍然只走 `resolveToolSpec`
// →`tools.Resolve`（E-1 收口后的唯一本体）。
func createTaskCore(ctx context.Context, deps Deps, a createTaskArgs) (storage.TaskRow, *status.Error) {
	purpose := a.Purpose
	if purpose == "" {
		purpose = "创建任务"
	}
	if trimEmpty(a.ProjectID) == "" {
		return storage.TaskRow{}, status.InvalidArgument("项目 id 不能为空")
	}
	proj, err := deps.Store.GetProject(ctx, a.ProjectID)
	if err != nil {
		return storage.TaskRow{}, err
	}
	// 归档的项目不能再挂任务。这道检查必须在这里（而不是界面藏掉下拉项）：
	// 单点强制 —— 任务可以从界面、工作流、AI 多路进来，只有核心这一份实现管得住所有入口。
	if proj.Status == "archived" {
		what := a.ArchivePurpose
		if what == "" {
			what = purpose
		}
		return storage.TaskRow{}, status.ProjectArchived(proj.ID, what)
	}

	// 工具注册表：工具必须先登记才能建任务（fail-closed）。
	// 未登记 = 没有实现 = 建出来的任务永远跑不了。
	// 外部工具（批次 B）：settings 里的登记也是注册表的一部分，禁用的拒绝建任务。
	spec, extEntry, terr := resolveToolSpec(ctx, deps, a.Tool, purpose)
	if terr != nil {
		return storage.TaskRow{}, terr
	}

	// 外部 nmap 的端口语义：外部进程的扫描端口集必须**显式**给出 ——
	// "默认全端口"会让一次不经意的提交变成大范围扫描。
	if spec.Kind == tools.KindExternal && extEntry.Kind == "nmap" && len(a.Ports) == 0 {
		return storage.TaskRow{}, status.InvalidArgument("外部 nmap 任务必须指定端口集")
	}

	// 幂等：同一个 idem_key 直接返回已有任务，不重复创建
	idemKey := trimEmpty(a.IdemKey)
	if idemKey == "" {
		if requestID := trimEmpty(a.RequestID); requestID != "" {
			idemKey = "request:" + requestID
		}
	}
	if key := idemKey; key != "" {
		if existing, gerr := deps.Store.GetTaskByIdemKey(ctx, a.ProjectID, key); gerr == nil {
			return existing, nil
		}
	}

	triggerKind := trimEmpty(a.TriggerKind)
	if triggerKind == "" {
		triggerKind = task.TriggerInitial
	}
	if triggerKind != task.TriggerInitial {
		return storage.TaskRow{}, status.InvalidArgument(
			"新任务只能以 initial 创建；重试与重新执行请走 RetryTask")
	}
	// 关联对象先按当前作用域复核，避免跨项目拒绝发生在审计 intent 之后。
	planVersionID := trimEmpty(a.PlanVersionID)
	planStepID := trimEmpty(a.PlanStepID)
	if a.ParentTaskID != "" {
		if _, gerr := deps.Store.GetTask(ctx, a.ParentTaskID); gerr != nil {
			return storage.TaskRow{}, gerr
		}
	}
	if planVersionID != "" {
		if _, gerr := deps.Store.GetExecutionPlan(ctx, planVersionID); gerr != nil {
			return storage.TaskRow{}, gerr
		}
		if planStepID != "" {
			steps, lerr := deps.Store.ListExecutionPlanSteps(ctx, planVersionID)
			if lerr != nil {
				return storage.TaskRow{}, lerr
			}
			found := false
			for _, step := range steps {
				if step.ID == planStepID {
					found = true
					break
				}
			}
			if !found {
				return storage.TaskRow{}, status.ProjectObjectNotFound("当前项目内不存在")
			}
		}
	} else if planStepID != "" {
		return storage.TaskRow{}, status.InvalidArgument(
			"任务指定计划步骤时必须同时指定计划版本")
	}

	t, terr := storage.NewTask(a.ProjectID, a.Type, a.Tool, a.Target, a.Source, a.Ports)
	if terr != nil {
		return storage.TaskRow{}, terr
	}
	t.ParentTaskID = a.ParentTaskID
	t.IdemKey = idemKey
	t.Config = trimEmpty(a.Config)
	t.TriggerKind = triggerKind
	t.PlanVersionID = planVersionID
	t.PlanStepID = planStepID
	t.SpecHash = task.SpecHash(t.ProjectID, t.Type, t.Tool, t.Target, t.Ports, t.Config)

	origin := a.Origin
	if trimEmpty(origin.Channel) == "" {
		origin.Channel = a.Source
	}
	if !containsString(storage.ValidTaskSources, origin.Channel) {
		return storage.TaskRow{}, status.InvalidArgument("任务来源通道不合法：%s", origin.Channel)
	}
	if origin.Channel != a.Source {
		return storage.TaskRow{}, status.InvalidArgument(
			"任务来源通道「%s」与 source「%s」不一致", origin.Channel, a.Source)
	}
	origin.RootRef = trimEmpty(origin.RootRef)
	origin.ParentRef = trimEmpty(origin.ParentRef)
	origin.ItemRef = trimEmpty(origin.ItemRef)
	origin.Label = clipText(trimEmpty(origin.Label), 200)
	if origin.Label == "" {
		origin.Label = "任务中心入口"
	}
	origin.CreatedAt = t.CreatedAt
	t.Origin = origin
	t.HasOrigin = true

	detail, _ := json.Marshal(map[string]any{
		"task_id": t.ID, "project_id": t.ProjectID, "type": t.Type,
		"tool": t.Tool, "target": t.Target, "ports": t.Ports,
		"full_ports":       spec.FullPorts,
		"attempt_group_id": t.AttemptGroupID, "attempt_no": t.AttemptNo,
		"trigger_kind":    t.TriggerKind,
		"plan_version_id": t.PlanVersionID, "plan_step_id": t.PlanStepID,
	})
	created, serr := createTaskWithAudit(ctx, deps, t, "task_created_intent", detail, a.Actor)
	if serr != nil && t.IdemKey != "" && serr.Code == status.CodeAlreadyExists {
		// **并发**同 `idem_key`（方案 §24 第 10 步 / 断言 A-17）。
		//
		// 上面那次"插入前查一遍"挡不住并发：两个请求可能同时查不到、
		// 同时插入，最后靠 `tasks` 上的部分唯一索引 `idx_task_idem` 兜底 ——
		// 而唯一索引只会**报错**，不会替你返回已有那条。
		// 2026-10-18 实测：40 轮、每轮两个请求同时进，80 次里 39 次拿到
		// 「同一项目下幂等键重复」—— 对调用方来说就是"重试失败"，
		// 与幂等的定义正好相反。
		//
		// 所以撞了唯一索引之后**回查一次**：此时另一条请求已经写进去了，
		// 把它交回去；查不到（极端窗口：对方事务回滚了）才把原错误抛出去。
		if existing, gerr := deps.Store.GetTaskByIdemKey(ctx, a.ProjectID, t.IdemKey); gerr == nil {
			return existing, nil
		}
	}
	return created, serr
}

// createTaskWithAudit 是"审计三段式 + 落库"的公共路径。
//
// ⚠️ **包级函数**（不是 taskServer 的方法）：工作流的工具节点也要走它，
// 而那一侧没有 taskServer 实例 —— 若留在方法上，唯一的后果是逼着调用方
// 自己再写一遍审计三段式（那就又把"每加一条入口就多一份同构逻辑"这条老路走回去了）。
//
// actor 由调用方声明（`audit.Actor*` 常量）：界面 / 工作流 = user，AI = ai-agent。
// 空串按 user 处理 —— 审计链上不允许出现"没主"的动作。
func createTaskWithAudit(
	ctx context.Context, deps Deps, t storage.TaskRow, intentEvent string, detail []byte,
	actor string,
) (storage.TaskRow, *status.Error) {
	if trimEmpty(actor) == "" {
		actor = audit.ActorUser
	}
	intentSeq, aerr := deps.Audit.Begin(ctx, audit.Record{
		EventType: intentEvent,
		Actor:     actor,
		Source:    t.Source,
		ProjectID: t.ProjectID,
		Target:    t.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return storage.TaskRow{}, aerr
	}

	guard := newAuthorizationGuard(deps)
	var (
		created     storage.TaskRow
		existing    storage.TaskRow
		hasExisting bool
		denied      *status.Error
	)
	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if t.IdemKey != "" {
			row, gerr := deps.Store.GetTaskByIdemKeyTx(ctx, tx, t.ProjectID, t.IdemKey)
			if gerr == nil {
				existing = row
				hasExisting = true
				return nil
			}
			if gerr.Code != status.CodeNotFound {
				return gerr
			}
		}
		eval := guard.evaluateNewAttemptTx(
			ctx, tx, t, t.TriggerKind, actor, time.Now().UTC(),
		)
		if eval.Err != nil && eval.Decision.ID == "" {
			denied = eval.Err
			return nil
		}
		if eval.DecisionResult == storage.DecisionDenied {
			if err := deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); err != nil {
				return err
			}
			denied = eval.Err
			return nil
		}
		t.AuthorizationDecisionID = eval.Decision.ID
		if eval.Approval != nil {
			t.ApprovalRequestID = eval.Approval.ID
		}
		if err := deps.Store.CreateTaskTx(ctx, tx, t); err != nil {
			return err
		}
		if err := deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); err != nil {
			return err
		}
		if eval.Approval != nil {
			if err := deps.Store.CreateApprovalRequestTx(ctx, tx, *eval.Approval); err != nil {
				return err
			}
		}
		created = t
		return nil
	})
	if werr != nil {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return storage.TaskRow{}, status.As(werr)
	}
	if hasExisting {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "幂等命中已有任务")
		return existing, nil
	}
	if denied != nil {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, denied.Message)
		return storage.TaskRow{}, denied
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, created.ID); err != nil {
		deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: `{"reason":"任务创建的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	if latest, gerr := deps.Store.GetTask(ctx, created.ID); gerr == nil {
		created = latest
	}
	return created, nil
}

// CreateTask 走与真实执行**完全相同的第一段**：工具校验 → 审计预写 → 落库。
//
// 工具必须先登记才能建任务（fail-closed）：未登记 = 没有实现 = 建出来的任务
// 永远跑不了。外部工具（批次 B）的 settings 登记也是注册表的一部分，
// 禁用的拒绝建任务。
//
// ⚠️ 本函数现在只是**参数适配**：真正的检查全在 `createTaskCore`
// （工作流那条入口用的是同一个函数，见它的注释）。
func (s *taskServer) CreateTask(ctx context.Context, req *pb.CreateTaskRequest) (*pb.CreateTaskResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateTaskResponse{Status: ToPB(pserr)}, nil
	}
	startPolicy := trimEmpty(req.GetStartPolicy())
	if startPolicy == "" {
		startPolicy = "manual"
	}
	if startPolicy != "manual" && startPolicy != "auto" {
		return &pb.CreateTaskResponse{Status: ToPB(status.InvalidArgument(
			"start_policy 只能是 manual 或 auto，收到 %q", startPolicy))}, nil
	}
	var origin storage.TaskOriginRow
	if o := req.GetOrigin(); o != nil {
		origin = storage.TaskOriginRow{
			Channel:   o.GetChannel(),
			RootRef:   o.GetRootRef(),
			ParentRef: o.GetParentRef(),
			ItemRef:   o.GetItemRef(),
			Label:     o.GetLabel(),
		}
	}
	lifecycle := newTaskLifecycle(s.deps)
	created, serr := lifecycle.submit(ctx, createTaskArgs{
		ProjectID:      projectID,
		Type:           req.GetType(),
		Tool:           req.GetTool(),
		Target:         req.GetTarget(),
		Source:         req.GetSource(),
		Ports:          toInts(req.GetPorts()),
		ParentTaskID:   req.GetParentTaskId(),
		IdemKey:        req.GetIdemKey(),
		Config:         req.GetConfig(),
		RequestID:      req.GetRequestId(),
		Origin:         origin,
		TriggerKind:    req.GetTriggerKind(),
		PlanVersionID:  req.GetPlanVersionId(),
		PlanStepID:     req.GetPlanStepId(),
		StartPolicy:    startPolicy,
		Purpose:        "创建任务",
		ArchivePurpose: "新建任务",
	})
	if serr != nil {
		return &pb.CreateTaskResponse{Status: ToPB(serr)}, nil
	}
	if startPolicy == "auto" && created.Status == task.StatusPending &&
		created.AuthorizationState != "approval_required" {
		started, startErr := lifecycle.start(ctx, created.ID)
		if startErr != nil {
			// 任务已经可靠落库。若仍停在等待中，原样返回失败原因；并发请求已经
			// 把它启动/收尾时则回读当前事实，避免幂等重发被误报失败。
			if cur, gerr := s.deps.Store.GetTask(ctx, created.ID); gerr == nil && cur.Status != task.StatusPending {
				created = cur
			} else {
				return &pb.CreateTaskResponse{Status: ToPB(startErr)}, nil
			}
		} else {
			created = *started
		}
	}

	publishTaskEvent(s.deps, created.ProjectID, created.ID, created.Status, created.Progress, "")
	return &pb.CreateTaskResponse{Task: toPBOut(created), Status: OK()}, nil
}

// resolveToolSpec 把任务的工具名解析成注册表 Spec —— **本层对唯一入口的薄封装**。
//
// 判定本体在 `tools.Resolve`（内置注册表 + 外部登记 + 类型白名单，**全平台一份**，
// E-1 收口 2026-09-22）。这里只做两件本层该做的事：
//
//	① 读登记原文 —— 那需要数据库，tools 包（叶子）不认识存储层；
//	② 把结论翻成人话（含调用场景的词）。
//
// ⚠️ **不许在这里重写判定**：此前本文件与 executor.go 各写了一遍同构逻辑，靠人工
// 保持同步 —— 而同类漏洞已经漏过两次（Start() 一次、RetryTask 一次，都是"只查内置
// 注册表"造成的判据漂移）。复制就会漂移，漂移的后果是闸门静默失效。
//
// purpose 只用于拒绝提示的措辞（"创建任务" / "工作流节点"）—— 判据与兜底顺序
// 两个调用点完全共用，只有那句话按场景换。
//
// ⚠️ **包级函数**（第二批改）：工作流的工具节点也要用它，那一侧没有 taskServer
// 实例；留在方法上只会逼调用方自己再写一遍判定 —— 那就把老路走回去了。
func resolveToolSpec(
	ctx context.Context, deps Deps, name, purpose string,
) (tools.Spec, tools.ExternalEntry, *status.Error) {
	raw := deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	spec, entry, verdict := tools.Resolve(raw, name)
	switch verdict {
	case tools.VerdictOK:
		return spec, entry, nil
	case tools.VerdictDisabled:
		// 区分「登记了但禁用」与「根本没有」——两种情况的人话不一样。
		// ⚠️ 措辞来自 `toolUnusableReason`（**唯一出处**）：工作流的保存校验
		// 也要说这句话，两处各写一份就会慢慢分叉。
		return tools.Spec{}, entry, status.InvalidArgument(
			"外部工具%s，才能%s", toolUnusableReason(name, entry, verdict), purpose)
	case tools.VerdictBadKind:
		// ⚠️ 清单**从白名单本身取，不写死** —— 由 `toolUnusableReason` 负责。
		// 写死过一次：加 nuclei 时那句"不在支持清单（subfinder / httpx / nmap）"就成了
		// 假话（它告诉使用者 nuclei 不在支持清单，而白名单里明明有它）。
		return tools.Spec{}, entry, status.InvalidArgument(
			"外部工具%s", toolUnusableReason(name, entry, verdict))
	default:
		return tools.Spec{}, tools.ExternalEntry{}, status.InvalidArgument(
			"未登记的工具「%s」：工具必须先在注册表登记才能%s", name, purpose)
	}
}

// createTaskCore 见上（公共段）。这里保留一段说明：第二批起，工作流的工具节点
// 也调用它 —— 于是"工作流绕过工具登记校验"这件事在结构上做不到。

func (s *taskServer) GetTask(ctx context.Context, req *pb.GetTaskRequest) (*pb.GetTaskResponse, error) {
	t, err := s.deps.Store.GetTask(ctx, req.GetId())
	if err != nil {
		return &pb.GetTaskResponse{Status: ToPB(err)}, nil
	}
	return &pb.GetTaskResponse{Task: toPBOut(t), Status: OK()}, nil
}

func (s *taskServer) ListTasks(ctx context.Context, req *pb.ListTasksRequest) (*pb.ListTasksResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListTasksResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	if limit > 200 {
		limit = 200
	}
	cursor, legacyOffset, keyset := decodeTaskCursor(page.GetCursor())
	filter := storage.TaskFilter{
		ProjectID: projectID,
		Status:    req.GetStatus(),
		Statuses:  req.GetStatuses(),
		Source:    req.GetSource(),
		Type:      req.GetType(),
		Keyword:   req.GetKeyword(),
		Limit:     limit,
		Offset:    legacyOffset,
	}
	if keyset {
		filter.CursorCreatedAt = cursor.CreatedAt
		filter.CursorID = cursor.ID
		// 多取一条只用于判断是否还有下一页，不依赖 offset。
		filter.Limit = limit + 1
	}
	rows, total, lerr := s.deps.Store.ListTasks(ctx, filter)
	if lerr != nil {
		return &pb.ListTasksResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListTasksResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	hasMore := false
	if keyset && len(rows) > limit {
		hasMore = true
		rows = rows[:limit]
	}
	for _, t := range rows {
		out.Tasks = append(out.Tasks, toPBOut(t))
	}
	if hasMore && len(rows) > 0 {
		last := rows[len(rows)-1]
		out.Page.NextCursor = encodeTaskCursor(last.CreatedAt, last.ID)
	} else if !keyset {
		off := legacyOffset
		if off+len(rows) < int(total) {
			out.Page.NextCursor = itoa(off + len(rows))
		}
	}
	return out, nil
}

// ListTaskAttempts 返回同一逻辑任务组内的全部执行尝试（按尝试序号升序）。
func (s *taskServer) ListTaskAttempts(
	ctx context.Context, req *pb.ListTaskAttemptsRequest,
) (*pb.ListTaskAttemptsResponse, error) {
	groupID := trimEmpty(req.GetAttemptGroupId())
	if groupID == "" {
		taskID := trimEmpty(req.GetTaskId())
		if taskID == "" {
			return &pb.ListTaskAttemptsResponse{Status: ToPB(status.InvalidArgument(
				"task_id 与 attempt_group_id 至少提供一个"))}, nil
		}
		cur, err := s.deps.Store.GetTask(ctx, taskID)
		if err != nil {
			return &pb.ListTaskAttemptsResponse{Status: ToPB(err)}, nil
		}
		groupID = cur.AttemptGroupID
		if groupID == "" {
			groupID = cur.ID
		}
	}
	rows, lerr := s.deps.Store.ListTaskAttempts(ctx, groupID)
	if lerr != nil {
		return &pb.ListTaskAttemptsResponse{Status: ToPB(lerr)}, nil
	}
	out := &pb.ListTaskAttemptsResponse{Status: OK()}
	for _, row := range rows {
		out.Attempts = append(out.Attempts, toPBOut(row))
	}
	return out, nil
}

// WatchTasks 用全局事件总线实现：任务状态变化统一走 task_* 事件。
func (s *taskServer) WatchTasks(req *pb.WatchTasksRequest, stream pb.TaskService_WatchTasksServer) error {
	projectID, serr := projectIDFromContext(stream.Context())
	if serr != nil {
		return scopeGrpcError(serr)
	}
	ch, cancel := s.deps.Bus.Subscribe(stream.Context(),
		[]string{"task_created", "task_status_changed", "task_failed"}, projectID)
	defer cancel()

	for {
		select {
		case e, ok := <-ch:
			if !ok {
				return nil
			}
			frame := &pb.TaskEvent{
				TaskId:    e.TaskID,
				Status:    eventField(e.Payload, "status"),
				TsUtc:     e.TimestampUTC,
				ErrorCode: eventField(e.Payload, "code"),
			}
			if err := stream.Send(frame); err != nil {
				return err
			}
		case <-stream.Context().Done():
			return nil
		}
	}
}

func (s *taskServer) CancelTask(ctx context.Context, req *pb.TaskControlRequest) (*pb.TaskControlResponse, error) {
	return s.control(ctx, req.GetId(), task.ActionCancel)
}

// PauseTask / ResumeTask 已撤（★ 2026-10-25「任务调度与控制批」）：它们是
// 没有执行机制支撑的幽灵动作（proto 的 rpc 一并删除，不留 API 假入口）。
// 急停由「取消」承担——同批起取消是真停（执行器任务级取消注册表）。

// StartTask 把等待中的任务交给执行器（执行器第一批，P0-2 定案：手动触发）。
// 校验、审计与状态流转全部在 executor.Start 里 —— 服务端只转发，
// 避免"开始执行"的规矩在两层各写一份。
func (s *taskServer) StartTask(ctx context.Context, req *pb.StartTaskRequest) (*pb.StartTaskResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.StartTaskResponse{Status: ToPB(status.InvalidArgument("任务 id 不能为空"))}, nil
	}
	t, serr := newTaskLifecycle(s.deps).start(ctx, req.GetId())
	if serr != nil {
		return &pb.StartTaskResponse{Status: ToPB(serr)}, nil
	}
	return &pb.StartTaskResponse{Task: toPBOut(*t), Status: OK()}, nil
}

// GetTaskOutput 一次取回任务的扫描结果与执行日志。
// 单独成 RPC 而不是塞进 GetTask：结果可能很多行，详情页要的时候才取，
// 列表页永远不背这份重量。
func (s *taskServer) GetTaskOutput(ctx context.Context, req *pb.GetTaskOutputRequest) (*pb.GetTaskOutputResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.GetTaskOutputResponse{Status: ToPB(status.InvalidArgument("任务 id 不能为空"))}, nil
	}
	if _, serr := s.deps.Store.GetTask(ctx, req.GetId()); serr != nil {
		return &pb.GetTaskOutputResponse{Status: ToPB(serr)}, nil
	}
	results, rerr := s.deps.Store.ListScanResults(ctx, req.GetId())
	if rerr != nil {
		return &pb.GetTaskOutputResponse{Status: ToPB(rerr)}, nil
	}
	logs, lerr := s.deps.Store.ListTaskLogs(ctx, req.GetId())
	if lerr != nil {
		return &pb.GetTaskOutputResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.GetTaskOutputResponse{Status: OK()}
	for _, r := range results {
		out.Results = append(out.Results, &pb.ScanResult{
			Id: r.ID, TaskId: r.TaskID, ProjectId: r.ProjectID,
			Host: r.Host, Port: int32(r.Port), State: r.State, ScannedAt: r.ScannedAt,
		})
	}
	for _, l := range logs {
		out.Logs = append(out.Logs, &pb.TaskLog{
			Seq: int32(l.Seq), Line: l.Line, LoggedAt: l.LoggedAt,
		})
	}
	return out, nil
}

// GetTaskLogs 增量读执行日志（★ 2026-10-26「实时输出」批）。
//
// 界面任务详情在任务运行期间跟着 `task_log_appended` 事件调它：
// 每次只取 `seq > after_seq` 的那几行，追加到日志框里。
//
// ⚠️ 与 `GetTaskOutput` 的分工：那边一次给「结果 + 全部日志」，是**打开详情**时用的；
// 这边只给日志、且可增量，是**跟随**时用的 —— 全端口扫描几万行结果，
// 跟随路径不该每 1.5 秒搬一遍。
func (s *taskServer) GetTaskLogs(ctx context.Context, req *pb.GetTaskLogsRequest) (*pb.GetTaskLogsResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.GetTaskLogsResponse{Status: ToPB(status.InvalidArgument("任务 id 不能为空"))}, nil
	}
	if _, serr := s.deps.Store.GetTask(ctx, req.GetId()); serr != nil {
		return &pb.GetTaskLogsResponse{Status: ToPB(serr)}, nil
	}
	rows, lerr := s.deps.Store.ListTaskLogsAfter(ctx, req.GetId(),
		int(req.GetAfterSeq()), int(req.GetLimit()))
	if lerr != nil {
		return &pb.GetTaskLogsResponse{Status: ToPB(lerr)}, nil
	}
	out := &pb.GetTaskLogsResponse{Status: OK()}
	for _, l := range rows {
		out.Logs = append(out.Logs, &pb.TaskLog{
			Seq: int32(l.Seq), Line: l.Line, LoggedAt: l.LoggedAt,
		})
	}
	return out, nil
}

// ListTaskTransitions 按稳定序号读取任务业务状态变化，供详情时间线展示。
func (s *taskServer) ListTaskTransitions(
	ctx context.Context, req *pb.ListTaskTransitionsRequest,
) (*pb.ListTaskTransitionsResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.ListTaskTransitionsResponse{
			Status: ToPB(status.InvalidArgument("任务 id 不能为空")),
		}, nil
	}
	if _, serr := s.deps.Store.GetTask(ctx, req.GetId()); serr != nil {
		return &pb.ListTaskTransitionsResponse{Status: ToPB(serr)}, nil
	}
	rows, lerr := s.deps.Store.ListTaskTransitions(
		ctx, req.GetId(), int(req.GetAfterSeq()), int(req.GetLimit()),
	)
	if lerr != nil {
		return &pb.ListTaskTransitionsResponse{Status: ToPB(lerr)}, nil
	}
	out := &pb.ListTaskTransitionsResponse{Status: OK()}
	for _, row := range rows {
		out.Transitions = append(out.Transitions, &pb.TaskTransition{
			Id:         row.ID,
			TaskId:     row.TaskID,
			Seq:        int32(row.Seq),
			FromStatus: row.FromStatus,
			ToStatus:   row.ToStatus,
			Event:      row.Event,
			OccurredAt: row.OccurredAt,
		})
	}
	return out, nil
}

// ListTaskResults 分页读取任务全部探测结果。界面只在用户查看“输出结果”
// 时调用；任务概览和进度刷新不再顺带搬几万行结果。
func (s *taskServer) ListTaskResults(
	ctx context.Context, req *pb.ListTaskResultsRequest,
) (*pb.ListTaskResultsResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.ListTaskResultsResponse{
			Status: ToPB(status.InvalidArgument("任务 id 不能为空")),
		}, nil
	}
	if _, serr := s.deps.Store.GetTask(ctx, req.GetId()); serr != nil {
		return &pb.ListTaskResultsResponse{Status: ToPB(serr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 200
	}
	offset := cursorOffset(page.GetCursor())
	rows, total, lerr := s.deps.Store.ListTaskResults(ctx, req.GetId(), limit, offset)
	if lerr != nil {
		return &pb.ListTaskResultsResponse{Status: ToPB(lerr)}, nil
	}
	out := &pb.ListTaskResultsResponse{
		Page:   &pb.PageResponse{Total: total},
		Status: OK(),
	}
	for _, row := range rows {
		out.Results = append(out.Results, &pb.ScanResult{
			Id:        row.ID,
			TaskId:    row.TaskID,
			ProjectId: row.ProjectID,
			Host:      row.Host,
			Port:      int32(row.Port),
			State:     row.State,
			ScannedAt: row.ScannedAt,
		})
	}
	if offset+len(rows) < int(total) {
		out.Page.NextCursor = itoa(offset + len(rows))
	}
	return out, nil
}

// control 是三个状态类控制动作的公共实现。
//
// 合法性由 internal/task 的状态机判定（**只有一份判断**），
// 非法动作返回 INVALID_ARGUMENT 并说明"当前状态允许哪些操作" ——
// 用户看到"不能取消"时，下一步该做什么应该是一目了然的。
func (s *taskServer) control(ctx context.Context, id string, action task.Action) (*pb.TaskControlResponse, error) {
	return newTaskLifecycle(s.deps).controlAs(
		ctx, id, action, audit.ActorUser, audit.SourceUI,
	)
}

func (l *taskLifecycle) controlAs(
	ctx context.Context, id string, action task.Action, actor, source string,
) (*pb.TaskControlResponse, error) {
	cur, err := l.deps.Store.GetTask(ctx, id)
	if err != nil {
		return &pb.TaskControlResponse{Status: ToPB(err)}, nil
	}
	if !task.Can(cur.Status, action) {
		return &pb.TaskControlResponse{Status: ToPB(status.InvalidArgument(
			"当前状态「%s」不支持「%s」；可用操作：%s",
			cur.Status, action, availableNames(task.AvailableActions(cur.Status))))}, nil
	}

	// 运行中的任务先由执行器确认已经收到取消信号；任务仍保持 running，
	// 等执行器真正退出收尾时才写 cancelled，避免“库里已取消、线程还在跑”。
	if action == task.ActionCancel && cur.Status == task.StatusRunning {
		detail, _ := json.Marshal(map[string]any{
			"task_id": id, "action": string(action), "from": cur.Status,
			"to": task.StatusCancelled, "mode": "requested",
		})
		intentSeq, aerr := l.deps.Audit.Begin(ctx, audit.Record{
			EventType: "task_cancel_intent",
			Actor:     actor,
			Source:    source,
			ProjectID: cur.ProjectID,
			Target:    cur.Target,
			Detail:    string(detail),
		})
		if aerr != nil {
			return &pb.TaskControlResponse{Status: ToPB(aerr)}, nil
		}
		if err := l.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, merr := l.deps.Store.MarkTaskStopRequestedTx(
				ctx, tx, id, "用户请求取消任务", time.Now().UTC(),
			)
			return merr
		}); err != nil {
			_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "记录停止请求失败")
			return &pb.TaskControlResponse{Status: ToPB(status.As(err))}, nil
		}
		if !l.deps.Executor.RequestCancel(id) {
			_ = l.deps.Store.WithWriteTx(contextWithoutCancel(ctx), func(tx *sql.Tx) error {
				return l.deps.Store.MarkTaskStopUnconfirmedTx(
					contextWithoutCancel(ctx), tx, id,
					"执行器无法确认取消信号", time.Now().UTC(),
				)
			})
			_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq,
				"运行中的任务无法确认取消信号")
			return &pb.TaskControlResponse{Status: ToPB(status.Conflict(
				"任务正在运行，但当前执行器无法确认取消信号；请稍后刷新，不会把仍在执行的任务写成已取消"))}, nil
		}
		if err := l.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
			l.deps.Bus.Publish(event.Event{
				Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem,
				ProjectID: cur.ProjectID,
				Payload:   `{"reason":"任务取消请求的 committed 标记失败"}`,
			})
		}
		deadline := time.Now().Add(3 * time.Second)
		for {
			after, gerr := l.deps.Store.GetTask(ctx, id)
			if ctx.Err() != nil {
				return &pb.TaskControlResponse{Status: ToPB(status.ProjectScopeClosed(
					"项目作用域已关闭，取消请求已发出但未能等待最终状态"))}, nil
			}
			if gerr == nil {
				if task.IsTerminal(after.Status) {
					publishTaskEvent(l.deps, after.ProjectID, after.ID, after.Status, after.Progress, "")
					return &pb.TaskControlResponse{Task: toPBOut(after), Status: OK()}, nil
				}
				if !time.Now().Before(deadline) {
					return &pb.TaskControlResponse{Task: toPBOut(after), Status: OK()}, nil
				}
			} else if !time.Now().Before(deadline) {
				return &pb.TaskControlResponse{Status: ToPB(gerr)}, nil
			}
			timer := time.NewTimer(25 * time.Millisecond)
			select {
			case <-ctx.Done():
				timer.Stop()
				return &pb.TaskControlResponse{Status: ToPB(status.ProjectScopeClosed(
					"项目作用域已关闭，取消请求已发出但未能等待最终状态"))}, nil
			case <-timer.C:
			}
		}
	}

	to := task.TargetStatus(action)
	detail, _ := json.Marshal(map[string]any{
		"task_id": id, "action": string(action), "from": cur.Status, "to": to,
	})

	intentSeq, aerr := l.deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_" + string(action) + "_intent",
		Actor:     actor,
		Source:    source,
		ProjectID: cur.ProjectID,
		Target:    cur.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.TaskControlResponse{Status: ToPB(aerr)}, nil
	}

	var updated bool
	werr := l.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := l.deps.Store.UpdateTaskStatusTx(ctx, tx, id, cur.Status, to)
		if err != nil {
			return err
		}
		updated = ok
		if ok && action == task.ActionCancel {
			if err := l.deps.Store.MarkTaskStoppedWithoutExecutorTx(
				ctx, tx, id, "任务尚未启动，已直接取消", time.Now().UTC(),
			); err != nil {
				return err
			}
			if err := l.deps.Store.RevokeUnusedApprovalsForTaskTx(ctx, tx, id); err != nil {
				return err
			}
		}
		return nil
	})
	if werr != nil {
		_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.TaskControlResponse{Status: ToPB(status.As(werr))}, nil
	}
	if !updated {
		_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "状态已被并发修改")
		return &pb.TaskControlResponse{Status: ToPB(status.Conflict(
			"任务 %s 的状态刚刚被改成了别的（你看到的是 %s），请刷新后重试", id, cur.Status))}, nil
	}
	if err := l.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		l.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: cur.ProjectID,
			Payload: `{"reason":"任务控制动作的 committed 标记失败"}`,
		})
	}

	// 取消要真停（★ 2026-10-25「任务调度与控制批」）：状态翻成 cancelled 之后，
	// 把执行器里那只运行也停掉——此前取消只改状态，扫描线程会继续把流量跑完。
	// 停不到（返回 false）= 任务已自然结束 / 还没开始，安静即可，不算错。
	if action == task.ActionCancel {
		l.deps.Executor.Cancel(id)
	}

	after, gerr := l.deps.Store.GetTask(ctx, id)
	if gerr != nil {
		return &pb.TaskControlResponse{Status: ToPB(gerr)}, nil
	}
	publishTaskEvent(l.deps, after.ProjectID, after.ID, after.Status, after.Progress, "")
	return &pb.TaskControlResponse{Task: toPBOut(after), Status: OK()}, nil
}

// RetryTask 派生同组的新执行尝试。
//
// 人工重试保持保守语义：新尝试默认停在等待中，不绕过“开始执行”确认；
// 未来 AuthorizationGuard 接在生命周期 start 前，也天然覆盖派生尝试。
func (s *taskServer) RetryTask(ctx context.Context, req *pb.RetryTaskRequest) (*pb.RetryTaskResponse, error) {
	return newTaskLifecycle(s.deps).retryTask(ctx, req)
}

func (l *taskLifecycle) retryTask(
	ctx context.Context, req *pb.RetryTaskRequest,
) (*pb.RetryTaskResponse, error) {
	origin, err := l.deps.Store.GetTask(ctx, req.GetId())
	if err != nil {
		return &pb.RetryTaskResponse{Status: ToPB(err)}, nil
	}
	action := task.ActionRetry
	triggerKind := task.TriggerManualRetry
	if req.GetReExecute() {
		action = task.ActionReExecute
		triggerKind = task.TriggerReExecute
	}
	if requested := trimEmpty(req.GetTriggerKind()); requested != "" {
		if requested != triggerKind {
			return &pb.RetryTaskResponse{Status: ToPB(status.InvalidArgument(
				"trigger_kind「%s」与 re_execute=%t 不一致", requested, req.GetReExecute()))}, nil
		}
	}
	idemKey := ""
	if key := trimEmpty(req.GetIdemKey()); key != "" {
		idemKey = "retry:" + origin.ID + ":" + key
		if existing, gerr := l.deps.Store.GetTaskByIdemKey(
			ctx, origin.ProjectID, idemKey,
		); gerr == nil {
			return &pb.RetryTaskResponse{Task: toPBOut(existing), Status: OK()}, nil
		} else if gerr.Code != status.CodeNotFound {
			return &pb.RetryTaskResponse{Status: ToPB(gerr)}, nil
		}
	}
	proj, perr := l.deps.Store.GetProject(ctx, origin.ProjectID)
	if perr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(perr)}, nil
	}
	if proj.Status == "archived" {
		return &pb.RetryTaskResponse{
			Status: ToPB(status.ProjectArchived(proj.ID, "重试或重新执行任务")),
		}, nil
	}
	if _, _, terr := resolveToolSpec(ctx, l.deps, origin.Tool, "派生新任务"); terr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(terr)}, nil
	}
	if !task.Can(origin.Status, action) {
		return &pb.RetryTaskResponse{Status: ToPB(status.InvalidArgument(
			"当前状态「%s」不支持「%s」；可用操作：%s",
			origin.Status, action, availableNames(task.AvailableActions(origin.Status))))}, nil
	}

	cfg, cfgErr := task.CopyExecutionConfig(origin.Config)
	if cfgErr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(status.InvalidArgument(
			"%s", cfgErr.Error()))}, nil
	}
	derived, terr := storage.NewTask(origin.ProjectID, origin.Type, origin.Tool,
		origin.Target, origin.Source, origin.Ports)
	if terr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(terr)}, nil
	}
	derived.ParentTaskID = origin.ParentTaskID
	derived.RetryOf = origin.ID
	derived.PreviousTaskID = origin.ID
	derived.AttemptGroupID = origin.AttemptGroupID
	derived.AttemptNo = 0
	if derived.AttemptGroupID == "" {
		derived.AttemptGroupID = origin.ID
	}
	derived.IdemKey = idemKey
	derived.Config = cfg
	derived.TriggerKind = triggerKind
	derived.SpecHash = task.SpecHash(
		derived.ProjectID, derived.Type, derived.Tool, derived.Target,
		derived.Ports, derived.Config,
	)
	if origin.HasOrigin {
		derived.Origin = origin.Origin
		derived.Origin.TaskID = ""
		derived.HasOrigin = true
	}

	detail, _ := json.Marshal(map[string]any{
		"task_id": derived.ID, "previous_task_id": origin.ID,
		"attempt_group_id": derived.AttemptGroupID,
		"trigger_kind":     triggerKind, "spec_hash": derived.SpecHash,
	})
	intentSeq, aerr := l.deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_retry_intent",
		Actor:     audit.ActorUser,
		Source:    audit.SourceUI,
		ProjectID: origin.ProjectID,
		Target:    origin.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(aerr)}, nil
	}

	var (
		created     storage.TaskRow
		existing    storage.TaskRow
		hasExisting bool
		blocked     *status.Error
	)
	guard := newAuthorizationGuard(l.deps)
	werr := l.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if idemKey != "" {
			row, gerr := l.deps.Store.GetTaskByIdemKeyTx(ctx, tx, origin.ProjectID, idemKey)
			if gerr == nil {
				existing = row
				hasExisting = true
				return nil
			}
			if gerr.Code != status.CodeNotFound {
				return gerr
			}
		}
		cur, gerr := l.deps.Store.GetTaskTx(ctx, tx, origin.ID)
		if gerr != nil {
			return gerr
		}
		if !task.Can(cur.Status, action) {
			return status.InvalidArgument(
				"当前状态「%s」不支持「%s」；可用操作：%s",
				cur.Status, action, availableNames(task.AvailableActions(cur.Status)))
		}
		hasChild, cerr := l.deps.Store.HasChildAttemptTx(ctx, tx, cur.ID)
		if cerr != nil {
			return cerr
		}
		if hasChild {
			return status.Conflict(
				"这条尝试已经派生过新尝试，请刷新后对最新尝试继续操作")
		}
		derived.AttemptGroupID = cur.AttemptGroupID
		if derived.AttemptGroupID == "" {
			derived.AttemptGroupID = cur.ID
		}
		derived.PreviousTaskID = cur.ID
		derived.RetryOf = cur.ID
		derived.ParentTaskID = cur.ParentTaskID
		derived.HasOrigin = cur.HasOrigin
		if cur.HasOrigin {
			derived.Origin = cur.Origin
			derived.Origin.TaskID = ""
		}
		nextNo, nerr := l.deps.Store.NextAttemptNoTx(ctx, tx, derived.AttemptGroupID)
		if nerr != nil {
			return nerr
		}
		derived.AttemptNo = nextNo
		derived.PlanVersionID = cur.PlanVersionID
		derived.PlanStepID = cur.PlanStepID
		eval := guard.evaluateNewAttemptTx(
			ctx, tx, derived, triggerKind, audit.ActorUser, time.Now().UTC(),
		)
		if eval.Err != nil && eval.Decision.ID == "" {
			blocked = eval.Err
			return nil
		}
		if eval.DecisionResult == storage.DecisionDenied {
			if err := l.deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); err != nil {
				return err
			}
			blocked = eval.Err
			return nil
		}
		derived.AuthorizationDecisionID = eval.Decision.ID
		if eval.Approval != nil {
			derived.ApprovalRequestID = eval.Approval.ID
		}
		reason := "已被人工重试替代"
		if action == task.ActionReExecute {
			reason = "已被重新执行替代"
		}
		if err := l.deps.Store.SkipScheduledRetryJobsForOriginTx(
			ctx, tx, cur.ID, reason,
		); err != nil {
			return err
		}
		created, cerr = l.deps.Store.CreateAttemptTx(ctx, tx, derived)
		if cerr != nil {
			return cerr
		}
		if cerr := l.deps.Store.CreateAuthorizationDecisionTx(ctx, tx, eval.Decision); cerr != nil {
			return cerr
		}
		if eval.Approval != nil {
			if cerr := l.deps.Store.CreateApprovalRequestTx(ctx, tx, *eval.Approval); cerr != nil {
				return cerr
			}
		}
		return nil
	})
	if werr != nil {
		_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "派生尝试业务写入失败")
		if idemKey != "" {
			if row, gerr := l.deps.Store.GetTaskByIdemKey(
				ctx, origin.ProjectID, idemKey,
			); gerr == nil {
				return &pb.RetryTaskResponse{Task: toPBOut(row), Status: OK()}, nil
			}
		}
		return &pb.RetryTaskResponse{Status: ToPB(status.As(werr))}, nil
	}
	if hasExisting {
		_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "幂等命中已有派生尝试")
		publishTaskEvent(l.deps, existing.ProjectID, existing.ID,
			existing.Status, existing.Progress, "")
		return &pb.RetryTaskResponse{Task: toPBOut(existing), Status: OK()}, nil
	}
	if blocked != nil {
		_ = l.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, blocked.Message)
		return &pb.RetryTaskResponse{Status: ToPB(blocked)}, nil
	}
	if err := l.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, created.ID); err != nil {
		l.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			ProjectID: origin.ProjectID,
			Payload:   `{"reason":"任务派生尝试的 committed 标记失败"}`,
		})
	}
	if latest, gerr := l.deps.Store.GetTask(ctx, created.ID); gerr == nil {
		created = latest
	}
	publishTaskEvent(l.deps, created.ProjectID, created.ID, created.Status, created.Progress, "")
	return &pb.RetryTaskResponse{Task: toPBOut(created), Status: OK()}, nil
}

// ------------------------------------------------------------------ 小工具

// publishTaskEvent 发任务状态事件（**包级函数**：工作流的工具节点建完任务
// 也要发同一条，好让任务中心跟着刷新 —— 而那一侧没有 taskServer 实例）。
func publishTaskEvent(deps Deps, projectID, taskID, st string, progress int, code string) {
	payload, _ := json.Marshal(map[string]any{
		"status": st, "progress": progress, "code": code,
	})
	eventType := "task_status_changed"
	if st == task.StatusFailed {
		// task_failed 是设计方案明列的关键事件，不吃 200ms 合并窗口
		eventType = "task_failed"
	}
	deps.Bus.Publish(event.Event{
		Type: eventType, Source: "core", Actor: audit.ActorSystem,
		ProjectID: projectID, TaskID: taskID, Payload: string(payload),
	})
}

func availableNames(as []task.Action) string {
	if len(as) == 0 {
		return "（无）"
	}
	out := ""
	for i, a := range as {
		if i > 0 {
			out += " / "
		}
		out += string(a)
	}
	return out
}

// eventField 从事件 payload（JSON）里取一个字符串字段。
func eventField(payload, key string) string {
	if payload == "" {
		return ""
	}
	var m map[string]any
	if err := json.Unmarshal([]byte(payload), &m); err != nil {
		return ""
	}
	v, _ := m[key].(string)
	return v
}
