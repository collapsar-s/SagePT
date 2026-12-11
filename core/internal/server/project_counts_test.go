package server

import (
	"context"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

// createVulnOverRPCWithSeverity 登记一条指定严重程度的漏洞。
// `createVulnOverRPC` 是它的 high 版本（绝大多数用例只关心"有一条漏洞"）。
func createVulnOverRPCWithSeverity(
	t *testing.T, conn *grpc.ClientConn, projectID, title, severity string,
) string {
	t.Helper()
	resp, err := pb.NewVulnServiceClient(conn).CreateVuln(context.Background(),
		&pb.CreateVulnRequest{
			ProjectId: projectID,
			Title:     title,
			Severity:  severity,
		})
	if err != nil {
		t.Fatalf("登记漏洞失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("登记漏洞返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetVuln().GetId()
}

// 项目列表必须带上「资产数 / 漏洞数 / 高风险漏洞数」。
//
// 这三个数**由核心算好给界面**（界面不自己按严重程度过滤 —— 判据只有一份：
// `storage.IsHighSeverity`）。所以这里验的是**接线**：存储层算出来了，
// 但服务层忘了填、或者忘了注册服务，界面上就是两列「0」和"筛选永远空"。
// 包内单测抓不到这两种错 —— 它们的表现都是"界面一片空白"。
func TestListProjectsCarriesCountsOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	projectID := newProject(t, conn, "计数项目")
	// 一条高危 + 一条中危：**只有前者算高风险**（中危不算，否则筛出来的
	// 就是"被扫过的项目"，不是"高风险项目"）。
	createVulnOverRPCWithSeverity(t, conn, projectID, "高危漏洞", "high")
	createVulnOverRPCWithSeverity(t, conn, projectID, "中危漏洞", "medium")

	resp, err := pb.NewProjectServiceClient(conn).ListProjects(ctx,
		&pb.ListProjectsRequest{})
	if err != nil {
		t.Fatalf("列项目失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("列项目返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	var got *pb.Project
	for _, p := range resp.GetProjects() {
		if p.GetId() == projectID {
			got = p
		}
	}
	if got == nil {
		t.Fatalf("列表里没找到刚建的项目 %s", projectID)
	}
	if got.GetVulnCount() != 2 {
		t.Errorf("漏洞数应 2，实际 %d", got.GetVulnCount())
	}
	if got.GetHighRiskVulnCount() != 1 {
		t.Errorf("高风险漏洞数应 1（中危不算），实际 %d", got.GetHighRiskVulnCount())
	}
	// 这个项目没有资产 —— 必须是**真的 0**（界面上显示 0），不是"查不到"。
	if got.GetAssetCount() != 0 {
		t.Errorf("资产数应 0，实际 %d", got.GetAssetCount())
	}
}

// 统计卡的「高风险」是真数字：名下有 ≥1 条严重/高危漏洞的项目才计入。
func TestGlobalStatsHighRiskIsReal(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	risky := newProject(t, conn, "有高危漏洞的项目")
	safe := newProject(t, conn, "只有低危漏洞的项目")
	createVulnOverRPCWithSeverity(t, conn, risky, "严重漏洞", "critical")
	createVulnOverRPCWithSeverity(t, conn, safe, "低危漏洞", "low")

	resp, err := pb.NewDashboardServiceClient(conn).GetGlobalStats(ctx,
		&pb.GetGlobalStatsRequest{})
	if err != nil {
		t.Fatalf("取全局统计失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("取全局统计返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	if got := resp.GetProjects().GetHighRisk(); got != 1 {
		t.Errorf("高风险项目数应 1（只有 risky 那条算），实际 %d", got)
	}
}
