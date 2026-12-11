package storage

import (
	"context"

	"github.com/sagept/sagept/core/internal/status"
)

// SecurityCount 安全数据概览的四个数字（首页「安全数据概览」卡片）。
//
// 对应协议 `SecurityStats`（`proto/core/v1/dashboard.proto`）的四个字段。
// 首页用全平台口径，项目详情用单项目口径 —— **同一个结构、同一个算法**，
// 只有 `WHERE project_id = ?` 一个差别。
type SecurityCount struct {
	Assets int64
	Vulns  int64
	// Critics / High 是**分开的**两个数：严重、高危。
	//
	// ⚠️ 「高风险」= 严重 + 高危，判据只有 `IsHighSeverity` 一份。
	// 这里给的是**原始严重程度计数**，不在这里再定义一遍"什么算高风险" ——
	// 需要合并口径的调用方自己加（那才是唯一判据的用法）。
	// 之所以分开给：首页那张卡要分别显示"严重几个 / 高危几个"，
	// 合并成一个数就丢掉了信息。
	Critics int64
	High    int64
}

// SecurityCounts 统计安全数据四指标。
//
// projectID 为空 = **全平台**（首页「安全数据概览」）；
// 给了 = **那个项目**（项目详情 `GetProjectStats`）。
//
// ## 为什么两个数一次查完
//
// §6.1.3 定的是「统计数字用**一次聚合查询**取回（避免 N+1）」。
// 资产只要一条 `COUNT(*)`；漏洞按严重程度 `GROUP BY` 一次算完四个数里的三个
// —— 不为了"漏洞总数"和"严重 / 高危"各查一遍（后者的代价随漏洞量线性上涨）。
//
// ## 为什么在这里算而不是界面自己数
//
// 界面上没有资产 / 漏洞全表（列表是分页取的），自己数只能数到"当前这一页"。
// 而且严重程度的归类规则一旦在界面再写一遍就会漂移 ——
// 本项目"同一语义两处实现"已复发多次（最近一次是外部工具类型清单散在五处）。
//
// ## 0 是真的 0
//
// 库里没有资产 / 漏洞时返回**全 0 且不报错**（新装环境就是这样）。
// 界面据此显示 0 —— 那是"查过了，是 0 条"，不是"查不到"。
// ⚠️ 这一点与「项目周期 / 资产标签」那类**没有数据源**的字段不同，
// 那些字段界面显示「—」。
func (s *Store) SecurityCounts(ctx context.Context, projectID string) (SecurityCount, *status.Error) {
	var out SecurityCount

	// ---- 资产总数 ----
	assetSQL := `SELECT COUNT(*) FROM assets`
	assetArgs := []any{}
	if projectID != "" {
		assetSQL += ` WHERE project_id = ?`
		assetArgs = append(assetArgs, projectID)
	}
	if err := s.reader.QueryRowContext(ctx, assetSQL, assetArgs...).Scan(&out.Assets); err != nil {
		return out, status.Internal("统计资产总数失败: %v", err)
	}

	// ---- 漏洞：总数 + 严重 / 高危（一次分组查询） ----
	vulnSQL := `SELECT severity, COUNT(*) FROM vulns`
	vulnArgs := []any{}
	if projectID != "" {
		vulnSQL += ` WHERE project_id = ?`
		vulnArgs = append(vulnArgs, projectID)
	}
	vulnSQL += ` GROUP BY severity`

	rows, err := s.reader.QueryContext(ctx, vulnSQL, vulnArgs...)
	if err != nil {
		return out, status.Internal("统计漏洞总数失败: %v", err)
	}
	defer rows.Close()
	for rows.Next() {
		var severity string
		var n int64
		if err := rows.Scan(&severity, &n); err != nil {
			return out, status.Internal("解析漏洞统计失败: %v", err)
		}
		out.Vulns += n
		switch severity {
		case VulnSeverityCritical:
			out.Critics += n
		case VulnSeverityHigh:
			out.High += n
		}
	}
	if err := rows.Err(); err != nil {
		return out, status.Internal("统计漏洞总数失败: %v", err)
	}

	return out, nil
}
