// 资产关系链的用例（2026-10-08 关系链批）。
//
// 重点验三件事：**父域按点分标签严格匹配**、**两端都在库里才连**、
// **重扫不堆重复的边**。
package storage

import (
	"context"
	"database/sql"
	"testing"
)

// 父域按**点分标签**去掉最左一段 —— 不是"后缀包含"。
func TestParentDomainIsLabelStrict(t *testing.T) {
	cases := map[string]string{
		"a.example.com":   "example.com",
		"a.b.example.com": "b.example.com",
		"A.Example.COM.":  "example.com", // 大小写与末尾点都归一
		"notexample.com":  "",            // 两段，父域是 com —— 不是资产
		"example.com":     "",            // 同上
		"com":             "",
		"":                "",
	}
	for host, want := range cases {
		if got := parentDomain(host); got != want {
			t.Errorf("parentDomain(%q) = %q，应为 %q", host, got, want)
		}
	}
}

// ★ 严格匹配的**行为面**：`notexample.com` 与 `example.com` **两个资产都在库里**时，
// 它们之间**不该**有 `domain_to_subdomain` 边 —— 只是字符串后缀撞上了。
//
// ⚠️ 这条必须**成对**验：只验"notexample.com 不连"挡不住"什么都不连"，
// 所以同一用例里 `a.example.com` 必须**连上**。
func TestSubdomainLinkIsLabelStrict(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "严格匹配项目")
	tk := mustTask(t, s, p.ID, "example.com")

	// ⚠️ **顺序很关键**：先建子域名、后建域名资产 —— 这样才会走到
	//    "域名资产的反向补边"那条路（本批反向对照当场证明：反过来写的话，
	//    域名先于子域名存在，反向补边根本不会跑，这条用例就变成了空转）。
	for _, host := range []string{"a.example.com", "www.notexample.com", "a.b.example.com"} {
		if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			_, _, werr := s.IngestSubdomainAssetTx(ctx, tx, tk.ID, p.ID, host)
			return werr
		}); err != nil {
			t.Fatalf("沉淀子域名 %s 失败: %v", host, err)
		}
	}
	// 域名资产：由 DNS 记录产出（`example.com` / `notexample.com` / `b.example.com`）
	ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeDnsRecord, "A 1.1.1.1", "example.com"),
		findingOf(p.ID, FindingTypeDnsRecord, "A 2.2.2.2", "notexample.com"),
		findingOf(p.ID, FindingTypeDnsRecord, "A 3.3.3.3", "b.example.com"),
	})

	rels, _, serr := s.ListAssetRelations(ctx, p.ID)
	if serr != nil {
		t.Fatalf("读关系失败: %v", serr)
	}
	// ⚠️ 断言必须**成对**（边的两端都要看）：只看"子域端有没有边"会把
	//    "连到了**正确的**父域"误判成"连错了" —— 本批第一版就是这么写的，
	//    被这条用例自己咬出来（`www.notexample.com` 确实有边，但父域是
	//    `notexample.com` 而不是 `example.com`，**那是对的**）。
	edges := map[string]bool{} // "父→子"
	for _, r := range rels {
		if r.RelationType == RelationDomainToSubdomain {
			edges[r.FromName+"→"+r.ToName] = true
		}
	}
	if !edges["example.com→a.example.com"] {
		t.Errorf("`a.example.com` 应连到 `example.com` —— 现有边：%v", edges)
	}
	if !edges["notexample.com→www.notexample.com"] {
		t.Errorf("`www.notexample.com` 应连到它**真正的**父域 `notexample.com` —— 现有边：%v", edges)
	}
	if edges["example.com→www.notexample.com"] {
		t.Error("`www.notexample.com` **不**是 `example.com` 的子域（只是字符串后缀撞上了）")
	}
	// ★ 孙域：`a.b.example.com` 的父域是 `b.example.com`，**不是** `example.com`。
	//   ⚠️ 这条才是真正需要"点分标签严格校验"的形态：预筛（`LIKE '%.example.com'`）
	//   会把孙域也捞进来，只有严格校验才挡得住 —— 少了它，孙域会被连到祖父域上。
	if !edges["b.example.com→a.b.example.com"] {
		t.Errorf("`a.b.example.com` 应连到 `b.example.com` —— 现有边：%v", edges)
	}
	if edges["example.com→a.b.example.com"] {
		t.Error("`a.b.example.com` 是**孙域**，不该连到祖父域 `example.com`（点分标签严格匹配）")
	}
}

// 每种资产类型**该连什么边**，一张表说清（`toKey` 恒为资产自己的键）。
func TestRelationsForAssetByType(t *testing.T) {
	cases := []struct {
		name  string
		spec  assetSpec
		wants []string // "relType|fromKey"
	}{
		{
			name:  "端口 → 连它所在的 IP",
			spec:  assetSpec{Host: "10.0.0.1", Port: 22, Type: AssetTypePort, DedupKey: DedupKeyPort("10.0.0.1", 22)},
			wants: []string{RelationIPToPort + "|" + DedupKeyIP("10.0.0.1")},
		},
		{
			name:  "服务 → 连它所在的口",
			spec:  assetSpec{Host: "10.0.0.1", Port: 22, Type: AssetTypeService, DedupKey: DedupKeyService("10.0.0.1", 22, "ssh")},
			wants: []string{RelationPortToService + "|" + DedupKeyPort("10.0.0.1", 22)},
		},
		{
			name:  "子域名 → 连它的父域",
			spec:  assetSpec{Host: "a.example.com", Type: AssetTypeSubdomain, DedupKey: DedupKeySubdomain("a.example.com")},
			wants: []string{RelationDomainToSubdomain + "|" + DedupKeyDomain("example.com")},
		},
		{
			name:  "两段主机名的子域名 → 没有父域可连（不是漏了）",
			spec:  assetSpec{Host: "example.com", Type: AssetTypeSubdomain, DedupKey: DedupKeySubdomain("example.com")},
			wants: nil,
		},
		{
			name:  "技术指纹 → 连它所在的子域",
			spec:  assetSpec{Host: "a.example.com", Type: AssetTypeFingerprint, DedupKey: DedupKeyFingerprint("a.example.com", "nginx")},
			wants: []string{RelationSubdomainToTechnology + "|" + DedupKeySubdomain("a.example.com")},
		},
		{
			name: "证书 → 域名与 IP **两条边都试**",
			spec: assetSpec{Host: "example.com", Type: AssetTypeCertificate, DedupKey: DedupKeyCertificate("ab")},
			wants: []string{
				RelationDomainToCert + "|" + DedupKeyDomain("example.com"),
				RelationIPToCert + "|" + DedupKeyIP("example.com"),
			},
		},
		{
			name:  "域名自己不连出去（它的边来自 DNS 那条发现）",
			spec:  assetSpec{Host: "example.com", Type: AssetTypeDomain, DedupKey: DedupKeyDomain("example.com")},
			wants: nil,
		},
		{
			name:  "IP 自己不连出去",
			spec:  assetSpec{Host: "10.0.0.1", Type: AssetTypeIP, DedupKey: DedupKeyIP("10.0.0.1")},
			wants: nil,
		},
		{
			name:  "URL 不连（url_to_web 要「网站」资产，本批没有）",
			spec:  assetSpec{Host: "example.com", Type: AssetTypeURL, DedupKey: DedupKeyWeb("https://example.com/a")},
			wants: nil,
		},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			got := []string{}
			for _, h := range relationsForAsset(c.spec) {
				if h.toKey != c.spec.DedupKey {
					t.Errorf("边的终点必须是这条资产自己：%q vs %q", h.toKey, c.spec.DedupKey)
				}
				got = append(got, h.relType+"|"+h.fromKey)
			}
			if len(got) != len(c.wants) {
				t.Fatalf("边数不符：got %v / want %v", got, c.wants)
			}
			for i := range got {
				if got[i] != c.wants[i] {
					t.Errorf("第 %d 条边不符：got %q / want %q", i, got[i], c.wants[i])
				}
			}
		})
	}
}

// 一条 DNS 记录**自己说明**域名与 IP 的关系 —— 「域名 → IP」就是这么来的。
func TestDnsRecordLinksDomainToIP(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "DNS 关系项目")

	ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeDnsRecord, "A 93.184.216.34", "example.com"),
	})

	rels, total, serr := s.ListAssetRelations(ctx, p.ID)
	if serr != nil {
		t.Fatalf("读关系失败: %v", serr)
	}
	if total != 1 || len(rels) != 1 {
		t.Fatalf("应恰好 1 条关系，实际 %d 条：%v", total, rels)
	}
	r := rels[0]
	if r.RelationType != RelationDomainToIP ||
		r.FromName != "example.com" || r.FromType != AssetTypeDomain ||
		r.ToName != "93.184.216.34" || r.ToType != AssetTypeIP {
		t.Fatalf("关系两端不符: %+v", r)
	}
}

// 扫端口会**自动补 IP 根节点**并连边；域名目标**绝不造节点**。
//
// ## 这条用例的立场变更（★ 2026-10-26「关系链补根」批）
//
// 改造前这里写的是「先扫端口时 IP 资产还不存在 → 不连边」——那是对的，但代价是：
// **只扫端口的场景下关系页整页空白**，看起来像这个功能没做（所有者实测发现的）。
// 本批改成：host 是 **IP 字面量**时，先把 IP 节点建进台账、再连边。
//
// ⚠️ 但"不编造关系"这条底线**没变**：host 是**域名**时，扫描手里没有它的 IP
// （解析是网络动作，不能塞进写库事务），所以**一个节点都不造、一条边都不连** ——
// 「域名 → IP」那条边只能由 DNS 记录任务产（那条链本来就是通的）。
func TestPortScanCreatesIPRootNodeButNeverInventsDomainEdges(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "根节点项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1")

	// ① 只扫端口（此前没有任何资产）→ IP 根节点被补上，边连上
	upsertAssets(t, s, tk.ID, []ScanResultRow{result(p.ID, "10.0.0.1", 22, "open")})
	rels, total, _ := s.ListAssetRelations(ctx, p.ID)
	if total != 1 {
		t.Fatalf("扫 IP 的端口应连上 1 条边（IP → 端口），实际 %d 条：%v", total, rels)
	}
	if rels[0].RelationType != RelationIPToPort ||
		rels[0].FromName != "10.0.0.1" || rels[0].ToName != "10.0.0.1:22" {
		t.Fatalf("边不符（应为 IP → 端口）: %+v", rels[0])
	}
	assets, assetTotal, _ := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if assetTotal != 2 {
		t.Fatalf("应沉淀 2 条资产（IP 根节点 + 端口），实际 %d 条：%v", assetTotal, assets)
	}

	// ② 重扫：节点与边都不重复堆
	upsertAssets(t, s, tk.ID, []ScanResultRow{result(p.ID, "10.0.0.1", 22, "open")})
	if _, again, _ := s.ListAssetRelations(ctx, p.ID); again != 1 {
		t.Fatalf("重扫不该堆重复的边，实际 %d 条", again)
	}

	// ③ 域名目标：不造节点、不连边（扫描手里没有它的 IP，硬连就是编造）
	upsertAssets(t, s, tk.ID, []ScanResultRow{result(p.ID, "www.example.com", 443, "open")})
	rels2, total2, _ := s.ListAssetRelations(ctx, p.ID)
	if total2 != 1 {
		t.Fatalf("域名目标不该新增边（仍是 ① 那条），实际 %d 条：%v", total2, rels2)
	}
	assets2, assetTotal2, _ := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if assetTotal2 != 3 {
		t.Fatalf("域名目标只该多一个端口资产（共 3 条），实际 %d 条：%v",
			assetTotal2, assets2)
	}
	for _, a := range assets2 {
		if a.Name == "www.example.com" {
			t.Fatalf("不该为域名目标凭空造一个域名节点: %+v", a)
		}
	}
}

// 重扫**不堆重复的边**，且 `first_seen_at` 不动（"首次连上"是历史事实）。
func TestRelationIsIdempotentAndKeepsFirstSeen(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "幂等关系项目")

	ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeDnsRecord, "A 1.2.3.4", "example.com"),
	})
	before, _, _ := s.ListAssetRelations(ctx, p.ID)
	if len(before) != 1 {
		t.Fatalf("应有 1 条边，实际 %d", len(before))
	}

	// 换个任务再扫一次同一条 DNS 记录
	ingestFindings(t, s, "task-2", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeDnsRecord, "A 1.2.3.4", "example.com"),
	})
	after, total, _ := s.ListAssetRelations(ctx, p.ID)
	if total != 1 || len(after) != 1 {
		t.Fatalf("重扫不该堆重复的边，实际 %d 条", total)
	}
	if after[0].ID != before[0].ID {
		t.Error("同一条边应被复用（id 不变），而不是删了重插")
	}
	if after[0].FirstSeenAt != before[0].FirstSeenAt {
		t.Errorf("首次连上时间不该被刷新: %q → %q", before[0].FirstSeenAt, after[0].FirstSeenAt)
	}
	if after[0].SourceTaskID != "task-2" {
		t.Errorf("来源任务应刷成最近一次: %q", after[0].SourceTaskID)
	}
}

// ★ `端口 → 服务` 这条边**只在反向那一步连得上**。
//
// `executor.finalize` 的顺序是「先写发现（服务）→ 再写扫描结果（端口）」——
// 服务资产**先于**端口资产诞生。只做正向推导（新资产连已存在的对端）的话，
// 服务资产沉淀那一刻端口资产还不存在 → 这条边**永远连不上**。
// 本批第一版就是这样，被这条用例咬出来，才有了 `backLinkRelationsTx`。
func TestPortToServiceEdgeNeedsReverseLink(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "端口服务项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1")

	// ① 先来服务发现（**与 finalize 里一样的顺序**：发现在前、扫描结果在后）
	ingestFindings(t, s, tk.ID, p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeService,
			NewServiceValue(22, "ssh", "SSH-2.0-OpenSSH_9.0"), "10.0.0.1"),
	})
	if _, total, _ := s.ListAssetRelations(ctx, p.ID); total != 0 {
		t.Fatalf("端口资产还不存在，这时不该有边，实际 %d 条", total)
	}

	// ② 再来端口（扫描结果）—— 反向补边在这一刻生效
	//
	// ⚠️ 现在是 **2 条**：`IP → 端口`（★ 2026-10-26 补的根节点）+ `端口 → 服务`
	//   （本用例要证的那条）。数量变了不代表这条用例失效 —— 它要证的是
	//   "服务先诞生、端口后诞生时，这条边仍连得上"，所以下面按**类型**找它，
	//   不按下标取第一条（按下标会在补根节点后静默取错边）。
	upsertAssets(t, s, tk.ID, []ScanResultRow{result(p.ID, "10.0.0.1", 22, "open")})
	rels, total, _ := s.ListAssetRelations(ctx, p.ID)
	if total != 2 {
		t.Fatalf("端口资产出现后应有 2 条边（IP → 端口、端口 → 服务），实际 %d 条：%v",
			total, rels)
	}
	var r *AssetRelationRow
	for i := range rels {
		if rels[i].RelationType == RelationPortToService {
			r = &rels[i]
		}
	}
	if r == nil {
		t.Fatalf("缺少「端口 → 服务」这条边（反向补边失效）：%v", rels)
	}
	if r.FromName != "10.0.0.1:22" || r.ToName != "ssh" {
		t.Fatalf("边不符（应为 端口 → 服务）: %+v", r)
	}
}

// 不带项目筛 = **全部项目**（与 `ListAssets` 同一口径）。
//
// ⚠️ 这条是**本批补的**：第一版只测了"带项目筛"，而 SQL 拼接在**不带筛**那条路上
// 拼出了 `WHERE r.1=1`（主查询硬编码了别名前缀、条件却给了裸 `1=1`）→ 查询报错
// → 兜底返回空。端到端当场咬到（**带筛 4 条、不带筛 0 条**），而单测因为
// **没覆盖这条分支**所以全绿 —— 补上它，这个坑就再也回不来了。
func TestListAssetRelationsWithoutProjectReturnsAll(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p1 := mustProject(t, s, "全部关系甲")
	p2 := mustProject(t, s, "全部关系乙")

	ingestFindings(t, s, "task-1", p1.ID, []FindingRow{
		findingOf(p1.ID, FindingTypeDnsRecord, "A 1.2.3.4", "a.example.com"),
	})
	ingestFindings(t, s, "task-2", p2.ID, []FindingRow{
		findingOf(p2.ID, FindingTypeDnsRecord, "A 5.6.7.8", "b.example.com"),
	})

	rels, total, serr := s.ListAssetRelations(ctx, "")
	if serr != nil {
		t.Fatalf("不带项目筛应能查出全部（这正是本批踩到的坑）: %v", serr)
	}
	if total != 2 || len(rels) != 2 {
		t.Fatalf("两个项目各 1 条边，共应 2 条，实际 %d 条：%v", total, rels)
	}
}

// 列表按项目隔离，且两端带显示名与类型（界面直接渲染，不用再查一次）。
func TestListAssetRelationsIsProjectScoped(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p1 := mustProject(t, s, "关系项目甲")
	p2 := mustProject(t, s, "关系项目乙")

	ingestFindings(t, s, "task-1", p1.ID, []FindingRow{
		findingOf(p1.ID, FindingTypeDnsRecord, "A 1.2.3.4", "a.example.com"),
	})
	ingestFindings(t, s, "task-2", p2.ID, []FindingRow{
		findingOf(p2.ID, FindingTypeDnsRecord, "A 5.6.7.8", "b.example.com"),
	})

	rels, total, _ := s.ListAssetRelations(ctx, p1.ID)
	if total != 1 || len(rels) != 1 {
		t.Fatalf("甲项目应只有 1 条边，实际 %d 条：%v", total, rels)
	}
	if rels[0].FromName != "a.example.com" || rels[0].ToName != "1.2.3.4" {
		t.Fatalf("两端显示名不符: %+v", rels[0])
	}
}
