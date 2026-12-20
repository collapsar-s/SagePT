package server

import (
	"context"
	"database/sql"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

// 安全数据那一组必须**真的算出来** —— 此前 `GetGlobalStats` / `GetProjectStats`
// 两处都返回空结构体（全 0），而库里明明有资产有漏洞：那两个 0 是**假数字**。
//
// ⚠️ 为什么这条必须有：当时首页那张卡走的是「功能未完成开发」占位
// （`api_provider.dashboard()` 压根不返回 security 块），所以
// **存储层单测、界面验收、端到端全都抓不到它** —— 协议在说谎，只是恰好没人读。
// 这类"没人读的假数据"最容易长期存活，所以从 RPC 这一层钉死。
func TestSecurityStatsOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	projectID := newProject(t, conn, "安全数据项目")
	// 严重 1 / 高危 2 / 中危 1 —— 中危**不算**高风险（判据 `storage.IsHighSeverity`）
	createVulnOverRPCWithSeverity(t, conn, projectID, "严重漏洞", "critical")
	createVulnOverRPCWithSeverity(t, conn, projectID, "高危漏洞甲", "high")
	createVulnOverRPCWithSeverity(t, conn, projectID, "高危漏洞乙", "high")
	createVulnOverRPCWithSeverity(t, conn, projectID, "中危漏洞", "medium")
	seedAssetOverStore(t, h, conn, projectID, "10.9.9.1", 8080)

	// ---- 全局口径：首页「安全数据概览」卡的数据来源 ----
	global, err := pb.NewDashboardServiceClient(conn).GetGlobalStats(ctx,
		&pb.GetGlobalStatsRequest{})
	if err != nil {
		t.Fatalf("取全局统计失败: %v", err)
	}
	if code := global.GetStatus().GetCode(); code != "" {
		t.Fatalf("取全局统计返回错误 [%s] %s", code, global.GetStatus().GetMessage())
	}
	gs := global.GetSecurity()
	// ★ 2026-10-26「关系链补根」批：扫端口顺带补 IP 根节点 → 资产 1 → 2
	if gs.GetAssets() != 2 || gs.GetVulns() != 4 || gs.GetCritics() != 1 || gs.GetHigh() != 2 {
		t.Errorf("全局安全数据应 2 资产 / 4 漏洞 / 1 严重 / 2 高危，实际 %+v", gs)
	}

	// ---- 单项目口径：项目详情 ----
	per, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctx,
		&pb.GetProjectStatsRequest{ProjectId: projectID})
	if err != nil {
		t.Fatalf("取项目统计失败: %v", err)
	}
	if code := per.GetStatus().GetCode(); code != "" {
		t.Fatalf("取项目统计返回错误 [%s] %s", code, per.GetStatus().GetMessage())
	}
	ps := per.GetSecurity()
	if ps.GetAssets() != 2 || ps.GetVulns() != 4 || ps.GetCritics() != 1 || ps.GetHigh() != 2 {
		t.Errorf("本项目安全数据应 2 资产 / 4 漏洞 / 1 严重 / 2 高危，实际 %+v", ps)
	}
}

// 单项目口径必须**真的按项目过滤** —— 别的项目名下的漏洞不能算到本项目头上。
//
// 这条与上一条分开写：上一条验"算得出数"，这一条验"数的范围对"。
// 漏了 `WHERE project_id = ?` 时，上一条仍然全绿（数据刚好都在同一个项目里）。
func TestProjectStatsSecurityIsScoped(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	mine := newProject(t, conn, "我的项目")
	other := newProject(t, conn, "别人的项目")
	createVulnOverRPCWithSeverity(t, conn, other, "别人的严重漏洞", "critical")

	per, err := pb.NewDashboardServiceClient(conn).GetProjectStats(ctx,
		&pb.GetProjectStatsRequest{ProjectId: mine})
	if err != nil {
		t.Fatalf("取项目统计失败: %v", err)
	}
	if got := per.GetSecurity().GetCritics(); got != 0 {
		t.Errorf("本项目没有漏洞，严重数应 0（不能把别的项目的算进来），实际 %d", got)
	}
	if got := per.GetSecurity().GetVulns(); got != 0 {
		t.Errorf("本项目没有漏洞，漏洞数应 0，实际 %d", got)
	}
}

// seedAssetOverStore 落一个资产：先真建一条任务（拿 task_id），
// 再走**扫描沉淀用的同一个存储入口**（`UpsertAssetsTx`）。
// 不直接写 SQL —— 否则表结构变了这里不会跟着红。
func seedAssetOverStore(
	t *testing.T, h *harness, conn *grpc.ClientConn, projectID, host string, port int32,
) {
	t.Helper()
	ctx := context.Background()
	created, err := pb.NewTaskServiceClient(conn).CreateTask(ctx, &pb.CreateTaskRequest{
		ProjectId: projectID, Type: "port_scan", Tool: "内置 portscan",
		Target: host, Ports: []int32{port}, Source: "ui",
	})
	if err != nil {
		t.Fatalf("建任务失败: %v", err)
	}
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("建任务返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	taskID := created.GetTask().GetId()
	err = h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, werr := h.store.UpsertAssetsTx(ctx, tx, taskID, []storage.ScanResultRow{
			{ProjectID: projectID, Host: host, Port: int(port), State: "open"},
		})
		return werr
	})
	if err != nil {
		t.Fatalf("沉淀资产失败: %v", err)
	}
}
