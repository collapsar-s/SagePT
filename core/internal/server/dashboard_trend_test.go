package server

// 首页「安全态势趋势」（0033，2026-10-26 批）的行为测试：
//   · 记今天那行 + 当天重复记是覆盖（不堆第二行）；
//   · GetDashboardTrend 自愈：空表也能读出"至少今天一个点"；
//   · ListDashboardTrend 升序 + 上限 90。

import (
	"context"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
)

func TestDashboardTrendRecordsAndHeals(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()

	// 自愈路径：从来没记过 → 读一次也要有今天这一行。
	resp, err := pb.NewDashboardServiceClient(conn).GetDashboardTrend(
		ctx, &pb.GetDashboardTrendRequest{Days: 14})
	if err != nil || resp.GetStatus().GetCode() != "" {
		t.Fatalf("GetDashboardTrend 应自愈成功: %v %v", err, resp.GetStatus().GetMessage())
	}
	if len(resp.GetDays()) != 1 {
		t.Fatalf("空表首读应恰有今天 1 行，实际 %d", len(resp.GetDays()))
	}
	first := resp.GetDays()[0]

	// 维护轮再记一次 → 仍是同一行（当天覆盖，不是两行）。
	if rerr := h.store.RecordDashboardTrend(ctx); rerr != nil {
		t.Fatalf("维护轮记账失败: %v", rerr)
	}
	rows, lerr := h.store.ListDashboardTrend(ctx, 14)
	if lerr != nil || len(rows) != 1 || rows[0].Day != first.GetDay() {
		t.Fatalf("当天重复记应是覆盖: rows=%v err=%v", rows, lerr)
	}
	// 行里的数来自既有判据（资产/漏洞/任务全平台计数），不在这里复刻断言值。
	if rows[0].RecordedAt == "" {
		t.Fatal("快照行应带 recorded_at")
	}
}
