package storage

import (
	"context"
	"database/sql"
	"strings"
	"testing"
)

// ingestFindings 在事务里跑一次"发现 → 资产"沉淀（与执行器收尾同一入口）。
func ingestFindings(t *testing.T, s *Store, taskID, projectID string, fs []FindingRow) int {
	t.Helper()
	ensureTaskID(t, s, taskID, projectID)
	created := 0
	err := s.WithWriteTx(context.Background(), func(tx *sql.Tx) error {
		var werr error
		created, werr = s.IngestFindingsTx(context.Background(), tx, taskID, fs)
		return werr
	})
	if err != nil {
		t.Fatalf("沉淀发现失败: %v", err)
	}
	return created
}

func findingOf(projectID, ftype, value, target string) FindingRow {
	return NewFinding("task-1", projectID, ftype, value, target, "2026-10-02T00:00:00Z")
}

func assetTypesOf(t *testing.T, s *Store, projectID string) map[string]string {
	t.Helper()
	rows, _, serr := s.ListAssets(context.Background(), AssetFilter{ProjectID: projectID})
	if serr != nil {
		t.Fatalf("读资产列表失败: %v", serr)
	}
	out := make(map[string]string, len(rows))
	for _, a := range rows {
		out[a.DedupKey] = a.Type
	}
	return out
}

// 四类"直接观测"的发现各自落成对应类型的资产（2026-10-02 资产类型扩采集第一批）。
//
// 一条 DNS 记录产出**两条**资产（域名 + 它解析到的 IP）：那是对同一事实的两个
// 侧面 —— "这个域名存在"与"它解析到这个地址"，都是观测结果，不是重复记账。
func TestIngestFindingsCreatesTypedAssets(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "类型扩采集项目")

	created := ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeHost, "10.0.0.9", "10.0.0.0/24"),
		findingOf(p.ID, FindingTypeDnsRecord, "A 93.184.216.34", "example.com"),
		findingOf(p.ID, FindingTypeHttpEndpoint, "200 https://example.com/admin ｜ 标题 后台", "example.com"),
		findingOf(p.ID, FindingTypeFingerprint, "nginx", "example.com"),
	})
	if created != 5 {
		t.Fatalf("应新建 5 条资产（IP 2 + 域名 1 + URL 1 + 指纹 1），实际 %d", created)
	}

	got := assetTypesOf(t, s, p.ID)
	want := map[string]string{
		"ip|10.0.0.9":                   AssetTypeIP,
		"domain|example.com":            AssetTypeDomain,
		"ip|93.184.216.34":              AssetTypeIP,
		"web|https|example.com|/admin":  AssetTypeURL,
		"fingerprint|example.com|nginx": AssetTypeFingerprint,
	}
	for k, v := range want {
		if got[k] != v {
			t.Errorf("键 %q 应为类型 %q，实际 %q（现有键：%v）", k, v, got[k], got)
		}
	}
}

// ★ 本次改造的**核心价值**：同一个主机上的不同资产类型**不再相互撞键**。
//
// 改造前 assets 的唯一约束是 `(project_id, host, port)`，而没有端口语义的类型
// 只能把 port 填 0 —— 于是「域名 example.com」「子域名 example.com」「指纹」在库里
// 是同一条键，**只能落一条**（storage/assets.go 的旧注释原话："没有端口语义，
// port 恒为 0"）。这条断言就是钉住那个病不再回来。
func TestSameHostDifferentTypesDoNotCollide(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "同主机不撞键项目")

	ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeDnsRecord, "A 1.2.3.4", "example.com"), // 域名 + IP
		findingOf(p.ID, FindingTypeFingerprint, "nginx", "example.com"),   // 技术指纹
	})
	// 人工确认的子域名（另一条写路径）落在同一个主机名上
	tk := mustTask(t, s, p.ID, "example.com")
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, _, werr := s.IngestSubdomainAssetTx(ctx, tx, tk.ID, p.ID, "example.com")
		return werr
	}); err != nil {
		t.Fatalf("沉淀子域名失败: %v", err)
	}

	got := assetTypesOf(t, s, p.ID)
	seen := map[string]bool{}
	for _, typ := range got {
		seen[typ] = true
	}
	for _, wantType := range []string{
		AssetTypeDomain, AssetTypeIP, AssetTypeFingerprint, AssetTypeSubdomain,
	} {
		if !seen[wantType] {
			t.Errorf("同一主机上的「%s」资产应当存在（改造前会与其它类型撞 (project_id, host, 0) 键）—— 现有键：%v", wantType, got)
		}
	}
	if len(got) != 4 {
		t.Fatalf("应有 4 条互不相同的键，实际 %d 条：%v", len(got), got)
	}
}

// 子域名（走人工确认）与内容发现的目录（本批不沉淀）都**不在**这条路径上。
// 跳过是有意设计，不是漏了 —— 所以既不新建、也不报错。
func TestIngestFindingsSkipsSubdomainAndDir(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "跳过类型项目")

	created := ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeSubdomain, "www.example.com", "example.com"),
		findingOf(p.ID, FindingTypeDir, "200 /admin", "example.com"),
	})
	if created != 0 {
		t.Fatalf("这两类本批不沉淀，实际新建 %d 条", created)
	}
	if rows, total, _ := s.ListAssets(context.Background(), AssetFilter{ProjectID: p.ID}); total != 0 || len(rows) != 0 {
		t.Fatalf("不该有任何资产，实际 %d 条", total)
	}
}

// 同键重复发现**不新增**（只刷新最近确认时间）—— 与端口那条路径同一口径。
func TestIngestFindingsIsIdempotent(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "幂等项目")

	f := findingOf(p.ID, FindingTypeHost, "10.0.0.9", "10.0.0.0/24")
	if n := ingestFindings(t, s, "task-1", p.ID, []FindingRow{f}); n != 1 {
		t.Fatalf("首次发现应新建 1 条，实际 %d", n)
	}
	if n := ingestFindings(t, s, "task-2", p.ID, []FindingRow{f}); n != 0 {
		t.Fatalf("同键重复发现不该新增，实际 %d", n)
	}
	if _, total, _ := s.ListAssets(context.Background(), AssetFilter{ProjectID: p.ID}); total != 1 {
		t.Fatalf("库里应只有 1 条，实际 %d", total)
	}
}

// 自动沉淀的那几类，**发现本身的入库状态也要如实跟着变**（2026-10-02 所有者选 A）。
//
// 不标的话，发现结果页会一直显示「待确认」、确认按钮也一直在，而点了**没有任何变化**
// （资产早就在库里了）—— 显示与事实不符，使用者会反复点。子域名走人工确认，不受影响。
func TestIngestFindingsMarksFindingIngested(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "状态如实项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1") // findings.task_id 有外键，得是真任务

	auto := NewFinding(tk.ID, p.ID, FindingTypeHost, "10.0.0.9", "10.0.0.0/24", "2026-10-02T00:00:00Z")
	manual := NewFinding(tk.ID, p.ID, FindingTypeSubdomain, "www.example.com", "example.com", "2026-10-02T00:00:00Z")
	// 与执行器收尾同样的顺序：先 InsertFindings 再 IngestFindings
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.InsertFindingsTx(ctx, tx, []FindingRow{auto, manual}); err != nil {
			return err
		}
		_, werr := s.IngestFindingsTx(ctx, tx, tk.ID, []FindingRow{auto, manual})
		return werr
	}); err != nil {
		t.Fatalf("沉淀失败: %v", err)
	}

	gotAuto, serr := s.GetFinding(ctx, auto.ID)
	if serr != nil {
		t.Fatalf("读回发现失败: %v", serr)
	}
	if gotAuto.IngestState != FindingIngested {
		t.Errorf("自动沉淀的发现状态应为 %q，实际 %q", FindingIngested, gotAuto.IngestState)
	}

	gotManual, serr := s.GetFinding(ctx, manual.ID)
	if serr != nil {
		t.Fatalf("读回发现失败: %v", serr)
	}
	if gotManual.IngestState != FindingPending {
		t.Errorf("子域名走人工确认，状态应保持 %q，实际 %q", FindingPending, gotManual.IngestState)
	}
}

// 非 A / AAAA 的 DNS 记录（MX / NS / TXT…）不该被当成 IP —— 它们的值是
// 主机名或任意文本，塞进"存活主机"是错的。
func TestDnsRecordIPOnlyAcceptsAddressRecords(t *testing.T) {
	cases := map[string]string{
		"A 93.184.216.34":     "93.184.216.34",
		"a 93.184.216.34":     "93.184.216.34", // 记录类型大小写不敏感
		"AAAA ::1":            "::1",
		"MX mail.example.com": "",
		"NS ns1.example.com":  "",
		"TXT v=spf1 -all":     "",
		"A 不是地址":              "",
		"没有空格":                "",
		"":                    "",
	}
	for in, want := range cases {
		if got := dnsRecordIP(in); got != want {
			t.Errorf("dnsRecordIP(%q) = %q，应为 %q", in, got, want)
		}
	}
}

// 网页端点的去重键**去查询参数**（设计 §5.9.2 的 url 口径：端点带各种参数，
// 去参才能合并），但**路径区分**。
func TestDedupKeyWebDropsQueryKeepsPath(t *testing.T) {
	same := []string{
		"https://example.com/admin",
		"https://example.com/admin/",
		"https://example.com/admin?id=1",
		"https://example.com/admin?page=2&sort=desc",
	}
	first := DedupKeyWeb(same[0])
	for _, u := range same[1:] {
		if got := DedupKeyWeb(u); got != first {
			t.Errorf("%q 应与 %q 同键（去查询参数 / 去末尾斜杠），实际 %q vs %q", u, same[0], got, first)
		}
	}
	if DedupKeyWeb("https://example.com/user") == first {
		t.Error("不同路径不该合并成同一条")
	}
}

// ---- 证书（2026-10-08 证书批）-----------------------------------------------

// 证书发现值的**编码与解析是一对**：编出来的一定解析得回去，一个字段都不能丢。
//
// 这条挡的是"执行器按一种格式拼、存储按另一种格式解"—— 分叉的表现是
// **证书一条都进不了台账**（解析失败即静默跳过），而界面上只是"什么都没发生"。
func TestCertificateValueRoundTrip(t *testing.T) {
	sum := strings.Repeat("a1b2c3d4", 8) // 64 位十六进制
	value := NewCertificateValue("example.com", "Let's Encrypt", "2026-12-01", sum)

	info, ok := parseCertificateValue(value)
	if !ok {
		t.Fatalf("编出来的值必须解析得回去: %q", value)
	}
	if info.CommonName != "example.com" || info.Issuer != "Let's Encrypt" ||
		info.NotAfter != "2026-12-01" || info.SHA256 != sum {
		t.Fatalf("往返丢字段: %+v（原值 %q）", info, value)
	}
}

// 缺字段时**不许把相邻段读成自己**：CN 空 → 第一段就是「颁发者 …」，
// 它必须落到颁发者上，而不是被当成证书主体。
func TestCertificateValueParsesAroundMissingFields(t *testing.T) {
	sum := strings.Repeat("f", 64)
	value := NewCertificateValue("", "Acme CA", "2027-01-02", sum)

	info, ok := parseCertificateValue(value)
	if !ok {
		t.Fatalf("应可解析: %q", value)
	}
	if info.CommonName != "" {
		t.Errorf("CN 为空时不该读出一个主体名，实际 %q", info.CommonName)
	}
	if info.Issuer != "Acme CA" || info.NotAfter != "2027-01-02" {
		t.Fatalf("空 CN 时相邻段被读错: %+v", info)
	}
}

// 认不出哈希就**跳过**（没有身份就没有去重键）—— 不猜、不拿别的字段凑。
func TestCertificateValueRejectsUnusableShapes(t *testing.T) {
	bad := []string{
		"",
		"example.com ｜ 颁发者 Acme ｜ 到期 2026-12-01",                     // 没有指纹段
		"example.com ｜ 颁发者 Acme ｜ sha256 太短",                         // 长度不对
		"example.com ｜ 颁发者 Acme ｜ sha256 " + strings.Repeat("z", 64), // 不是十六进制
	}
	for _, v := range bad {
		if _, ok := parseCertificateValue(v); ok {
			t.Errorf("这种值不该被接受: %q", v)
		}
	}
}

// ★ 证书的去重键**按内容**，且**不做小写化** —— 设计 §5.9.2 明文点名
// `certificate`（哈希区分大小写）是"不能默认全局小写化"的反例。
//
// 这条同时钉住另一件事：**同一张证书挂在不同主机上只落一条**
// （去重键里没有 host）—— 那是设计口径，不是漏了。
func TestDedupKeyCertificateIsContentAddressedAndCaseSensitive(t *testing.T) {
	lower := strings.Repeat("ab", 32)
	upper := strings.ToUpper(lower)

	if DedupKeyCertificate(lower) == DedupKeyCertificate(upper) {
		t.Error("大小写不同的指纹不该合并 —— 设计 §5.9.2 点名 certificate 不许小写化")
	}
	if !strings.HasPrefix(DedupKeyCertificate(lower), "certificate|") {
		t.Errorf("去重键应带类型前缀: %q", DedupKeyCertificate(lower))
	}
}

// 证书发现落成一条「证书」资产：身份取**指纹**（不是主机），
// 名字带上"谁签的、什么时候到期"（资产表没有这两个字段，只能放名字里），
// 发现本身如实标成「已入库」。
func TestIngestCertificateFindingCreatesCertificateAsset(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "证书资产项目")
	tk := mustTask(t, s, p.ID, "127.0.0.1")

	sum := strings.Repeat("9", 64)
	value := NewCertificateValue("example.com", "Let's Encrypt", "2026-12-01", sum)
	// 同一张证书从**两个不同主机**被看到 —— 内容相同即同一条资产
	f1 := NewFinding(tk.ID, p.ID, FindingTypeCertificate, value, "a.example.com", "2026-10-08T00:00:00Z")
	f2 := NewFinding(tk.ID, p.ID, FindingTypeCertificate, value, "b.example.com", "2026-10-08T00:00:00Z")

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.InsertFindingsTx(ctx, tx, []FindingRow{f1, f2}); err != nil {
			return err
		}
		_, werr := s.IngestFindingsTx(ctx, tx, tk.ID, []FindingRow{f1, f2})
		return werr
	}); err != nil {
		t.Fatalf("沉淀失败: %v", err)
	}

	rows, total, serr := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if serr != nil {
		t.Fatalf("读资产失败: %v", serr)
	}
	if total != 1 || len(rows) != 1 {
		t.Fatalf("同一张证书（同内容）应只落 1 条，实际 %d 条", total)
	}
	a := rows[0]
	if a.Type != AssetTypeCertificate {
		t.Errorf("资产类型应为 %q，实际 %q", AssetTypeCertificate, a.Type)
	}
	if a.Value != sum {
		t.Errorf("资产的值应是指纹本身（身份），实际 %q", a.Value)
	}
	if a.DedupKey != DedupKeyCertificate(sum) {
		t.Errorf("去重键应为 %q，实际 %q", DedupKeyCertificate(sum), a.DedupKey)
	}
	for _, want := range []string{"example.com", "Let's Encrypt", "2026-12-01"} {
		if !strings.Contains(a.Name, want) {
			t.Errorf("资产名应能看到 %q（谁签的 / 什么时候到期），实际 %q", want, a.Name)
		}
	}

	got, serr := s.GetFinding(ctx, f1.ID)
	if serr != nil {
		t.Fatalf("读回发现失败: %v", serr)
	}
	if got.IngestState != FindingIngested {
		t.Errorf("自动沉淀的证书发现应标 %q，实际 %q", FindingIngested, got.IngestState)
	}
}

// 认不出指纹的证书发现**不落资产**，也不报错（与 dir / subdomain 同一口径：
// 跳过是有意设计）。这条与上面那条是**成对**的 —— 只测"该落时落了"挡不住
// "什么都往里塞"。
func TestIngestCertificateFindingWithoutHashIsSkipped(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "无指纹证书项目")

	created := ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeCertificate, "example.com ｜ 颁发者 Acme", "example.com"),
	})
	if created != 0 {
		t.Fatalf("没有指纹就没有身份，不该落资产，实际新建 %d 条", created)
	}
	if _, total, _ := s.ListAssets(context.Background(), AssetFilter{ProjectID: p.ID}); total != 0 {
		t.Fatalf("不该有任何资产，实际 %d 条", total)
	}
}

// ---- 服务识别（2026-10-08 服务识别批）---------------------------------------

// 服务发现值的**编码与解析是一对**（与证书同一纪律）。
//
// ⚠️ **端口必须往返成功**：`findings` 表没有端口列，端口只存在于这个值里 ——
// 丢了这个字段，沉淀时拼不出 `service|<host>|<port>|<名>` 这个键，
// 表现为"服务一条都进不了台账"，而界面上只是"什么都没发生"。
func TestServiceValueRoundTrip(t *testing.T) {
	value := NewServiceValue(22, "ssh", "SSH-2.0-OpenSSH_9.0")
	info, ok := parseServiceValue(value)
	if !ok {
		t.Fatalf("编出来的值必须解析得回去: %q", value)
	}
	if info.Port != 22 || info.Name != "ssh" || info.Product != "SSH-2.0-OpenSSH_9.0" {
		t.Fatalf("往返丢字段: %+v（原值 %q）", info, value)
	}

	// 产品为空时整段省略，解析回来仍要正确
	noProduct := NewServiceValue(443, "https", "")
	info2, ok := parseServiceValue(noProduct)
	if !ok || info2.Port != 443 || info2.Name != "https" || info2.Product != "" {
		t.Fatalf("无产品段时应仍可解析: %q → %+v ok=%v", noProduct, info2, ok)
	}
}

// 端口非法 / 服务名为空 → **拒**（调用方据此跳过，不猜）。
func TestServiceValueRejectsUnusableShapes(t *testing.T) {
	bad := []string{
		"",
		"服务 ssh",            // 没有端口段
		"端口 0 ｜ 服务 ssh",     // 端口 0 不是端口
		"端口 70000 ｜ 服务 ssh", // 越界
		"端口 abc ｜ 服务 ssh",   // 不是数字
		"端口 22",             // 没有服务名
		"端口 22 ｜ 服务 ",       // 服务名空
	}
	for _, v := range bad {
		if _, ok := parseServiceValue(v); ok {
			t.Errorf("这种值不该被接受: %q", v)
		}
	}
}

// ★ 服务的去重键**带端口**：同一台机器上 22 跑 ssh、3306 跑 mysql 是**两条**服务。
//
// 这条挡的是"把服务当成主机级属性"——那样一台机器只会剩一条服务资产。
// 顺带钉住主机名大小写不敏感（域名大小写不敏感，与其它键一致）。
func TestDedupKeyServiceIsPortScoped(t *testing.T) {
	// ⚠️ 必须用**同一个服务名**比不同端口 —— 拿 ssh 比 mysql 是假的：
	//    名字不同本来就不相等，把端口从键里去掉它照样绿（本批反向对照当场抓到）。
	http80 := DedupKeyService("10.0.0.1", 80, "http")
	http8080 := DedupKeyService("10.0.0.1", 8080, "http")
	if http80 == http8080 {
		t.Error("同一主机上不同端口的**同名**服务不该合并成一条（键里必须有端口）")
	}
	if DedupKeyService("EXAMPLE.com", 22, "ssh") != DedupKeyService("example.com", 22, "ssh") {
		t.Error("主机名大小写不敏感（与其它去重键一致）")
	}
	if !strings.HasPrefix(http80, "service|") {
		t.Errorf("去重键应带类型前缀: %q", http80)
	}
}

// 服务发现落成一条「服务」资产：名字取服务名、`value` 取"服务自己说的原话"，
// 端口落到资产行上（资产详情要靠 host+port 把它和端口资产对上），
// 发现本身如实标「已入库」。
func TestIngestServiceFindingCreatesServiceAsset(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	p := mustProject(t, s, "服务资产项目")
	tk := mustTask(t, s, p.ID, "10.0.0.1")

	value := NewServiceValue(22, "ssh", "SSH-2.0-OpenSSH_9.0")
	f := NewFinding(tk.ID, p.ID, FindingTypeService, value, "10.0.0.1", "2026-10-08T00:00:00Z")

	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if err := s.InsertFindingsTx(ctx, tx, []FindingRow{f}); err != nil {
			return err
		}
		_, werr := s.IngestFindingsTx(ctx, tx, tk.ID, []FindingRow{f})
		return werr
	}); err != nil {
		t.Fatalf("沉淀失败: %v", err)
	}

	rows, total, serr := s.ListAssets(ctx, AssetFilter{ProjectID: p.ID})
	if serr != nil {
		t.Fatalf("读资产失败: %v", serr)
	}
	if total != 1 || len(rows) != 1 {
		t.Fatalf("应落 1 条服务资产，实际 %d 条", total)
	}
	a := rows[0]
	if a.Type != AssetTypeService {
		t.Errorf("资产类型应为 %q，实际 %q", AssetTypeService, a.Type)
	}
	if a.Name != "ssh" {
		t.Errorf("名字应取服务名（详情页「服务」列用它），实际 %q", a.Name)
	}
	if a.Value != "SSH-2.0-OpenSSH_9.0" {
		t.Errorf("value 应取服务原话（详情页「识别产品」列用它），实际 %q", a.Value)
	}
	if a.Port != 22 {
		t.Errorf("端口应落到资产行上（详情页靠 host+port 关联），实际 %d", a.Port)
	}
	if a.DedupKey != DedupKeyService("10.0.0.1", 22, "ssh") {
		t.Errorf("去重键不符: %q", a.DedupKey)
	}

	got, serr := s.GetFinding(ctx, f.ID)
	if serr != nil {
		t.Fatalf("读回发现失败: %v", serr)
	}
	if got.IngestState != FindingIngested {
		t.Errorf("自动沉淀的服务发现应标 %q，实际 %q", FindingIngested, got.IngestState)
	}
}

// 同主机不同端口的服务**各落一条**（与去重键那条成对：键对了，沉淀也要对）。
//
// ⚠️ 两个端口跑的是**同一个服务名**（`https`）—— 拿 ssh 比 mysql 是假的：
//
//	名字不同本来就不会撞键，把端口从键里去掉它照样绿（反向对照当场抓到）。
func TestIngestServiceFindingsPerPortAreSeparateAssets(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "多服务项目")

	created := ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeService, NewServiceValue(443, "https", "h2"), "10.0.0.1"),
		findingOf(p.ID, FindingTypeService, NewServiceValue(8443, "https", "h2"), "10.0.0.1"),
	})
	if created != 2 {
		t.Fatalf("两个端口的同名服务应各落一条（共 2 条），实际 %d", created)
	}
	rows, total, _ := s.ListAssets(context.Background(), AssetFilter{ProjectID: p.ID})
	if total != 2 {
		t.Fatalf("库里应有 2 条，实际 %d", total)
	}
	ports := map[int]int{}
	for _, a := range rows {
		ports[a.Port]++
	}
	if ports[443] != 1 || ports[8443] != 1 {
		t.Fatalf("端口与资产的对应关系不符: %v", ports)
	}
}

// 认不出端口 / 服务名的服务发现**不落资产**，也不报错。
func TestIngestServiceFindingWithoutPortIsSkipped(t *testing.T) {
	s := openTestStore(t)
	p := mustProject(t, s, "无端口服务项目")

	created := ingestFindings(t, s, "task-1", p.ID, []FindingRow{
		findingOf(p.ID, FindingTypeService, "服务 ssh", "10.0.0.1"),
	})
	if created != 0 {
		t.Fatalf("没有端口就拼不出键，不该落资产，实际新建 %d 条", created)
	}
	if _, total, _ := s.ListAssets(context.Background(), AssetFilter{ProjectID: p.ID}); total != 0 {
		t.Fatalf("不该有任何资产，实际 %d 条", total)
	}
}
