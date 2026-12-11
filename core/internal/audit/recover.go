package audit

import (
	"context"
	"fmt"
	"time"
)

// IntentRow 是一条处于 intent 态的审计记录（自愈时需要用它去业务库找对应记录）。
type IntentRow struct {
	Seq       int64
	EventType string
	ProjectID string
	Target    string
	Detail    string
	TSUtc     string
}

// RecoverResult 是一次启动自愈的结果。
type RecoverResult struct {
	Scanned   int
	Committed int
	Aborted   int
	Failed    int
}

// BusinessProbe 是自愈时用来查业务库的回调。
//
// 为什么要回调而不是本包直接查：审计库与业务库是两个文件、两套连接，
// 本包不该知道业务表长什么样（那是 storage 的事）。
// 返回 businessRef + found 表示"业务写入确实发生了"。
type BusinessProbe func(ctx context.Context, rec IntentRow) (businessRef string, found bool, err error)

// RecoverStale 实现 §5.4.4 第 ④ 步「启动自愈」：
//
//	扫描 status='intent' 且超过 TTL（默认 5 分钟）的记录：
//	├─ 业务库存在对应记录 → 补记 committed
//	└─ 业务库不存在       → 标记 aborted
//
// 为什么必须有这一步：审计是「预写 intent」的，进程在 intent 之后、
// committed 之前崩掉时，链上会留下一条永远悬着的 intent。
// 不处理的话，用户会看到一堆"进行中"的幽灵记录。
func (l *Log) RecoverStale(ctx context.Context, ttl time.Duration, probe BusinessProbe) (RecoverResult, error) {
	var res RecoverResult
	if ttl <= 0 {
		ttl = 5 * time.Minute
	}

	deadline := time.Now().UTC().Add(-ttl).Format(time.RFC3339)

	// 先全部读进内存再处理 —— 不能在持有 rows 的同时调 Commit：
	// 审计库只有 1 条连接（单写者），持有 rows 会把这唯一连接占住，Commit 永远等不到 → 死锁。
	rows, err := l.db.QueryContext(ctx, `
		SELECT seq, event_type, COALESCE(project_id,''), COALESCE(target,''),
		       COALESCE(detail,''), ts_utc
		FROM audit_log
		WHERE status = ? AND ts_utc < ?
		ORDER BY seq ASC`, StatusIntent, deadline)
	if err != nil {
		return res, fmt.Errorf("扫描滞留 intent 失败: %w", err)
	}
	var stale []IntentRow
	for rows.Next() {
		var r IntentRow
		if err := rows.Scan(&r.Seq, &r.EventType, &r.ProjectID, &r.Target, &r.Detail, &r.TSUtc); err != nil {
			rows.Close()
			return res, fmt.Errorf("解析滞留 intent 失败: %w", err)
		}
		stale = append(stale, r)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return res, fmt.Errorf("遍历滞留 intent 失败: %w", err)
	}
	rows.Close()

	for _, r := range stale {
		res.Scanned++
		ref, found, perr := probe(ctx, r)
		if perr != nil {
			res.Failed++
			continue
		}
		if found {
			if err := l.Commit(ctx, r.Seq, ref); err != nil {
				res.Failed++
				continue
			}
			res.Committed++
			continue
		}
		if err := l.Abort(ctx, r.Seq, "启动自愈：业务库无对应记录"); err != nil {
			res.Failed++
			continue
		}
		res.Aborted++
	}
	return res, nil
}
