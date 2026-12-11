package server

// report.go —— 报告完整形态（第 16 个 gRPC 服务）。
//
// 口径（设计方案 V6.2 §6.2.6 D-31 + 需求_报告PDF_双栏清单 V1.0 四条 P0）：
//
//   md / html / pdf 三种格式都从 GenerateReport 一条路落盘 + 留底：
//   界面侧组装（红线：报告在界面侧生成 —— md/html 的正文随 RPC 传入直写，
//   pdf 收结构化块由 core/internal/report 渲染），核心写文件 + .sha256 侧车
//   + HMAC 签名（复用审计链密钥）+ reports 台账（chain_seq = 生成前链头）。
//
//   ⚠️ 台账唯一写者：reports 表只有 storage.CreateReportTx 一条路，
//   绕行直写会被 audit_ui 的静态断言咬红（与 WriteChunkTx / payload_sync 同款守卫）。
//   ⚠️ 留底不可变：本服务没有"删台账"“改台账”的语义 —— 留底的价值在不可变。

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/report"
	"github.com/sagept/sagept/core/internal/status"
	"github.com/sagept/sagept/core/internal/storage"
)

// reportServer 实现报告服务。
type reportServer struct {
	pb.UnimplementedReportServiceServer
	deps Deps
}

// reportFormats 收的格式（与 0027 CHECK 约束同源；界面侧 REPORT_FORMATS 对齐）。
var reportFormats = map[string]bool{
	storage.ReportFormatMD:   true,
	storage.ReportFormatHTML: true,
	storage.ReportFormatPDF:  true,
}

// toPBReportRecord 存储行 → 契约消息（verify_status 由校验方法填，生成/列表恒空）。
func toPBReportRecord(r storage.ReportRow) *pb.ReportRecord {
	return &pb.ReportRecord{
		Id:         r.ID,
		ProjectId:  r.ProjectID,
		Title:      r.Title,
		Format:     r.Format,
		FilePath:   r.FilePath,
		FileSha256: r.FileSHA256,
		FileHmac:   r.FileHMAC,
		ChainSeq:   r.ChainSeq,
		CreatedAt:  r.CreatedAt,
	}
}

// blocksFromPB 契约块 → 排版块。kind 白名单外的块**拒绝**而不是忽略
// —— 静默丢内容比报错更糟（报告是交付物）。
func blocksFromPB(in []*pb.ReportBlock) ([]report.Block, *status.Error) {
	out := make([]report.Block, 0, len(in))
	for _, b := range in {
		switch b.GetKind() {
		case "heading", "sub", "para", "bullet", "meta", "rule":
			out = append(out, report.Block{Kind: b.GetKind(), Text: b.GetText()})
		case "code":
			out = append(out, report.Block{Kind: "code", Code: b.GetCode(), CodeTitle: b.GetCodeTitle()})
		case "table":
			t := b.GetTable()
			if t == nil {
				return nil, status.InvalidArgument("table 块缺表格数据")
			}
			rt := &report.Table{Columns: t.GetColumns()}
			for _, row := range t.GetRows() {
				rt.Rows = append(rt.Rows, row.GetCells())
			}
			out = append(out, report.Block{Kind: "table", Table: rt})
		default:
			return nil, status.InvalidArgument("未知的内容块类型：%q", b.GetKind())
		}
	}
	return out, nil
}

// fileHMAC 计算文件字节的 HMAC-SHA256（审计链密钥；只在这里与 Verify 出现）。
func (s *reportServer) fileHMAC(data []byte) string {
	mac := hmac.New(sha256.New, s.deps.AuditKey)
	mac.Write(data)
	return hex.EncodeToString(mac.Sum(nil))
}

// writeWithSidecar 写主文件 + .sha256 侧车（sha256sum -c 兼容格式，与既有
// 界面侧侧车同格式）。任一步失败把已写出的文件清掉 —— 不留"半截交付物"。
func writeWithSidecar(path string, data []byte) (string, error) {
	if err := os.WriteFile(path, data, 0o644); err != nil {
		return "", fmt.Errorf("写报告文件失败: %w", err)
	}
	sum := sha256.Sum256(data)
	digest := hex.EncodeToString(sum[:])
	sidecar := fmt.Sprintf("%s  %s\n", digest, filepath.Base(path))
	if err := os.WriteFile(path+".sha256", []byte(sidecar), 0o644); err != nil {
		_ = os.Remove(path)
		return "", fmt.Errorf("写校验文件失败: %w", err)
	}
	return digest, nil
}

// GenerateReport 生成报告（md/html 直写文本；pdf 由核心渲染）。
func (s *reportServer) GenerateReport(ctx context.Context, req *pb.GenerateReportRequest) (*pb.GenerateReportResponse, error) {
	projectID := trimEmpty(req.GetProjectId())
	title := trimEmpty(req.GetTitle())
	format := trimEmpty(req.GetFormat())
	filePath := trimEmpty(req.GetFilePath())

	if projectID == "" {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"报告必须挂在项目下 —— 台账按项目归属"))}, nil
	}
	if _, err := s.deps.Store.GetProject(ctx, projectID); err != nil {
		return &pb.GenerateReportResponse{Status: ToPB(err)}, nil
	}
	if title == "" {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"报告标题不能为空 —— 它是台账里被认出来的那句话"))}, nil
	}
	if !reportFormats[format] {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"格式不支持：%s（只收 md / html / pdf，Word/PPT 按裁定不做）", format))}, nil
	}
	if filePath == "" || !filepath.IsAbs(filePath) {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"文件路径必须是绝对路径（另存为选出的就是绝对路径）"))}, nil
	}
	if ext := strings.TrimPrefix(filepath.Ext(filePath), "."); ext != format {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"文件后缀（.%s）与格式（%s）不一致 —— 报告文件不能挂着骗人的后缀", ext, format))}, nil
	}
	dir := filepath.Dir(filePath)
	if _, err := os.Stat(dir); err != nil {
		return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
			"目标目录不存在：%s", dir))}, nil
	}

	var data []byte
	switch format {
	case storage.ReportFormatMD, storage.ReportFormatHTML:
		data = []byte(req.GetTextPayload())
		if len(data) == 0 {
			return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
				"报告正文不能为空 —— 空文件是假装有功能"))}, nil
		}
	case storage.ReportFormatPDF:
		content := req.GetContent()
		if content == nil || len(content.GetBlocks()) == 0 {
			return &pb.GenerateReportResponse{Status: ToPB(status.InvalidArgument(
				"PDF 内容不能为空 —— 没有内容块可渲染"))}, nil
		}
		blocks, err := blocksFromPB(content.GetBlocks())
		if err != nil {
			return &pb.GenerateReportResponse{Status: ToPB(err)}, nil
		}
		doc := report.Doc{
			Title:     firstNonEmpty(content.GetTitle(), title),
			MetaLines: content.GetMetaLines(),
			Blocks:    blocks,
		}
		rendered, rerr := report.Render(doc)
		if rerr != nil {
			return &pb.GenerateReportResponse{Status: ToPB(status.Internal("渲染 PDF 失败: %s", rerr.Error()))}, nil
		}
		data = rendered
	}

	digest, werr := writeWithSidecar(filePath, data)
	if werr != nil {
		return &pb.GenerateReportResponse{Status: ToPB(status.Internal("%s", werr.Error()))}, nil
	}

	// chain_seq = 生成**前**的审计链链头（"报告数据生成时，审计链走到这里"；
	// 本次生成的 intent/committed 两条紧随其后）。
	headSeq, _ := s.deps.Audit.Head()

	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "report_generated_intent",
		Actor:     audit.ActorUser, Source: "ui",
		Target: title,
		Detail: fmt.Sprintf(`{"format":%q,"bytes":%d,"path":%q,"chain_seq":%d}`,
			format, len(data), filePath, headSeq),
	})
	if aerr != nil {
		_ = os.Remove(filePath)
		_ = os.Remove(filePath + ".sha256")
		return &pb.GenerateReportResponse{Status: ToPB(aerr)}, nil
	}

	row := storage.NewReport(projectID, title, format, filePath, digest, s.fileHMAC(data), headSeq)
	werr = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateReportTx(ctx, tx, row)
	})
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "报告台账写入失败")
		_ = os.Remove(filePath)
		_ = os.Remove(filePath + ".sha256")
		return &pb.GenerateReportResponse{Status: ToPB(status.As(werr))}, nil
	}
	if err := s.deps.Audit.Commit(contextWithoutCancel(ctx), intentSeq, row.ID); err != nil {
		s.deps.Bus.Publish(event.Event{
			Type: event.AuditDegraded, Source: "core", Actor: audit.ActorSystem,
			Payload: `{"reason":"报告生成的 committed 标记失败，将由启动自愈补记"}`,
		})
	}

	stored, gerr := s.deps.Store.GetReport(ctx, row.ID)
	if gerr != nil {
		return &pb.GenerateReportResponse{Status: ToPB(status.As(gerr))}, nil
	}
	return &pb.GenerateReportResponse{Status: OK(), Record: toPBReportRecord(stored)}, nil
}

// ListReports 项目内报告台账（created_at 倒序）。
func (s *reportServer) ListReports(ctx context.Context, req *pb.ListReportsRequest) (*pb.ListReportsResponse, error) {
	projectID := trimEmpty(req.GetProjectId())
	if projectID == "" {
		return &pb.ListReportsResponse{Status: ToPB(status.InvalidArgument(
			"必须指定项目 —— 台账按项目归属"))}, nil
	}
	page := req.GetPage()
	limit := int(page.GetPageSize())
	if limit <= 0 {
		limit = 200
	}
	off := cursorOffset(page.GetCursor())
	rows, total, err := s.deps.Store.ListReportsByProject(ctx, projectID, int64(limit), int64(off))
	if err != nil {
		return &pb.ListReportsResponse{Status: ToPB(status.As(err))}, nil
	}
	records := make([]*pb.ReportRecord, 0, len(rows))
	for _, r := range rows {
		records = append(records, toPBReportRecord(r))
	}
	return &pb.ListReportsResponse{
		Status:  OK(),
		Reports: records,
		Total:   total,
	}, nil
}

// VerifyReport 完整性校验：文件在不在、SHA-256 对不对、HMAC 对不对 —— 三态如实，
// 不给"大概没变"这种话。
func (s *reportServer) VerifyReport(ctx context.Context, req *pb.VerifyReportRequest) (*pb.VerifyReportResponse, error) {
	row, err := s.deps.Store.GetReport(ctx, trimEmpty(req.GetReportId()))
	if err != nil {
		return &pb.VerifyReportResponse{Status: ToPB(status.As(err))}, nil
	}
	record := toPBReportRecord(row)

	data, rerr := os.ReadFile(row.FilePath)
	if rerr != nil {
		record.VerifyStatus = "file_missing"
		return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
	}
	sum := sha256.Sum256(data)
	if hex.EncodeToString(sum[:]) != row.FileSHA256 {
		record.VerifyStatus = "hash_mismatch"
		return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
	}
	if !hmac.Equal([]byte(s.fileHMAC(data)), []byte(row.FileHMAC)) {
		record.VerifyStatus = "hmac_mismatch"
		return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
	}
	record.VerifyStatus = "ok"
	return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
}
