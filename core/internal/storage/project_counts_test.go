package storage

import (
	"context"
	"testing"
)

// 「高风险」判据：只有严重 + 高危算，中危 / 低危 / 信息不算。
//
// 这条口径是**全平台唯一的一份**（项目列表的「风险」筛选、统计卡的「高风险」、
// `Project.high_risk_vuln_count` 都用它），所以它单独被钉住。
func TestIsHighSeverity(t *testing.T) {
	for _, code := range []string{VulnSeverityCritical, VulnSeverityHigh} {
		if !IsHighSeverity(code) {
			t.Errorf("%s 应当算高风险", code)
		}
	}
	// 中危不算 —— 否则项目只要被扫过一次就几乎必然变红，"高风险"这个筛选也就没用了。
	for _, code := range []string{
		VulnSeverityMedium, VulnSeverityLow, VulnSeverityInfo, "", "unknown",
	} {
		if IsHighSeverity(code) {
			t.Errorf("%q 不该算高风险", code)
		}
	}
}

// 项目名下数据量：**一次**算出全部项目的资产数 / 漏洞数 / 高风险漏洞数。
func TestProjectDataCounts(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	p1 := mustProject(t, s, "高风险项目")
	p2 := mustProject(t, s, "常规项目")
	p3 := mustProject(t, s, "还没数据的项目")

	// p1：2 个资产；3 条漏洞，其中 2 条高风险（严重 + 高危）
	seedAsset(t, s, p1.ID, "10.0.0.1", 80)
	seedAsset(t, s, p1.ID, "10.0.0.2", 443)
	seedVuln(t, s, p1.ID, "严重漏洞", VulnSeverityCritical)
	seedVuln(t, s, p1.ID, "高危漏洞", VulnSeverityHigh)
	seedVuln(t, s, p1.ID, "中危漏洞", VulnSeverityMedium)
	// p2：没有资产，1 条低危漏洞 —— **有漏洞但不是高风险**（这正是容易搞错的地方）
	seedVuln(t, s, p2.ID, "低危漏洞", VulnSeverityLow)

	counts, err := s.ProjectDataCounts(ctx)
	if err != nil {
		t.Fatalf("统计项目数据量失败: %v", err)
	}

	if c := counts[p1.ID]; c.Assets != 4 || c.Vulns != 3 || c.HighVulns != 2 {
		// ★ 2026-10-26「关系链补根」批：扫端口会顺带把两个 IP 建进台账 → 资产 2 → 4
		t.Errorf("p1 应 4 资产 / 3 漏洞 / 2 高风险，实际 %+v", c)
	}
	if c := counts[p2.ID]; c.Assets != 0 || c.Vulns != 1 || c.HighVulns != 0 {
		t.Errorf("p2 应 0 资产 / 1 漏洞 / 0 高风险（低危不算），实际 %+v", c)
	}
	// 名下什么都没有的项目**不出现在 map 里**：调用方取零值。
	// 那是"真的 0 条"（界面上显示 0），不是"查不到"（界面显示「—」）。
	if _, ok := counts[p3.ID]; ok {
		t.Errorf("没有数据的项目不该出现在统计结果里，实际 %+v", counts[p3.ID])
	}
}

// 资产与漏洞**都不存在**时不能报错，返回空表即可（新装环境就是这样）。
func TestProjectDataCountsOnEmptyDatabase(t *testing.T) {
	s := openTestStore(t)
	counts, err := s.ProjectDataCounts(context.Background())
	if err != nil {
		t.Fatalf("空库统计不该报错: %v", err)
	}
	if len(counts) != 0 {
		t.Errorf("空库应返回空表，实际 %+v", counts)
	}
}

// seedAsset 走**真路径**落一个资产（扫描沉淀），不直接写 SQL ——
// 直接写 SQL 的话，将来表结构变了这里不会跟着红。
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
