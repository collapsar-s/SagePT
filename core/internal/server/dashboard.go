package server

import (
	"context"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

type dashboardServer struct {
	pb.UnimplementedDashboardServiceServer
	deps Deps
}

func (s *dashboardServer) GetProjectStats(ctx context.Context, req *pb.GetProjectStatsRequest) (*pb.GetProjectStatsResponse, error) {
	_ = req
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(serr)}, nil
	}
	// 先确认项目存在 —— 对一个不存在的项目返回"全 0 统计"会让人以为项目是空的，
	// 而不是"项目根本不存在"。这两种情况的处置完全不同。
	if _, err := s.deps.Store.GetProject(ctx, projectID); err != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(err)}, nil
	}
	taskByStatus, terr := s.deps.Store.CountTasksByStatus(ctx, projectID)
	if terr != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(terr)}, nil
	}
	// 安全数据：单项目口径。**这一组此前同样是假 0**（2026-09-21 一并修）。
	// 项目不存在的情况已在上面拦掉，所以到这里必然是
	// "项目真的没有资产 / 漏洞" = 真的 0。
	security, serr := s.deps.Store.SecurityCounts(ctx, projectID)
	if serr != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(serr)}, nil
	}
	return &pb.GetProjectStatsResponse{
		Security: securityStatsFrom(security),
		Tasks:    taskStatsFrom(taskByStatus),
		Status:   OK(),
	}, nil
}

// securityStatsFrom 把存储层的安全数据计数折成协议结构。
//
// 四个字段**逐一对上**（资产 / 漏洞 / 严重 / 高危），不做任何合并：
// 「高风险」= 严重 + 高危 的合并口径属于**展示层**的选择，
// 而唯一判据在 `storage.IsHighSeverity` —— 这里只是搬运，不重新定义。
func securityStatsFrom(c storage.SecurityCount) *pb.SecurityStats {
	return &pb.SecurityStats{
		Assets:  c.Assets,
		Vulns:   c.Vulns,
		Critics: c.Critics,
		High:    c.High,
	}
}

// taskStatsFrom 把按状态的计数折成界面上的五指标。
func taskStatsFrom(byStatus map[string]int64) *pb.TaskStats {
	var total int64
	for _, n := range byStatus {
		total += n
	}
	return &pb.TaskStats{
		Total:     total,
		Running:   byStatus["running"],
		Pending:   byStatus["pending"] + byStatus["queued"] + byStatus["paused"],
		Succeeded: byStatus["succeeded"],
		Failed:    byStatus["failed"] + byStatus["interrupted"],
	}
}
