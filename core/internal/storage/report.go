package storage

// report.go —— reports 表（报告台账）唯一写者。
//
// 口径（设计方案 V6.2 §6.2.6 D-31 + 报告双栏清单 V1.0 P0-2/P0-3）：
//
//  1. 台账行的唯一写入入口是 CreateReportTx（服务层 GenerateReport 的事务内
//     调用）—— 任何绕过它直写 reports 的路径都会被静态断言咬红（G）。
//  2. file_hmac 复用审计链密钥，计算与校验只在核心侧；界面只看结果。
//  3. 报告文件本体在使用者自选目录（另存为），不随项目删除而删：
//     项目删除后台账行保留，校验状态如实报「文件不存在」。
//  4. chain_seq 是生成那一刻审计链的链头序号 —— 与审计链对得上才算
//     "此时间点基于这些数据生成"（事后无法抵赖）。

import (
	"context"
	"database/sql"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// 报告格式代号（reports.format 的 CHECK 约束同源；界面侧 REPORT_FORMATS 对齐）。
const (
	ReportFormatMD   = "md"
	ReportFormatHTML = "html"
	ReportFormatPDF  = "pdf"
)

// 报告来源代号（reports.origin 的 CHECK 约束同源）。
const (
	ReportOriginUI = "ui"
	ReportOriginAI = "ai"
)

// ReportRow 一条报告台账（= 一次生成的留底）。
type ReportRow struct {
	ID         string
	ProjectID  string
	Title      string
	Format     string
	Origin     string
	FilePath   string
	FileSHA256 string
	FileHMAC   string
	ChainSeq   int64
	CreatedAt  string
}

// NewReport 组一条台账行（时间由本函数统一打，保持全表口径一致）。
func NewReport(projectID, title, format, filePath, fileSHA256, fileHMAC string, chainSeq int64) ReportRow {
	return ReportRow{
		ID:         uuid.NewString(),
		ProjectID:  projectID,
		Title:      title,
		Format:     format,
		Origin:     ReportOriginUI,
		FilePath:   filePath,
		FileSHA256: fileSHA256,
		FileHMAC:   fileHMAC,
		ChainSeq:   chainSeq,
		CreatedAt:  time.Now().UTC().Format(time.RFC3339),
	}
}

// CreateReportTx 台账唯一写入入口（调用方事务内执行；与审计三段式的业务段同事务）。
func (s *Store) CreateReportTx(ctx context.Context, tx *sql.Tx, r ReportRow) error {
	projectID, serr := scopeProjectID(ctx, r.ProjectID)
	if serr != nil {
		return serr
	}
	if projectID != "" {
		r.ProjectID = projectID
	}
	_, err := tx.ExecContext(ctx, `
		INSERT INTO reports (id, project_id, title, format, origin, file_path, file_sha256, file_hmac, chain_seq, created_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		r.ID, r.ProjectID, r.Title, r.Format, r.Origin,
		r.FilePath, r.FileSHA256, r.FileHMAC, r.ChainSeq, r.CreatedAt)
	if err != nil {
		return fmt.Errorf("写报告台账失败: %w", err)
	}
	return nil
}

// GetReport 读单条台账。
func (s *Store) GetReport(ctx context.Context, id string) (ReportRow, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return ReportRow{}, serr
	}
	var r ReportRow
	query := `
		SELECT id, project_id, title, format, origin, file_path, file_sha256, file_hmac, chain_seq, created_at
		FROM reports WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	err := s.reader.QueryRowContext(ctx, query, args...).Scan(
		&r.ID, &r.ProjectID, &r.Title, &r.Format, &r.Origin,
		&r.FilePath, &r.FileSHA256, &r.FileHMAC, &r.ChainSeq, &r.CreatedAt)
	if err == sql.ErrNoRows {
		if projectID != "" {
			return ReportRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return ReportRow{}, status.NotFound("报告台账不存在：%s", id)
	}
	if err != nil {
		return ReportRow{}, fmt.Errorf("读报告台账失败: %w", err)
	}
	return r, nil
}

// ListReportsByProject 项目内报告台账（created_at 倒序；分批清单 P0-3 的页签数据源）。
func (s *Store) ListReportsByProject(ctx context.Context, projectID string, limit, offset int64) ([]ReportRow, int64, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	if limit <= 0 {
		limit = 200
	}
	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM reports WHERE project_id = ?`, projectID).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("数报告台账失败: %w", err)
	}
	rows, err := s.reader.QueryContext(ctx, `
		SELECT id, project_id, title, format, origin, file_path, file_sha256, file_hmac, chain_seq, created_at
		FROM reports WHERE project_id = ? ORDER BY created_at DESC, id LIMIT ? OFFSET ?`,
		projectID, limit, offset)
	if err != nil {
		return nil, 0, fmt.Errorf("列报告台账失败: %w", err)
	}
	defer rows.Close()
	var out []ReportRow
	for rows.Next() {
		var r ReportRow
		if err := rows.Scan(&r.ID, &r.ProjectID, &r.Title, &r.Format, &r.Origin,
			&r.FilePath, &r.FileSHA256, &r.FileHMAC, &r.ChainSeq, &r.CreatedAt); err != nil {
			return nil, 0, fmt.Errorf("读报告台账行失败: %w", err)
		}
		out = append(out, r)
	}
	return out, total, rows.Err()
}

// CountReports 台账总数（诊断/验收用）。
func (s *Store) CountReports(ctx context.Context) (int64, error) {
	var n int64
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM reports`).Scan(&n); err != nil {
		return 0, fmt.Errorf("数报告总数失败: %w", err)
	}
	return n, nil
}
