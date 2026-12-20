package storage

import (
	"context"
	"testing"
)

// 安全数据四指标：只按单个项目口径统计，严重 / 高危**分开数**。
//
// 回归背景（2026-09-21）：统计接口曾返回**空结构体（全 0）** —— 库里明明有
// 资产有漏洞，这两个 0 是**假数字**。P5 起跨项目/全平台业务统计已退出公开
// 契约，存储层对空 projectID 也 fail-closed，不再提供"全平台"业务聚合。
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

	// P5：空 projectID 不再代表全平台，业务统计必须绑定项目。
	all, serr := s.SecurityCounts(ctx, "")
	if serr == nil || all.Assets != 0 || all.Vulns != 0 {
		t.Fatalf("空 projectID 必须 fail-closed，不能返回全平台聚合: %+v %v", all, serr)
	}
}

// 库里什么都没有时返回**全 0 且不报错** —— 新装环境就是这样。
func TestSecurityCountsOnEmptyDatabase(t *testing.T) {
	s := openTestStore(t)
	project := mustProject(t, s, "空项目")
	got, err := s.SecurityCounts(context.Background(), project.ID)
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

func TestIsHighSeverity(t *testing.T) {
	for _, code := range []string{VulnSeverityCritical, VulnSeverityHigh} {
		if !IsHighSeverity(code) {
			t.Errorf("%s 应当算高风险", code)
		}
	}
	for _, code := range []string{
		VulnSeverityMedium, VulnSeverityLow, VulnSeverityInfo, "", "unknown",
	} {
		if IsHighSeverity(code) {
			t.Errorf("%q 不该算高风险", code)
		}
	}
}

// seedAsset 走**真路径**落一个资产（扫描沉淀），不直接写 SQL。
func seedAsset(t *testing.T, s *Store, projectID, host string, port int) {
	t.Helper()
	ctx := context.Background()
	tk := mustTask(t, s, projectID, host)
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		t.Fatalf("开事务失败: %v", err)
	}
	if _, err := s.UpsertAssetsTx(ctx, tx, tk.ID, []ScanResultRow{
		{ProjectID: projectID, Host: host, Port: port, State: "open"},
	}); err != nil {
		_ = tx.Rollback()
		t.Fatalf("沉淀资产失败: %v", err)
	}
	if err := tx.Commit(); err != nil {
		t.Fatalf("提交资产失败: %v", err)
	}
}

// seedVuln 走**真路径**登记一条漏洞。
func seedVuln(t *testing.T, s *Store, projectID, title, severity string) {
	t.Helper()
	v := NewVuln(projectID, title, "注入", severity, "", "", "")
	if err := s.CreateVuln(context.Background(), v); err != nil {
		t.Fatalf("登记漏洞失败: %v", err)
	}
}
