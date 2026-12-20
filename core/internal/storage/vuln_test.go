package storage

import (
	"context"
	"testing"

	"github.com/sagept/sagept/core/internal/vulnerability"
)

// 竖切最短路：建项目 → 登记漏洞 → 读回来逐字段一致。
func TestVulnCreateThenGetRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "漏洞归属项目")

	v := NewVuln(p.ID, "SQL 注入（登录接口）", "注入", VulnSeverityCritical, "CVE-2026-1234", "10.10.10.5", "登录框存在布尔盲注")
	if err := s.CreateVuln(ctx, v); err != nil {
		t.Fatalf("写入漏洞失败: %v", err)
	}

	got, serr := s.GetVuln(ctx, v.ID)
	if serr != nil {
		t.Fatalf("读取漏洞失败: %v", serr)
	}
	if got.Title != v.Title || got.Severity != v.Severity || got.Status != vulnerability.StatusDiscovered {
		t.Fatalf("回读不一致: title=%q severity=%q status=%q", got.Title, got.Severity, got.Status)
	}
	if got.VulnType != "注入" || got.CveID != "CVE-2026-1234" || got.AffectedAsset != "10.10.10.5" {
		t.Fatalf("可选字段回读不一致: %+v", got)
	}
	if got.Source != "manual" {
		t.Fatalf("第一批只允许 manual 来源，实际 %q", got.Source)
	}
}

// 创建一律从 discovered 起步 —— 生命周期必须从起点开始，不允许冒充"已关闭"。
func TestVulnAlwaysStartsDiscovered(t *testing.T) {
	if v := NewVuln("p", "任意标题", "", VulnSeverityHigh, "", "", ""); v.Status != vulnerability.StatusDiscovered {
		t.Fatalf("新建漏洞状态应为 discovered，实际 %q", v.Status)
	}
}

// 列表：按严重程度 / 状态 / 关键词过滤，按发现时间倒序。
func TestVulnListFilters(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "过滤测试项目")

	rows := []VulnRow{
		NewVuln(p.ID, "盲注", "注入", VulnSeverityCritical, "CVE-2026-0001", "10.0.0.1", ""),
		NewVuln(p.ID, "弱口令", "弱口令", VulnSeverityHigh, "", "10.0.0.2", ""),
		NewVuln(p.ID, "信息泄露", "信息泄露", VulnSeverityMedium, "", "10.0.0.3", "备份文件可下载"),
	}
	for _, v := range rows {
		if err := s.CreateVuln(ctx, v); err != nil {
			t.Fatalf("写入漏洞失败: %v", err)
		}
	}

	// 不过滤：全部可见
	all, total, serr := s.ListVulns(ctx, "", "", "", "", 50, 0)
	if serr != nil {
		t.Fatalf("列出漏洞失败: %v", serr)
	}
	if total != 3 || len(all) != 3 {
		t.Fatalf("应为 3 条，实际 total=%d len=%d", total, len(all))
	}

	// 按严重程度
	highs, htotal, serr := s.ListVulns(ctx, p.ID, VulnSeverityHigh, "", "", 50, 0)
	if serr != nil || htotal != 1 || len(highs) != 1 || highs[0].Title != "弱口令" {
		t.Fatalf("按严重程度过滤不符: n=%d err=%v", htotal, serr)
	}

	// 按关键词（命中 CVE 与资产）
	byCVE, ctotal, serr := s.ListVulns(ctx, "", "", "", "CVE-2026-0001", 50, 0)
	if serr != nil || ctotal != 1 || byCVE[0].Title != "盲注" {
		t.Fatalf("按 CVE 关键词过滤不符: n=%d", ctotal)
	}
	byAsset, atotal, serr := s.ListVulns(ctx, "", "", "", "10.0.0.3", 50, 0)
	if serr != nil || atotal != 1 || byAsset[0].Title != "信息泄露" {
		t.Fatalf("按资产关键词过滤不符: n=%d", atotal)
	}

	// 排序：最新发现的在前（三条同秒创建时按 created_at 倒序兜底）
	first, _, serr := s.ListVulns(ctx, "", "", "", "", 50, 0)
	if serr != nil {
		t.Fatalf("排序查询失败: %v", serr)
	}
	if first[0].FoundAt < first[len(first)-1].FoundAt {
		t.Fatalf("发现时间应为倒序: first=%q last=%q", first[0].FoundAt, first[len(first)-1].FoundAt)
	}
}

// 归属校验：不存在的项目 id 不能挂漏洞（外键 + 服务层双保险中，本层靠外键拒绝）。
func TestVulnRejectsUnknownProject(t *testing.T) {
	s := openTestStore(t)
	v := NewVuln("不存在的项目", "标题", "", VulnSeverityLow, "", "", "")
	if err := s.CreateVuln(context.Background(), v); err == nil {
		t.Fatal("挂到不存在的项目应当被外键拒绝")
	}
}
