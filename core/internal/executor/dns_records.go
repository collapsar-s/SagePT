// DNS 记录解析执行路径（执行器第三批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是：对目标域名逐类解析常见记录（A / AAAA / CNAME / MX / TXT / NS），
// 每条记录记为一条发现（findings 表，类型 dns_record，状态 pending）。
// 不做的是：不与目标主机建立任何连接（RiskLow 的依据）；确认入库也不产生
// 资产 ——「确认后进资产」的语义只给了子域名（核心单点规则），DNS 记录
// 确认后停在「已入库」状态，供报告与追溯。
//
// ## 出站边界（与子域名收集同一条纪律）
//
// DNS 查询走系统解析器 —— 没有新增出站面；查询结果只记录、不拨号。
//
// ## 判级
//
// 每类记录的一次查询要么"有答案"（有记录 / 确定不存在 NXDOMAIN），要么
// "没答案"（解析器故障）。全部查询都没答案 = DNS 不可用，任务按失败收尾；
// 域名不存在（NXDOMAIN）是真结果：成功、0 条记录。

package executor

import (
	"context"
	"fmt"
	"net"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// dnsRecordTypes 是本执行器查询的记录类型（日志里给人看的清单）。
const dnsRecordTypes = "A/AAAA/CNAME/MX/TXT/NS"

// dnsQueryCount 是查询次数（A/AAAA 合并一次 LookupHost，共 5 次）。
const dnsQueryCount = 5

// runDnsRecords 执行一次 DNS 记录解析。
func (e *Executor) runDnsRecords(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	// DNS 记录解析只对域名有意义：IP 目标没有"这条域名的记录"可言，
	// 按失败收尾并写明原因，而不是拼出一个不存在的域名去查。
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，DNS 查询未发起"})
		return
	}
	if net.ParseIP(t.Target) != nil {
		e.finalize(t, false, "目标不是域名",
			nil, nil, []string{
				fmt.Sprintf("目标「%s」是 IP 地址，DNS 记录解析需要域名目标，任务按失败收尾", t.Target)})
		return
	}

	res := e.deps.Resolver
	if res == nil {
		res = net.DefaultResolver
	}

	findings, lines, ok, summary := collectDnsRecords(
		ctx, res, t.ID, t.ProjectID, t.Target)
	e.finalize(t, ok, summary, nil, findings, lines)
}

// collectDnsRecords 逐类查询记录（6 条查询，量小不做并发）。
// 全部查询共用一个超时预算：解析器不可用时 6 条一起快速失败，
// 而不是各等 3 秒把任务拖到 18 秒。
// 返回：发现记录、日志行、任务是否成功、摘要。
func collectDnsRecords(
	ctx context.Context,
	res resolver,
	taskID, projectID, target string,
) ([]storage.FindingRow, []string, bool, string) {
	ctx, cancel := context.WithTimeout(ctx, 6*dnsTimeout)
	defer cancel()

	now := time.Now().UTC().Format(time.RFC3339)
	lines := []string{
		fmt.Sprintf("开始执行 · 类型 dns · 目标 %s · 查询 %s", target, dnsRecordTypes),
	}

	var (
		findings []storage.FindingRow
		answered int // 有答案的查询数（含"确定不存在"）
		failed   int // 解析器故障数
		add      = func(recType, value string) {
			findings = append(findings, storage.NewFinding(
				taskID, projectID, storage.FindingTypeDnsRecord,
				recType+" "+value, target, now))
		}
	)

	// ---- A / AAAA（一次 LookupHost 同时给出两族地址）----
	if ips, err := res.LookupHost(ctx, target); err == nil {
		answered++
		for _, ip := range ips {
			recType := "A"
			if strings.Contains(ip, ":") {
				recType = "AAAA"
			}
			add(recType, ip)
			lines = append(lines, fmt.Sprintf("%s %s", recType, ip))
		}
	} else if isNXDOMAIN(err) {
		// 域名不存在是确定的答案：成功、0 条，后面的查询不用再问
		lines = append(lines, fmt.Sprintf("%s：域名不存在（NXDOMAIN）", target))
		return findings, append(lines, "执行完成 · 0 条记录（域名不存在）"),
			true, "0 条记录（域名不存在）"
	} else {
		failed++
		lines = append(lines, fmt.Sprintf("A/AAAA：查询失败（%v）", err))
	}

	// ---- CNAME（指向自身的不算别名，不记）----
	if cname, err := res.LookupCNAME(ctx, target); err == nil {
		answered++
		if alias := strings.TrimSuffix(cname, "."); alias != "" && alias != target {
			add("CNAME", alias)
			lines = append(lines, fmt.Sprintf("CNAME %s", alias))
		}
	} else if !isNXDOMAIN(err) {
		failed++
		lines = append(lines, fmt.Sprintf("CNAME：查询失败（%v）", err))
	} else {
		answered++
	}

	// ---- MX ----
	if mxs, err := res.LookupMX(ctx, target); err == nil {
		answered++
		for _, mx := range mxs {
			host := strings.TrimSuffix(mx.Host, ".")
			add("MX", fmt.Sprintf("%d %s", mx.Pref, host))
			lines = append(lines, fmt.Sprintf("MX %d %s", mx.Pref, host))
		}
	} else if !isNXDOMAIN(err) {
		failed++
		lines = append(lines, fmt.Sprintf("MX：查询失败（%v）", err))
	} else {
		answered++
	}

	// ---- TXT（逐条字符串记录）----
	if txts, err := res.LookupTXT(ctx, target); err == nil {
		answered++
		for _, txt := range txts {
			add("TXT", txt)
			lines = append(lines, fmt.Sprintf("TXT %s", txt))
		}
	} else if !isNXDOMAIN(err) {
		failed++
		lines = append(lines, fmt.Sprintf("TXT：查询失败（%v）", err))
	} else {
		answered++
	}

	// ---- NS ----
	if nss, err := res.LookupNS(ctx, target); err == nil {
		answered++
		for _, ns := range nss {
			host := strings.TrimSuffix(ns.Host, ".")
			add("NS", host)
			lines = append(lines, fmt.Sprintf("NS %s", host))
		}
	} else if !isNXDOMAIN(err) {
		failed++
		lines = append(lines, fmt.Sprintf("NS：查询失败（%v）", err))
	} else {
		answered++
	}

	summary := fmt.Sprintf("解析出 %d 条 DNS 记录（5 类查询中 %d 类有答案）",
		len(findings), answered)
	if len(findings) == 0 {
		summary = "0 条记录（域名存在但无可见记录）"
	}
	ok := failed < dnsQueryCount
	if !ok {
		summary = "DNS 解析不可用，任务按失败收尾"
		lines = append(lines, "所有查询均失败，任务按失败收尾")
	}
	return findings, append(lines, "执行完成 · "+summary), ok, summary
}
