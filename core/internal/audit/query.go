// 审计链的读取路径。
//
// 为什么不放在 storage 包里：审计链住在**独立的 audit.db**（§7.1 三库一目录），
// 它的连接、串行写入与启动自愈都由本包持有。让 storage 去读 audit.db，等于把
// "审计库坏了不影响业务"这条设计意图的边界抹掉 —— 那正是 §7.1 分库的理由之一。
package audit

import (
	"context"
	"strings"

	"github.com/sagept/sagept/core/internal/status"
)

// chainMachinery 是**不作为一次业务操作展示**的事件类型。
//
// 来源：§5.4.4 三段式第 ③ 步 —— 在把 intent 原地更新为 committed 之外，
// 还会"追加一条 `audit_committed` 事件形成二级链"；`audit_aborted` 同理；
// `clock_skew_detected` 是链自身的时间线提示（§5.4.5）。
//
// 三者都是链的内部结构，不是使用者的操作。不过滤的表现是：界面上每次操作
// 显示成两行（业务那行 + 一条 `audit_committed`），看起来像重复记录。
// **信息一条不少**：intent 那条记录本身已被原地更新为最终状态。
var chainMachinery = []string{EventCommitted, EventAborted, EventClockSkew}

// maxQueryLimit 是单次查询的条数上限。
// 审计记录只增不减，不设上限等于允许一次调用把整条链拉进内存。
const maxQueryLimit = 200

// defaultQueryLimit 是调用方没给 page_size 时的默认值。
const defaultQueryLimit = 50

// QueryFilter 是审计记录的查询条件。
//
// 三个过滤字段都是**空串 = 不过滤**，可以任意组合。这样同一个方法既服务
// "按项目翻账"（项目详情·操作记录），也服务"全局检索"（系统设置·日志，
// 设计方案 D-23 / C-14）—— 两边的查询计划完全一样，拆成两个方法只会多出
// 一份要同步的语义。
type QueryFilter struct {
	ProjectID string // 空 = 不按项目过滤
	Actor     string // 空 = 不按操作者过滤（user / system / …）
	EventType string // 空 = 不按事件类型过滤（核心写入的原样字符串，含 `_intent`）
	Limit     int    // <=0 或 >maxQueryLimit 时取默认值 / 上限
	Offset    int
}

// QueryRecord 是一条审计记录的读取投影。
//
// 比写入用的 Record 多两个字段（status / business_ref：不参与哈希，只在三态与
// 业务关联上有意义），少两个（prev_hash / record_hash：链的内部结构，
// 只在 §5.4.5 完整性校验时有意义）。**故意不暴露哈希**：暴露了就会诱使
// 调用方自己去"校验"链，而校验只有一份实现（VerifyChain）。
type QueryRecord struct {
	Seq         int64
	EventType   string
	Actor       string
	Source      string
	ProjectID   string
	Target      string
	Detail      string
	TSUtc       string
	Status      string
	BusinessRef string
}

// QueryRecords 按条件翻审计账，按 seq **倒序**（最新在前）返回，并给出符合条件总数。
//
// 只读：本函数不发任何写语句，也不参与链的推进。审计记录的唯一产生路径是
// Begin / Commit / Abort（以及 Append），都走写入协程。
func (l *Log) QueryRecords(ctx context.Context, f QueryFilter) ([]QueryRecord, int64, *status.Error) {
	where := []string{"event_type NOT IN (" + placeholders(len(chainMachinery)) + ")"}
	args := make([]any, 0, len(chainMachinery)+3)
	for _, t := range chainMachinery {
		args = append(args, t)
	}
	if f.ProjectID != "" {
		where = append(where, "project_id = ?")
		args = append(args, f.ProjectID)
	}
	// actor / event_type 都是**精确匹配**：给一个库里不存在的取值就返回 0 条，
	// 而不是"忽略这个条件"——忽略会让界面上的筛选器看起来失效（筛了却全量返回），
	// 那种"看起来没坏"的行为比空结果更难查。
	if f.Actor != "" {
		where = append(where, "actor = ?")
		args = append(args, f.Actor)
	}
	if f.EventType != "" {
		where = append(where, "event_type = ?")
		args = append(args, f.EventType)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := l.db.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM audit_log WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计审计记录数失败: %v", err)
	}

	limit := clampLimit(f.Limit)
	offset := f.Offset
	if offset < 0 {
		offset = 0
	}

	// COALESCE 而不是直接 Scan：project_id / target / detail / business_ref 可为 NULL
	// （见 log.go 的 nullable()）。显式归一成空串，读出来的是确定的形状。
	rows, err := l.db.QueryContext(ctx,
		`SELECT seq, event_type, actor, source,
		        COALESCE(project_id, ''), COALESCE(target, ''), COALESCE(detail, ''),
		        ts_utc, status, COALESCE(business_ref, '')
		 FROM audit_log WHERE `+cond+` ORDER BY seq DESC LIMIT ? OFFSET ?`,
		append(args, limit, offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询审计记录失败: %v", err)
	}
	defer rows.Close()

	out := make([]QueryRecord, 0, limit)
	for rows.Next() {
		var r QueryRecord
		if err := rows.Scan(&r.Seq, &r.EventType, &r.Actor, &r.Source,
			&r.ProjectID, &r.Target, &r.Detail, &r.TSUtc, &r.Status, &r.BusinessRef); err != nil {
			return nil, 0, status.Internal("解析审计记录失败: %v", err)
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("读取审计记录失败: %v", err)
	}
	return out, total, nil
}

// clampLimit 把调用方给的条数夹到 [默认值, 上限] 之间。
// 抽成函数是为了能被单测直接覆盖 —— 上限保护不该只能靠"造 200 条记录"来验。
func clampLimit(n int) int {
	if n <= 0 {
		return defaultQueryLimit
	}
	if n > maxQueryLimit {
		return maxQueryLimit
	}
	return n
}

// placeholders 生成 "?,?,?" 这种占位串。
func placeholders(n int) string {
	if n <= 0 {
		return ""
	}
	return strings.TrimSuffix(strings.Repeat("?,", n), ",")
}
