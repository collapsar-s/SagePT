// asset_ingest.go · 从「发现结果」沉淀资产（2026-10-02 资产类型扩采集第一批）。
//
// ## 这一批解决什么
//
// 在此之前，资产台账里只有两类：`端口`（扫描结果自动入库）与 `子域名`（人工确认
// 入库）。而**采集侧早就在产更多东西** —— DNS 记录 / 存活主机 / 网页端点 / 技术指纹
// 四种发现都已经写进 `findings` 表（见 executor 各探测器的 `NewFinding` 调用点），
// 只是从来没有往资产里落。本文件把这条断掉的线接上。
//
// ## 为什么这四类**自动**入库，而子域名仍要人工确认
//
// 判据是「这条发现是**直接观测**还是**枚举推测**」：
//
//   - `dns_record` / `host` / `http_endpoint` / `fingerprint` —— 都是"我探到 / 看到它了"，
//     与端口扫描同一性质（端口本来就是自动入库的，2026-09-19 P0-1 定案）；
//   - `subdomain` —— 靠字典**枚举猜测**出来的候选，量大、噪声高，所以当初定为
//     人工确认后入库（2026-09-19 定案）。**本批不动它。**
//
// ## 2026-10-08 证书批：第五类（`certificate`）
//
// 上面四类之后，再加一类 **证书**（`AssetTypeCertificate`）。它和那四类有两点不同：
//
//   - **身份不是主机**：同一张证书可以挂在多个主机 / 多个端口上，所以去重键按
//     设计 §5.9.2 走「**证书内容 SHA-256**」，而不是 host 系列（`DedupKeyCertificate`）；
//   - **它没有"消失"判据**：证书续期会换一张证书 → 换一个哈希 → 台账里**多一条**，
//     旧那条不会被自动标成不活跃。这是**已知且被接受**的语义（见该函数注释与
//     交付说明的「如实划界」），不是漏做。
//
// ## 2026-10-08 服务识别批：第六类（`service`）
//
// 再一类 **服务**（`AssetTypeService`）。它的特点是**带端口语义**：
// 去重键 = `service|<host>|<端口>|<服务名>` —— 同一台机器上 22 跑 ssh、
// 3306 跑 mysql 是**两条**服务。⚠️ 键里的"父资产 ID"用的是 host（临时口径，
// 与 `DedupKeyFingerprint` 同族），关系链落地后两条一起改成真父 id。
//
// 采集侧见 `executor/service_probe.go`：在端口扫描那条**已经打开的连接**上
// 多读一次 Banner，不新建连接。
//
// ## 不去重的边界（如实写在代码里，别让下一个人以为漏了）
//
//   - `dir`（内容发现的路径）**本批不沉淀** —— 它是"某个路径返回了 200"，
//     与 `http_endpoint` 语义重叠，先看前四类跑起来什么样再定；
//   - `subdomain` 不在这里沉淀（走 `IngestSubdomainAssetTx`，人工确认路径）。
//
// ## 与端口那条写路径的关系
//
// 端口走 `UpsertAssetsTx`（数据来自 scan_results，带 open/closed 两态）；
// 本条走 findings（"发现即活跃"，没有 closed 语义）。**两条写路径，
// 同一套记账纪律**：先查现状再动账、只有真实转换才记流水。
// 两者共用 `upsertActiveAssetTx` —— 它是"发现即活跃"这一形态的唯一落点。

package storage

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"net"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/sagept/sagept/core/internal/status"
)

// 资产类型常量：设计 §6.2.4 的 13 类里，本文件落这几类（端口 / 子域名见 assets.go）。
const (
	AssetTypeDomain      = "域名"
	AssetTypeIP          = "IP"
	AssetTypeURL         = "URL" // 设计里 url（端点级）：协议+主机+端口+路径
	AssetTypeFingerprint = "技术指纹"
	// AssetTypeCertificate TLS 证书（2026-10-08 证书批）。
	//
	// 与其它类型的区别：**它没有"主机"语义** —— 同一张证书可以挂在多个
	// 主机 / 多个端口上。所以去重键按设计走「证书内容」，见 `DedupKeyCertificate`。
	AssetTypeCertificate = "证书"
	// AssetTypeService 端口上的服务（2026-10-08 服务识别批）。
	//
	// ⚠️ 它**有端口语义**（与端口 / 证书两类都不同）：去重键带上端口，
	// 因为"同一台机器上 22 跑 ssh、3306 跑 mysql"是两条服务，不是一条。
	AssetTypeService = "服务"
)

// DedupKeyWeb 网页端点（设计 §5.9.2 的 `url` 口径）：协议 + 主机 + 端口 +
// **归一化路径（去查询参数）** —— 端点会带各种参数，去参才能合并成一条。
//
// URL 解析不了时退回"整串小写"兜底：宁可键粗一点（可能少合并几条），
// 也不要让一条畸形 URL 把整个沉淀事务打挂。
func DedupKeyWeb(rawURL string) string {
	s := strings.TrimSpace(rawURL)
	u, err := url.Parse(s)
	if err != nil || u.Host == "" {
		return "web|" + strings.ToLower(s)
	}
	path := strings.TrimRight(u.Path, "/")
	if path == "" {
		path = "/"
	}
	return "web|" + strings.ToLower(u.Scheme) + "|" + strings.ToLower(u.Host) + "|" + path
}

// DedupKeyFingerprint 技术指纹（设计 §5.9.2 的 `technology` 口径 = 父资产 ID + 名称）。
//
// ⚠️ 本批用**识别所在的 host** 代替"父资产 ID"：关系链还没落地，拿不到稳定的
// 父资产 id。等关系链接上之后这里要改成真父 id（届时旧键要重算，属已知代价）。
func DedupKeyFingerprint(host, name string) string {
	return "fingerprint|" + strings.ToLower(strings.TrimSpace(host)) + "|" +
		strings.TrimSpace(name)
}

// DedupKeyCertificate 证书（设计 §5.9.2 的 `certificate` 口径 = **证书内容 SHA-256**）。
//
// ⚠️⚠️ **绝不做小写化** —— 设计 §5.9.2 明文点名：`js`（路径区分大小写）与
// `certificate`（**哈希区分大小写**）是"不能默认全局小写化"的两个反例。
// 小写化会把两张不同的证书并成一条（SHA-256 是十六进制，大小写写法不同
// 不代表内容不同，但**我们不做任何归一化** —— 归一化是"猜"，而这里
// 判据只有一份：核心算出来的那串原文）。
//
// 由此带来一条**已知且被接受**的语义（写进交付说明的「如实划界」）：
// 证书**续期**会换一张证书 → 换一个哈希 → **进台账的是新的一条**，
// 旧的那条不会被自动标成"不活跃"（我们没有"证书消失"的判据）。
func DedupKeyCertificate(sha256Hex string) string {
	return "certificate|" + strings.TrimSpace(sha256Hex)
}

// DedupKeyService 服务（设计 §5.9.2 的 `service` 口径 = 父资产 ID + 服务名）。
//
// ⚠️ **父资产 ID 现在拿不到**（关系链还没落地）→ 本批用**主机 + 端口 + 服务名**
// 代替，与 `DedupKeyFingerprint` 那条临时口径**是同一族**（它用 host 代替父 id）。
// 关系链落地后这两条要**一起**改成真父 id（届时旧键要重算，属已知代价）。
//
// 为什么带端口（指纹那条没带）：服务是**端口级**的事实 —— 同一台机器上
// 22 跑 ssh、3306 跑 mysql 是两条服务；不带端口会把它们并成一条。
func DedupKeyService(host string, port int, name string) string {
	return "service|" + strings.ToLower(strings.TrimSpace(host)) + "|" +
		strconv.Itoa(port) + "|" + strings.TrimSpace(name)
}

// assetSpec 是"要沉淀的一条资产"（与来源解耦：端口扫描与发现结果都能产出它）。
type assetSpec struct {
	Host     string
	Port     int // 没有端口语义的类型恒为 0
	Type     string
	Name     string
	Value    string
	DedupKey string
}

// upsertActiveAssetTx 把一条"发现即活跃"的资产写进台账，返回 (资产 id, 是否新入库, 错误)。
//
// 与 `UpsertAssetsTx` 同一套记账纪律：**先查现状再动账**（变化记录需要"之前是什么"），
// 只有真实转换才记流水 —— 新建记 `added`，closed → open 记 `state_changed`；
// 已活跃的重复发现只刷新 `last_seen_at`，不堆"没变化的变化"。
func upsertActiveAssetTx(ctx context.Context, tx *sql.Tx, taskID, projectID string,
	spec assetSpec, now string) (string, bool, error) {
	var assetID, prevState string
	qerr := tx.QueryRowContext(ctx,
		`SELECT id, state FROM assets WHERE project_id = ? AND dedup_key = ?`,
		projectID, spec.DedupKey).Scan(&assetID, &prevState)
	existed := qerr == nil
	if qerr != nil && !errors.Is(qerr, sql.ErrNoRows) {
		return "", false, fmt.Errorf("查询已有资产失败: %w", qerr)
	}
	if !existed {
		assetID = uuid.NewString()
	}

	if _, err := tx.ExecContext(ctx, `
		INSERT INTO assets
		  (id, project_id, host, port, type, name, value, dedup_key, state, risk, tags,
		   source_task_id, first_seen_at, last_seen_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', '', '', ?, ?, ?)
		ON CONFLICT(project_id, dedup_key) DO UPDATE SET
		  state = 'open',
		  source_task_id = excluded.source_task_id,
		  last_seen_at = excluded.last_seen_at`,
		assetID, projectID, spec.Host, spec.Port, spec.Type, spec.Name, spec.Value,
		spec.DedupKey, taskID, now, now,
	); err != nil {
		return "", false, fmt.Errorf("沉淀%s资产失败: %w", spec.Type, err)
	}

	switch {
	case !existed:
		if err := recordAssetChangeTx(ctx, tx, assetID, projectID,
			AssetChangeAdded, "", "open", taskID, now); err != nil {
			return "", false, err
		}
	case prevState == "closed":
		if err := recordAssetChangeTx(ctx, tx, assetID, projectID,
			AssetChangeStateChanged, "closed", "open", taskID, now); err != nil {
			return "", false, err
		}
	}
	// 关系链（2026-10-08）：这条资产**该连出去的边**顺手连上 ——
	// 与资产沉淀**同一事务**（要么一起入账、要么一起不入账）。
	// 对端不存在就不连（`linkRelationTx` 按去重键查不到即跳过），不提前造节点。
	if err := linkRelationsForAssetTx(ctx, tx, projectID, spec, taskID, now); err != nil {
		return "", false, err
	}
	return assetID, !existed, nil
}

// IngestFindingsTx 在事务里把一批发现沉淀成资产（执行器收尾的同一事务调用）。
//
// 返回新入库的条数（同键重复发现不算 —— 只刷新最近确认时间）。
// 不需要沉淀的类型**静静跳过**：跳过是有意设计（见文件头"不去重的边界"），
// 不是漏了 —— 所以这里不报错、也不记日志噪音。
//
// ⚠️ 它同时把**被沉淀的那条发现**标成「已入库」—— 发现结果页那一行的状态与
// 确认按钮都跟着变（理由见函数体内那段注释）。子域名不会被标（它没被沉淀）。
func (s *Store) IngestFindingsTx(ctx context.Context, tx *sql.Tx, taskID string,
	findings []FindingRow) (int, error) {
	now := time.Now().UTC().Format(time.RFC3339)
	created := 0
	for _, f := range findings {
		projectID, serr := scopeProjectID(ctx, f.ProjectID)
		if serr != nil {
			return created, serr
		}
		if projectID != "" {
			f.ProjectID = projectID
		}
		if strings.TrimSpace(f.ProjectID) == "" {
			return created, status.InvalidArgument("发现结果缺少项目归属")
		}
		specs := assetsFromFinding(f)
		if len(specs) == 0 {
			continue // 该类不走自动沉淀（子域名走人工确认 / dir 本批不沉淀）
		}
		for _, spec := range specs {
			_, isNew, err := upsertActiveAssetTx(ctx, tx, taskID, f.ProjectID, spec, now)
			if err != nil {
				return created, err
			}
			if isNew {
				created++
			}
		}
		// 这条发现**自己说明的两个资产**之间的关系（目前只有「域名 → IP」）——
		// 两端都是刚 upsert 出来的，与资产沉淀同一事务。
		for _, h := range relationHintsFromFinding(f, specs) {
			if _, err := linkRelationTx(ctx, tx, f.ProjectID, h.fromKey, h.toKey,
				h.relType, taskID, now); err != nil {
				return created, err
			}
		}
		// ★ 状态如实：这类发现已经**自动**入库了，就标成「已入库」。
		//
		//   ⚠️ 不标的话，列表会一直显示「待确认」、确认按钮也一直在，而点了
		//   **不会有任何变化**（资产早就在库里了）—— 显示与事实不符，使用者
		//   会反复点。走 `SetFindingStateTx`（人工复核那个入口）是因为它做的
		//   正是同一件事（pending → 目标态），别为"自动"另开第二个写入口。
		if _, err := s.SetFindingStateTx(ctx, tx, f.ID, FindingIngested); err != nil {
			return created, err
		}
	}
	return created, nil
}

// assetsFromFinding 把一条发现翻成 0~2 条资产规格。
//
// 为什么可能两条：一条 DNS 记录同时说明两件事 —— "这个域名存在"（域名资产）
// 与"它解析到这个地址"（IP 资产）。两条都是**观测事实**，不是重复记账。
func assetsFromFinding(f FindingRow) []assetSpec {
	switch f.FindingType {
	case FindingTypeHost:
		ip := strings.TrimSpace(f.Value)
		if ip == "" {
			return nil
		}
		return []assetSpec{ipSpec(ip)}

	case FindingTypeDnsRecord:
		// value 形状 = 「记录类型 + 空格 + 值」，例如「A 93.184.216.34」「MX mail.example.com」。
		out := make([]assetSpec, 0, 2)
		if t := strings.TrimSpace(f.SourceTarget); t != "" && net.ParseIP(t) == nil {
			// 任务目标是域名（不是 IP 字面量）→ 域名本身也是一条资产
			out = append(out, assetSpec{
				Host: t, Type: AssetTypeDomain, Name: t, Value: t,
				DedupKey: DedupKeyDomain(t),
			})
		}
		if ip := dnsRecordIP(f.Value); ip != "" {
			out = append(out, ipSpec(ip))
		}
		return out

	case FindingTypeHttpEndpoint:
		// value 形状 = 「状态码 + 空格 + URL [｜ 标题 xxx]」，例如「200 https://a/b ｜ 标题 首页」
		raw := httpEndpointURL(f.Value)
		if raw == "" {
			return nil
		}
		u, err := url.Parse(raw)
		if err != nil || u.Host == "" {
			return nil
		}
		return []assetSpec{{
			Host: u.Host, Type: AssetTypeURL, Name: raw, Value: raw,
			DedupKey: DedupKeyWeb(raw),
		}}

	case FindingTypeFingerprint:
		name := strings.TrimSpace(f.Value)
		if name == "" {
			return nil
		}
		host := strings.TrimSpace(f.SourceTarget)
		return []assetSpec{{
			Host: host, Type: AssetTypeFingerprint, Name: name, Value: name,
			DedupKey: DedupKeyFingerprint(host, name),
		}}

	case FindingTypeCertificate:
		// 证书：身份是**证书内容**（SHA-256），不是主机 —— 同一张证书可以挂在
		// 多个主机 / 多个端口上，按主机去重会把它拆成好几条（见 DedupKeyCertificate）。
		info, ok := parseCertificateValue(f.Value)
		if !ok {
			return nil // 认不出哈希 → 跳过，不猜
		}
		host := strings.TrimSpace(f.SourceTarget)
		return []assetSpec{{
			Host:     host,
			Type:     AssetTypeCertificate,
			Name:     certificateAssetName(info, host),
			Value:    info.SHA256,
			DedupKey: DedupKeyCertificate(info.SHA256),
		}}

	case FindingTypeService:
		// 服务：身份是**主机 + 端口 + 服务名**（同一台机器上不同端口的服务是两条）。
		// 名字给服务名（如 `ssh`），`value` 给"服务自己说的原话"（如 `SSH-2.0-OpenSSH_9.0`）
		// —— 资产详情「端口与服务」表的**服务列取 name、识别产品列取 value**。
		info, ok := parseServiceValue(f.Value)
		if !ok {
			return nil // 认不出端口或服务名 → 跳过，不猜
		}
		host := strings.TrimSpace(f.SourceTarget)
		return []assetSpec{{
			Host:     host,
			Port:     info.Port,
			Type:     AssetTypeService,
			Name:     info.Name,
			Value:    info.Product,
			DedupKey: DedupKeyService(host, info.Port, info.Name),
		}}
	}
	// subdomain（走人工确认）/ dir（本批不沉淀）/ 未知类型
	return nil
}

func ipSpec(ip string) assetSpec {
	return assetSpec{Host: ip, Type: AssetTypeIP, Name: ip, Value: ip, DedupKey: DedupKeyIP(ip)}
}

// dnsRecordIP 从「A 93.184.216.34」这种值里取出地址；非 A / AAAA 记录返回空串。
//
// 只认 A / AAAA 是有意的：MX / NS / TXT 的值是主机名或任意文本，
// 拿它们当 IP 资产会把域名塞进"存活主机"里。
func dnsRecordIP(value string) string {
	v := strings.TrimSpace(value)
	i := strings.IndexByte(v, ' ')
	if i <= 0 {
		return ""
	}
	switch strings.ToUpper(v[:i]) {
	case "A", "AAAA":
		rest := strings.TrimSpace(v[i+1:])
		if net.ParseIP(rest) != nil {
			return rest
		}
	}
	return ""
}

// httpEndpointURL 从「200 https://a/b ｜ 标题 首页」里取出 URL（第二段）。
//
// 解析失败返回空串 —— 调用方据此跳过，不猜。
func httpEndpointURL(value string) string {
	fields := strings.Fields(strings.TrimSpace(value))
	if len(fields) < 2 {
		return ""
	}
	return fields[1]
}

// certSegSep 证书发现值的分段符（与 http_endpoint 的「｜ 标题 …」同一套写法）。
const certSegSep = " ｜ "

// certificateInfo 证书发现值里可解析出来的四样。
type certificateInfo struct {
	CommonName string // 证书主体（CN）
	Issuer     string // 颁发者
	NotAfter   string // 到期日 YYYY-MM-DD
	SHA256     string // 证书内容指纹（**身份**，去重键用它）
}

// serviceInfo 服务发现值里可解析出来的三样。
type serviceInfo struct {
	Port    int
	Name    string // 服务名（ssh / ftp / https …）
	Product string // 服务自己说的原话（可空）
}

// NewServiceValue 拼一条服务发现值 —— **格式的唯一出处**：
//
//	`端口 <n> ｜ 服务 <名称> ｜ 产品 <原话>`
//
// （`产品` 段为空时整段省略。）
//
// ⚠️ **端口必须进值里**：`findings` 表**没有端口列**，而服务的去重键要带端口 ——
// 端口不进来，沉淀时就拼不出键，表现为"服务一条都进不了台账"。
// 与 `parseServiceValue` 是一对，同文件、有往返单测。
func NewServiceValue(port int, name, product string) string {
	segs := []string{"端口 " + strconv.Itoa(port), "服务 " + strings.TrimSpace(name)}
	if p := strings.TrimSpace(product); p != "" {
		segs = append(segs, "产品 "+p)
	}
	return strings.Join(segs, certSegSep)
}

// parseServiceValue 解析服务发现值。
//
// 判据落在**带标签的分段**上（不是按位置取第几段）—— 段数少了、顺序变了、
// 中间某段为空，都不会把"服务"读成"产品"。
// **端口非法或服务名为空即拒**（调用方据此跳过，不猜）。
func parseServiceValue(value string) (serviceInfo, bool) {
	var info serviceInfo
	for _, seg := range strings.Split(strings.TrimSpace(value), certSegSep) {
		seg = strings.TrimSpace(seg)
		switch {
		case strings.HasPrefix(seg, "端口 "):
			n, err := strconv.Atoi(strings.TrimSpace(strings.TrimPrefix(seg, "端口 ")))
			if err != nil || n <= 0 || n > 65535 {
				return serviceInfo{}, false
			}
			info.Port = n
		case strings.HasPrefix(seg, "服务 "):
			info.Name = strings.TrimSpace(strings.TrimPrefix(seg, "服务 "))
		case strings.HasPrefix(seg, "产品 "):
			info.Product = strings.TrimSpace(strings.TrimPrefix(seg, "产品 "))
		}
	}
	if info.Port == 0 || info.Name == "" {
		return serviceInfo{}, false
	}
	return info, true
}

// NewCertificateValue 拼一条证书发现值 —— **格式的唯一出处**：
//
//	`<CN> ｜ 颁发者 <O> ｜ 到期 <YYYY-MM-DD> ｜ sha256 <hex>`
//
// 与 `parseCertificateValue` 是**一对**：谁改格式都要两边一起改，所以它们放在
// 同一个文件、由单测钉住"编出来的一定解析得回去"（往返一致）。
// ⚠️ **执行器侧只调本函数，不自己拼字符串** —— 拼两处必然分叉，
// 而分叉的表现是"证书一条都进不了台账"（解析失败即静默跳过）。
func NewCertificateValue(commonName, issuer, notAfter, sha256Hex string) string {
	segs := make([]string, 0, 4)
	if cn := strings.TrimSpace(commonName); cn != "" {
		segs = append(segs, cn)
	}
	if o := strings.TrimSpace(issuer); o != "" {
		segs = append(segs, "颁发者 "+o)
	}
	if d := strings.TrimSpace(notAfter); d != "" {
		segs = append(segs, "到期 "+d)
	}
	segs = append(segs, "sha256 "+strings.TrimSpace(sha256Hex))
	return strings.Join(segs, certSegSep)
}

// parseCertificateValue 解析证书发现值：
//
//	`<CN> ｜ 颁发者 <O> ｜ 到期 <YYYY-MM-DD> ｜ sha256 <hex>`
//
// 判据落在**带标签的分段**上（不是按位置取第几段）—— 段数少了、顺序变了、
// 中间某段是空的，都不会把"颁发者"读成"到期日"。认不出哈希（缺失 / 不是
// 64 位十六进制）返回 ok=false：**没有哈希就没有身份，没有身份就没有去重键**，
// 这时宁可跳过也不猜（调用方 `assetsFromFinding` 据此返回空）。
func parseCertificateValue(value string) (certificateInfo, bool) {
	var info certificateInfo
	for i, seg := range strings.Split(strings.TrimSpace(value), certSegSep) {
		seg = strings.TrimSpace(seg)
		switch {
		case strings.HasPrefix(seg, "颁发者 "):
			info.Issuer = strings.TrimSpace(strings.TrimPrefix(seg, "颁发者 "))
		case strings.HasPrefix(seg, "到期 "):
			info.NotAfter = strings.TrimSpace(strings.TrimPrefix(seg, "到期 "))
		case strings.HasPrefix(seg, "sha256 "):
			info.SHA256 = strings.TrimSpace(strings.TrimPrefix(seg, "sha256 "))
		case i == 0:
			info.CommonName = seg
		}
	}
	if !isSHA256Hex(info.SHA256) {
		return certificateInfo{}, false
	}
	return info, true
}

// isSHA256Hex 报告 s 是不是 64 位十六进制（大小写都算 —— 本函数**只校验形状**，
// 不做任何归一化；归一化会改变去重键，而键的判据只有一份，见 DedupKeyCertificate）。
func isSHA256Hex(s string) bool {
	if len(s) != 64 {
		return false
	}
	for _, r := range s {
		switch {
		case r >= '0' && r <= '9', r >= 'a' && r <= 'f', r >= 'A' && r <= 'F':
		default:
			return false
		}
	}
	return true
}

// certificateAssetName 证书资产的显示名（台账与详情都直接显示这一栏）。
//
// 为什么把「颁发者 / 到期」塞进名字里：**资产表没有这两个字段**，而使用者
// 点开一张证书最想知道的就是"谁签的、什么时候到期"。名字是唯一不用改表结构
// 就能让它们上屏的地方 —— 新增字段要动迁移与协议，收益不成比例。
// 代价是名字偏长，如实记在交付说明的「如实划界」里。
func certificateAssetName(info certificateInfo, host string) string {
	who := info.CommonName
	if who == "" {
		who = host
	}
	if who == "" {
		// CN 与来源主机都空：退回用指纹前 12 位 —— 那是它**真实的身份**，
		// 不是编出来的名字。
		who = "证书 " + info.SHA256[:12]
	}
	parts := make([]string, 0, 2)
	if info.Issuer != "" {
		parts = append(parts, info.Issuer)
	}
	if info.NotAfter != "" {
		parts = append(parts, "到期 "+info.NotAfter)
	}
	if len(parts) == 0 {
		return who
	}
	return who + "（" + strings.Join(parts, " · ") + "）"
}
