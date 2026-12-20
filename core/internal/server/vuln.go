package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"strings"
	"time"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/vulnerability"
)

// vulnServer 实现漏洞服务。
//
// 已落地：登记（CreateVuln）、列表（ListVulns）、取单条含证据（GetVuln）、
// **编辑基本信息（UpdateVuln，2026-09-20）**、**状态流转（UpdateVulnStatus，含证据门槛）**。
//
// ⚠️ **编辑与流转是两条路，别合并**：编辑改不了状态（`UpdateVulnRequest` 里
// 结构上就没有 status 字段），状态只能走流转（带流转表校验 + 证据门槛）。
// 合并了就等于给证据门槛开后门 —— 先编辑成「已确认」再补证据即可绕过。
//
// 边界（如实写明）：
//   - **「验证记录」是"撤掉"，不是"欠着"**（2026-09-20 所有者裁定）：后台从来没有这张表，
//     界面上的「验证记录」页签与「发起验证」按钮已一并删除。
//     这里原先写着"验证记录还没有写入口、界面上如实显示未完成开发"——
//     撤掉之后那句话就成了**说过期话**（界面早就不显示它了），一并改准。
//   - 「修复建议 / 复测记录」已随 C-35 去掉修复 / 复测两个环节一并删除，同属"撤掉"。
//
// ⚠️ **POC 库已不再属于本服务的"边界"**（2026-09-20 T-07-A）：它有自己的
// `PocService`（登记 + 列表，见 `server/poc.go`）—— 这句原先写着"POC 库…还没有写入口"，
// 加了 PocService 之后就成了**说过期话**，一并改准。
//
// ⚠️ **漏洞的"自动发现"已落地**（2026-09-20 T-07-B / T-07-C），不是"仍未落地"：
// `vuln_scan` 任务会读 POC 库逐条跑，命中的写一条 `source=scan` 的漏洞，
// 与扫描结果 / 日志 / 资产 / 终态**同一事务**（见 `executor/vuln_scan.go`，
// 含 nuclei 型模板的外部工具路径）。
// **这里原先写着"自动发现仍未落地、vuln_scan 还不会扫出漏洞"—— 那是 T-07-B
// 落地之前的状态，已过期。** 核对完成度请以 `executor/vuln_scan.go` 为准，别信这句话。
type vulnServer struct {
	pb.UnimplementedVulnServiceServer
	deps Deps
}

func toPBVuln(v storage.VulnRow) *pb.Vuln {
	return &pb.Vuln{
		Id:            v.ID,
		ProjectId:     v.ProjectID,
		Title:         v.Title,
		VulnType:      v.VulnType,
		Severity:      v.Severity,
		Status:        v.Status,
		CveId:         v.CveID,
		AffectedAsset: v.AffectedAsset,
		Description:   v.Description,
		Source:        v.Source,
		FoundAt:       v.FoundAt,
		CreatedAt:     v.CreatedAt,
		UpdatedAt:     v.UpdatedAt,
		PocId:         v.PocID,
		PocResult:     v.PocResult,
	}
}

func (s *vulnServer) ListVulns(ctx context.Context, req *pb.ListVulnsRequest) (*pb.ListVulnsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListVulnsResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListVulns(ctx,
		projectID, req.GetSeverity(), req.GetStatus(), req.GetKeyword(),
		limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListVulnsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListVulnsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, v := range rows {
		out.Vulns = append(out.Vulns, toPBVuln(v))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// CreateVuln 人工登记漏洞，走审计三段式。
//
// 为什么登记也要留痕：漏洞记录是复测与追责的起点 —— "这条漏洞谁在什么时候报的"
// 只能从审计链回答。与审批决定同一纪律：登记与留痕同时成立。
func (s *vulnServer) CreateVuln(ctx context.Context, req *pb.CreateVulnRequest) (*pb.CreateVulnResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.CreateVulnResponse{Status: ToPB(pserr)}, nil
	}
	if trimEmpty(req.GetTitle()) == "" {
		return &pb.CreateVulnResponse{Status: ToPB(status.InvalidArgument("漏洞名称不能为空"))}, nil
	}
	if !storage.ValidVulnSeverity(req.GetSeverity()) {
		return &pb.CreateVulnResponse{Status: ToPB(status.InvalidArgument(
			"严重程度必须是 critical / high / medium / low / info 之一，收到「%s」", req.GetSeverity()))}, nil
	}
	proj, err := s.deps.Store.GetProject(ctx, projectID)
	if err != nil {
		return &pb.CreateVulnResponse{Status: ToPB(err)}, nil
	}
	// 与建任务同一纪律：归档项目单点拒绝（界面藏不藏下拉项都不算数）。
	if proj.Status == "archived" {
		return &pb.CreateVulnResponse{Status: ToPB(status.ProjectArchived(proj.ID, "登记漏洞"))}, nil
	}

	v := storage.NewVuln(projectID, req.GetTitle(), req.GetVulnType(),
		req.GetSeverity(), req.GetCveId(), req.GetAffectedAsset(), req.GetDescription())

	detail, _ := json.Marshal(map[string]any{
		"vuln_id":   v.ID,
		"project":   proj.Name,
		"title":     v.Title,
		"severity":  v.Severity,
		"vuln_type": v.VulnType,
		"cve":       v.CveID,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "vuln_created_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: v.ProjectID,
		Target:    v.AffectedAsset,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.CreateVulnResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateVulnTx(ctx, tx, v)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.CreateVulnResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, v.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: v.ProjectID,
			Payload: `{"reason":"漏洞登记的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type: "vuln_created", Source: "core", Actor: audit.ActorUser,
		ProjectID: v.ProjectID, Payload: string(detail),
	})
	return &pb.CreateVulnResponse{Vuln: toPBVuln(v), Status: OK()}, nil
}

// GetVuln 取单条漏洞，**附带证据与「允许的下一步状态」**。
//
// 为什么单开一个接口而不是让 ListVulns 带回这些：
//   - 证据（原始请求 / 响应）可能很大，列表每次翻页都搬一遍是白花的时间；
//   - `allowed_next` 是"这一步能改成什么"，只有打开详情页才需要。
func (s *vulnServer) GetVuln(ctx context.Context, req *pb.GetVulnRequest) (*pb.GetVulnResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.GetVulnResponse{Status: ToPB(status.InvalidArgument("漏洞 id 不能为空"))}, nil
	}
	v, err := s.deps.Store.GetVuln(ctx, req.GetId())
	if err != nil {
		return &pb.GetVulnResponse{Status: ToPB(err)}, nil
	}
	ev := vulnerability.ParseEvidence(v.Evidence)
	return &pb.GetVulnResponse{
		Vuln: toPBVuln(v),
		Evidence: &pb.VulnEvidence{
			RawRequest:  ev.RawRequest,
			RawResponse: ev.RawResponse,
			Notes:       ev.Notes,
		},
		// 流转规则只有一份（vulnerability 包）—— 界面问核心要，不自己复制一份。
		AllowedNext: vulnerability.AllowedNext(v.Status),
		Status:      OK(),
	}, nil
}

// UpdateVuln 编辑漏洞的**基本信息**，走审计三段式。
//
// ## 为什么开头先 Get 一次
//
// 不只是"顺便校验存在"，而是**审计链需要知道改了什么** ——
// 只记"编辑了漏洞 X"回答不了"是不是把严重程度从高危改成低危了"。
// 所以先读旧值、算出**只有真的变了的字段**，再写。
//
// ## 这里刻意不接受状态
//
// 见 `pb.UpdateVulnRequest` 的说明：**结构上没有那个字段**。
// 想改状态只有 `UpdateVulnStatus` 一条路 —— 那条带流转表校验与证据门槛。
// 用"结构上不可能"而不是"实现里忽略"，是因为后者很容易被下一个人"顺手接上"，
// 而一接上，**证据门槛就废了**（先编辑成已确认、再补证据）。
//
// ## 一个字段都没变时如实拒绝
//
// 不写一条"改了但什么都没改"的审计 —— 那种记录会让审计链上多出一堆
// 看不出意义的条目，反而埋掉真的改动。
func (s *vulnServer) UpdateVuln(ctx context.Context, req *pb.UpdateVulnRequest) (*pb.UpdateVulnResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.UpdateVulnResponse{Status: ToPB(status.InvalidArgument("漏洞 id 不能为空"))}, nil
	}
	if trimEmpty(req.GetTitle()) == "" {
		return &pb.UpdateVulnResponse{Status: ToPB(status.InvalidArgument("漏洞名称不能为空"))}, nil
	}
	if !storage.ValidVulnSeverity(req.GetSeverity()) {
		return &pb.UpdateVulnResponse{Status: ToPB(status.InvalidArgument(
			"严重程度必须是 critical / high / medium / low / info 之一，收到「%s」", req.GetSeverity()))}, nil
	}

	old, gerr := s.deps.Store.GetVuln(ctx, req.GetId())
	if gerr != nil {
		return &pb.UpdateVulnResponse{Status: ToPB(gerr)}, nil
	}
	proj, perr := s.deps.Store.GetProject(ctx, old.ProjectID)
	if perr != nil {
		return &pb.UpdateVulnResponse{Status: ToPB(perr)}, nil
	}
	// 与登记同一纪律：归档项目里的漏洞不许改（核心单点拦，界面藏不藏按钮都不算数）。
	if proj.Status == "archived" {
		return &pb.UpdateVulnResponse{Status: ToPB(status.ProjectArchived(proj.ID, "编辑漏洞"))}, nil
	}

	title := trimEmpty(req.GetTitle())
	vulnType := trimEmpty(req.GetVulnType())
	severity := req.GetSeverity()
	cveID := trimEmpty(req.GetCveId())
	affectedAsset := trimEmpty(req.GetAffectedAsset())
	description := trimEmpty(req.GetDescription())
	now := time.Now().UTC().Format(time.RFC3339)

	// 只记**真的变了的**字段。整份快照塞进 detail 的话，读的人还得自己逐字段比对。
	changed := map[string][2]string{}
	addIf := func(field, before, after string) {
		if before != after {
			changed[field] = [2]string{before, after}
		}
	}
	addIf("名称", old.Title, title)
	addIf("严重程度", old.Severity, severity)
	addIf("类型", old.VulnType, vulnType)
	addIf("CVE", old.CveID, cveID)
	addIf("影响资产", old.AffectedAsset, affectedAsset)
	addIf("描述", old.Description, description)

	if len(changed) == 0 {
		return &pb.UpdateVulnResponse{Status: ToPB(status.InvalidArgument("没有任何字段发生变化"))}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"vuln_id": old.ID,
		"project": proj.Name,
		"title":   title,
		"changed": changed,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "vuln_updated_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: old.ProjectID,
		Target:    affectedAsset,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.UpdateVulnResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.UpdateVulnTx(ctx, tx, old.ID, title, vulnType, severity,
			cveID, affectedAsset, description, now)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpdateVulnResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, old.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: old.ProjectID,
			Payload: `{"reason":"漏洞编辑的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type: "vuln_updated", Source: "core", Actor: audit.ActorUser,
		ProjectID: old.ProjectID, Payload: string(detail),
	})

	// 回读一次：返回给界面的必须是**真的存下去的那条**，
	// 而不是内存里准备存的那份 —— 否则写坏了界面也显示成功（假成功）。
	saved, serr := s.deps.Store.GetVuln(ctx, old.ID)
	if serr != nil {
		return &pb.UpdateVulnResponse{Status: ToPB(serr)}, nil
	}
	return &pb.UpdateVulnResponse{Vuln: toPBVuln(saved), Status: OK()}, nil
}

// UpdateVulnStatus 漏洞状态流转（§6.2.5），走审计三段式。
//
// 三道校验，顺序不能颠倒：
//  1. 目标状态必须是合法代号（否则后面的判断都无意义）；
//  2. 这一步必须是流转表允许的（跳步 / 终态改判在这里被拒，回 INVALID_TRANSITION）；
//  3. 转「待确认」时证据必须齐备（回 EVIDENCE_REQUIRED）。
//
// 证据的语义：请求带了就用新的，**没带就沿用已存的** ——
// 所以"已经存过证据的漏洞"再走一次待确认不必重贴一遍。
// 判断依据是**这次生效的证据**（incoming 或已存），不是只看请求里有没有。
func (s *vulnServer) UpdateVulnStatus(ctx context.Context, req *pb.UpdateVulnStatusRequest) (*pb.UpdateVulnStatusResponse, error) {
	if trimEmpty(req.GetId()) == "" {
		return &pb.UpdateVulnStatusResponse{Status: ToPB(status.InvalidArgument("漏洞 id 不能为空"))}, nil
	}
	cur, err := s.deps.Store.GetVuln(ctx, req.GetId())
	if err != nil {
		return &pb.UpdateVulnStatusResponse{Status: ToPB(err)}, nil
	}

	incoming := vulnerability.Evidence{
		RawRequest:  req.GetEvidence().GetRawRequest(),
		RawResponse: req.GetEvidence().GetRawResponse(),
		Notes:       req.GetEvidence().GetNotes(),
	}
	ev := vulnerability.ParseEvidence(cur.Evidence)
	if !incoming.Empty() || strings.TrimSpace(incoming.Notes) != "" {
		ev = incoming
	}

	to := req.GetToStatus()
	if verr := vulnerability.Validate(cur.Status, to, ev); verr != nil {
		return &pb.UpdateVulnStatusResponse{Status: ToPB(verr)}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"vuln_id": cur.ID,
		"title":   cur.Title,
		"from":    cur.Status,
		"to":      to,
		"note":    strings.TrimSpace(req.GetNote()),
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "vuln_status_changed_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: cur.ProjectID,
		Target:    cur.AffectedAsset,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.UpdateVulnStatusResponse{Status: ToPB(aerr)}, nil
	}

	now := time.Now().UTC().Format(time.RFC3339)
	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.UpdateVulnStatusTx(ctx, tx, cur.ID, to, ev.JSON(), now)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.UpdateVulnStatusResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, cur.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: cur.ProjectID,
			Payload: `{"reason":"漏洞状态变更的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	s.deps.Bus.Publish(event.Event{
		Type: "vuln_status_changed", Source: "core", Actor: audit.ActorUser,
		ProjectID: cur.ProjectID, Payload: string(detail),
	})

	// 回读一次再返回：给界面的必须是**库里的样子**，而不是"我以为写进去的样子"
	// （updated_at 由写入路径生成，本地拼不出来）。
	updated, gerr := s.deps.Store.GetVuln(ctx, cur.ID)
	if gerr != nil {
		return &pb.UpdateVulnStatusResponse{Status: ToPB(gerr)}, nil
	}
	return &pb.UpdateVulnStatusResponse{Vuln: toPBVuln(updated), Status: OK()}, nil
}
