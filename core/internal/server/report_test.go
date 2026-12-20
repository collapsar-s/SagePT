package server

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// reportPDFBlocks 一份"三种块都用到"的 PDF 内容（标题 / 段落 / 表格 / 证据代码块）。
// 表格与代码块是报告里最容易排版出问题的地方，所以竖切必须覆盖到。
func reportPDFBlocks() []*pb.ReportBlock {
	return []*pb.ReportBlock{
		{Kind: "heading", Text: "执行摘要"},
		{Kind: "para", Text: "本次测试覆盖 3 个目标，发现 1 个严重、2 个高危。"},
		{Kind: "table", Table: &pb.ReportTable{
			Columns: []string{"等级", "数量"},
			Rows: []*pb.ReportRow{
				{Cells: []string{"严重", "1"}},
				{Cells: []string{"高危", "2"}},
			},
		}},
		{Kind: "code", Code: "GET /admin HTTP/1.1\nHost: example.com", CodeTitle: "证据 · HTTP 请求"},
	}
}

func reportClient(t *testing.T) (pb.ReportServiceClient, func()) {
	t.Helper()
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	return pb.NewReportServiceClient(conn), func() { _ = conn.Close() }
}

func genReport(t *testing.T, c pb.ReportServiceClient, req *pb.GenerateReportRequest) *pb.GenerateReportResponse {
	t.Helper()
	resp, err := c.GenerateReport(context.Background(), req)
	if err != nil {
		t.Fatalf("GenerateReport 协议级失败: %v", err)
	}
	return resp
}

func mustGenReport(t *testing.T, c pb.ReportServiceClient, req *pb.GenerateReportRequest) *pb.ReportRecord {
	t.Helper()
	resp := genReport(t, c, req)
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("生成报告失败 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetRecord()
}

func projectReportArtifact(h *harness, projectID, relative string) string {
	return filepath.Join(
		h.deps.Cfg.DataRoot, "projects", projectID, "reports", filepath.FromSlash(relative),
	)
}

// md 竖切：生成 → 真文件落盘 + .sha256 侧车 → 台账返回 → 列表看得到 → 校验 ok。
func TestReportVerticalSliceMarkdown(t *testing.T) {
	// 项目要先建出来 —— 报告必须挂在项目下（台账按项目归属）。
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	ctx := context.Background()
	projectID := newProject(t, conn, "报告竖切项目")
	client := pb.NewReportServiceClient(conn)

	relative := "渗透测试报告.md"
	path := projectReportArtifact(h, projectID, relative)
	rec := mustGenReport(t, client, &pb.GenerateReportRequest{
		Title: "渗透测试报告", Format: "md",
		FilePath: relative, TextPayload: "# 渗透测试报告\n\n正文一段。\n",
	})

	// ① 真文件真的在磁盘上，内容就是传进去的那份（核心不加工 md/html 正文）。
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("报告文件没落盘: %v", err)
	}
	if !strings.Contains(string(data), "正文一段") {
		t.Fatalf("文件内容与传入正文不一致: %q", string(data))
	}

	// ② .sha256 侧车（sha256sum -c 兼容），摘要与文件实际摘要一致。
	sidecar, err := os.ReadFile(path + ".sha256")
	if err != nil {
		t.Fatalf(".sha256 侧车没写出来: %v", err)
	}
	sum := sha256.Sum256(data)
	digest := hex.EncodeToString(sum[:])
	if !strings.HasPrefix(string(sidecar), digest) {
		t.Fatalf("侧车摘要与文件实际摘要不符：侧车=%q 实际=%s", string(sidecar), digest)
	}

	// ③ 台账返回的就是真存下去的那条（不是内存里准备存的那份）。
	if rec.GetId() == "" || rec.GetProjectId() != projectID || rec.GetFormat() != "md" ||
		rec.GetOrigin() != storage.ReportOriginUI ||
		rec.GetFilePath() != "reports/"+relative || rec.GetFileSha256() != digest || rec.GetFileHmac() == "" {
		t.Fatalf("台账返回不完整或不一致: %+v", rec)
	}

	// ④ 列表看得到（页签的数据源）。
	list, err := client.ListReports(ctx, &pb.ListReportsRequest{})
	if err != nil {
		t.Fatalf("列报告台账失败: %v", err)
	}
	if list.GetTotal() != 1 || len(list.GetReports()) != 1 || list.GetReports()[0].GetId() != rec.GetId() {
		t.Fatalf("台账应有 1 条，实际 total=%d rows=%d", list.GetTotal(), len(list.GetReports()))
	}

	// ⑤ 校验 = ok（文件在、摘要对、签名对）。
	ver, err := client.VerifyReport(ctx, &pb.VerifyReportRequest{ReportId: rec.GetId()})
	if err != nil {
		t.Fatalf("校验失败: %v", err)
	}
	if ver.GetVerifyStatus() != "ok" {
		t.Fatalf("刚生成的报告应校验通过，实际 %q（%s）", ver.GetVerifyStatus(), ver.GetStatus().GetMessage())
	}
}

// PDF 竖切：核心真渲染出 PDF（不是把 HTML 改个后缀），且与 md 走同一条台账路径。
func TestReportPdfIsReallyRendered(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	ctx := context.Background()
	projectID := newProject(t, conn, "报告PDF项目")
	client := pb.NewReportServiceClient(conn)

	relative := "报告.pdf"
	path := projectReportArtifact(h, projectID, relative)
	rec := mustGenReport(t, client, &pb.GenerateReportRequest{
		Title: "PDF 报告", Format: "pdf", FilePath: relative,
		Content: &pb.ReportContent{Title: "PDF 报告", MetaLines: []string{"授权依据：未填写"}, Blocks: reportPDFBlocks()},
	})
	if rec.GetFormat() != "pdf" {
		t.Fatalf("台账格式应为 pdf，实际 %q", rec.GetFormat())
	}

	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("PDF 没落盘: %v", err)
	}
	if !bytes.HasPrefix(data, []byte("%PDF-")) {
		t.Fatalf("产出的不是 PDF（头 8 字节 = %q）—— 改后缀不算生成 PDF", string(data[:min(8, len(data))]))
	}
	// 含表格与代码块的文档不可能只有几百字节；太小说明排版整段丢了。
	if len(data) < 2000 {
		t.Fatalf("PDF 体积异常小（%d 字节），排版可能整段丢了", len(data))
	}
	if _, err := os.Stat(path + ".sha256"); err != nil {
		t.Fatalf("PDF 也要有 .sha256 侧车: %v", err)
	}
	// 校验同样成立 —— PDF 与 md/html 共用一套留底与校验。
	ver, _ := client.VerifyReport(ctx, &pb.VerifyReportRequest{ReportId: rec.GetId()})
	if ver.GetVerifyStatus() != "ok" {
		t.Fatalf("PDF 生成后校验应为 ok，实际 %q", ver.GetVerifyStatus())
	}
}

// 校验三态如实：改一个字 → hash_mismatch；删文件 → file_missing。
// **不许**给"大概没变"这种话 —— 这是报告作为交付物的防伪底线。
func TestVerifyReportDetectsTamperAndMissingFile(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	projectID := newProject(t, conn, "报告防伪项目")
	client := pb.NewReportServiceClient(conn)

	relative := "防伪报告.md"
	path := projectReportArtifact(h, projectID, relative)
	rec := mustGenReport(t, client, &pb.GenerateReportRequest{
		Title: "防伪报告", Format: "md",
		FilePath: relative, TextPayload: "# 原始内容\n",
	})

	// ① 原样 → ok
	if got := verifyStatus(t, client, rec.GetId()); got != "ok" {
		t.Fatalf("未改动时应为 ok，实际 %q", got)
	}

	// ② 事后改一个字 → 必须验出"被动过"
	orig, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	tampered := append(append([]byte{}, orig...), []byte("改过")...)
	if err := os.WriteFile(path, tampered, 0o644); err != nil {
		t.Fatal(err)
	}
	if got := verifyStatus(t, client, rec.GetId()); got != "hash_mismatch" {
		t.Fatalf("文件被改过应报 hash_mismatch，实际 %q", got)
	}

	// ③ 文件被删 → 如实说"文件不存在"，不是"校验通过"
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if got := verifyStatus(t, client, rec.GetId()); got != "file_missing" {
		t.Fatalf("文件被删应报 file_missing，实际 %q", got)
	}
}

func verifyStatus(t *testing.T, c pb.ReportServiceClient, id string) string {
	t.Helper()
	resp, err := c.VerifyReport(context.Background(), &pb.VerifyReportRequest{ReportId: id})
	if err != nil {
		t.Fatalf("校验协议级失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("校验返回错误 [%s] %s", code, resp.GetStatus().GetMessage())
	}
	return resp.GetVerifyStatus()
}

// 坏输入一律当场拒，而且理由是人话（不是"生成成功但文件是空的"）。
func TestGenerateReportRejectsBadInput(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	newProject(t, conn, "报告坏输入项目")
	client := pb.NewReportServiceClient(conn)

	cases := []struct {
		name string
		req  *pb.GenerateReportRequest
		want string
	}{
		{"缺标题", &pb.GenerateReportRequest{Format: "md",
			FilePath: "a.md", TextPayload: "x"}, status.CodeInvalidArgument},
		{"格式不支持", &pb.GenerateReportRequest{Title: "t", Format: "docx",
			FilePath: "a.docx", TextPayload: "x"}, status.CodeInvalidArgument},
		{"绝对路径", &pb.GenerateReportRequest{Title: "t", Format: "md",
			FilePath: filepath.Join(t.TempDir(), "a.md"), TextPayload: "x"}, status.CodeInvalidArgument},
		{"目录穿越", &pb.GenerateReportRequest{Title: "t", Format: "md",
			FilePath: "../escape.md", TextPayload: "x"}, status.CodeInvalidArgument},
		{"后缀与格式不符", &pb.GenerateReportRequest{Title: "t", Format: "md",
			FilePath: "a.pdf", TextPayload: "x"}, status.CodeInvalidArgument},
		{"md 正文为空", &pb.GenerateReportRequest{Title: "t", Format: "md",
			FilePath: "a.md"}, status.CodeInvalidArgument},
		{"pdf 没有内容块", &pb.GenerateReportRequest{Title: "t", Format: "pdf",
			FilePath: "a.pdf", Content: &pb.ReportContent{}}, status.CodeInvalidArgument},
		{"pdf 未知块类型", &pb.GenerateReportRequest{Title: "t", Format: "pdf",
			FilePath: "a.pdf",
			Content:  &pb.ReportContent{Blocks: []*pb.ReportBlock{{Kind: "iframe", Text: "x"}}}},
			status.CodeInvalidArgument},
		{"pdf 表格块缺数据", &pb.GenerateReportRequest{Title: "t", Format: "pdf",
			FilePath: "a.pdf",
			Content:  &pb.ReportContent{Blocks: []*pb.ReportBlock{{Kind: "table"}}}},
			status.CodeInvalidArgument},
	}

	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			resp := genReport(t, client, c.req)
			if got := resp.GetStatus().GetCode(); got != c.want {
				t.Fatalf("期望错误码 %s，实际 %q（消息：%s）", c.want, got, resp.GetStatus().GetMessage())
			}
			if msg := resp.GetStatus().GetMessage(); msg == "" {
				t.Fatal("拒绝理由不能为空 —— 使用者要看得懂为什么没生成")
			}
		})
	}

	// 全部被拒 → 一条台账都不该留下（"拒了但记了一笔"是脏数据）。
	list, _ := client.ListReports(context.Background(), &pb.ListReportsRequest{})
	if list.GetTotal() != 0 {
		t.Fatalf("坏输入被拒后不该留下台账，实际 %d 条", list.GetTotal())
	}
}

// 写盘失败要如实报错，且**不留半截文件、不记台账**（宁可没有，不要假交付物）。
func TestGenerateReportLeavesNothingWhenWriteFails(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	projectID := newProject(t, conn, "报告写盘失败项目")
	client := pb.NewReportServiceClient(conn)

	path := projectReportArtifact(h, projectID, "blocked.md")
	if err := os.MkdirAll(path, 0o750); err != nil {
		t.Fatal(err)
	}

	resp := genReport(t, client, &pb.GenerateReportRequest{
		Title: "写不进去", Format: "md", FilePath: "blocked.md", TextPayload: "# x\n",
	})
	if code := resp.GetStatus().GetCode(); code == "" {
		t.Fatal("目录不可写时应如实报错，实际报成功了")
	}
	if info, err := os.Stat(path); err != nil || !info.IsDir() {
		t.Fatalf("失败时不应把目标目录改成报告文件: %v %+v", err, info)
	}
	list, _ := client.ListReports(context.Background(), &pb.ListReportsRequest{})
	if list.GetTotal() != 0 {
		t.Fatalf("写盘失败不该记台账，实际 %d 条", list.GetTotal())
	}
}

func TestGenerateReportDoesNotFollowSidecarSymlink(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	projectID := newProject(t, conn, "报告侧车边界项目")
	client := pb.NewReportServiceClient(conn)

	mainPath := projectReportArtifact(h, projectID, "symlink.md")
	sidecarPath := mainPath + ".sha256"
	if err := os.MkdirAll(filepath.Dir(mainPath), 0o750); err != nil {
		t.Fatal(err)
	}
	outside := filepath.Join(t.TempDir(), "outside.txt")
	if err := os.WriteFile(outside, []byte("unchanged"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, sidecarPath); err != nil {
		t.Skipf("当前平台不支持符号链接: %v", err)
	}

	resp := genReport(t, client, &pb.GenerateReportRequest{
		FilePath: "symlink.md", TextPayload: "# x\n",
	})
	if resp.GetStatus().GetCode() == "" {
		t.Fatal("校验侧车路径存在符号链接时必须拒绝")
	}
	if data, err := os.ReadFile(outside); err != nil || string(data) != "unchanged" {
		t.Fatalf("不得通过符号链接写项目外文件: %v %q", err, data)
	}
	if _, err := os.Stat(mainPath); !os.IsNotExist(err) {
		t.Fatalf("拒绝后不得留下主报告文件: %v", err)
	}
}

// 生成一次 = 审计链上留下三段式（intent → committed），且台账的 chain_seq
// 等于**生成前**的链头序号 —— 这才答得出"这份报告基于哪个时间点的数据生成"。
func TestGenerateReportLeavesAuditChain(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	ctx := context.Background()
	newProject(t, conn, "报告审计项目")
	client := pb.NewReportServiceClient(conn)

	headBefore, _ := h.auditLg.Head()
	rec := mustGenReport(t, client, &pb.GenerateReportRequest{
		Title: "审计留痕报告", Format: "md", FilePath: "audit.md", TextPayload: "# x\n",
	})

	if rec.GetChainSeq() != headBefore {
		t.Fatalf("chain_seq 应等于生成前链头 %d，实际 %d", headBefore, rec.GetChainSeq())
	}

	rows, err := h.auditLg.DB().QueryContext(ctx,
		`SELECT event_type, status, COALESCE(target,'') FROM audit_log
		 WHERE event_type IN ('report_generated_intent','audit_committed') ORDER BY seq`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()

	intentCommitted := false
	for rows.Next() {
		var et, st, target string
		if err := rows.Scan(&et, &st, &target); err != nil {
			t.Fatal(err)
		}
		if et == "report_generated_intent" && st == "committed" && target == "审计留痕报告" {
			intentCommitted = true
		}
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	if !intentCommitted {
		t.Fatal("审计链上没有 report_generated_intent 的 committed 记录 —— 生成没有留痕")
	}
}

// 台账按项目隔离：别的项目查不到，也不能靠"换个项目 id"看到。
func TestListReportsIsScopedToProject(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	defer conn.Close()
	ctx := context.Background()
	pa := newProject(t, conn, "报告项目甲")
	pbID := newProject(t, conn, "报告项目乙")
	client := pb.NewReportServiceClient(conn)

	resetTestDialProject(conn, pa)
	mustGenReport(t, client, &pb.GenerateReportRequest{
		Title: "甲的报告", Format: "md",
		FilePath: "a.md", TextPayload: "# a\n"})

	resetTestDialProject(conn, pbID)
	listB, _ := client.ListReports(ctx, &pb.ListReportsRequest{})
	if listB.GetTotal() != 0 || len(listB.GetReports()) != 0 {
		t.Fatalf("项目乙不该看到项目甲的台账，实际 %d 条", listB.GetTotal())
	}
	resetTestDialProject(conn, pa)
	listA, _ := client.ListReports(ctx, &pb.ListReportsRequest{})
	if listA.GetTotal() != 1 {
		t.Fatalf("项目甲应有 1 条台账，实际 %d", listA.GetTotal())
	}
	// 无项目作用域不能靠省略 project_id 查台账。
	raw := dialWithTokenRaw(t, h.addr)
	if _, err := pb.NewReportServiceClient(raw).ListReports(
		ctx, &pb.ListReportsRequest{},
	); err == nil {
		t.Fatal("无项目作用域不得查询报告台账")
	}
}

// 校验不存在的台账要报 NOT_FOUND，不是"校验通过"也不是"文件不存在"。
func TestVerifyUnknownReportIsNotFound(t *testing.T) {
	h := newHarness(t)
	conn := dialWithTokenRaw(t, h.addr)
	projectID := newProject(t, conn, "未知报告项目")
	scope := openTestScope(t, conn, projectID, "report-unknown")
	client := pb.NewReportServiceClient(conn)
	resp, err := client.VerifyReport(
		scopedContext(scope, "report-unknown"),
		&pb.VerifyReportRequest{ReportId: "no-such-id"},
	)
	if err != nil {
		t.Fatalf("协议级失败: %v", err)
	}
	if resp.GetStatus().GetCode() != status.CodeProjectObjectNotFound {
		t.Fatalf("未知台账应报 PROJECT_OBJECT_NOT_FOUND，实际 %q（verify_status=%q）",
			resp.GetStatus().GetCode(), resp.GetVerifyStatus())
	}
}
