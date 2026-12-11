// Package storage · 首页「安全态势趋势」的每日快照（0033，2026-10-26 批）。
//
// 口径见迁移 0033 的注释（按天 / 不回填 / 当天覆盖 / 缺行如实断档）。
// 这里是唯一的写者（RecordDashboardTrend）与唯一的读者（ListDashboardTrend）。
package storage

import (
	"context"
	"database/sql"
	"errors"
	"time"
)

// TrendDayRow 是 dashboard_trend 的一行（一天）。
type TrendDayRow struct {
	Day        string
	Assets     int64
	Vulns      int64
	HighRisk   int64
	Tasks      int64
	RecordedAt string
}

// trendDay 返回 UTC 观测日（YYYY-MM-DD）。全平台快照没有"时区归属人"，
// 统一 UTC（与库内其余时间戳同口径），不跟宿主机时区漂。
func trendDay(now time.Time) string {
	return now.UTC().Format("2006-01-02")
}

// RecordDashboardTrend 记/刷今天那行快照（INSERT OR REPLACE —— 当天重复
// 记就是覆盖，没有第二份账）。计数全部复用既有判据：
//   - 资产 / 漏洞 / 严重 / 高危：SecurityCounts（空 projectID = 全平台）；
//   - 「高风险」= 严重 + 高危：IsHighSeverity 的合并口径在它自己的注释里，
//     这里只做加法，不再定义一遍"什么算高风险"；
//   - 任务：CountTasksByStatus 求和（全部状态 —— "建了多少活"是总量口径，
//     状态分布是活动流的事，不混在这张表里）。
//
// 失败如实返回错误（调用方决定要不要喊出来）；读计数失败就不写行 ——
// 写一行半截快照比缺一行更糟。
func (s *Store) RecordDashboardTrend(ctx context.Context) error {
	sec, serr := s.SecurityCounts(ctx, "")
	if serr != nil {
		return serr
	}
	byStatus, terr := s.CountTasksByStatus(ctx, "")
	if terr != nil {
		return terr
	}
	var tasks int64
	for _, n := range byStatus {
		tasks += n
	}
	now := time.Now().UTC()
	_, err := s.writer.ExecContext(ctx, `
		INSERT OR REPLACE INTO dashboard_trend
		  (day, assets, vulns, high_risk, tasks, recorded_at)
		VALUES (?, ?, ?, ?, ?, ?)`,
		trendDay(now), sec.Assets, sec.Vulns, sec.Critics+sec.High, tasks,
		now.Format(time.RFC3339))
	if err != nil {
		return err
	}
	return nil
}

// LatestTrendDay 返回最近一行快照（begin, true）；表空返回 ("", false)。
// 「今天记过了吗」的判据用它：GetDashboardTrend 读之前自愈兜底要问。
func (s *Store) LatestTrendDay(ctx context.Context) (TrendDayRow, bool, error) {
	var row TrendDayRow
	err := s.writer.QueryRowContext(ctx, `
		SELECT day, assets, vulns, high_risk, tasks, recorded_at
		FROM dashboard_trend ORDER BY day DESC LIMIT 1`).
		Scan(&row.Day, &row.Assets, &row.Vulns, &row.HighRisk, &row.Tasks, &row.RecordedAt)
	if errors.Is(err, sql.ErrNoRows) {
		return TrendDayRow{}, false, nil // 空表不是错误
	}
	if err != nil {
		return TrendDayRow{}, false, err
	}
	return row, true, nil
}

// ListDashboardTrend 取最近 limit 天的快照（按 day **升序** —— 折线图从左
// 往右是时间前进方向）。limit<=0 用 14；上限 90（更早的以天粒度没有意义，
// 要看长趋势去导出）。
func (s *Store) ListDashboardTrend(ctx context.Context, limit int) ([]TrendDayRow, error) {
	if limit <= 0 {
		limit = 14
	}
	if limit > 90 {
		limit = 90
	}
	rows, err := s.writer.QueryContext(ctx, `
		SELECT day, assets, vulns, high_risk, tasks, recorded_at
		FROM dashboard_trend ORDER BY day DESC LIMIT ?`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]TrendDayRow, 0, limit)
	for rows.Next() {
		var row TrendDayRow
		if err := rows.Scan(&row.Day, &row.Assets, &row.Vulns, &row.HighRisk,
			&row.Tasks, &row.RecordedAt); err != nil {
			return nil, err
		}
		out = append(out, row)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	// 翻转成升序
	for i, j := 0, len(out)-1; i < j; i, j = i+1, j-1 {
		out[i], out[j] = out[j], out[i]
	}
	return out, nil
}
