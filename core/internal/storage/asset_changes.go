// 资产变化流水（0009 迁移）：台账只存现状，"上次开着这次关了"只能靠流水留证。
//
// 写入只有一条路径：UpsertAssetsTx 在沉淀资产的同一事务里记变化 ——
// 没有"手动记一条变化"的入口，也就没有漏记的口子。
// 本文件的写入助手只做 Tx 内单步写入；ListAssetChanges 供界面读。

package storage

import (
	"context"
	"database/sql"
	"fmt"
	"strings"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// AssetChangeRow 对应 asset_changes 表的一行（AssetName 由查询 JOIN 带出）。
type AssetChangeRow struct {
	ID           string
	AssetID      string
	AssetName    string // 「host:port」，JOIN assets 带出
	ProjectID    string
	ChangeType   string // added / state_changed
	BeforeValue  string // 状态代号；首次发现为空串
	AfterValue   string // 状态代号 open / closed
	SourceTaskID string
	ChangedAt    string
}

// 变化类型代号（0009 迁移注释的定案）。
const (
	AssetChangeAdded        = "added"         // 首次发现
	AssetChangeStateChanged = "state_changed" // 状态变化（open↔closed 真实转换）
)

// recordAssetChangeTx 在事务里记一条变化。仅本包内使用 ——
// 变化只能随资产沉淀产生，不设独立写入口（见文件头）。
func recordAssetChangeTx(ctx context.Context, tx *sql.Tx, assetID, projectID, changeType, before, after, taskID, changedAt string) error {
	_, err := tx.ExecContext(ctx, `
		INSERT INTO asset_changes
		  (id, asset_id, project_id, change_type, before_value, after_value,
		   source_task_id, changed_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		uuid.NewString(), assetID, projectID, changeType, before, after, taskID, changedAt)
	if err != nil {
		return fmt.Errorf("记录资产变化失败: %w", err)
	}
	return nil
}

// AssetChangeFilter 是变化流水的查询条件。
type AssetChangeFilter struct {
	ProjectID  string
	ChangeType string // added / state_changed，空 = 全部
	Limit      int
	Offset     int
}

// ListAssetChanges 返回变化流水与总数（最新变化在前）。
func (s *Store) ListAssetChanges(ctx context.Context, f AssetChangeFilter) ([]AssetChangeRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, f.ProjectID)
	if serr != nil {
		return nil, 0, serr
	}
	f.ProjectID = projectID
	where := []string{"1=1"}
	args := []any{}
	if f.ProjectID != "" {
		where = append(where, "c.project_id = ?")
		args = append(args, f.ProjectID)
	}
	if f.ChangeType != "" {
		where = append(where, "c.change_type = ?")
		args = append(args, f.ChangeType)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM asset_changes c WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计资产变化数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT c.id, c.asset_id, COALESCE(a.name, ''), c.project_id, c.change_type,
		        c.before_value, c.after_value, c.source_task_id, c.changed_at
		 FROM asset_changes c
		 LEFT JOIN assets a ON a.id = c.asset_id AND a.project_id = c.project_id
		 WHERE `+cond+` ORDER BY c.changed_at DESC LIMIT ? OFFSET ?`,
		append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询资产变化失败: %v", err)
	}
	defer rows.Close()

	out := []AssetChangeRow{}
	for rows.Next() {
		var c AssetChangeRow
		if err := rows.Scan(&c.ID, &c.AssetID, &c.AssetName, &c.ProjectID, &c.ChangeType,
			&c.BeforeValue, &c.AfterValue, &c.SourceTaskID, &c.ChangedAt); err != nil {
			return nil, 0, status.Internal("解析资产变化行失败: %v", err)
		}
		out = append(out, c)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历资产变化失败: %v", err)
	}
	return out, total, nil
}
