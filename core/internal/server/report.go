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

	"github.com/google/uuid"
	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/event"
	"github.com/sagept/sagept/core/internal/projectfiles"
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
		Origin:     r.Origin,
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
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o640)
	if err != nil {
		return "", fmt.Errorf("写报告文件失败: %w", err)
	}
	if _, err := file.Write(data); err != nil {
		_ = file.Close()
		_ = os.Remove(path)
		return "", fmt.Errorf("写报告文件失败: %w", err)
	}
	if err := file.Close(); err != nil {
		_ = os.Remove(path)
		return "", fmt.Errorf("关闭报告文件失败: %w", err)
	}
	sum := sha256.Sum256(data)
	digest := hex.EncodeToString(sum[:])
	sidecar := fmt.Sprintf("%s  %s\n", digest, filepath.Base(path))
	sidecarFile, err := os.OpenFile(path+".sha256", os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o640)
	if err != nil {
		_ = os.Remove(path)
		return "", fmt.Errorf("写校验文件失败: %w", err)
	}
	if _, err := sidecarFile.WriteString(sidecar); err != nil {
		_ = sidecarFile.Close()
		_ = os.Remove(path)
		_ = os.Remove(path + ".sha256")
		return "", fmt.Errorf("写校验文件失败: %w", err)
	}
	if err := sidecarFile.Close(); err != nil {
		_ = os.Remove(path)
		_ = os.Remove(path + ".sha256")
		return "", fmt.Errorf("关闭校验文件失败: %w", err)
	}
	return digest, nil
}

type renderedReport struct {
	data         []byte
	relativePath string
}

// validateAndRenderReport 是界面生成与 AI 能力生成共用的“校验 + 产出字节”段。
//
// 它不写文件、不写台账、不写审计 —— 那三步由调用方按各自的事务边界编排。
func (s *reportServer) validateAndRenderReport(
	ctx context.Context, req *pb.GenerateReportRequest,
) (renderedReport, *status.Error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return renderedReport{}, serr
	}
	title := trimEmpty(req.GetTitle())
	format := trimEmpty(req.GetFormat())
	requestedPath := trimEmpty(req.GetFilePath())

	if _, err := s.deps.Store.GetProject(ctx, projectID); err != nil {
		return renderedReport{}, err
	}
	if title == "" {
		return renderedReport{}, status.InvalidArgument(
			"报告标题不能为空 —— 它是台账里被认出来的那句话")
	}
	if !reportFormats[format] {
		return renderedReport{}, status.InvalidArgument(
			"格式不支持：%s（只收 md / html / pdf，Word/PPT 按裁定不做）", format)
	}
	if requestedPath == "" {
		requestedPath = uuid.NewString() + "." + format
	}
	relativePath, pathErr := projectfiles.CleanRelative(requestedPath)
	if pathErr != nil {
		return renderedReport{}, status.InvalidArgument(
			"报告路径必须位于当前项目目录内的相对路径：%v", pathErr)
	}
	if ext := strings.TrimPrefix(filepath.Ext(relativePath), "."); ext != format {
		return renderedReport{}, status.InvalidArgument(
			"文件后缀（.%s）与格式（%s）不一致 —— 报告文件不能挂着骗人的后缀", ext, format)
	}

	var data []byte
	switch format {
	case storage.ReportFormatMD, storage.ReportFormatHTML:
		data = []byte(req.GetTextPayload())
		if len(data) == 0 {
			return renderedReport{}, status.InvalidArgument("报告正文不能为空 —— 空文件是假装有功能")
		}
	case storage.ReportFormatPDF:
		content := req.GetContent()
		if content == nil || len(content.GetBlocks()) == 0 {
			return renderedReport{}, status.InvalidArgument("PDF 内容不能为空 —— 没有内容块可渲染")
		}
		blocks, err := blocksFromPB(content.GetBlocks())
		if err != nil {
			return renderedReport{}, err
		}
		doc := report.Doc{
			Title:     firstNonEmpty(content.GetTitle(), title),
			MetaLines: content.GetMetaLines(),
			Blocks:    blocks,
		}
		rendered, rerr := report.Render(doc)
		if rerr != nil {
			return renderedReport{}, status.Internal("渲染 PDF 失败: %s", rerr.Error())
		}
		data = rendered
	}
	return renderedReport{data: data, relativePath: relativePath}, nil
}

// writeReportArtifact 写主文件 + 侧车 + 报告台账。审计由调用方负责，
// 因此本函数只保证业务写入的原子性（台账失败会清掉已写文件）。
func (s *reportServer) writeReportArtifact(
	ctx context.Context, req *pb.GenerateReportRequest, rendered renderedReport, chainSeq int64,
	origin string,
) (storage.ReportRow, *status.Error) {
	projectID, serr := projectIDFromContext(ctx)
	if serr != nil {
		return storage.ReportRow{}, serr
	}
	title := trimEmpty(req.GetTitle())
	format := trimEmpty(req.GetFormat())
	root, rerr := projectfiles.ProjectRoot(s.deps.Cfg.DataRoot, projectID)
	if rerr != nil {
		return storage.ReportRow{}, status.Internal("准备项目文件目录失败: %v", rerr)
	}
	absolutePath, cleanPath, rerr := projectfiles.ResolveForWrite(
		root, "reports/"+rendered.relativePath,
	)
	if rerr != nil {
		return storage.ReportRow{}, status.InvalidArgument("报告文件路径不合法: %v", rerr)
	}

	digest, werr := writeWithSidecar(absolutePath, rendered.data)
	if werr != nil {
		return storage.ReportRow{}, status.Internal("%s", werr.Error())
	}

	row := storage.NewReport(
		projectID, title, format, cleanPath, digest, s.fileHMAC(rendered.data), chainSeq,
	)
	row.Origin = origin
	werr = s.deps.Store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		return s.deps.Store.CreateReportTx(ctx, tx, row)
	})
	if werr != nil {
		_ = os.Remove(absolutePath)
		_ = os.Remove(absolutePath + ".sha256")
		return storage.ReportRow{}, status.As(werr)
	}
	return row, nil
}

// GenerateReport 生成报告（md/html 直写文本；pdf 由核心渲染）。
func (s *reportServer) GenerateReport(ctx context.Context, req *pb.GenerateReportRequest) (*pb.GenerateReportResponse, error) {
	rendered, verr := s.validateAndRenderReport(ctx, req)
	if verr != nil {
		return &pb.GenerateReportResponse{Status: ToPB(verr)}, nil
	}
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.GenerateReportResponse{Status: ToPB(pserr)}, nil
	}
	// chain_seq = 生成**前**的审计链链头（"报告数据生成时，审计链走到这里"；
	// 本次生成的 intent/committed 两条紧随其后）。
	headSeq, _ := s.deps.Audit.Head()
	intentSeq, aerr := s.deps.Audit.Begin(ctx, audit.Record{
		EventType: "report_generated_intent",
		Actor:     audit.ActorUser, Source: "ui",
		ProjectID: projectID,
		Target:    trimEmpty(req.GetTitle()),
		Detail: fmt.Sprintf(`{"format":%q,"bytes":%d,"path":%q,"chain_seq":%d}`,
			trimEmpty(req.GetFormat()), len(rendered.data), rendered.relativePath, headSeq),
	})
	if aerr != nil {
		return &pb.GenerateReportResponse{Status: ToPB(aerr)}, nil
	}
	row, werr := s.writeReportArtifact(ctx, req, rendered, headSeq, storage.ReportOriginUI)
	if werr != nil {
		_ = s.deps.Audit.Abort(contextWithoutCancel(ctx), intentSeq, "报告写入失败")
		return &pb.GenerateReportResponse{Status: ToPB(werr)}, nil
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
	projectID, pserr := projectIDFromContext(ctx)
	if pserr != nil {
		return &pb.ListReportsResponse{Status: ToPB(pserr)}, nil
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

	root, rootErr := projectfiles.ProjectRoot(s.deps.Cfg.DataRoot, row.ProjectID)
	if rootErr != nil {
		record.VerifyStatus = "file_missing"
		return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
	}
	path, pathErr := projectfiles.ResolveExisting(root, row.FilePath)
	if pathErr != nil {
		record.VerifyStatus = "file_missing"
		return &pb.VerifyReportResponse{Status: OK(), Record: record, VerifyStatus: record.VerifyStatus}, nil
	}
	data, rerr := os.ReadFile(path)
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
