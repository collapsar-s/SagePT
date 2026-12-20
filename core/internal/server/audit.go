// 审计链的读取接口（AuditService，设计方案 V6.2 §8.1）。
//
// **只读服务**：审计写入路径不在这里 —— 审计的唯一写者是 audit.Log 自己的
// 写入协程，任何服务绕过它直接 INSERT 都会破坏 §5.4.3 的链序。
package server

import (
	"context"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
)

type auditServer struct {
	pb.UnimplementedAuditServiceServer
	deps Deps
}

// QueryAuditLog 翻当前项目的审计账，可按操作者 / 事件类型过滤，最新在前。
// 项目永远来自有效项目作用域；平台上下文不能读取项目审计内容。
//
// 链机制记录（audit_committed / audit_aborted / clock_skew_detected）由
// audit.QueryRecords 过滤掉，理由写在 proto 的注释里（§5.4.4 第 ③ 步的二级链
// 不是一次操作，不过滤会让每次操作在界面上显示成两行）。
func (s *auditServer) QueryAuditLog(ctx context.Context, req *pb.QueryAuditLogRequest) (*pb.QueryAuditLogResponse, error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.QueryAuditLogResponse{Status: ToPB(serr)}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 50
	}

	rows, total, qerr := s.deps.Audit.QueryRecords(ctx, audit.QueryFilter{
		ProjectID: projectID,
		Actor:     req.GetActor(),
		EventType: req.GetEventType(),
		Limit:     limit,
		Offset:    cursorOffset(page.GetCursor()),
	})
	if qerr != nil {
		return &pb.QueryAuditLogResponse{Status: ToPB(qerr)}, nil
	}

	out := &pb.QueryAuditLogResponse{
		Status:  OK(),
		Page:    &pb.PageResponse{Total: total},
		Records: make([]*pb.AuditRecord, 0, len(rows)),
	}
	for _, r := range rows {
		out.Records = append(out.Records, &pb.AuditRecord{
			Seq:         r.Seq,
			EventType:   r.EventType,
			Actor:       r.Actor,
			Source:      r.Source,
			ProjectId:   r.ProjectID,
			Target:      r.Target,
			Detail:      r.Detail,
			TsUtc:       r.TSUtc,
			Status:      r.Status,
			BusinessRef: r.BusinessRef,
		})
	}
	if off := cursorOffset(page.GetCursor()); off+len(rows) < int(total) {
		out.Page.NextCursor = itoa(off + len(rows))
	}
	return out, nil
}
