// 内容发现执行路径（执行器第七批，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是**目录与文件发现**：按内置常用路径字典（dirscanPaths，50 条）
// 对目标 Web 端口发 GET 请求，非 404 特征的应答记为一条发现（findings 表，
// 类型 dir，状态 pending，带状态码）。带**软 404 识别**：先用一个随机不
// 存在的路径探基线，之后凡是「状态码 + 正文长度」与基线一致的路径都按
// 不存在处理 —— 不识别软 404 会满屏假发现。
// 不做的是：不用外部大字典（每端口请求量有硬上限，见 dirscanPaths）、
// 不跟随跳转、不对发现的内容做进一步爬取。
//
// ## 请求量控制
//
// 每端口 = 1 次探活（先 HTTPS 后 HTTP 定协议）+ 1 次软 404 基线 +
// 至多 50 条字典路径，总计约 52 次 —— 写进工具登记的 Impact，量有硬上限。
//
// ## 出站边界与判级
//
// 与 HTTP 探测共用带护栏客户端（webclient.go）；目标无法解析 = 失败，
// 端口没有 Web 服务 = 真结果（0 条）。

package executor

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// dirscanPaths 内置常用路径字典（第一批，小而常用）。
// 量大、带爆破性质的字典属于外部工具范畴，登记后按同一调度接入。
var dirscanPaths = []string{
	"/robots.txt", "/sitemap.xml", "/favicon.ico", "/crossdomain.xml",
	"/.env", "/.git/HEAD", "/.svn/entries", "/.DS_Store", "/web.config",
	"/admin", "/admin/", "/administrator", "/login", "/signin", "/logout",
	"/register", "/signup", "/dashboard", "/console", "/manage", "/manager",
	"/api", "/api/", "/api/v1", "/api/v2", "/graphql", "/swagger", "/swagger.json",
	"/api-docs", "/docs", "/doc", "/help", "/status", "/health", "/healthz",
	"/actuator", "/actuator/health", "/metrics", "/server-status", "/info",
	"/debug", "/phpinfo.php", "/test", "/backup", "/backups", "/db.sql",
	"/dump.sql", "/config.php", "/configuration.php", "/wp-login.php",
	"/uploads", "/static", "/assets", "/media", "/tmp",
}

// dirscanBaselinePath 是软 404 基线用的路径（刻意生僻，不该真实存在）。
const dirscanBaselinePath = "/sagept-probe-nonexistent-9x7q"

// dirscanTimeout 是整次枚举的兜底超时（防止慢服务器把任务拖死）。
const dirscanTimeout = 120 * time.Second

// runContentDiscover 执行一次内容发现。
func (e *Executor) runContentDiscover(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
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
			[]string{"授权状态已失效，内容发现未发起"})
		return
	}

	findings, lines, ok, summary := collectContentDiscoveries(
		ctx, t.ID, t.ProjectID, t.Target, ports, e.ua(), e.schemes(),
		func(done, total int) {
			progress := done * 100 / total
			e.updateProgress(t, progress)
			e.publish(t, progress, "")
		}, e.limitWait, e.workers())
	e.finalize(t, ok, summary, nil, findings, lines)
}

// collectContentDiscoveries 探活 → 软 404 基线 → 并发枚举字典路径。
// 返回：发现记录、日志行、任务是否成功、摘要。
func collectContentDiscoveries(
	ctx context.Context,
	taskID, projectID, target string,
	ports []int,
	ua string,
	schemes []string,
	onProgress func(done, total int),
	// limit = 等限速放行（nil = 不限速）。**必须传给每一次发包**，
	// 否则这一条路径会绕开限速（守门断言会咬红）。
	limit limitGate,
	// workers = 并发枚举的度（★ 2026-10-25 扫描参数批起由「扫描并发档位」
	// 配置，调用点传 `e.workers()`）。
	workers int,
) ([]storage.FindingRow, []string, bool, string) {
	host, ports := webTarget(target, ports)

	lines := []string{
		fmt.Sprintf("开始执行 · 类型 content · 目标 %s · 端口 %s · 字典 %d 条路径",
			target, joinPorts(ports), len(dirscanPaths)),
	}

	allowedSet := make(map[int]bool, len(ports))
	for _, p := range ports {
		allowedSet[p] = true
	}
	client := newGuardedWebClient(host, allowedSet)

	ctx, cancel := context.WithTimeout(ctx, dirscanTimeout)
	defer cancel()

	now := time.Now().UTC().Format(time.RFC3339)

	// ---- ① 探活：每个端口先 HTTPS 后 HTTP，用第一个应答的协议枚举 ----
	scheme := ""
	var baseURL string
	for _, port := range ports {
		for _, s := range schemes {
			u := fmt.Sprintf("%s://%s", s, net.JoinHostPort(host, fmt.Sprint(port)))
			if s == "https" && port == 443 {
				u = "https://" + host
			}
			if s == "http" && port == 80 {
				u = "http://" + host
			}
			ok, err := probeOnce(ctx, client, u, ua, limit)
			if err == nil && ok {
				scheme = s
				baseURL = strings.TrimSuffix(u, "/")
				break
			}
			// ⚠️ 限速等待没等出来 = **这个请求根本没发出去**。
			//    与"目标没响应"必须分开：否则报告会写成"目标没有响应的 Web 服务"，
			//    而真相是平台自己一张包都没发。
			if isLimitWaitFailure(err) {
				lines = append(lines, fmt.Sprintf("%s：限速等待超时，请求未发出", u))
				return nil, append(lines, "限速等待超时，探活未完成，任务按失败收尾"),
					false, "限速等待超时，任务按失败收尾"
			}
			if err != nil && isDnsNotFound(err) {
				lines = append(lines, fmt.Sprintf("%s：域名无法解析", u))
				return nil, append(lines, "域名无法解析，任务按失败收尾"),
					false, "目标无法解析，任务按失败收尾"
			}
		}
		if scheme != "" {
			break
		}
	}
	if scheme == "" {
		return nil, append(lines, "目标没有响应的 Web 服务"),
			true, "0 条内容（目标没有响应的 Web 服务）"
	}
	lines = append(lines, fmt.Sprintf("探活成功：%s（后续路径都用这个协议）", baseURL))

	// ---- ② 软 404 基线 ----
	baseStatus, baseLen, err := fetchMeta(ctx, client, baseURL+dirscanBaselinePath, ua, limit)
	if err != nil {
		lines = append(lines, fmt.Sprintf("软 404 基线探测失败（%v），按无基线继续", abbreviate(err.Error())))
		baseStatus, baseLen = -1, -1
	} else {
		lines = append(lines, fmt.Sprintf(
			"软 404 基线：%s → %d（%d 字节），与之相同的路径按不存在处理",
			dirscanBaselinePath, baseStatus, baseLen))
	}

	// ---- ③ 并发枚举 ----
	var (
		mu       sync.Mutex
		findings []storage.FindingRow
		done     int
		wg       sync.WaitGroup
		sem      = make(chan struct{}, workers)
	)
	for _, path := range dirscanPaths {
		// 取消检查（★ 2026-10-25）：不再发起新请求。
		if ctx.Err() != nil {
			break
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(path string) {
			defer wg.Done()
			defer func() { <-sem }()

			status, length, err := fetchMeta(ctx, client, baseURL+path, ua, limit)

			mu.Lock()
			done++
			switch {
			case isLimitWaitFailure(err):
				// 与"目标没答"分开记：这一条**根本没发出去**，不能当成"路径不存在"。
				lines = append(lines, fmt.Sprintf(
					"%s：限速等待超时，请求未发出（该路径未被检查）", path))
			case err != nil:
				// 单路径失败不影响整体，留日志即可
				lines = append(lines, fmt.Sprintf("%s：请求失败", path))
			case status == baseStatus && length == baseLen:
				lines = append(lines, fmt.Sprintf("%s：软 404（与基线一致），跳过", path))
			case isInterestingStatus(status):
				findings = append(findings, storage.NewFinding(
					taskID, projectID, storage.FindingTypeDir,
					fmt.Sprintf("%d %s", status, path), target, now))
				lines = append(lines, fmt.Sprintf("%s → %d（%d 字节）", path, status, length))
			default:
				lines = append(lines, fmt.Sprintf("%s → %d，跳过", path, status))
			}
			fire := onProgress != nil && (done%5 == 0 || done == len(dirscanPaths))
			mu.Unlock()

			if fire {
				onProgress(done, len(dirscanPaths))
			}
		}(path)
	}
	wg.Wait()

	summary := fmt.Sprintf("发现 %d 条内容 / 字典 %d 条", len(findings), len(dirscanPaths))
	return findings, append(lines, "执行完成 · "+summary), true, summary
}

// isInterestingStatus 判定一个状态码是否值得记录：
// 2xx（存在）、3xx（跳转，本身是信息）、401/403（存在但要权限 —— 都是有价值的发现）。
// 404 / 5xx 不记：404 是不存在，5xx 是服务器内部问题、不是内容。
func isInterestingStatus(status int) bool {
	return (status >= 200 && status < 400) || status == 401 || status == 403
}

// probeOnce 发一个 GET，返回 (有应答, 错误)。
//
// ⚠️ 它必须能走到 `doHTTPWith`（**唯一的 HTTP 请求入口**，限速等待在那里）——
// 所以本函数虽然叫"once"，却**不是**一条可以绕过限速的捷径：
// `client.Do(` 不许出现在这里（有扫源码的守门断言钉着）。
func probeOnce(ctx context.Context, client *http.Client, rawURL, ua string,
	limit limitGate,
) (bool, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return false, err
	}
	req.Header.Set("User-Agent", ua)
	resp, err := doHTTPWith(client, req, limit)
	if err != nil {
		return false, err
	}
	resp.Body.Close()
	return true, nil
}

// fetchMeta 发 GET 并返回 (状态码, 正文长度)。正文只读前 64KB，够判软 404。
// ⚠️ 出站口径与 `probeOnce` 同一条，见其注释。
func fetchMeta(ctx context.Context, client *http.Client, rawURL, ua string,
	limit limitGate,
) (int, int, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return 0, 0, err
	}
	req.Header.Set("User-Agent", ua)
	resp, err := doHTTPWith(client, req, limit)
	if err != nil {
		return 0, 0, err
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	return resp.StatusCode, len(raw), nil
}
