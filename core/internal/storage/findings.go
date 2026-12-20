// 发现结果（findings 表，0010 迁移）：非端口类标准化发现的存储。
//
// 与 scan_results 的分工：端口发现的"每次尝试"证据在 scan_results，
// 其 open 行即端口发现（入库状态 LEFT JOIN assets 推导）；本表存的是
// **没有端口语义**的发现（子域名等），带自己的入库状态机
//（pending → ingested / ignored，写入口属后续批次）。
//
// 审计边界：写入只做 Tx 内单步（InsertFindingsTx），三段式由执行器编排。

package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// FindingRow 对应 findings 表的一行。
type FindingRow struct {
	ID           string
	TaskID       string
	ProjectID    string
	FindingType  string // subdomain（第一批唯一）
	Value        string // 发现值，如 www.example.com
	SourceTarget string // 来源任务的目标
	IngestState  string // pending / ingested / ignored
	FoundAt      string
}

// 发现类型与入库状态代号（0010 迁移注释的定案）。
const (
	FindingTypeSubdomain    = "subdomain"
	FindingTypeDnsRecord    = "dns_record"
	FindingTypeHttpEndpoint = "http_endpoint"
	FindingTypeHost         = "host"
	FindingTypeFingerprint  = "fingerprint"
	FindingTypeDir          = "dir"
	// FindingTypeCertificate TLS 证书（2026-10-08 证书批）。
	//
	// 采集口径：**HTTP 探测的 TLS 握手副产品** —— 探测时本来就要完成握手，
	// 证书就在手上（`http.Response.TLS`），**不额外连一次目标**。
	// ⚠️ 由此带来一条使用上的边界：**只跑端口扫描不会产生证书发现**，
	// 要跑「HTTP 探测」才有（已写进交付说明的「如实划界」）。
	FindingTypeCertificate = "certificate"
	// FindingTypeService 端口上的服务（2026-10-08 服务识别批）。
	//
	// 采集口径：**端口扫描那条已经打开的连接**上多读一次 Banner（不新建连接），
	// 读不到再试一次 TLS 握手。只做常见服务端口，且有硬上限 ——
	// 详见 `executor/service_probe.go` 的文件头。
	FindingTypeService = "service"

	FindingPending  = "pending"
	FindingIngested = "ingested"
	FindingIgnored  = "ignored"
)

// ValidFindingTargetState 报告 s 是否是人工复核允许设置的入库状态。
// pending 不能手工设 —— "没复核过"不是一种复核结论。
func ValidFindingTargetState(s string) bool {
	return s == FindingIngested || s == FindingIgnored
}

// NewFinding 构造一条发现记录。入库状态一律 pending：人工确认的写入口
// 属后续批次，在那之前不允许任何路径冒充"已入库 / 已忽略"。
func NewFinding(taskID, projectID, findingType, value, sourceTarget, foundAt string) FindingRow {
	return FindingRow{
		ID:           uuid.NewString(),
		TaskID:       taskID,
		ProjectID:    projectID,
		FindingType:  findingType,
		Value:        strings.TrimSpace(value),
		SourceTarget: strings.TrimSpace(sourceTarget),
		IngestState:  FindingPending,
		FoundAt:      foundAt,
	}
}

// InsertFindingsTx 在事务里写入一批发现（执行器收尾同一事务）。
func (s *Store) InsertFindingsTx(ctx context.Context, tx *sql.Tx, rows []FindingRow) error {
	for _, f := range rows {
		projectID, serr := scopeProjectID(ctx, f.ProjectID)
		if serr != nil {
			return serr
		}
		if projectID != "" {
			f.ProjectID = projectID
		}
		if strings.TrimSpace(f.ProjectID) == "" {
			return status.InvalidArgument("发现结果缺少项目归属")
		}
		var taskProject string
		err := tx.QueryRowContext(ctx,
			`SELECT project_id FROM tasks WHERE id = ?`, f.TaskID).Scan(&taskProject)
		if errors.Is(err, sql.ErrNoRows) {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		if err != nil {
			return fmt.Errorf("校验发现来源任务失败: %w", err)
		}
		if f.ProjectID != "" && taskProject != f.ProjectID {
			return status.ProjectScopeMismatch("发现来源任务属于其他项目")
		}
		if projectID != "" && taskProject != projectID {
			return status.ProjectObjectNotFound("当前项目内不存在")
		}
		if _, err := tx.ExecContext(ctx, `
			INSERT INTO findings
			  (id, task_id, project_id, finding_type, value, source_target,
			   ingest_state, found_at)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
			f.ID, f.TaskID, f.ProjectID, f.FindingType, f.Value, f.SourceTarget,
			f.IngestState, f.FoundAt,
		); err != nil {
			return fmt.Errorf("写入发现结果失败: %w", err)
		}
	}
	return nil
}

// ListFindings 列出发现结果，可按项目 / 任务 / 类型过滤（最新发现在前）。
func (s *Store) ListFindings(ctx context.Context, projectID, taskID, findingType string, limit, offset int) ([]FindingRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	if taskID != "" && projectID != "" {
		task, gerr := s.GetTask(ctx, taskID)
		if gerr != nil || task.ProjectID != projectID {
			return nil, 0, status.ProjectObjectNotFound("当前项目内不存在")
		}
	}
	where := []string{"1=1"}
	args := []any{}
	if projectID != "" {
		where = append(where, "project_id = ?")
		args = append(args, projectID)
	}
	if taskID != "" {
		where = append(where, "task_id = ?")
		args = append(args, taskID)
	}
	if findingType != "" {
		where = append(where, "finding_type = ?")
		args = append(args, findingType)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM findings WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计发现结果失败: %v", err)
	}

	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, task_id, project_id, finding_type, value, source_target,
		        ingest_state, found_at
		 FROM findings WHERE `+cond+` ORDER BY found_at DESC LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询发现结果失败: %v", err)
	}
	defer rows.Close()

	out := []FindingRow{}
	for rows.Next() {
		var f FindingRow
		if err := rows.Scan(&f.ID, &f.TaskID, &f.ProjectID, &f.FindingType,
			&f.Value, &f.SourceTarget, &f.IngestState, &f.FoundAt); err != nil {
			return nil, 0, status.Internal("解析发现结果行失败: %v", err)
		}
		out = append(out, f)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历发现结果失败: %v", err)
	}
	return out, total, nil
}

// GetFinding 读一条发现（不存在返回 status.NotFound）。
func (s *Store) GetFinding(ctx context.Context, id string) (FindingRow, *status.Error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return FindingRow{}, serr
	}
	var f FindingRow
	query := `SELECT id, task_id, project_id, finding_type, value, source_target,
		        ingest_state, found_at
		 FROM findings WHERE id = ?`
	args := []any{id}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	err := s.reader.QueryRowContext(ctx, query, args...).
		Scan(&f.ID, &f.TaskID, &f.ProjectID, &f.FindingType, &f.Value,
			&f.SourceTarget, &f.IngestState, &f.FoundAt)
	if errors.Is(err, sql.ErrNoRows) {
		if projectID != "" {
			return FindingRow{}, status.ProjectObjectNotFound("当前项目内不存在")
		}
		return FindingRow{}, status.NotFound("发现结果不存在: %s", id)
	}
	if err != nil {
		return FindingRow{}, status.Internal("读取发现结果失败: %v", err)
	}
	return f, nil
}

// SetFindingStateTx 在事务里改一条发现的入库状态，返回改动行数
// （0 = 发现不存在或已不是 pending，调用方据此拒绝）。
func (s *Store) SetFindingStateTx(ctx context.Context, tx *sql.Tx, id, state string) (int64, error) {
	projectID, serr := requireScopedProject(ctx)
	if serr != nil {
		return 0, serr
	}
	query := `UPDATE findings SET ingest_state = ? WHERE id = ? AND ingest_state = ?`
	args := []any{state, id, FindingPending}
	if projectID != "" {
		query += ` AND project_id = ?`
		args = append(args, projectID)
	}
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return 0, fmt.Errorf("更新发现结果状态失败: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("统计发现结果改动失败: %w", err)
	}
	return n, nil
}
