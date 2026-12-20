package storage

import (
	"context"
	"testing"
)

// 安全数据四指标：全平台口径与单项目口径都要对得上，且严重 / 高危**分开数**。
//
// 回归背景（2026-09-21）：`GetGlobalStats` / `GetProjectStats` 两处一直返回
// **空结构体（全 0）** —— 库里明明有资产有漏洞，这两个 0 是**假数字**。
// 首页那张卡当时靠"界面不读这个字段"躲过去了（显示的是「功能未完成开发」占位），
// 但协议本身在说谎。这条钉住"算出来的数是对的"。
func TestSecurityCounts(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	p1 := mustProject(t, s, "有数据的项目")
	p2 := mustProject(t, s, "只有一条低危的项目")

	// p1：2 个资产；4 条漏洞 —— 严重 1 / 高危 2 / 中危 1（中危不算高风险）
	seedAsset(t, s, p1.ID, "10.0.0.1", 80)
	seedAsset(t, s, p1.ID, "10.0.0.2", 443)
	seedVuln(t, s, p1.ID, "严重漏洞", VulnSeverityCritical)
	seedVuln(t, s, p1.ID, "高危漏洞甲", VulnSeverityHigh)
	seedVuln(t, s, p1.ID, "高危漏洞乙", VulnSeverityHigh)
	seedVuln(t, s, p1.ID, "中危漏洞", VulnSeverityMedium)
	// p2：没有资产，1 条低危 —— **有漏洞，但严重 / 高危都是 0**
	seedVuln(t, s, p2.ID, "低危漏洞", VulnSeverityLow)

	// ---- 单项目口径 ----
	got, err := s.SecurityCounts(ctx, p1.ID)
	if err != nil {
		t.Fatalf("统计 p1 失败: %v", err)
	}
	if got.Assets != 4 || got.Vulns != 4 || got.Critics != 1 || got.High != 2 {
		// ★ 2026-10-26「关系链补根」批：两个 IP 根节点也算资产 → 2 → 4
		t.Errorf("p1 应 4 资产 / 4 漏洞 / 1 严重 / 2 高危，实际 %+v", got)
	}

	got2, err := s.SecurityCounts(ctx, p2.ID)
	if err != nil {
		t.Fatalf("统计 p2 失败: %v", err)
	}
	// 低危既不算严重也不算高危 —— 这正是最容易写成"有漏洞就有高风险"的地方。
	if got2.Assets != 0 || got2.Vulns != 1 || got2.Critics != 0 || got2.High != 0 {
		t.Errorf("p2 应 0 资产 / 1 漏洞 / 0 严重 / 0 高危，实际 %+v", got2)
	}

	// ---- 全平台口径（首页用）：空 projectID ----
	all, err := s.SecurityCounts(ctx, "")
	if err != nil {
		t.Fatalf("统计全平台失败: %v", err)
	}
	if all.Assets != 4 || all.Vulns != 5 || all.Critics != 1 || all.High != 2 {
		t.Errorf("全平台应 4 资产 / 5 漏洞 / 1 严重 / 2 高危，实际 %+v", all)
	}
}

// 库里什么都没有时返回**全 0 且不报错** —— 新装环境就是这样。
//
// ⚠️ 这个 0 与"没做"必须能分开：界面显示 0 表示"查过了、是 0 条"，
// 显示「—」才是"没有数据源"。两者不能混（本项目最在意的一条线）。
func TestSecurityCountsOnEmptyDatabase(t *testing.T) {
	s := openTestStore(t)
	got, err := s.SecurityCounts(context.Background(), "")
	if err != nil {
		t.Fatalf("空库统计不该报错: %v", err)
	}
	if got.Assets != 0 || got.Vulns != 0 || got.Critics != 0 || got.High != 0 {
		t.Errorf("空库应全 0，实际 %+v", got)
	}
	// 给一个不存在的项目，同样是 0（不是报错）—— 与"项目不存在"由服务层单独拦
	// （`GetProjectStats` 会先 `GetProject` 确认存在），存储层不越权判断。
	none, err := s.SecurityCounts(context.Background(), "no-such-project")
	if err != nil {
		t.Fatalf("不存在的项目不该报错: %v", err)
	}
	if none.Vulns != 0 {
		t.Errorf("不存在的项目应 0 漏洞，实际 %+v", none)
	}
}
