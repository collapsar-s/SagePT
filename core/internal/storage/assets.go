// 资产入库第一批的存储：assets 表（执行器扫描收尾时自动沉淀）。
//
// 与 execution.go 的分工：扫描结果存**历史**（每次探测尝试一行，聚合会丢证据），
// 资产表存**现状**（一个「项目+IP+端口」一行，重扫刷新）。两者在执行器收尾的
// **同一事务**里写入 —— 资产要么跟着这次扫描一起入账，要么一起不入账。
//
// 审计边界：本文件的写入方法只做 **Tx 内的单步写入**，三段式审计的
// intent / commit 由调用方（executor）编排 —— 与 task.go / execution.go 的
// 既有分工一致。资产业务没有独立的界面写入口（第一批连"手动入库"都没有），
// 唯一的写入来源就是执行器收尾。

package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

// AssetRow 对应 assets 表的一行。
type AssetRow struct {
	ID           string
	ProjectID    string
	Host         string
	Port         int // 没有端口语义的类型恒为 0（不再靠它去重）
	Type         string
	Name         string // 台账的资产名称列
	Value        string // 资产本身的值（域名 / IP / 指纹名 …）
	DedupKey     string // 按类型分派的去重键（见下方 DedupKey* 函数）
	State        string // open=活跃 / closed=不活跃
	Risk         string
	Tags         string
	SourceTaskID string
	FirstSeenAt  string // RFC 3339 UTC
	LastSeenAt   string // RFC 3339 UTC
}

// ------------------------------------------------------------------ 去重键
//
// 设计 §5.9.2「去重键按类型分派」的落点：**每种类型自己决定键长什么样** ——
// 不能图省事对所有权重做小写化，那会破坏区分大小写的类型（js 路径、证书哈希）。
//
// ⚠️ 这里是键的**唯一出处**：写入路径一律调这些函数，不许在别处拼字符串。
// ⚠️ 与迁移 `0029` 回填的 SQL 口径**必须逐字一致**
//
//	（`'port|' || host || '|' || port`、`'subdomain|' || lower(host)`）——
//	对不上，旧数据与新写入就会变成两条记录。
//
// 键格式（`|` 分隔，前缀是类型槽）：
//
//	port|<host>|<port> · subdomain|<host> · domain|<域名> · ip|<IP>
func DedupKeyPort(host string, port int) string {
	return "port|" + strings.TrimSpace(host) + "|" + strconv.Itoa(port)
}

// DedupKeySubdomain 子域名：小写（域名大小写不敏感）。
func DedupKeySubdomain(host string) string {
	return "subdomain|" + strings.ToLower(strings.TrimSpace(host))
}

// DedupKeyDomain 域名：小写 + 去末尾点（设计 §5.9.2 的 domain 口径）。
//
// ⚠️ 那条口径里还有一步 **punycode 归一化**（`例子.中国` 与
// `xn--fsqu00a.xn--fiqs8s` 是同一条），**本批没做** —— 它要引入
// `golang.org/x/net/idna` 这个新依赖，而当前域名的来源是 DNS 解析结果
// （链路里已经是 ASCII）。这是"零新外部依赖"与"口径完整"之间的一次
// 有意取舍，已写进交付说明的「如实划界」。
func DedupKeyDomain(name string) string {
	return "domain|" + strings.ToLower(strings.TrimRight(strings.TrimSpace(name), "."))
}

// DedupKeyIP 存活主机：原样保留（IPv6 归一化由调用方负责 —— SQL 里做不了
// 可靠的 IPv6 归一化，见交付说明的「如实划界」）。
func DedupKeyIP(ip string) string {
	return "ip|" + strings.TrimSpace(ip)
}

// UpsertAssetsTx 在事务里把一批扫描结果沉淀为资产（P0-3 定案：更新，不新增）。
//
//   - open   → 没有则新建（first_seen=now），已有则回到活跃并刷新
//     last_seen / 来源任务（first_seen 不动 —— "首次发现"是历史事实）；
//   - closed → 只把**已有**记录标成「不活跃」，不新建：
//     没开过门的口不进资产，关了门的口保留档案不删除；
//   - filtered（无响应）→ 不动：说不清开还是关，不能凭"没回应"改账。
//
// 变化记录（0009 起）随本事务同步落账：**真实转换**才记 —— 首次入账记
// added，open↔closed 记 state_changed；重扫刷新（open→open）与关门后
// 反复扫（closed→closed）不记，否则每扫一次堆一条"没变化的变化"。
//
// 返回实际写入的行数（新建 + 更新），供调用方核对。
func (s *Store) UpsertAssetsTx(ctx context.Context, tx *sql.Tx, taskID string, results []ScanResultRow) (int, error) {
	var scopedProject string
	if resolved, ok := projectscope.FromContext(ctx); ok {
		if resolved.Class == projectscope.ClassPlatform {
			return 0, status.PlatformScopeRejected("平台上下文不能写入项目资产")
		}
		scopedProject = resolved.ProjectID
	}
	now := time.Now().UTC().Format(time.RFC3339)
	touched := 0
	taskProject := ""
	if len(results) > 0 && taskID != "" {
		err := tx.QueryRowContext(ctx,
			`SELECT project_id FROM tasks WHERE id = ?`, taskID).Scan(&taskProject)
		if errors.Is(err, sql.ErrNoRows) {
			return 0, status.ProjectObjectNotFound("当前项目内不存在")
		}
		if err != nil {
			return 0, fmt.Errorf("校验资产业务来源失败: %w", err)
		}
	}
	for _, r := range results {
		if scopedProject != "" {
			if r.ProjectID != "" && r.ProjectID != scopedProject {
				return touched, status.ProjectObjectNotFound("当前项目内不存在")
			}
			r.ProjectID = scopedProject
		}
		if strings.TrimSpace(r.ProjectID) == "" {
			return touched, status.InvalidArgument("资产结果缺少项目归属")
		}
		if taskID != "" && taskProject != r.ProjectID {
			return touched, status.ProjectObjectNotFound("当前项目内不存在")
		}
		switch r.State {
		case "open":
			// 先查现状再动账：变化记录需要"之前是什么"，而 ON CONFLICT
			// 一条语句做完就不知道旧值了。单写者 + 本事务内，无并发窗口。
			key := DedupKeyPort(r.Host, r.Port)
			var assetID, prevState string
			qerr := tx.QueryRowContext(ctx,
				`SELECT id, state FROM assets WHERE project_id = ? AND dedup_key = ?`,
				r.ProjectID, key).Scan(&assetID, &prevState)
			existed := qerr == nil
			if qerr != nil && !errors.Is(qerr, sql.ErrNoRows) {
				return touched, fmt.Errorf("查询已有资产失败: %w", qerr)
			}

			if !existed {
				assetID = uuid.NewString()
			}
			res, err := tx.ExecContext(ctx, `
				INSERT INTO assets
				  (id, project_id, host, port, type, name, value, dedup_key, state, risk, tags,
				   source_task_id, first_seen_at, last_seen_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', '', '', ?, ?, ?)
				ON CONFLICT(project_id, dedup_key) DO UPDATE SET
				  state = 'open',
				  source_task_id = excluded.source_task_id,
				  last_seen_at = excluded.last_seen_at`,
				assetID, r.ProjectID, r.Host, r.Port, AssetTypePort,
				assetName(r.Host, r.Port), assetName(r.Host, r.Port), key, taskID, now, now,
			)
			if err != nil {
				return touched, fmt.Errorf("沉淀资产失败: %w", err)
			}
			touched += affected(res)

			switch {
			case !existed:
				if err := recordAssetChangeTx(ctx, tx, assetID, r.ProjectID,
					AssetChangeAdded, "", "open", taskID, now); err != nil {
					return touched, err
				}
			case prevState == "closed":
				// 重新活跃也是真实转换（不活跃 → 活跃），要留痕
				if err := recordAssetChangeTx(ctx, tx, assetID, r.ProjectID,
					AssetChangeStateChanged, "closed", "open", taskID, now); err != nil {
					return touched, err
				}
			}
			// ★ 2026-10-26「关系链补根」批：**先把这个口的根节点建出来**。
			//
			// 为什么：`relationsForAsset` 给「端口」算的起点键恒为 `ip|host`
			// （`DedupKeyIP`），对端不存在时 `linkRelationTx` 静默跳过 ——
			// 于是"只扫端口、没先做存活探测"的场景下，关系页**整页空白**，
			// 看起来像这个功能没做（实测就是这么发现的）。
			//
			// ⚠️ **只在 host 是 IP 字面量时补**。域名目标手里**没有它的 IP**
			//    （解析是网络动作，不能塞进写库事务），硬连一条边就是编造关系；
			//    「域名 → IP」那条边由 DNS 记录任务负责 —— 那条链本来就是通的。
			//    子域名不在这里造：它的入库口径是**人工确认**（枚举推测 ≠ 观测事实）。
			if net.ParseIP(strings.TrimSpace(r.Host)) != nil {
				_, ipCreated, ierr := upsertActiveAssetTx(ctx, tx, taskID, r.ProjectID, assetSpec{
					Host: r.Host, Type: AssetTypeIP, Name: r.Host, Value: r.Host,
					DedupKey: DedupKeyIP(r.Host),
				}, now)
				if ierr != nil {
					return touched, ierr
				}
				if ipCreated {
					touched++ // 新资产就是新资产，台账条数如实加一
				}
			}
			// 关系链（2026-10-08）：这个口开在这个 IP 上 —— 与资产沉淀**同一事务**。
			// 对端（IP 资产）不存在就不连，不提前造节点。
			if err := linkRelationsForAssetTx(ctx, tx, r.ProjectID, assetSpec{
				Host: r.Host, Port: r.Port, Type: AssetTypePort, DedupKey: key,
			}, taskID, now); err != nil {
				return touched, err
			}
		case "closed":
			key := DedupKeyPort(r.Host, r.Port)
			var assetID, prevState string
			qerr := tx.QueryRowContext(ctx,
				`SELECT id, state FROM assets WHERE project_id = ? AND dedup_key = ?`,
				r.ProjectID, key).Scan(&assetID, &prevState)
			existed := qerr == nil
			if qerr != nil && !errors.Is(qerr, sql.ErrNoRows) {
				return touched, fmt.Errorf("查询已有资产失败: %w", qerr)
			}
			if !existed {
				// 没开过门的口不进资产，也就没有"变化"可言
				continue
			}

			res, err := tx.ExecContext(ctx, `
				UPDATE assets SET state = 'closed', source_task_id = ?, last_seen_at = ?
				WHERE project_id = ? AND dedup_key = ?`,
				taskID, now, r.ProjectID, key,
			)
			if err != nil {
				return touched, fmt.Errorf("标记资产不活跃失败: %w", err)
			}
			touched += affected(res)

			if prevState == "open" {
				// 只有活跃 → 不活跃是真实转换；已是不活跃再扫只刷新时间
				if err := recordAssetChangeTx(ctx, tx, assetID, r.ProjectID,
					AssetChangeStateChanged, "open", "closed", taskID, now); err != nil {
					return touched, err
				}
			}
		}
	}
	return touched, nil
}

// AssetTypeSubdomain 是人工确认的子域名资产（发现收尾批次起有此类型）。
// 子域名不因扫描自动入库，只因人工确认入库（所有者 2026-09-19 批准「确认后进资产」）——
// AssetTypePort 端口类资产。
//
// ⚠️ 它原先**没有常量** —— 类型名是写死在 `UpsertAssetsTx` 的 INSERT 里的
// SQL 字面量 `'端口'`（其余类型都走 Go 常量）。2026-10-08 关系链批需要按类型
// 分派连边（`asset_relations.go` 的 `relationsForAsset`），这才有了常量；
// 顺手把那条 SQL 也改成占位符 —— **一条语义只留一处**（原先的登记见
// `待办与未接入.md` §二.84）。
const AssetTypePort = "端口"

// AssetTypeSubdomain 子域名类资产（**人工确认**入库 —— 判据是「枚举推测 vs 直接观测」，
// 见 `asset_ingest.go` 的文件头）。
// 它没有端口语义，`port` 列恒为 0；去重靠 `dedup_key`（`subdomain|<host>`），
// **不再依赖 port**（2026-10-02 迁移 0029 起）。
const AssetTypeSubdomain = "子域名"

// IngestSubdomainAssetTx 在事务里把确认的子域名沉淀为一条资产。
// 与 UpsertAssetsTx 同一套记账纪律：先查现状再动账，只有真实转换
// （新建 / closed → open）才记流水；已是活跃的同名子域名只刷新时间。
// 返回资产 id 与本次是否新入库。
func (s *Store) IngestSubdomainAssetTx(ctx context.Context, tx *sql.Tx, taskID, projectID, host string) (string, bool, error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return "", false, serr
	}
	now := time.Now().UTC().Format(time.RFC3339)
	// 与「发现结果沉淀」共用同一套 upsert（asset_ingest.go）——
	// 两者的语义完全相同（发现即活跃、真实转换才记流水），没有理由写两遍。
	return upsertActiveAssetTx(ctx, tx, taskID, projectID, assetSpec{
		Host: host, Type: AssetTypeSubdomain, Name: host, Value: host,
		DedupKey: DedupKeySubdomain(host),
	}, now)
}

// AssetFilter 是资产列表的查询条件。
type AssetFilter struct {
	ProjectID string
	State     string // open / closed，空 = 全部
	Keyword   string
	Limit     int
	Offset    int
}

// ListAssets 返回符合条件的资产与总数（按主机、端口排序，展示稳定）。
func (s *Store) ListAssets(ctx context.Context, f AssetFilter) ([]AssetRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, f.ProjectID)
	if serr != nil {
		return nil, 0, serr
	}
	f.ProjectID = projectID
	where := []string{"1=1"}
	args := []any{}
	if f.ProjectID != "" {
		where = append(where, "project_id = ?")
		args = append(args, f.ProjectID)
	}
	if f.State != "" {
		where = append(where, "state = ?")
		args = append(args, f.State)
	}
	if kw := strings.TrimSpace(f.Keyword); kw != "" {
		where = append(where, "(name LIKE ? OR host LIKE ? OR id LIKE ?)")
		like := "%" + kw + "%"
		args = append(args, like, like, like)
	}
	cond := strings.Join(where, " AND ")

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		"SELECT COUNT(*) FROM assets WHERE "+cond, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计资产数失败: %v", err)
	}

	limit := f.Limit
	if limit <= 0 || limit > 200 {
		limit = 50
	}
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, project_id, host, port, type, name, value, dedup_key, state, risk, tags,
		        source_task_id, first_seen_at, last_seen_at
		 FROM assets WHERE `+cond+` ORDER BY host, port LIMIT ? OFFSET ?`,
		append(args, limit, f.Offset)...)
	if err != nil {
		return nil, 0, status.Internal("查询资产列表失败: %v", err)
	}
	defer rows.Close()

	out := []AssetRow{}
	for rows.Next() {
		var a AssetRow
		if err := rows.Scan(&a.ID, &a.ProjectID, &a.Host, &a.Port, &a.Type, &a.Name,
			&a.Value, &a.DedupKey, &a.State, &a.Risk, &a.Tags, &a.SourceTaskID,
			&a.FirstSeenAt, &a.LastSeenAt); err != nil {
			return nil, 0, status.Internal("解析资产行失败: %v", err)
		}
		out = append(out, a)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历资产列表失败: %v", err)
	}
	return out, total, nil
}

// ------------------------------------------------------------------ 内部

func assetName(host string, port int) string {
	return fmt.Sprintf("%s:%d", host, port)
}

func affected(res sql.Result) int {
	n, err := res.RowsAffected()
	if err != nil {
		return 0
	}
	return int(n)
}
