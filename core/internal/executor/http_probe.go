// HTTP 探测执行路径（执行器第四批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是：对目标 Web 端口发少量 GET 请求（每端口先 HTTPS 后 HTTP 各至多
// 一次，不跟随跳转、不提交任何数据），把应答的端点记为一条发现
//（findings 表，类型 http_endpoint，状态 pending），带状态码与页面标题。
// 不做的是：不跟随跳转（跳转目标没被授权，跟出去就是越界请求）、
// 不做目录爆破 / 指纹识别（那是另外两类能力，登记后按同一调度接入）。
//
// ## 证书（2026-10-08 证书批）
//
// HTTPS 那一次应答里顺手把对端证书也记一条发现（类型 `certificate`）——
// **复用这次握手**（`http.Response.TLS`），**不额外连一次目标**。
// ⚠️ 由此的边界：证书是**这条探测路径的副产品**，不是独立探测能力 ——
// 只跑端口扫描不会有证书发现。要不要把它做成独立能力，等所有者拍板
// （已登记在交付说明的「如实划界」）。
//
// ## 出站边界（与端口扫描同一纪律）
//
// 每次建连前核对「目标 + 端口」都在本任务的授权集里 —— 传输层拨号器
// 统一拦截，不是在调用点逐个判断；跳转被禁用后请求不会跑到别的域名。
//
// ## 判级
//
// 与端口扫描同判级：目标无法解析 = 任务失败；端口没有 Web 服务 =
// 真结果（成功、0 条发现）。

package executor

import (
	"context"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// httpProbeTimeout 单个请求的超时；httpAskTimeout 域名解析判级沿用同一量级。
// ⚠️ User-Agent 的**出厂默认与取值入口**已收到 `executor.go`（`HttpUserAgent` / `e.ua()`）——
//
//	原先这里另有一个 `httpUserAgent` 常量，那是"第二份定义"（2026-10-13 已删）。
const httpProbeTimeout = 5 * time.Second

// httpProbeDefaults 是不填端口时的默认探测端口（常用 Web 端口，
// 是门禁"常用端口"授权语义的子集）。
var httpProbeDefaults = []int{80, 443}

var titleRe = regexp.MustCompile(`(?is)<title[^>]*>(.*?)</title>`)

// runHttpProbe 执行一次 HTTP 探测。
func (e *Executor) runHttpProbe(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	ports := t.Ports
	if len(ports) == 0 {
		ports = httpProbeDefaults
	}
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，HTTP 探测未发起"})
		return
	}

	findings, lines, ok, summary := collectHttpProbes(
		ctx, t.ID, t.ProjectID, t.Target, ports, e.ua(), e.schemes(),
		func(done, total int) {
			progress := done * 100 / total
			e.updateProgress(t, progress)
			e.publish(t, progress, "")
		}, e.limitWait)
	e.finalize(t, ok, summary, nil, findings, lines)
}

// collectHttpProbes 逐端口探测（先 HTTPS 后 HTTP）。
// 返回：发现记录、日志行、任务是否成功、摘要。
func collectHttpProbes(
	ctx context.Context,
	taskID, projectID, target string,
	ports []int,
	ua string,
	schemes []string,
	onProgress func(done, total int),
	// limit = 等限速放行（nil = 不限速）；每一次发包都要过它。
	limit limitGate,
) ([]storage.FindingRow, []string, bool, string) {
	host, ports := webTarget(target, ports)

	total := len(ports) * len(schemes) // 每端口按配置的协议顺序各一次
	lines := []string{
		fmt.Sprintf("开始执行 · 类型 http · 目标 %s · 端口 %s · 每端口按 %s 顺序尝试",
			target, joinPorts(ports), strings.Join(schemes, " → ")),
	}

	// 出站授权集：只有本任务的端口能出去（完整网址目标 = 只有它自己的端口）。
	allowedSet := make(map[int]bool, len(ports))
	for _, p := range ports {
		allowedSet[p] = true
	}
	client := newGuardedWebClient(host, allowedSet)

	var (
		findings  []storage.FindingRow
		answered  int
		endpoints int // 只数 http_endpoint —— 证书也进 findings，不能拿 len(findings) 当端点数
		certs     int
		dnsFail   bool
		// limitFail = 有请求**因为等不到限速额度而根本没发出去**。
		// 与 dnsFail 同一处置（任务失败），理由见 `isLimitWaitFailure`。
		limitFail bool
		now       = time.Now().UTC().Format(time.RFC3339)
	)
	probe := func(port int, scheme string) {
		probeURL := fmt.Sprintf("%s://%s", scheme, net.JoinHostPort(host, strconv.Itoa(port)))
		if scheme == "https" && port == 443 {
			probeURL = fmt.Sprintf("https://%s", host)
		}
		if scheme == "http" && port == 80 {
			probeURL = fmt.Sprintf("http://%s", host)
		}

		req, err := http.NewRequestWithContext(ctx, http.MethodGet, probeURL, nil)
		if err != nil {
			lines = append(lines, fmt.Sprintf("%s：请求构造失败（%v）", probeURL, err))
			return
		}
		req.Header.Set("User-Agent", ua)
		// 限速等待走 `doHTTPWith`（唯一 HTTP 请求入口）—— 见其注释。
		resp, err := doHTTPWith(client, req, limit)
		if err != nil {
			var dnsErr *net.DNSError
			if isLimitWaitFailure(err) {
				// **没发出去** ≠ "目标没答"：这条要单独记，否则摘要会写成
				// "目标没有响应的 Web 服务"（实际是平台自己踩了刹车）。
				limitFail = true
				lines = append(lines, fmt.Sprintf("%s：限速等待超时，请求未发出", probeURL))
				return
			}
			if errors.As(err, &dnsErr) && dnsErr.IsNotFound {
				dnsFail = true
				lines = append(lines, fmt.Sprintf("%s：域名无法解析", probeURL))
				return
			}
			lines = append(lines, fmt.Sprintf("%s：无应答（%v）", probeURL, abbreviate(err.Error())))
			return
		}
		defer resp.Body.Close()
		answered++

		// 证书（2026-10-08 证书批）：**复用这次握手** —— `resp.TLS` 是标准库在
		// https 响应上附带的连接状态（握手已经完成，证书就在里面），
		// **不额外连一次目标**。这是"证书这批最便宜"的由来。
		// ⚠️ 由此的边界：只跑端口扫描不会有证书发现，要跑「HTTP 探测」才有。
		if scheme == "https" && resp.TLS != nil && len(resp.TLS.PeerCertificates) > 0 {
			if value, brief := certObservation(resp.TLS.PeerCertificates[0]); value != "" {
				findings = append(findings, storage.NewFinding(
					taskID, projectID, storage.FindingTypeCertificate, value, target, now))
				certs++
				lines = append(lines, fmt.Sprintf("%s → 证书 %s", probeURL, brief))
			}
		}

		title := extractTitle(resp.Body)
		value := fmt.Sprintf("%d %s", resp.StatusCode, probeURL)
		if title != "" {
			value += " ｜ 标题 " + title
		}
		findings = append(findings, storage.NewFinding(
			taskID, projectID, storage.FindingTypeHttpEndpoint, value, target, now))
		endpoints++
		lines = append(lines, fmt.Sprintf("%s → %d%s",
			probeURL, resp.StatusCode, titleSuffix(title)))
	}

	done := 0
	step := func() {
		done++
		if onProgress != nil && (done%len(schemes) == 0 || done == total) {
			onProgress(done, total)
		}
	}
	for _, port := range ports {
		for _, scheme := range schemes {
			probe(port, scheme)
			step()
		}
	}

	ok := (!dnsFail || answered > 0) && !limitFail
	summary := fmt.Sprintf("探测到 %d 个 Web 端点", endpoints)
	if certs > 0 {
		summary += fmt.Sprintf("、%d 张证书", certs)
	}
	if endpoints == 0 && ok {
		summary = "0 个端点（目标没有响应的 Web 服务）"
	}
	if !ok {
		if limitFail {
			summary = "限速等待超时（部分请求未发出），任务按失败收尾"
			lines = append(lines, "有请求因等不到「全平台速率上限」的额度而未发出，任务按失败收尾")
		} else {
			summary = "目标无法解析，任务按失败收尾"
			lines = append(lines, "域名无法解析，任务按失败收尾")
		}
	}
	return findings, append(lines, "执行完成 · "+summary), ok, summary
}

// extractTitle 从应答正文里抠页面标题（只读前 64KB，够 <title> 落在头部）。
func extractTitle(body io.Reader) string {
	raw, err := io.ReadAll(io.LimitReader(body, 64<<10))
	if err != nil {
		return ""
	}
	m := titleRe.FindSubmatch(raw)
	if m == nil {
		return ""
	}
	title := strings.Join(strings.Fields(string(m[1])), " ")
	if length := len([]rune(title)); length > 80 {
		title = string([]rune(title)[:80]) + "…"
	}
	return title
}

func titleSuffix(title string) string {
	if title == "" {
		return ""
	}
	return " ｜ 标题 " + title
}

// certObservation 从对端**叶子证书**取出（发现值, 日志摘要）。
//
// 发现值的格式由 `storage.NewCertificateValue` 定 —— 那是**格式的唯一出处**
// （与解析它的 `parseCertificateValue` 同一个文件，有往返单测钉着）。
// 摘要只给人看，不参与任何判据。
func certObservation(leaf *x509.Certificate) (string, string) {
	if leaf == nil {
		return "", ""
	}
	sum := sha256.Sum256(leaf.Raw)
	hexSum := hex.EncodeToString(sum[:])

	cn := strings.TrimSpace(leaf.Subject.CommonName)
	issuer := ""
	if len(leaf.Issuer.Organization) > 0 {
		issuer = strings.TrimSpace(leaf.Issuer.Organization[0])
	}
	if issuer == "" {
		issuer = strings.TrimSpace(leaf.Issuer.CommonName)
	}
	notAfter := leaf.NotAfter.UTC().Format("2006-01-02")

	who := cn
	if who == "" {
		who = hexSum[:12] // 没有 CN 就用指纹前缀 —— 那是它真实的身份，不是编的
	}
	brief := who + "（"
	if issuer != "" {
		brief += issuer + " · "
	}
	brief += "到期 " + notAfter + "）"

	return storage.NewCertificateValue(cn, issuer, notAfter, hexSum), brief
}

func abbreviate(s string) string {
	if len(s) > 120 {
		return s[:120] + "…"
	}
	return s
}
