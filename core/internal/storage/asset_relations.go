// 资产关系链（迁移 0030，2026-10-08 关系链批）。
//
// ## 它是什么
//
// 资产之间的**有向边**：域名 → IP → 端口 → 服务，域名 → 子域名 → 技术指纹，
// 域名 / IP → 证书。「资产中心 → 资产关系」页签读的就是这张表。
//
// ## 三条纪律
//
//  1. **与资产沉淀同一事务**：边在"资产刚 upsert 完"的那一刻连上
//     （`asset_ingest.go` 与 `assets.go` 各调一次本文件的入口）——
//     要么一起入账、要么一起不入账。**不做事后补账扫描**（那会引入
//     "什么时候跑"的第二个问题）。
//  2. **两端都必须已经存在**：边按**去重键**表达，连的时候查库解析成 id；
//     对端不存在就**不连**（不提前造节点，也不记一条悬空的边）。
//  3. **不猜**：父域按**点分标签**严格匹配（`notexample.com` 不属于 `example.com`）；
//     对不上的类型不连。判据只有这一份。
//
// ## 本批不做哪几种（设计的关系枚举里有，但节点还不存在）
//
//   `url_to_web`（要「网站」资产）/ `web_to_js`（要「JS 文件」）/ `js_to_api`
//   （要 API 节点，设计划在 Phase 7）—— **不是漏了**。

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

// 关系类型代号（设计方案 §6.2.4 的关系类型枚举）。
const (
	RelationDomainToIP            = "domain_to_ip"
	RelationIPToPort              = "ip_to_port"
	RelationPortToService         = "port_to_service"
	RelationDomainToSubdomain     = "domain_to_subdomain"
	RelationSubdomainToTechnology = "subdomain_to_technology"
	RelationDomainToCert          = "domain_to_cert"
	RelationIPToCert              = "ip_to_cert"
)

// maxRelationsPerQuery 一次最多返回多少条边。
//
// ⚠️ 截断时**必须把总数透出**（`ListAssetRelations` 的 total）——
// 静默截断会让人以为"就这么点关系"。
const maxRelationsPerQuery = 500

// AssetRelationRow 关系表的一行（含两端资产的显示信息，界面直接渲染）。
type AssetRelationRow struct {
	ID           string
	ProjectID    string
	FromAssetID  string
	FromName     string // JOIN 资产表带出的显示名
	FromType     string
	ToAssetID    string
	ToName       string
	ToType       string
	RelationType string
	SourceTaskID string
	FirstSeenAt  string
	LastSeenAt   string
}

// relationHint 一条待连的边：两端用**去重键**表达。
//
// 为什么不是 id：边是在"资产刚 upsert 完"那一刻连的，那时另一端
// （甚至这一端）的 id 才刚拿到或还没拿到 —— 用键表达，连的时候再解析。
type relationHint struct {
	fromKey string
	toKey   string
	relType string
}

// normHost 主机名归一：小写 + 去末尾点（域名大小写不敏感，与去重键口径一致）。
func normHost(h string) string {
	return strings.ToLower(strings.TrimRight(strings.TrimSpace(h), "."))
}

// parentDomain 取严格意义上的父域：按**点分标签**去掉最左一段。
//
// ⚠️ 判据必须是"标签"而不是"后缀包含"：`notexample.com` **不**属于
// `example.com`（它只是字符串后缀撞上了）。这条有专门用例钉住。
// 少于 3 段不给父域 —— `example.com` 的父域是 `com`，那是顶级域、不是资产。
func parentDomain(host string) string {
	parts := strings.Split(normHost(host), ".")
	if len(parts) < 3 {
		return ""
	}
	return strings.Join(parts[1:], ".")
}

// relationsForAsset 一条刚沉淀的资产**该连出去的边**。
//
// 统一形状：`toKey` 恒为这条资产自己的键（新资产是边的终点），
// `fromKey` 按类型算出来 —— 于是每种关系都只有一行、没有第二个地方再算一遍。
//
// 只有**两端都是观测事实**才连：比如「端口 → 服务」要服务真的认出来了，
// 「域名 → 证书」要证书真的取到了。
func relationsForAsset(spec assetSpec) []relationHint {
	host := strings.TrimSpace(spec.Host)
	switch spec.Type {
	case AssetTypePort:
		// 这个口开在这个 IP 上
		return []relationHint{{
			fromKey: DedupKeyIP(host), toKey: spec.DedupKey, relType: RelationIPToPort,
		}}
	case AssetTypeService:
		// 这个服务跑在这个口上
		return []relationHint{{
			fromKey: DedupKeyPort(host, spec.Port), toKey: spec.DedupKey,
			relType: RelationPortToService,
		}}
	case AssetTypeSubdomain:
		if parent := parentDomain(host); parent != "" {
			return []relationHint{{
				fromKey: DedupKeyDomain(parent), toKey: spec.DedupKey,
				relType: RelationDomainToSubdomain,
			}}
		}
	case AssetTypeFingerprint:
		// 这个组件是在这个子域上识别到的
		return []relationHint{{
			fromKey: DedupKeySubdomain(host), toKey: spec.DedupKey,
			relType: RelationSubdomainToTechnology,
		}}
	case AssetTypeCertificate:
		// 同一张证书可能既挂在域名下、又挂在 IP 下 —— **两条边都试着连**
		// （哪条连得上取决于库里有没有那个节点，连不上就不连）
		return []relationHint{
			{fromKey: DedupKeyDomain(host), toKey: spec.DedupKey, relType: RelationDomainToCert},
			{fromKey: DedupKeyIP(host), toKey: spec.DedupKey, relType: RelationIPToCert},
		}
	}
	// 域名 / IP / URL：它们自己不连出去（域名的边来自 DNS 记录那条发现，
	// 见 `assetsFromFinding` 的 hints；URL 的 url_to_web 要「网站」资产，本批不做）
	return nil
}

// linkRelationsForAssetTx 一条资产刚沉淀完，把**与它相关的边**连上（两个方向都做）。
//
// 调用点只有两个（`upsertActiveAssetTx` 与 `UpsertAssetsTx`）——
// 两条写路径都要连，漏一条就会"有的资产有关系、有的没有"。
//
// ⚠️ 它**不是 `*Store` 的方法**：全程只用 `tx`，不用 Store 的任何状态 ——
// 而 `upsertActiveAssetTx` 是个自由函数，方法挂不上去（同族：`recordAssetChangeTx`）。
//
// ⚠️⚠️ **反向那一步是必须的，不是"事后补账"**：
//
//	`executor.finalize` 里的顺序是「先写发现（服务）→ 再写扫描结果（端口）」——
//	也就是说**服务资产先于端口资产诞生**。只做正向（新资产连已存在的对端）的话，
//	「端口 → 服务」这条边**永远连不上**。同理，"先扫端口、后做 DNS"时
//	「IP → 端口」也连不上。反向那一步把这两种顺序都补齐。
func linkRelationsForAssetTx(ctx context.Context, tx *sql.Tx,
	projectID string, spec assetSpec, taskID, now string) error {
	for _, h := range relationsForAsset(spec) {
		if _, err := linkRelationTx(ctx, tx, projectID, h.fromKey, h.toKey,
			h.relType, taskID, now); err != nil {
			return err
		}
	}
	return backLinkRelationsTx(ctx, tx, projectID, spec, taskID, now)
}

// relationChild 反向补边时"要找的已存在子资产"的判据。
type relationChild struct {
	assetType string // 子资产的类型
	relType   string // 连成什么关系
	withPort  bool   // 还要端口相等（服务是按 host + port 定位的）
	byParent  bool   // 按**父域**判（子域名）：候选要过 `parentDomain` 严格校验
}

// relationChildrenFor 新资产是"父"的时候，该回头找哪些已存在的"子"。
//
// 与 `relationsForAsset` 合起来才完整：每种资产既可能是边的起点，也可能是终点。
func relationChildrenFor(spec assetSpec) []relationChild {
	switch spec.Type {
	case AssetTypeDomain:
		return []relationChild{
			{assetType: AssetTypeSubdomain, relType: RelationDomainToSubdomain, byParent: true},
			{assetType: AssetTypeCertificate, relType: RelationDomainToCert},
		}
	case AssetTypeIP:
		return []relationChild{
			{assetType: AssetTypePort, relType: RelationIPToPort},
			{assetType: AssetTypeCertificate, relType: RelationIPToCert},
		}
	case AssetTypePort:
		return []relationChild{
			{assetType: AssetTypeService, relType: RelationPortToService, withPort: true},
		}
	case AssetTypeSubdomain:
		return []relationChild{
			{assetType: AssetTypeFingerprint, relType: RelationSubdomainToTechnology},
		}
	}
	return nil
}

// relationCandidate 一条候选子资产（只需要判据用到的三样）。
type relationCandidate struct {
	key  string
	host string
	port int
}

// relationCandidatesTx 找"可能连得上的子资产"：**同主机**的该类型资产。
//
// ⚠️ 查询里的 `host = ? OR host LIKE '%.<host>'` **只是预筛**，不是判据 ——
// `LIKE` 对含 `_` / `%` 的域名会多匹配（`_` 是 LIKE 的单字符通配符），
// 所以**判据在 Go 里**（`candidateMatches`：子域名过 `parentDomain` 严格校验，
// 其余必须 `host` 完全相等）。预筛只会"多"、不会"少"，所以**不会漏边**。
func relationCandidatesTx(ctx context.Context, tx *sql.Tx,
	projectID, assetType, host string) ([]relationCandidate, error) {
	rows, err := tx.QueryContext(ctx, `
		SELECT dedup_key, host, port FROM assets
		 WHERE project_id = ? AND type = ? AND (host = ? OR host LIKE ?)`,
		projectID, assetType, host, "%."+host)
	if err != nil {
		return nil, fmt.Errorf("查询关系候选失败: %w", err)
	}
	defer rows.Close()

	out := []relationCandidate{}
	for rows.Next() {
		var c relationCandidate
		if err := rows.Scan(&c.key, &c.host, &c.port); err != nil {
			return nil, fmt.Errorf("解析关系候选失败: %w", err)
		}
		out = append(out, c)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("遍历关系候选失败: %w", err)
	}
	return out, nil
}

// candidateMatches 候选**真的是**这个父资产的子吗（判据只有这一份）。
func candidateMatches(ch relationChild, c relationCandidate, parent assetSpec) bool {
	if ch.byParent {
		// 子域名的父域必须**严格**对得上（点分标签），不是后缀包含
		return parentDomain(c.host) == normHost(parent.Host)
	}
	if normHost(c.host) != normHost(parent.Host) {
		return false
	}
	if ch.withPort {
		return c.port == parent.Port
	}
	return true
}

// backLinkRelationsTx 反向补边：新资产是"父"时，把**已经存在的**"子"连过来。
func backLinkRelationsTx(ctx context.Context, tx *sql.Tx,
	projectID string, spec assetSpec, taskID, now string) error {
	children := relationChildrenFor(spec)
	if len(children) == 0 {
		return nil
	}
	host := strings.TrimSpace(spec.Host)
	for _, ch := range children {
		cands, err := relationCandidatesTx(ctx, tx, projectID, ch.assetType, host)
		if err != nil {
			return err
		}
		for _, c := range cands {
			if !candidateMatches(ch, c, spec) {
				continue
			}
			if _, err := linkRelationTx(ctx, tx, projectID, spec.DedupKey, c.key,
				ch.relType, taskID, now); err != nil {
				return err
			}
		}
	}
	return nil
}

// relationHintsFromFinding 一条发现**自己同时说明的两个资产**之间的关系。
//
// 为什么单独一条路（不走 `relationsForAsset`）：那边推导的是"新资产 → 已存在的对端"，
// 而这里的两端**都是这条发现自己产出的**，谈不上谁是"对端"。
//
// 目前只有一种：一条 DNS 记录同时说明「这个域名存在」与「它解析到这个地址」
// —— **域名 → IP 就是这么来的**（设计 §6.2.4 关系链的第一个环）。
func relationHintsFromFinding(f FindingRow, specs []assetSpec) []relationHint {
	if f.FindingType != FindingTypeDnsRecord || len(specs) < 2 {
		return nil
	}
	var domainKey, ipKey string
	for _, s := range specs {
		switch s.Type {
		case AssetTypeDomain:
			domainKey = s.DedupKey
		case AssetTypeIP:
			ipKey = s.DedupKey
		}
	}
	if domainKey == "" || ipKey == "" {
		return nil
	}
	return []relationHint{{fromKey: domainKey, toKey: ipKey, relType: RelationDomainToIP}}
}

// linkRelationTx 在事务里连一条边，返回是否新建。
//
// 两端**都必须已经存在**：按去重键查不到就不连（不造节点、不记悬空边）。
// 已存在同一对同类型的边时只刷新 `last_seen_at` / 来源任务 ——
// **重扫不堆重复的边**（`first_seen_at` 不动："首次连上"是历史事实）。
func linkRelationTx(ctx context.Context, tx *sql.Tx,
	projectID, fromKey, toKey, relType, taskID, now string) (bool, error) {
	fromID, ok, err := assetIDByKeyTx(ctx, tx, projectID, fromKey)
	if err != nil {
		return false, err
	}
	if !ok {
		return false, nil
	}
	toID, ok, err := assetIDByKeyTx(ctx, tx, projectID, toKey)
	if err != nil {
		return false, err
	}
	if !ok {
		return false, nil
	}
	if fromID == toID {
		return false, nil // 防呆：自环不是关系
	}

	var existing string
	qerr := tx.QueryRowContext(ctx, `
		SELECT id FROM asset_relations
		 WHERE project_id = ? AND from_asset_id = ? AND to_asset_id = ? AND relation_type = ?`,
		projectID, fromID, toID, relType).Scan(&existing)
	if qerr != nil && !errors.Is(qerr, sql.ErrNoRows) {
		return false, fmt.Errorf("查询已有关系失败: %w", qerr)
	}
	if qerr == nil {
		if _, err := tx.ExecContext(ctx, `
			UPDATE asset_relations SET last_seen_at = ?, source_task_id = ?
			 WHERE id = ?`, now, taskID, existing); err != nil {
			return false, fmt.Errorf("刷新关系失败: %w", err)
		}
		return false, nil
	}

	if _, err := tx.ExecContext(ctx, `
		INSERT INTO asset_relations
		  (id, project_id, from_asset_id, to_asset_id, relation_type,
		   source_task_id, first_seen_at, last_seen_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		uuid.NewString(), projectID, fromID, toID, relType, taskID, now, now,
	); err != nil {
		return false, fmt.Errorf("写入关系失败: %w", err)
	}
	return true, nil
}

// assetIDByKeyTx 按去重键查资产 id（查不到返回 ok=false，不是错误）。
func assetIDByKeyTx(ctx context.Context, tx *sql.Tx, projectID, dedupKey string) (string, bool, error) {
	var id string
	err := tx.QueryRowContext(ctx,
		`SELECT id FROM assets WHERE project_id = ? AND dedup_key = ?`,
		projectID, dedupKey).Scan(&id)
	if errors.Is(err, sql.ErrNoRows) {
		return "", false, nil
	}
	if err != nil {
		return "", false, fmt.Errorf("按去重键查资产失败: %w", err)
	}
	return id, true, nil
}

// ListAssetRelations 列出资产关系（两端带显示名，供界面直接渲染）。
// `projectID` 为空 = 全部项目（与 `ListAssets` 同一口径）。
//
// 返回 (关系, 总数, 错误)。**截断时总数仍然如实**：界面据此写
// 「共 N 条，本页显示 M 条」，不做静默截断。
func (s *Store) ListAssetRelations(ctx context.Context, projectID string) ([]AssetRelationRow, int64, *status.Error) {
	projectID, serr := scopeProjectID(ctx, projectID)
	if serr != nil {
		return nil, 0, serr
	}
	// ⚠️ 条件里**自带表别名 `r.`**，而两处 SQL 都写 `WHERE ` + 这个串（**不再自己加前缀**）——
	//    两边都要带上 `FROM asset_relations r` 的别名，否则 `r.project_id` 解析不了。
	//    本批踩到的形态是反过来：主查询硬编码了 `r.` 前缀、条件却给了裸 `1=1`
	//    → 拼成 `WHERE r.1=1`，**SQL 直接报错**，表现是"**不带项目筛时一条都查不到**"
	//    （带项目筛 4 条、不带筛 0 条，端到端当场咬到）。
	where, args := "1=1", []any{}
	if projectID != "" {
		where, args = "r.project_id = ?", []any{projectID}
	}

	var total int64
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM asset_relations r WHERE `+where, args...).Scan(&total); err != nil {
		return nil, 0, status.Internal("统计资产关系失败: %v", err)
	}

	rows, err := s.reader.QueryContext(ctx, `
		SELECT r.id, r.project_id,
		       r.from_asset_id, fa.name, fa.type,
		       r.to_asset_id,   ta.name, ta.type,
		       r.relation_type, r.source_task_id, r.first_seen_at, r.last_seen_at
		  FROM asset_relations r
		  JOIN assets fa ON fa.id = r.from_asset_id AND fa.project_id = r.project_id
		  JOIN assets ta ON ta.id = r.to_asset_id AND ta.project_id = r.project_id
		 WHERE `+where+`
		 ORDER BY r.relation_type, fa.name, ta.name
		 LIMIT ?`, append(args, maxRelationsPerQuery)...)
	if err != nil {
		return nil, 0, status.Internal("查询资产关系失败: %v", err)
	}
	defer rows.Close()

	out := []AssetRelationRow{}
	for rows.Next() {
		var r AssetRelationRow
		if err := rows.Scan(&r.ID, &r.ProjectID,
			&r.FromAssetID, &r.FromName, &r.FromType,
			&r.ToAssetID, &r.ToName, &r.ToType,
			&r.RelationType, &r.SourceTaskID, &r.FirstSeenAt, &r.LastSeenAt); err != nil {
			return nil, 0, status.Internal("解析资产关系行失败: %v", err)
		}
		out = append(out, r)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, status.Internal("遍历资产关系失败: %v", err)
	}
	return out, total, nil
}
