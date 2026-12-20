// 端口发现与通用发现的读写接口（结果入库 / 子域名收集批次起为真数据）。
//
// 读取：端口发现的"每次尝试"证据在 scan_results，其 open 行即端口发现；
// 通用发现（子域名等）在 findings 表。
// 写入：探测产出的产生只来自执行器收尾（与结果/日志/资产同一事务）；
// 界面对发现结果唯一的写入口是**人工复核**（ReviewFinding）——确认 / 忽略。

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
)

// ListScanResults 端口发现（结果入库批次起为真数据）。
//
// 只返回 state='open' 的探测产出；closed / filtered 是"扫过但没发现"的证据，
// 走任务详情页（GetTaskOutput），不进发现结果列表。
// target（来源目标）由 JOIN tasks 带出；asset_id 由 LEFT JOIN assets 推导入库状态，
// 空 = 未入库 —— 界面如实显示，不在这里硬造"待确认"之类的状态。
func (s *taskServer) ListScanResults(ctx context.Context, req *pb.ListScanResultsRequest) (*pb.ListScanResultsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListScanResultsResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListScanFindings(ctx,
		projectID, req.GetTaskId(), limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListScanResultsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListScanResultsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, f := range rows {
		out.Results = append(out.Results, &pb.ScanResult{
			Id:        f.ID,
			TaskId:    f.TaskID,
			ProjectId: f.ProjectID,
			Host:      f.Host,
			Port:      int32(f.Port),
			State:     f.State,
			ScannedAt: f.ScannedAt,
			Target:    f.Target,
			AssetId:   f.AssetID,
		})
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// ListFindings 通用发现（子域名收集批次起为真数据）。
// 端口发现不在这里（见 ListScanResults 的分工说明，proto Finding 注释同源）。
func (s *taskServer) ListFindings(ctx context.Context, req *pb.ListFindingsRequest) (*pb.ListFindingsResponse, error) {
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListFindingsResponse{Status: ToPB(pserr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}
	rows, total, err := s.deps.Store.ListFindings(ctx,
		projectID, req.GetTaskId(), req.GetFindingType(),
		limit, cursorOffset(page.GetCursor()))
	if err != nil {
		return &pb.ListFindingsResponse{Status: ToPB(err)}, nil
	}

	out := &pb.ListFindingsResponse{Page: &pb.PageResponse{Total: total}, Status: OK()}
	for _, f := range rows {
		out.Findings = append(out.Findings, toPBFinding(f))
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}

// ReviewFinding 人工复核发现结果，走审计三段式（与漏洞登记同一纪律）。
//
// 语义（所有者 2026-09-19 批准「确认后进资产」）：
//   - ingested：确认入库。子域名同时沉淀为一条「子域名」资产（与发现改状态
//     同一事务 —— 要么都成立，要么都不动）；
//   - ignored：忽略（误报 / 不关注），不进资产。
//
// 只允许 pending → ingested / ignored：复核结论一经给出，不能在本入口改判
// （撤销复核属后续批次）。这条规则和"已复核过"的提示语都写在核心单点，
// 界面藏按钮只是提前告诉用户，不构成放行依据。
func (s *taskServer) ReviewFinding(ctx context.Context, req *pb.ReviewFindingRequest) (*pb.ReviewFindingResponse, error) {
	id := trimEmpty(req.GetId())
	if id == "" {
		return &pb.ReviewFindingResponse{Status: ToPB(status.InvalidArgument("发现结果 id 不能为空"))}, nil
	}
	state := trimEmpty(req.GetState())
	if !storage.ValidFindingTargetState(state) {
		return &pb.ReviewFindingResponse{Status: ToPB(status.InvalidArgument(
			"复核结论必须是 ingested（确认入库）或 ignored（忽略），收到「%s」", state))}, nil
	}

	f, err := s.deps.Store.GetFinding(ctx, id)
	if err != nil {
		return &pb.ReviewFindingResponse{Status: ToPB(err)}, nil
	}
	if f.IngestState != storage.FindingPending {
		return &pb.ReviewFindingResponse{Status: ToPB(status.InvalidArgument(
			"该发现已复核过（当前状态 %s），本入口不能改判", f.IngestState))}, nil
	}
	proj, err := s.deps.Store.GetProject(ctx, f.ProjectID)
	if err != nil {
		return &pb.ReviewFindingResponse{Status: ToPB(err)}, nil
	}
	// 与建任务 / 漏洞登记同一纪律：归档项目单点拒绝。
	if proj.Status == "archived" {
		return &pb.ReviewFindingResponse{Status: ToPB(status.ProjectArchived(f.ProjectID, "复核发现结果"))}, nil
	}

	detail, _ := json.Marshal(map[string]any{
		"finding_id": f.ID,
		"type":       f.FindingType,
		"value":      f.Value,
		"action":     state,
	})
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "finding_reviewed_intent",
		Actor:     audit.ActorUser,
		Source:    "ui",
		ProjectID: f.ProjectID,
		Target:    f.Value,
		Detail:    string(detail),
	})
	if aerr != nil {
		return &pb.ReviewFindingResponse{Status: ToPB(aerr)}, nil
	}

	werr := s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if state == storage.FindingIngested && f.FindingType == storage.FindingTypeSubdomain {
			// 确认子域名 → 与改状态同一事务沉淀资产：要么都成立，要么都不动
			if _, _, err := s.deps.Store.IngestSubdomainAssetTx(ctx, tx,
				f.TaskID, f.ProjectID, f.Value); err != nil {
				return err
			}
		}
		affected, err := s.deps.Store.SetFindingStateTx(ctx, tx, f.ID, state)
		if err != nil {
			return err
		}
		if affected == 0 {
			return status.Conflict("该发现已被其他操作复核，请刷新后重试")
		}
		return nil
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "业务写入失败")
		return &pb.ReviewFindingResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, f.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: "audit_degraded", Source: "core", Actor: audit.ActorSystem, ProjectID: f.ProjectID,
			Payload: `{"reason":"发现复核的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	f.IngestState = state
	s.deps.Bus.Publish(event.Event{
		Type: "finding_reviewed", Source: "core", Actor: audit.ActorUser,
		ProjectID: f.ProjectID, TaskID: f.TaskID, Payload: string(detail),
	})
	return &pb.ReviewFindingResponse{Finding: toPBFinding(f), Status: OK()}, nil
}

func toPBFinding(f storage.FindingRow) *pb.Finding {
	return &pb.Finding{
		Id:           f.ID,
		TaskId:       f.TaskID,
		ProjectId:    f.ProjectID,
		FindingType:  f.FindingType,
		Value:        f.Value,
		SourceTarget: f.SourceTarget,
		IngestState:  f.IngestState,
		FoundAt:      f.FoundAt,
	}
}
