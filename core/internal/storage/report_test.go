package storage

import (
	"context"
	"database/sql"
	"testing"

	"github.com/sagept/sagept/core/internal/status"
)

// createReport 走唯一写入入口（调用方事务内执行），与 service 层同一路径。
func createReport(t *testing.T, s *Store, r ReportRow) {
	t.Helper()
	err := s.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		return s.CreateReportTx(context.Background(), tx, r)
	})
	if err != nil {
		t.Fatalf("写报告台账失败: %v", err)
	}
}

// 报告台账存储层的最短竖切：写 → 读回 → 列 → 计数，逐字段一致。
func TestReportRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "报告竖切项目")

	row := NewReport(p.ID, "渗透测试报告", ReportFormatPDF,
		"/tmp/报告.pdf", "aa11", "bb22", 42)
	row.Origin = ReportOriginAI
	createReport(t, s, row)

	got, err := s.GetReport(ctx, row.ID)
	if err != nil {
		t.Fatalf("读报告台账失败: %v", err)
	}
	if got.ID != row.ID || got.ProjectID != p.ID || got.Title != row.Title ||
		got.Format != ReportFormatPDF || got.Origin != ReportOriginAI ||
		got.FilePath != row.FilePath ||
		got.FileSHA256 != row.FileSHA256 || got.FileHMAC != row.FileHMAC ||
		got.ChainSeq != 42 || got.CreatedAt != row.CreatedAt {
		t.Fatalf("报告台账回读不一致：\n got=%+v\nwant=%+v", got, row)
	}

	rows, total, lerr := s.ListReportsByProject(ctx, p.ID, 0, 0)
	if lerr != nil {
		t.Fatalf("列报告台账失败: %v", lerr)
	}
	if total != 1 || len(rows) != 1 || rows[0].ID != row.ID {
		t.Fatalf("应有 1 条台账，实际 total=%d rows=%d", total, len(rows))
	}

	if n, cerr := s.CountReports(ctx); cerr != nil || n != 1 {
		t.Fatalf("CountReports 应为 1，实际 n=%d err=%v", n, cerr)
	}
}

// 台账按项目隔离，且 created_at 倒序（同秒并列时按 id 兜底，故用固定时间验证顺序）。
func TestReportsIsolatedByProjectAndOrdered(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	pa := mustProject(t, s, "项目甲")
	pb := mustProject(t, s, "项目乙")

	older := NewReport(pa.ID, "第一版", ReportFormatMD, "/tmp/a1.md", "h1", "m1", 1)
	older.CreatedAt = "2026-01-01T00:00:01Z"
	newer := NewReport(pa.ID, "第二版", ReportFormatHTML, "/tmp/a2.html", "h2", "m2", 2)
	newer.CreatedAt = "2026-01-01T00:00:09Z"
	other := NewReport(pb.ID, "别人家的", ReportFormatPDF, "/tmp/b.pdf", "h3", "m3", 3)
	other.CreatedAt = "2026-01-01T00:00:05Z"

	createReport(t, s, older)
	createReport(t, s, newer)
	createReport(t, s, other)

	rows, total, err := s.ListReportsByProject(ctx, pa.ID, 0, 0)
	if err != nil {
		t.Fatalf("列报告台账失败: %v", err)
	}
	if total != 2 || len(rows) != 2 {
		t.Fatalf("项目甲应有 2 条台账，实际 total=%d rows=%d", total, len(rows))
	}
	if rows[0].ID != newer.ID || rows[1].ID != older.ID {
		t.Fatalf("台账应按 created_at 倒序（新在前），实际首条=%q", rows[0].Title)
	}
	for _, r := range rows {
		if r.ProjectID != pa.ID {
			t.Fatalf("项目甲里出现了别的项目的台账：%+v", r)
		}
	}

	// 项目乙只看到自己那条 —— 隔离是"看不到"，不是"看不到但算进总数"。
	if _, n, _ := s.ListReportsByProject(ctx, pb.ID, 0, 0); n != 1 {
		t.Fatalf("项目乙应有 1 条台账，实际 %d", n)
	}
	if n, _ := s.CountReports(ctx); n != 3 {
		t.Fatalf("台账总数应为 3，实际 %d", n)
	}
}

// 分页：limit / offset 生效（页签按项目翻页要用）。
func TestListReportsByProjectPaging(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "报告分页项目")

	for i, at := range []string{
		"2026-01-01T00:00:01Z", "2026-01-01T00:00:02Z", "2026-01-01T00:00:03Z",
	} {
		r := NewReport(p.ID, "第 "+string(rune('A'+i))+" 版", ReportFormatMD,
			"/tmp/x.md", "h", "m", int64(i))
		r.CreatedAt = at
		createReport(t, s, r)
	}

	page1, total, err := s.ListReportsByProject(ctx, p.ID, 2, 0)
	if err != nil {
		t.Fatalf("列报告台账失败: %v", err)
	}
	if total != 3 || len(page1) != 2 {
		t.Fatalf("第一页应 2 条、总数 3，实际 rows=%d total=%d", len(page1), total)
	}
	page2, _, _ := s.ListReportsByProject(ctx, p.ID, 2, 2)
	if len(page2) != 1 {
		t.Fatalf("第二页应 1 条，实际 %d", len(page2))
	}
	if page1[0].ID == page2[0].ID {
		t.Fatal("两页返回了同一条 —— offset 没生效")
	}
}

// 读不存在的台账要报 NOT_FOUND，**不是**"共 0 条" ——
// 「不存在」与「存在但为空」是两件事（同 AI 会话账本先例）。
func TestGetReportNotFoundIsHonest(t *testing.T) {
	s := openTestStore(t)
	_, err := s.GetReport(context.Background(), "no-such-report-id")
	if err == nil {
		t.Fatal("读不存在的台账应报错，实际返回了空行")
	}
	if se := status.As(err); se == nil || se.Code != status.CodeNotFound {
		t.Fatalf("应报 NOT_FOUND，实际 %v", err)
	}
}

// 格式代号与迁移 0027 的 CHECK 约束同源：DDL 允许集外的值必须**当场被拒**。
// 这条是"代码常量 ↔ 建表约束"的交叉核对 —— 两边任一处漂了都会红。
func TestReportFormatIsEnforcedByDDL(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "报告格式约束项目")

	bad := NewReport(p.ID, "Word 报告", "docx", "/tmp/x.docx", "h", "m", 1)
	err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.CreateReportTx(ctx, tx, bad)
	})
	if err == nil {
		t.Fatal("格式 docx 应被 CHECK 约束拒绝（C-21 裁定不做 Word/PPT），实际写进去了")
	}
	if n, _ := s.CountReports(ctx); n != 0 {
		t.Fatalf("被拒的那条不该留下痕迹，实际台账有 %d 条", n)
	}
}
