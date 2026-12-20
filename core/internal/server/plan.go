// ============================================================================
// plan.go · 计划任务（定时扫描）的 RPC 层
//
// 口径（登记簿 §102①，双栏清单钉死）：简单档周期 / 错过不补 / source=scheduler
// / 同一计划同时只跑一个实例 / 第一版只支持扫描类（类型随工具派生）。
//
// ⚠️ 本文件只管"计划长什么样"：到点触发什么在 scheduler.go（同包单点持有）。
// 触发走的 createTaskCore 是全平台唯一建任务公共段 —— 本文件**不重复**
// 工具校验之外的任何执行判据；保存时的工具校验只是把"到期必然失败"提前到
// "保存当场说清"，到期时 createTaskCore 还会再校验一次（纵深防御，不省）。
// ============================================================================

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
	"github.com/sagept/sagept/core/internal/tools"
)

type planServer struct {
	pb.UnimplementedPlanServiceServer
	deps Deps
}

// toPBPlan 把存储行转成契约消息。projectNames / taskStatuses 由调用方批量现查
// （ListPlans 一次查全表两份映射；单条回读时查这一个）—— 派生列引用不复制。
func (s *planServer) toPBPlan(p storage.PlanRow,
	projectNames map[string]string, taskStatuses map[string]string) *pb.ScheduledPlan {
	out := &pb.ScheduledPlan{
		Id:             p.ID,
		Name:           p.Name,
		ProjectId:      p.ProjectID,
		ProjectName:    projectNames[p.ProjectID],
		Tool:           p.Tool,
		Target:         p.Target,
		Ports:          toInt32(p.Ports),
		ScheduleKind:   p.ScheduleKind,
		ScheduleValue:  p.ScheduleValue,
		Enabled:        p.Enabled,
		NextRunAt:      p.NextRunAt,
		LastRunAt:      p.LastRunAt,
		LastTaskId:     p.LastTaskID,
		LastTaskStatus: taskStatuses[p.LastTaskID],
		LastSkipReason: p.LastSkipReason,
		RunCount:       int64(p.RunCount),
		CreatedAt:      p.CreatedAt,
		UpdatedAt:      p.UpdatedAt,
	}
	return out
}

// planRefMaps 批量现查两条派生列（项目名 / 上次任务状态）。
func (s *planServer) planRefMaps(ctx context.Context, plans []storage.PlanRow,
) (map[string]string, map[string]string, *status.Error) {
	projectIDs := make([]string, 0, len(plans))
	taskIDs := make([]string, 0, len(plans))
	for _, p := range plans {
		if p.ProjectID != "" {
			projectIDs = append(projectIDs, p.ProjectID)
		}
		if p.LastTaskID != "" {
			taskIDs = append(taskIDs, p.LastTaskID)
		}
	}
	names, nerr := s.deps.Store.PlanProjectNames(ctx, projectIDs)
	if nerr != nil {
		return nil, nil, nerr
	}
	statuses, terr := s.deps.Store.PlanTaskStatuses(ctx, taskIDs)
	if terr != nil {
		return nil, nil, terr
	}
	return names, statuses, nil
}

func (s *planServer) ListPlans(ctx context.Context, req *pb.ListPlansRequest) (*pb.ListPlansResponse, error) {
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	offset := cursorOffset(page.GetCursor())
	plans, total, err := s.deps.Store.ListPlans(ctx, req.GetKeyword(), limit, offset)
	if err != nil {
		return &pb.ListPlansResponse{Status: ToPB(err)}, nil
	}
	names, statuses, rerr := s.planRefMaps(ctx, plans)
	if rerr != nil {
		return &pb.ListPlansResponse{Status: ToPB(rerr)}, nil
	}
	out := &pb.ListPlansResponse{
		Status: OK(),
		Page:   &pb.PageResponse{Total: total},
	}
	for _, p := range plans {
		out.Plans = append(out.Plans, s.toPBPlan(p, names, statuses))
	}
	if offset+len(plans) < int(total) {
		out.Page.NextCursor = itoa(offset + len(plans))
	}
	return out, nil
}

// UpsertPlan 新建或更新一条计划（空编号 = 新建，照 AgentService 先例）。
//
// 保存时就把"到期必然失败"的三件事拦下：项目没了或归档了 / 工具未登记 /
// 外部 nmap 没给端口集 —— 到期建任务时 createTaskCore 还会再校验一次，
// 这里提前拦只是让使用者在保存当场就说清楚，不是第二份判据。
// next_run_at 由核心算好落库（改了周期才重算，改名字不能推迟下回运行）。
func (s *planServer) UpsertPlan(ctx context.Context, req *pb.UpsertPlanRequest) (*pb.UpsertPlanResponse, error) {
	name := trimEmpty(req.GetName())
	id := trimEmpty(req.GetId())
	creating := id == ""

	if name == "" {
		return &pb.UpsertPlanResponse{Status: ToPB(status.InvalidArgument(
			"计划名不能为空 —— 名字是它被选中时的那句话"))}, nil
	}
	// 新建时编号由核心生成（不在请求里）—— 回读按真实编号。
	createdID := id
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.UpsertPlanResponse{Status: ToPB(pserr)}, nil
	}
	proj, gerr := s.deps.Store.GetProject(ctx, projectID)
	if gerr != nil {
		return &pb.UpsertPlanResponse{Status: ToPB(gerr)}, nil
	}
	if proj.Status == "archived" {
		return &pb.UpsertPlanResponse{Status: ToPB(status.ProjectArchived(
			proj.ID, "保存计划任务"))}, nil
	}
	// 工具必须已登记（fail-closed）。未登记 = 没有实现 = 到期建的任务永远跑不了。
	spec, extEntry, terr := resolveToolSpec(ctx, s.deps, req.GetTool(), "被计划任务使用")
	if terr != nil {
		return &pb.UpsertPlanResponse{Status: ToPB(terr)}, nil
	}
	// 第一版只支持扫描类（口径 §102①，2026-10-26 拍板）。内置工具里唯一的
	// 非扫描类是 HTTP / API 调用 —— 它把任意请求体发给目标，"定时自动发"
	// 与它的风险形态不匹配（2026-10-27 真机验收发现下拉里摆了出来，核心
	// 原本不拦）。想手动发，任务中心随时可以，那里本来就是人工把关。
	if spec.Kind == tools.KindHTTPRequest {
		return &pb.UpsertPlanResponse{Status: ToPB(status.InvalidArgument(
			"计划任务第一版只支持扫描类工具，「HTTP / API 调用」请到任务中心手动发起"))}, nil
	}
	// 外部 nmap 的端口语义与 createTaskCore 同一条：外部进程的扫描端口集必须显式给出。
	if spec.Kind == tools.KindExternal && extEntry.Kind == "nmap" && len(req.GetPorts()) == 0 {
		return &pb.UpsertPlanResponse{Status: ToPB(status.InvalidArgument(
			"外部 nmap 计划必须指定端口集"))}, nil
	}

	ports := toInts(req.GetPorts())

	if creating {
		p := storage.NewPlan(name, projectID, req.GetTool(), req.GetTarget(),
			ports, req.GetScheduleKind(), req.GetScheduleValue())
		nr, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, time.Now())
		if nerr != nil {
			return &pb.UpsertPlanResponse{Status: ToPB(nerr)}, nil
		}
		p.NextRunAt = nr.Format(time.RFC3339)
		detail, _ := json.Marshal(map[string]any{
			"plan_id": p.ID, "name": p.Name, "project_id": p.ProjectID,
			"tool": p.Tool, "target": p.Target,
			"schedule_kind": p.ScheduleKind, "schedule_value": p.ScheduleValue,
			"next_run_at": p.NextRunAt,
		})
		intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
			EventType: "plan_created_intent",
			Actor:     audit.ActorUser, Source: "ui",
			Target: p.Name, Detail: string(detail),
		})
		if aerr != nil {
			return &pb.UpsertPlanResponse{Status: ToPB(aerr)}, nil
		}
		werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			return s.deps.Store.CreatePlanTx(ctx, tx, p)
		})
		if werr != nil {
			_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
			return &pb.UpsertPlanResponse{Status: ToPB(status.As(werr))}, nil
		}
		if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, p.ID); err != nil {
			s.deps.Bus.Publish(event.Event{
				Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
				Payload: `{"reason":"计划任务创建的 committed 标记失败，将由启动自愈补记"}`,
			})
		}
		createdID = p.ID
	} else {
		old, oerr := s.deps.Store.GetPlan(ctx, id)
		if oerr != nil {
			return &pb.UpsertPlanResponse{Status: ToPB(oerr)}, nil
		}
		p := old // 运行记账（last_* / run_count / created_at）原样保留
		p.Name = name
		p.ProjectID = projectID
		p.Tool = req.GetTool()
		p.Target = req.GetTarget()
		p.Ports = ports
		p.ScheduleKind = trimEmpty(req.GetScheduleKind())
		p.ScheduleValue = trimEmpty(req.GetScheduleValue())
		p.Enabled = req.GetEnabled()
		// 改了周期才重算 next_run_at —— 改名字/换目标不能悄悄推迟下回运行。
		if p.ScheduleKind != old.ScheduleKind || p.ScheduleValue != old.ScheduleValue {
			nr, nerr := nextRunAfter(p.ScheduleKind, p.ScheduleValue, time.Now())
			if nerr != nil {
				return &pb.UpsertPlanResponse{Status: ToPB(nerr)}, nil
			}
			p.NextRunAt = nr.Format(time.RFC3339)
		}
		detail, _ := json.Marshal(map[string]any{
			"plan_id": p.ID, "name": p.Name, "project_id": p.ProjectID,
			"tool": p.Tool, "target": p.Target, "enabled": p.Enabled,
			"schedule_kind": p.ScheduleKind, "schedule_value": p.ScheduleValue,
			"next_run_at": p.NextRunAt,
		})
		intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
			EventType: "plan_updated_intent",
			Actor:     audit.ActorUser, Source: "ui",
			Target: p.Name, Detail: string(detail),
		})
		if aerr != nil {
			return &pb.UpsertPlanResponse{Status: ToPB(aerr)}, nil
		}
		werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			n, e := s.deps.Store.UpdatePlanTx(ctx, tx, p)
			if e != nil {
				return e
			}
			if n == 0 {
				return status.NotFound("计划不存在：%s", id)
			}
			return nil
		})
		if werr != nil {
			_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
			return &pb.UpsertPlanResponse{Status: ToPB(status.As(werr))}, nil
		}
		if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, p.ID); err != nil {
			s.deps.Bus.Publish(event.Event{
				Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
				Payload: `{"reason":"计划任务更新的 committed 标记失败，将由启动自愈补记"}`,
			})
		}
	}

	// 新建时编号是核心生成的（p.ID），不在请求里 —— 回读按真实编号。
	saved, gerr := s.deps.Store.GetPlan(ctx, createdID)
	if gerr != nil {
		return &pb.UpsertPlanResponse{Status: ToPB(gerr)}, nil
	}
	names, statuses, rerr := s.planRefMaps(ctx, []storage.PlanRow{saved})
	if rerr != nil {
		return &pb.UpsertPlanResponse{Status: ToPB(rerr)}, nil
	}
	return &pb.UpsertPlanResponse{
		Status:  OK(),
		Plan:    s.toPBPlan(saved, names, statuses),
		Created: creating,
	}, nil
}

// DeletePlan 删除一条计划（硬删行；历史任务一条不动 —— 口径 §102①-6）。
func (s *planServer) DeletePlan(ctx context.Context, req *pb.DeletePlanRequest) (*pb.DeletePlanResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.DeletePlanResponse{Status: ToPB(status.InvalidArgument("计划编号不能为空"))}, nil
	}
	before, gerr := s.deps.Store.GetPlan(ctx, id)
	if gerr != nil {
		return &pb.DeletePlanResponse{Status: ToPB(gerr)}, nil
	}
	// 删除前的完整快照：行删了，"删的是哪一个、它当时怎么配的"仍然答得出来。
	detail, _ := json.Marshal(map[string]any{
		"plan_id": before.ID, "name": before.Name,
		"project_id": before.ProjectID, "tool": before.Tool, "target": before.Target,
		"schedule_kind": before.ScheduleKind, "schedule_value": before.ScheduleValue,
		"run_count":  before.RunCount,
		"tasks_kept": true, // 历史任务一条不动 —— 将来对账的口径声明
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "plan_deleted_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: before.Name, Detail: string(detail),
	})
	if aerr != nil {
		return &pb.DeletePlanResponse{Status: ToPB(aerr)}, nil
	}
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		n, e := s.deps.Store.DeletePlanTx(ctx, tx, id)
		if e != nil {
			return e
		}
		if n == 0 {
			return status.NotFound("计划不存在：%s", id)
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.DeletePlanResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, id); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"计划任务删除的 committed 标记失败，将由启动自愈补记"}`,
		})
	}
	return &pb.DeletePlanResponse{Name: before.Name, Status: OK()}, nil
}
