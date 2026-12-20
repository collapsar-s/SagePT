package server

import (
	"context"
	"database/sql"
	"encoding/json"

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
		Id:               t.ID,
		ProjectId:        t.ProjectID,
		ParentTaskId:     t.ParentTaskID,
		RetryOf:          t.RetryOf,
		Type:             t.Type,
		Tool:             t.Tool,
		Target:           t.Target,
		Ports:            toInt32(t.Ports),
		Source:           t.Source,
		IdemKey:          t.IdemKey,
		Status:           t.Status,
		Progress:         int32(t.Progress),
		Config:           t.Config,
		ResultSummary:    t.ResultSummary,
		CommittedBatches: int32(t.CommittedBatches),
		ResultComplete:   t.ResultComplete,
		Error:            t.Error,
		CreatedAt:        t.CreatedAt,
		StartedAt:        t.StartedAt,
		FinishedAt:       t.FinishedAt,
	}
	if t.TotalBatches >= 0 {
		out.TotalBatches = int32(t.TotalBatches)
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
	if key := trimEmpty(a.IdemKey); key != "" {
		if existing, gerr := deps.Store.GetTaskByIdemKey(ctx, a.ProjectID, key); gerr == nil {
			return existing, nil
		}
	}

	t, terr := storage.NewTask(a.ProjectID, a.Type, a.Tool, a.Target, a.Source, a.Ports)
	if terr != nil {
		return storage.TaskRow{}, terr
	}
	t.ParentTaskID = a.ParentTaskID
	t.IdemKey = trimEmpty(a.IdemKey)
	t.Config = trimEmpty(a.Config)

	detail, _ := json.Marshal(map[string]any{
		"task_id": t.ID, "project_id": t.ProjectID, "type": t.Type,
		"tool": t.Tool, "target": t.Target, "ports": t.Ports,
		"full_ports": spec.FullPorts,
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

	werr := deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return deps.Store.CreateTaskTx(ctx, tx, t)
	})
	if werr != nil {
		_ = deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return storage.TaskRow{}, status.As(werr)
	}
	if err := deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, t.ID); err != nil {
		deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: t.ProjectID,
			Payload: `{"reason":"任务创建的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return t, nil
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
	created, serr := createTaskCore(ctx, s.deps, createTaskArgs{
		ProjectID:      req.GetProjectId(),
		Type:           req.GetType(),
		Tool:           req.GetTool(),
		Target:         req.GetTarget(),
		Source:         req.GetSource(),
		Ports:          toInts(req.GetPorts()),
		ParentTaskID:   req.GetParentTaskId(),
		IdemKey:        req.GetIdemKey(),
		Config:         req.GetConfig(),
		Purpose:        "创建任务",
		ArchivePurpose: "新建任务",
	})
	if serr != nil {
		return &pb.CreateTaskResponse{Status: ToPB(serr)}, nil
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
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, lerr := s.deps.Store.ListTasks(ctx, storage.TaskFilter{
		ProjectID: req.GetProjectId(),
		Status:    req.GetStatus(),
		Source:    req.GetSource(),
		Type:      req.GetType(),
		Keyword:   req.GetKeyword(),
		Limit:     limit,
		Offset:    cursorOffset(page.GetCursor()),
	})
	if lerr != nil {
		return &pb.ListTasksResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListTasksResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, t := range rows {
		out.Tasks = append(out.Tasks, toPBOut(t))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// WatchTasks 用全局事件总线实现：任务状态变化统一走 task_* 事件。
func (s *taskServer) WatchTasks(req *pb.WatchTasksRequest, stream pb.TaskService_WatchTasksServer) error {
	ch, cancel := s.deps.Bus.Subscribe(stream.Context(),
		[]string{"task_created", "task_status_changed", "task_failed"}, req.GetProjectId())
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
	t, serr := s.deps.Executor.Start(ctx, req.GetId())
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

// control 是三个状态类控制动作的公共实现。
//
// 合法性由 internal/task 的状态机判定（**只有一份判断**），
// 非法动作返回 INVALID_ARGUMENT 并说明"当前状态允许哪些操作" ——
// 用户看到"不能取消"时，下一步该做什么应该是一目了然的。
func (s *taskServer) control(ctx context.Context, id string, action task.Action) (*pb.TaskControlResponse, error) {
	cur, err := s.deps.Store.GetTask(ctx, id)
	if err != nil {
		return &pb.TaskControlResponse{Status: ToPB(err)}, nil
	}
	if !task.Can(cur.Status, action) {
		return &pb.TaskControlResponse{Status: ToPB(status.InvalidArgument(
			"当前状态「%s」不支持「%s」；可用操作：%s",
			cur.Status, action, availableNames(task.AvailableActions(cur.Status))))}, nil
	}

	to := task.TargetStatus(action)
	detail, _ := json.Marshal(map[string]any{
		"task_id": id, "action": string(action), "from": cur.Status, "to": to,
	})

	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "task_" + string(action) + "_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: cur.ProjectID,
		Target:    cur.Target,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.TaskControlResponse{Status: ToPB(aerr)}, nil
	}

	var updated bool
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		ok, err := s.deps.Store.UpdateTaskStatusTx(ctx, tx, id, cur.Status, to)
		if err != nil {
			return err
		}
		updated = ok
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.TaskControlResponse{Status: ToPB(status.As(werr))}, nil
	}
	if !updated {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "状态已被并发修改")
		return &pb.TaskControlResponse{Status: ToPB(status.Conflict(
			"任务 %s 的状态刚刚被改成了别的（你看到的是 %s），请刷新后重试", id, cur.Status))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: cur.ProjectID,
			Payload: `{"reason":"任务控制动作的 committed 标记失败"}`,
		})
	}

	// 取消要真停（★ 2026-10-25「任务调度与控制批」）：状态翻成 cancelled 之后，
	// 把执行器里那只运行也停掉——此前取消只改状态，扫描线程会继续把流量跑完。
	// 停不到（返回 false）= 任务已自然结束 / 还没开始，安静即可，不算错。
	if action == task.ActionCancel {
		s.deps.Executor.Cancel(id)
	}

	after, gerr := s.deps.Store.GetTask(ctx, id)
	if gerr != nil {
		return &pb.TaskControlResponse{Status: ToPB(gerr)}, nil
	}
	publishTaskEvent(s.deps, after.ProjectID, after.ID, after.Status, after.Progress, "")
	return &pb.TaskControlResponse{Task: toPBOut(after), Status: OK()}, nil
}

// RetryTask 派生一个新任务（设计方案 §5.12.1：可重试 → **生成派生任务**）。
//
// 关键点：派生任务**走与新建完全相同的路径**（工具校验 / 审计 / 幂等一项不少）。
// 派生语义所有者已确认（2026-09-19）。
//
// ⚠️ 设计方案把「重试」与「重新执行」列为两个动作，但没有说明二者差别。
// 本实现行为一致，只把 re_execute 标记写进新任务的 config 里以便追溯。
// 二者的差别**留到执行器落地时再定义**（届时二者才有可观察的行为差异）；
// 在那之前保持一致是如实反映，不是遗漏。
func (s *taskServer) RetryTask(ctx context.Context, req *pb.RetryTaskRequest) (*pb.RetryTaskResponse, error) {
	origin, err := s.deps.Store.GetTask(ctx, req.GetId())
	if err != nil {
		return &pb.RetryTaskResponse{Status: ToPB(err)}, nil
	}
	// 原任务的工具也必须能解析（历史遗留数据可能没有）——
	// 派生任务要走与新建相同的工具校验，没有定义就没法走。
	//
	// ⚠️ 这里必须走 resolveToolSpec（内置 + 外部登记**同一份口径**）。
	// 原先只查 tools.Get（内置注册表），外部工具任务的 tool 是外部登记 id
	// （t-xxxx），查不到 → 重试被误拒。fail-closed 所以不是安全洞，
	// 但界面上外部工具任务的「重试 / 重新执行」是坏的（2026-09-19 复核抓到，
	// 与 Start() 那次是同一类判据漂移）。
	if _, _, terr := resolveToolSpec(ctx, s.deps, origin.Tool, "派生新任务"); terr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(terr)}, nil
	}
	action := task.ActionRetry
	if req.GetReExecute() {
		action = task.ActionReExecute
	}
	if !task.Can(origin.Status, action) {
		return &pb.RetryTaskResponse{Status: ToPB(status.InvalidArgument(
			"当前状态「%s」不支持「%s」；可用操作：%s",
			origin.Status, action, availableNames(task.AvailableActions(origin.Status))))}, nil
	}

	derived, terr := storage.NewTask(origin.ProjectID, origin.Type, origin.Tool,
		origin.Target, origin.Source, origin.Ports)
	if terr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(terr)}, nil
	}
	derived.ParentTaskID = origin.ParentTaskID
	derived.RetryOf = origin.ID
	// 刻意**不继承 idem_key**：继承的话会撞唯一约束，幂等键是"同一次提交"的标识，
	// 派生任务是新的一次提交。
	derived.Config = storage.TaskConfigJSON(map[string]any{
		"re_execute":    req.GetReExecute(),
		"derived_from":  origin.ID,
		"origin_config": origin.Config,
	})

	detail, _ := json.Marshal(map[string]any{
		"task_id": derived.ID, "retry_of": origin.ID, "re_execute": req.GetReExecute(),
	})
	created, serr := createTaskWithAudit(ctx, s.deps, derived, "task_retry_intent", detail, audit.ActorUser)
	if serr != nil {
		return &pb.RetryTaskResponse{Status: ToPB(serr)}, nil
	}
	publishTaskEvent(s.deps, created.ProjectID, created.ID, created.Status, created.Progress, "")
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
