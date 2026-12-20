// 指纹识别执行路径（执行器第六批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是**被动识别**：对目标 Web 端口取一次响应（每端口先 HTTPS 后 HTTP
// 各至多一次，不跟随跳转），按保守签名表从响应头、页面特征与 Cookie 三处
// 认已知组件，每认出一样记一条发现（findings 表，类型 fingerprint，
// 状态 pending）。签名表只收"一眼能认"的特征 —— 宁可认不出，也不猜。
// 不做的是：主动引爆破特征路径（/wp-admin 之类，那是内容发现的范畴）、
// 版本号级别的精确判断（响应头里的版本只随证据展示，不当结论）。
//
// ## 出站边界
//
// 与 HTTP 探测共用同一份带护栏的客户端（webclient.go）：目标与端口都在
// 授权集内才发请求，不跟随跳转。
//
// ## 判级
//
// 与 HTTP 探测一致：目标无法解析 = 任务失败；没有 Web 服务或认不出
// 任何特征 = 真结果（成功、0 条）。

package executor

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// fingerprintSig 是一条指纹签名：只收"一眼能认"的特征。
type fingerprintSig struct {
	Name     string         // 组件名（发现值）
	Where    string         // 特征位置：header / body / cookie
	Header   string         // Where=header 时要看的头名（如 Server）
	Pattern  *regexp.Regexp // 匹配规则
	Evidence string         // 给人看的证据说明
}

// fingerprintSigs 保守签名表（内置第一批）。认不出 ≠ 没有，只是不猜。
var fingerprintSigs = []fingerprintSig{
	// ---- 响应头 ----
	{Name: "nginx", Where: "header", Header: "Server",
		Pattern: regexp.MustCompile(`(?i)^nginx`), Evidence: "Server 响应头"},
	{Name: "Apache", Where: "header", Header: "Server",
		Pattern: regexp.MustCompile(`(?i)^apache`), Evidence: "Server 响应头"},
	{Name: "IIS", Where: "header", Header: "Server",
		Pattern: regexp.MustCompile(`(?i)^microsoft-iis`), Evidence: "Server 响应头"},
	{Name: "LiteSpeed", Where: "header", Header: "Server",
		Pattern: regexp.MustCompile(`(?i)^litespeed`), Evidence: "Server 响应头"},
	{Name: "openresty", Where: "header", Header: "Server",
		Pattern: regexp.MustCompile(`(?i)^openresty`), Evidence: "Server 响应头"},
	{Name: "PHP", Where: "header", Header: "X-Powered-By",
		Pattern: regexp.MustCompile(`(?i)php`), Evidence: "X-Powered-By 响应头"},
	{Name: "ASP.NET", Where: "header", Header: "X-Powered-By",
		Pattern: regexp.MustCompile(`(?i)asp\.net`), Evidence: "X-Powered-By 响应头"},
	{Name: "Express", Where: "header", Header: "X-Powered-By",
		Pattern: regexp.MustCompile(`(?i)express`), Evidence: "X-Powered-By 响应头"},
	{Name: "Next.js", Where: "header", Header: "X-Powered-By",
		Pattern: regexp.MustCompile(`(?i)next\.js`), Evidence: "X-Powered-By 响应头"},
	// ---- 页面特征（正文前 64KB）----
	{Name: "WordPress", Where: "body",
		Pattern: regexp.MustCompile(`(?i)wp-content|wp-includes`), Evidence: "页面引用 wp-content/wp-includes"},
	{Name: "Drupal", Where: "body",
		Pattern: regexp.MustCompile(`(?i)drupal`), Evidence: "页面含 Drupal 特征"},
	{Name: "Joomla", Where: "body",
		Pattern: regexp.MustCompile(`(?i)/media/joomla/|joomla!`), Evidence: "页面含 Joomla 特征"},
	{Name: "Next.js", Where: "body",
		Pattern: regexp.MustCompile(`__NEXT_DATA__`), Evidence: "页面含 __NEXT_DATA__"},
	{Name: "Nuxt", Where: "body",
		Pattern: regexp.MustCompile(`__NUXT__`), Evidence: "页面含 __NUXT__"},
	{Name: "jQuery", Where: "body",
		Pattern: regexp.MustCompile(`(?i)jquery[.-]`), Evidence: "页面引用 jQuery"},
	{Name: "Vue.js", Where: "body",
		Pattern: regexp.MustCompile(`(?i)data-v-app|vue(\.runtime)?\.global\.js`), Evidence: "页面含 Vue 特征"},
	{Name: "GitLab", Where: "body",
		Pattern: regexp.MustCompile(`(?i)gitlab`), Evidence: "页面含 GitLab 特征"},
	{Name: "phpMyAdmin", Where: "body",
		Pattern: regexp.MustCompile(`(?i)phpmyadmin`), Evidence: "页面含 phpMyAdmin 特征"},
	{Name: "Ant Design", Where: "body",
		Pattern: regexp.MustCompile(`(?i)ant-design|antd[-.]`), Evidence: "页面引用 Ant Design"},
	{Name: "Element UI", Where: "body",
		Pattern: regexp.MustCompile(`(?i)element-ui|el-button`), Evidence: "页面引用 Element UI"},
	// ---- Cookie 名 ----
	{Name: "PHP", Where: "cookie",
		Pattern: regexp.MustCompile(`(?i)^PHPSESSID$`), Evidence: "PHPSESSID 会话 Cookie"},
	{Name: "Java", Where: "cookie",
		Pattern: regexp.MustCompile(`(?i)^JSESSIONID$`), Evidence: "JSESSIONID 会话 Cookie"},
	{Name: "ASP.NET", Where: "cookie",
		Pattern: regexp.MustCompile(`(?i)^ASP\.NET_SessionId$`), Evidence: "ASP.NET 会话 Cookie"},
	{Name: "Django", Where: "cookie",
		Pattern: regexp.MustCompile(`(?i)^csrftoken$`), Evidence: "csrftoken 会话 Cookie"},
	{Name: "Laravel", Where: "cookie",
		Pattern: regexp.MustCompile(`(?i)^laravel_session$`), Evidence: "Laravel 会话 Cookie"},
}

// runFingerprint 执行一次指纹识别。
func (e *Executor) runFingerprint(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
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
			[]string{"授权状态已失效，指纹识别未发起"})
		return
	}

	findings, lines, ok, summary := collectFingerprints(
		ctx, t.ID, t.ProjectID, t.Target, ports, e.ua(), e.schemes(),
		func(done, total int) {
			progress := done * 100 / total
			e.updateProgress(t, progress)
			e.publish(t, progress, "")
		}, e.limitWait)
	e.finalize(t, ok, summary, nil, findings, lines)
}

// collectFingerprints 逐端口取响应并按签名表识别（顺序探测，与 HTTP 探测同构）。
// 返回：发现记录、日志行、任务是否成功、摘要。
func collectFingerprints(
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

	total := len(ports) * len(schemes)
	lines := []string{
		fmt.Sprintf("开始执行 · 类型 fingerprint · 目标 %s · 端口 %s · 被动识别（不引爆破路径）",
			target, joinPorts(ports)),
	}

	allowedSet := make(map[int]bool, len(ports))
	for _, p := range ports {
		allowedSet[p] = true
	}
	client := newGuardedWebClient(host, allowedSet)

	var (
		findings []storage.FindingRow
		answered int
		dnsFail  bool
		// limitFail = 有请求**因为等不到限速额度而根本没发出去**（见 `isLimitWaitFailure`）。
		limitFail bool
		done      int
		now       = time.Now().UTC().Format(time.RFC3339)
	)
	step := func() {
		done++
		if onProgress != nil && (done%len(schemes) == 0 || done == total) {
			onProgress(done, total)
		}
	}
	for _, port := range ports {
		for _, scheme := range schemes {
			probeURL := fmt.Sprintf("%s://%s", scheme, net.JoinHostPort(host, fmt.Sprint(port)))
			if scheme == "https" && port == 443 {
				probeURL = "https://" + host
			}
			if scheme == "http" && port == 80 {
				probeURL = "http://" + host
			}

			req, err := http.NewRequestWithContext(ctx, http.MethodGet, probeURL, nil)
			if err != nil {
				lines = append(lines, fmt.Sprintf("%s：请求构造失败（%v）", probeURL, err))
				step()
				continue
			}
			req.Header.Set("User-Agent", ua)
			// 限速等待走 `doHTTPWith`（唯一 HTTP 请求入口）—— 见其注释。
			resp, err := doHTTPWith(client, req, limit)
			if err != nil {
				var dnsErr *net.DNSError
				if isLimitWaitFailure(err) {
					limitFail = true
					lines = append(lines, fmt.Sprintf("%s：限速等待超时，请求未发出", probeURL))
				} else if errors.As(err, &dnsErr) && dnsErr.IsNotFound {
					dnsFail = true
					lines = append(lines, fmt.Sprintf("%s：域名无法解析", probeURL))
				} else {
					lines = append(lines, fmt.Sprintf("%s：无应答（%s）", probeURL, abbreviate(err.Error())))
				}
				step()
				continue
			}

			answered++
			// 正文只读前 64KB（<title> 与绝大多数特征都在头部）
			raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
			resp.Body.Close()

			matched := matchFingerprints(resp, raw)
			if len(matched) > 0 {
				for _, name := range matched {
					findings = append(findings, storage.NewFinding(
						taskID, projectID, storage.FindingTypeFingerprint,
						name, target, now))
				}
				lines = append(lines, fmt.Sprintf("%s → 识别出 %s",
					probeURL, strings.Join(matched, "、")))
			} else {
				lines = append(lines, fmt.Sprintf("%s → %d（无可识别特征）",
					probeURL, resp.StatusCode))
			}
			step()
		}
	}

	ok := (!dnsFail || answered > 0) && !limitFail
	summary := fmt.Sprintf("识别出 %d 项指纹", len(findings))
	if len(findings) == 0 && ok {
		summary = "0 项指纹（没有可识别的特征）"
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

// matchFingerprints 按签名表核对一次响应：响应头、页面特征（正文前 64KB）、
// Cookie 名三处。同一组件只记一条（先认到的特征作证据）。
// 返回的是发现值：「组件名（证据）」。
func matchFingerprints(resp *http.Response, body []byte) []string {
	seen := map[string]bool{}
	var out []string
	add := func(name, evidence string) {
		if !seen[name] {
			seen[name] = true
			out = append(out, name+"（"+evidence+"）")
		}
	}
	for _, sig := range fingerprintSigs {
		switch sig.Where {
		case "header":
			if v := resp.Header.Get(sig.Header); v != "" && sig.Pattern.MatchString(v) {
				add(sig.Name, sig.Evidence)
			}
		case "body":
			if sig.Pattern.Match(body) {
				add(sig.Name, sig.Evidence)
			}
		case "cookie":
			for _, c := range resp.Cookies() {
				if sig.Pattern.MatchString(c.Name) {
					add(sig.Name, sig.Evidence)
					break
				}
			}
		}
	}
	return out
}
