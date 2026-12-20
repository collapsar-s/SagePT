// Web 探测共用的出站护栏与目标解析（HTTP 探测 / 指纹识别共用一份实现）。
//
// 纪律与端口扫描同一套：
//   - 完整网址目标只认它自己的协议与端口；
//   - 每次建连前核对「目标 + 端口」都在本任务的授权集里（传输层统一拦截）；
//   - 不跟随跳转 —— 跳转目标没经过门禁授权，跟出去就是越界请求。

package executor

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"strings"
)

// webTarget 解析探测目标：返回 (主机, 端口集)。
// 完整网址目标（http/https 开头）只认它自己的端口；域名 / IP 目标用任务给的端口。
func webTarget(target string, ports []int) (string, []int) {
	if u, err := url.Parse(target); err == nil && u.Scheme != "" && u.Host != "" {
		host := u.Hostname()
		if p := u.Port(); p != "" {
			port, _ := strconv.Atoi(p)
			return host, []int{port}
		}
		if u.Scheme == "https" {
			return host, []int{443}
		}
		return host, []int{80}
	}
	return target, ports
}

// newGuardedWebClient 构造带出站护栏的 HTTP 客户端。
// host 是授权的目标主机；allowedSet 是授权的端口集，对不上的拨号一律拒绝。
func newGuardedWebClient(host string, allowedSet map[int]bool) *http.Client {
	return &http.Client{
		Timeout: httpProbeTimeout,
		// 不跟随跳转：ErrUseLastResponse = 停在第一跳，3xx 本身就是要记录的答案。
		CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
			return http.ErrUseLastResponse
		},
		Transport: &http.Transport{
			// 探测方不是浏览器：证书链问题不该把端点藏掉（不发敏感数据）。
			TLSClientConfig:       &tls.Config{InsecureSkipVerify: true}, //nolint:gosec // 探测语义需要
			ResponseHeaderTimeout: httpProbeTimeout,
			DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
				// 出站授权集：目标与端口都对不上就一张包都不发（纵深防御 ——
				// 请求列表本身就是按授权集生成的，这里挡的是将来改错代码）。
				h, p, splitErr := net.SplitHostPort(addr)
				if splitErr != nil {
					return nil, fmt.Errorf("出站地址无法解析: %w", splitErr)
				}
				port, atoiErr := strconv.Atoi(p)
				if atoiErr != nil || !strings.EqualFold(h, host) || !allowedSet[port] {
					return nil, fmt.Errorf("出站被拦截：%s 不在本任务授权集内", addr)
				}
				var d net.Dialer
				return d.DialContext(ctx, network, addr)
			},
		},
	}
}

// isDnsNotFound 判断一个请求错误是否由"域名解析不了"引起
// （解析不了 = 目标写错或 DNS 坏了，属于任务失败；连不上 = 真结果）。
func isDnsNotFound(err error) bool {
	var dnsErr *net.DNSError
	if errors.As(err, &dnsErr) {
		return dnsErr.IsNotFound
	}
	return false
}
