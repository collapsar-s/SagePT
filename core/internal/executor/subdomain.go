// 子域名收集执行路径（执行器第二批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是**DNS 字典枚举**：对内置常用前缀（subdomainCandidates）逐个拼出
// 候选域名并查询解析，解析成功即记为一条发现（findings 表，状态 pending）。
// 不做的是：不与目标主机建立任何连接（RiskLow 的依据）、不做证书透明度
// / 外部工具级的大规模枚举（登记外部工具属后续批次）。
//
// ## 出站边界（与端口扫描同一纪律的对齐说明）
//
// DNS 查询走系统解析器 —— 与门禁解析目标、端口扫描解析域名用的是
// **同一条既有通道**，没有新增出站面。发现的子域名只记录、不拨号。
//
// ## 产出去向
//
// 发现写 findings 表（ingest_state=pending）：资产的颗粒度是
// 「项目+IP+端口」（2026-09-19 定案），子域名没有端口语义，
// 不自动进资产 ——「待确认」如实停着，人工确认写入口属后续批次。

package executor

import (
	"context"
	"errors"
	"fmt"
	"net"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// dnsTimeout 单个候选的解析超时。超时/失败按"查询失败"计，不算任务失败。
const dnsTimeout = 3 * time.Second

// subdomainCandidates 内置候选前缀（最小常用字典）。
// 真实场景的大规模枚举（证书透明度、外部工具）登记后按同一调度接入。
var subdomainCandidates = []string{
	"www", "mail", "ftp", "api", "dev", "test", "staging", "vpn",
	"ns1", "ns2", "smtp", "pop", "imap", "blog", "shop", "admin",
	"portal", "git", "gitlab", "jenkins", "wiki", "oa", "crm", "erp",
	"m", "mobile", "app", "static", "img", "cdn", "ws", "gw",
	"db", "redis", "es", "k8s", "sso", "auth", "id", "pay",
}

// resolver 抽象 DNS 解析：net.DefaultResolver 天然满足，测试注入替身用。
// 不直接用 *net.Resolver 类型字段，是为了让替身不必伪装 net.Resolver 的全部方法。
// 方法集覆盖两个执行器的需要：子域名收集只查地址，DNS 记录解析查全部类型。
type resolver interface {
	LookupHost(ctx context.Context, host string) ([]string, error)
	LookupCNAME(ctx context.Context, host string) (string, error)
	LookupMX(ctx context.Context, name string) ([]*net.MX, error)
	LookupTXT(ctx context.Context, name string) ([]string, error)
	LookupNS(ctx context.Context, name string) ([]*net.NS, error)
}

// runSubdomain 执行一次子域名收集。
func (e *Executor) runSubdomain(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	res := e.deps.Resolver
	if res == nil {
		res = net.DefaultResolver
	}
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，子域名查询未发起"})
		return
	}

	// 进度节流（与端口扫描同一理由）：逐候选发事件会把总线打爆。
	onProgress := func(done, total int) {
		progress := done * 100 / total
		e.updateProgress(t, progress)
		e.publish(t, progress, "")
	}

	findings, detailLines, found, failed := collectSubdomains(
		ctx, res, t.ID, t.ProjectID, t.Target,
		subdomainCandidates, onProgress, e.workers())

	lines := append([]string{
		fmt.Sprintf("开始执行 · 类型 %s · 目标 %s · 内置字典 %d 个候选前缀",
			t.Type, t.Target, len(subdomainCandidates)),
	}, detailLines...)

	// 全部查询失败 = 解析器不可用，任务按失败收尾（与端口扫描的
	// "目标无法解析"同一判级）；全部"不存在"是真结果，成功、0 发现。
	scanOK := failed < len(subdomainCandidates)
	summary := fmt.Sprintf("发现 %d / 候选 %d 子域名", found, len(subdomainCandidates))
	lines = append(lines, "执行完成 · "+summary)
	if !scanOK {
		summary = "DNS 解析不可用，任务按失败收尾"
		lines = append(lines, "所有查询均失败，任务按失败收尾")
	}
	e.finalize(t, scanOK, summary, nil, findings, lines)
}

// collectSubdomains 对每个候选前缀做一次解析（并发度 = workers，★ 2026-10-25
// 扫描参数批起由「扫描并发档位」配置，调用点传 `e.workers()`）。
// 返回：发现记录、逐候选明细（日志行）、成功数、查询失败数。
// "不存在"（NXDOMAIN）是正常枚举结果，不算失败；只有解析器故障才计入失败。
func collectSubdomains(
	ctx context.Context,
	res resolver,
	taskID, projectID, target string,
	candidates []string,
	onProgress func(done, total int),
	workers int,
) ([]storage.FindingRow, []string, int, int) {
	var (
		mu         sync.Mutex
		findings   []storage.FindingRow
		lines      []string
		done       int
		foundCount int
		errCount   int
		wg         sync.WaitGroup
		sem        = make(chan struct{}, workers)
	)
	progressStep := len(candidates) / 100
	if progressStep < 1 {
		progressStep = 1
	}

	for _, cand := range candidates {
		// 取消检查（★ 2026-10-25）：不再发起新解析，没查的候选不计入结果。
		if ctx.Err() != nil {
			break
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(cand string) {
			defer wg.Done()
			defer func() { <-sem }()

			sub := cand + "." + target
			ips, err := lookupWithTimeout(ctx, res, sub)

			mu.Lock()
			done++
			var line string
			switch {
			case err == nil:
				foundCount++
				findings = append(findings, storage.NewFinding(
					taskID, projectID, storage.FindingTypeSubdomain,
					sub, target, time.Now().UTC().Format(time.RFC3339)))
				line = fmt.Sprintf("%s：解析成功（%d 个地址）", sub, len(ips))
			case isNXDOMAIN(err):
				line = fmt.Sprintf("%s：不存在", sub)
			default:
				errCount++
				line = fmt.Sprintf("%s：查询失败（%v）", sub, err)
			}
			lines = append(lines, line)
			fire := onProgress != nil &&
				(done%progressStep == 0 || done == len(candidates))
			mu.Unlock()

			if fire {
				onProgress(done, len(candidates))
			}
		}(cand)
	}
	wg.Wait()
	return findings, lines, foundCount, errCount
}

func lookupWithTimeout(ctx context.Context, res resolver, host string) ([]string, error) {
	// 任务 ctx 作父（★ 2026-10-25 取消接真）：任务被取消时在途解析一并中止。
	c, cancel := context.WithTimeout(ctx, dnsTimeout)
	defer cancel()
	return res.LookupHost(c, host)
}

// isNXDOMAIN 区分"域名不存在"（正常枚举结果）与"解析器坏了"（环境故障）。
func isNXDOMAIN(err error) bool {
	var dnsErr *net.DNSError
	if errors.As(err, &dnsErr) {
		return dnsErr.IsNotFound
	}
	return false
}
