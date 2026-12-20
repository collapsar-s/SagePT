package server

import (
	"context"
	"time"

	"github.com/sagept/sagept/core/internal/status"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

type dashboardServer struct {
	pb.UnimplementedDashboardServiceServer
	deps Deps
}

// GetGlobalStats 一次调用返回全部统计数字（§6.1.3「一次聚合查询，避免 N+1」）。
//
// 三组数字都是**真查出来的**：项目、任务、安全数据（资产 / 漏洞）。
//
// ⚠️ **安全数据那一组此前是空结构体（全 0）**（2026-09-21 修）：
// `assets` / `vulns` 两张表其实早已建好，库里也确实有数据，那两个 0 是**假数字**。
// 当时之所以没暴露到界面上，只是因为 `api_provider.dashboard()` 压根不返回
// security 块（首页那张卡走「功能未完成开发」占位）—— 也就是说：
// **协议在说谎，只是恰好没人读它**。现在由 `storage.SecurityCounts` 真算。
func (s *dashboardServer) GetGlobalStats(ctx context.Context, _ *pb.GetGlobalStatsRequest) (*pb.GetGlobalStatsResponse, error) {
	byStatus, err := s.deps.Store.CountProjectsByStatus(ctx)
	if err != nil {
		return &pb.GetGlobalStatsResponse{Status: ToPB(err)}, nil
	}
	taskByStatus, terr := s.deps.Store.CountTasksByStatus(ctx, "")
	if terr != nil {
		return &pb.GetGlobalStatsResponse{Status: ToPB(terr)}, nil
	}
	// 高风险项目 = 名下有 ≥1 条「严重 / 高危」漏洞的项目。判据由核心独占
	// （`storage.IsHighSeverity`），不在这里再写一遍严重程度清单。
	counts, cerr := s.deps.Store.ProjectDataCounts(ctx)
	if cerr != nil {
		return &pb.GetGlobalStatsResponse{Status: ToPB(cerr)}, nil
	}
	var highRisk int64
	for _, c := range counts {
		if c.HighVulns > 0 {
			highRisk++
		}
	}
	// 安全数据：全平台口径（空 projectID）。
	security, serr := s.deps.Store.SecurityCounts(ctx, "")
	if serr != nil {
		return &pb.GetGlobalStatsResponse{Status: ToPB(serr)}, nil
	}

	return &pb.GetGlobalStatsResponse{
		Projects: projectStatsFrom(byStatus, highRisk),
		Security: securityStatsFrom(security),
		Tasks:    taskStatsFrom(taskByStatus),
		Status:   OK(),
	}, nil
}

func (s *dashboardServer) GetProjectStats(ctx context.Context, req *pb.GetProjectStatsRequest) (*pb.GetProjectStatsResponse, error) {
	// 先确认项目存在 —— 对一个不存在的项目返回"全 0 统计"会让人以为项目是空的，
	// 而不是"项目根本不存在"。这两种情况的处置完全不同。
	if _, err := s.deps.Store.GetProject(ctx, req.GetProjectId()); err != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(err)}, nil
	}
	taskByStatus, terr := s.deps.Store.CountTasksByStatus(ctx, req.GetProjectId())
	if terr != nil {
		return &pb.GetProjectStatsResponse{Status: ToPB(terr)}, nil
	}
	// 安全数据：单项目口径。**这一组此前同样是假 0**（与 GetGlobalStats 同根因，
	// 2026-09-21 一并修）。项目不存在的情况已在上面拦掉，所以到这里必然是
	// "项目真的没有资产 / 漏洞" = 真的 0。
	security, serr := s.deps.Store.SecurityCounts(ctx, req.GetProjectId())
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

// projectStatsFrom 把按状态的计数折成界面上的四指标。
// `highRisk` 是**名下有 ≥1 条严重/高危漏洞**的项目数，由调用方先算好
// （口径见 `storage.IsHighSeverity`；统计范围是**全部项目**，
// 与「项目总数 / 进行中 / 已完成」三项同一口径，含已归档）。
func projectStatsFrom(byStatus map[string]int64, highRisk int64) *pb.ProjectStats {
	var total int64
	for _, n := range byStatus {
		total += n
	}
	// 进行中 = 活跃 + 准备中（用户视角"还没结束的项目"）；
	// 归档是第三种收尾态，既不计入进行中也不计入已完成。
	return &pb.ProjectStats{
		Total:     total,
		Active:    byStatus["active"] + byStatus["preparing"],
		Completed: byStatus["completed"],
		HighRisk:  highRisk,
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

// GetDashboardTrend 首页「安全态势趋势」（★ 2026-10-26 批，迁移 0033）。
//
// 读之前先自愈：今天还没记（维护轮被关 / 隔多天首次打开）就先补记今天这行
// —— 保证使用者打开首页永远看得到"至少今天这一个点"。历史不回填（口径见
// 0033 注释），失败如实带回（快照写不进去时不装作读成功）。
func (s *dashboardServer) GetDashboardTrend(
	ctx context.Context, req *pb.GetDashboardTrendRequest,
) (*pb.GetDashboardTrendResponse, error) {
	if latest, ok, err := s.deps.Store.LatestTrendDay(ctx); err == nil && (!ok || latest.Day != todayUTC()) {
		if rerr := s.deps.Store.RecordDashboardTrend(ctx); rerr != nil {
			return &pb.GetDashboardTrendResponse{Status: ToPB(status.Internal(
				"今天的态势快照没记上：%v", rerr))}, nil
		}
	}
	rows, lerr := s.deps.Store.ListDashboardTrend(ctx, int(req.GetDays()))
	if lerr != nil {
		return &pb.GetDashboardTrendResponse{Status: ToPB(status.Internal(
			"读取态势趋势失败：%v", lerr))}, nil
	}
	out := &pb.GetDashboardTrendResponse{Status: OK()}
	for _, r := range rows {
		out.Days = append(out.Days, &pb.TrendDay{
			Day: r.Day, Assets: r.Assets, Vulns: r.Vulns,
			HighRisk: r.HighRisk, Tasks: r.Tasks,
		})
	}
	return out, nil
}

// todayUTC 与 storage.trendDay 同一口径（UTC 日）。不直接导出 storage 的
// 私有函数 —— 两处口径一致性由 GetDashboardTrend 的行为测试钉住。
func todayUTC() string { return time.Now().UTC().Format("2006-01-02") }
