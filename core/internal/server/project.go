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
)

type projectServer struct {
	pb.UnimplementedProjectServiceServer
	deps Deps
}

func toPBProject(p storage.Project) *pb.Project {
	return &pb.Project{
		Id:          p.ID,
		Name:        p.Name,
		Description: p.Description,
		Status:      p.Status,
		RoeLevel:    p.RoELevel,
		OwnerId:     p.OwnerID,
		CreatedAt:   p.CreatedAt,
		UpdatedAt:   p.UpdatedAt,
	}
}

// attachProjectCounts 给一批项目补上「资产数 / 漏洞数 / 高风险漏洞数」。
//
// 为什么三个字段由核心算：界面要的是"这个项目有多高危"，
// 而「高风险」的判据只有一份（`storage.IsHighSeverity`）。让界面自己按
// 严重程度过滤，就又多了一份会漂移的规则 —— 本项目"同一语义两处实现"复发过多次。
//
// 一次分组查询算全部（§6.1.3「一次聚合查询，避免 N+1」），不是每个项目问一次。
// 查不到的键取零值：**没有资产就是真的 0 条**，不是"查不到"（两者在界面上
// 是不同的显示：「0」是结论，「—」是"没做"）。
func (s *projectServer) attachProjectCounts(ctx context.Context, out []*pb.Project) *status.Error {
	if len(out) == 0 {
		return nil
	}
	counts, err := s.deps.Store.ProjectDataCounts(ctx)
	if err != nil {
		return err
	}
	for _, p := range out {
		c := counts[p.GetId()]
		p.AssetCount = c.Assets
		p.VulnCount = c.Vulns
		p.HighRiskVulnCount = c.HighVulns
	}
	return nil
}

// CreateProject 走完整的审计三段式（设计方案 §5.4.4）。
//
// 顺序不可调换：
//
//	① 预写 intent  —— 失败即拒绝业务（这是唯一能跨库成立的承诺）
//	② 业务写入    —— 在一个事务里完成项目写入
//	③ 更新 committed —— 该 UPDATE 不参与哈希；另追加一条 audit_committed 形成二级链
//
// 注意 ③ 失败时的处置：业务**已经**提交了，不能回滚。此时 intent 会留在 intent 态，
// 由启动自愈补记。所以这里不回滚、不报错给用户，但要发一条 audit_degraded 关键事件 ——
// "系统在悄悄降级"是绝对不允许的。
func (s *projectServer) CreateProject(ctx context.Context, req *pb.CreateProjectRequest) (*pb.CreateProjectResponse, error) {
	p, perr := storage.NewProject(req.GetName(), req.GetDescription(), req.GetRoeLevel())
	if perr != nil {
		return &pb.CreateProjectResponse{Status: ToPB(perr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"project_id": p.ID,
		"name":       p.Name,
		"roe_level":  p.RoELevel,
	})

	// ① 预写 intent。失败即拒绝业务 —— 绝不"先写了再说"。
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "project_created_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: p.ID,
		Target:    p.Name,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.CreateProjectResponse{Status: ToPB(aerr)}, nil
	}

	// ② 业务写入
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateProjectTx(ctx, tx, p)
	})
	if werr != nil {
		// 业务没写成 → 中止 intent（业务库不存在对应记录，自愈也会判成 aborted）
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.CreateProjectResponse{Status: ToPB(status.As(werr))}, nil
	}

	// ③ 标记已提交
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, p.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type:      "audit_degraded",
			Source:    "core",
			Actor:     "system",
			ProjectID: p.ID,
			Payload:   `{"reason":"project_created 的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type:      "project_created",
		Source:    "core",
		Actor:     audit.ActorUser,
		ProjectID: p.ID,
		Payload:   string(detail),
	})

	created := toPBProject(p)
	if cerr := s.attachProjectCounts(ctx, []*pb.Project{created}); cerr != nil {
		return &pb.CreateProjectResponse{Status: ToPB(cerr)}, nil
	}
	return &pb.CreateProjectResponse{Project: created, Status: OK()}, nil
}

func (s *projectServer) UpdateProject(ctx context.Context, req *pb.UpdateProjectRequest) (*pb.UpdateProjectResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.UpdateProjectResponse{Status: ToPB(status.InvalidArgument("项目 id 不能为空"))}, nil
	}

	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "project_updated_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: req.GetId(),
		Detail:    `{"project_id":"` + req.GetId() + `"}`,
	})
	if aerr != nil {
		return &pb.UpdateProjectResponse{Status: ToPB(aerr)}, nil
	}

	var updated storage.Project
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		patch := storage.Project{
			Name:        req.GetName(),
			Description: req.GetDescription(),
			Status:      req.GetStatus(),
			RoELevel:    req.GetRoeLevel(),
		}
		if err := s.deps.Store.UpdateProjectTx(ctx, tx, req.GetId(), patch); err != nil {
			return err
		}
		updated = patch
		updated.ID = req.GetId()
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpdateProjectResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, req.GetId()); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: req.GetId(),
			Payload: `{"reason":"project_updated 的 committed 标记失败"}`,
		})
	}

	// 回读一次，返回库里的真实状态（而不是把入参回显给用户）
	full, gerr := s.deps.Store.GetProject(ctx, req.GetId())
	if gerr != nil {
		return &pb.UpdateProjectResponse{Status: ToPB(gerr)}, nil
	}
	s.deps.Bus.Publish(event.Event{
		Type: "project_updated", Source: "core", Actor: audit.ActorUser, ProjectID: req.GetId(),
	})
	pbFull := toPBProject(full)
	if cerr := s.attachProjectCounts(ctx, []*pb.Project{pbFull}); cerr != nil {
		return &pb.UpdateProjectResponse{Status: ToPB(cerr)}, nil
	}
	return &pb.UpdateProjectResponse{Project: pbFull, Status: OK()}, nil
}

func (s *projectServer) ListProjects(ctx context.Context, req *pb.ListProjectsRequest) (*pb.ListProjectsResponse, error) {
	page := req.GetPage()
	limit := int(page.GetPageSize())
	// V1 用"十进制偏移"作游标：项目量级在千级以内。
	// 真正的 keyset 游标留给资产表（十万级那张，见设计方案 §6.2 的性能预算）。
	offset := cursorOffset(page.GetCursor())
	if limit <= 0 {
		limit = 50
	}

	projects, total, lerr := s.deps.Store.ListProjects(ctx, storage.ProjectFilter{
		Keyword: req.GetKeyword(),
		Status:  req.GetStatus(),
		Sort:    req.GetSort(),
		Limit:   limit,
		Offset:  offset,
	})
	if lerr != nil {
		return &pb.ListProjectsResponse{Status: ToPB(lerr)}, nil
	}

	out := &pb.ListProjectsResponse{
		Page:   &pb.PageResponse{Total: total},
		Status: OK(),
	}
	for _, p := range projects {
		out.Projects = append(out.Projects, toPBProject(p))
	}
	if cerr := s.attachProjectCounts(ctx, out.Projects); cerr != nil {
		return &pb.ListProjectsResponse{Status: ToPB(cerr)}, nil
	}
	if offset+len(projects) < int(total) {
		out.Page.NextCursor = itoa(offset + len(projects))
	}
	return out, nil
}

func (s *projectServer) ArchiveProject(ctx context.Context, req *pb.ArchiveProjectRequest) (*pb.ArchiveProjectResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.ArchiveProjectResponse{Status: ToPB(status.InvalidArgument("项目 id 不能为空"))}, nil
	}

	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "project_archived_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: req.GetId(),
		Detail:    `{"project_id":"` + req.GetId() + `"}`,
	})
	if aerr != nil {
		return &pb.ArchiveProjectResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.UpdateProjectTx(ctx, tx, req.GetId(),
			storage.Project{Status: "archived"})
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.ArchiveProjectResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, req.GetId()); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: req.GetId(),
			Payload: `{"reason":"project_archived 的 committed 标记失败"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type: "project_archived", Source: "core", Actor: audit.ActorUser, ProjectID: req.GetId(),
	})
	return &pb.ArchiveProjectResponse{Status: OK()}, nil
}

// exportPayload 是导出包的形状（V1 用 JSON，方案里未规定具体容器格式）。
type exportPayload struct {
	ExportedAt string          `json:"exported_at"`
	Project    storage.Project `json:"project"`
}

func (s *projectServer) ExportProject(ctx context.Context, req *pb.ExportProjectRequest) (*pb.ExportProjectResponse, error) {
	p, perr := s.deps.Store.GetProject(ctx, req.GetId())
	if perr != nil {
		return &pb.ExportProjectResponse{Status: ToPB(perr)}, nil
	}
	b, err := json.MarshalIndent(exportPayload{
		ExportedAt: time.Now().UTC().Format(time.RFC3339),
		Project:    p,
	}, "", "  ")
	if err != nil {
		return &pb.ExportProjectResponse{Status: ToPB(status.Internal("导出序列化失败: %v", err))}, nil
	}
	return &pb.ExportProjectResponse{Payload: b, Status: OK()}, nil
}

func (s *projectServer) ImportProject(ctx context.Context, req *pb.ImportProjectRequest) (*pb.ImportProjectResponse, error) {
	var payload exportPayload
	if err := json.Unmarshal(req.GetPayload(), &payload); err != nil {
		return &pb.ImportProjectResponse{Status: ToPB(status.InvalidArgument("导入包解析失败：%v", err))}, nil
	}
	if trimEmpty(payload.Project.Name) == "" {
		return &pb.ImportProjectResponse{Status: ToPB(status.InvalidArgument("导入包里没有项目名称"))}, nil
	}

	// 导入等同于"新建一个项目"：id 与创建时间重新生成，避免与既有记录撞主键。
	create := &pb.CreateProjectRequest{
		Name:        payload.Project.Name,
		Description: payload.Project.Description,
		RoeLevel:    payload.Project.RoELevel,
	}
	res, err := s.CreateProject(ctx, create)
	if err != nil {
		return nil, err
	}
	return &pb.ImportProjectResponse{Project: res.GetProject(), Status: res.GetStatus()}, nil
}
