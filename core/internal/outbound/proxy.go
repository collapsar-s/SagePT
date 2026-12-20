// Package outbound 是 SagePT **唯一的对外连接出口**（红线：单点强制 ——
// 代码评审时搜 `net.Dial` / `net.DialTimeout` 即可发现旁路）。
//
// ## 它现在管什么
//
// 只有一个入口：`DialChecked`。语义是「只允许拨**本任务自己声明的目标与端口**」。
// 这是对任务参数自洽性的核对（防的是将来改错代码把请求发到别的地址），
// **不是策略拦截** —— 任务能声明什么目标，由建任务入口与工具登记表决定。
//
// ## 它现在不管什么（2026-09-20 变更，所有者裁定）
//
// 原「出站治理」那一套已整体删除：白名单门禁 `Policy.Whitelist` / `Check` /
// `DialContext` / `matchWhitelist` / 强制 127.0.0.1 代理（含紧急直连模式）。
// 删除理由有两条，缺一不可：
//
//  1. 它**没有任何生产调用方** —— 执行器的拨号走 `DialChecked`，
//     白名单那条路只剩单元测试在调；
//  2. 所有者要求「底层网络默认放行、无出站拦截」。
//
// 代理转发（给外部工具子进程用）**从未实现**，仍属后续批次 ——
// 外部进程的网络行为由它自己的代码决定，本包管不住。
package outbound

import (
	"net"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

// Proxy 是出站出口。
type Proxy struct {
	// dialer 是实际拨号器，测试时替换为假实现（不真发包）。
	dialer func(network, addr string, timeout time.Duration) (net.Conn, error)
}

// New 构造出站出口。
func New() *Proxy {
	return &Proxy{dialer: func(network, addr string, timeout time.Duration) (net.Conn, error) {
		if timeout > 0 {
			return net.DialTimeout(network, addr, timeout)
		}
		return net.Dial(network, addr)
	}}
}

// DialChecked 按**显式授权集**拨号 —— 执行器任务路径的出站出口。
//
// allow 判断的是「这个地址是不是本任务自己声明的目标与端口」；返回 false
// 一律拒绝。allow 为 nil 视为调用方没准备好，同样拒绝（fail-closed：
// 拿不到授权集就不许发包）。
func (p *Proxy) DialChecked(network, addr string, timeout time.Duration,
	allow func(host, port string) bool,
) (net.Conn, error) {
	if allow == nil {
		return nil, status.OutboundProxyUnavailable("出站拒绝：未提供授权集").
			WithDetail("target", addr)
	}
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, status.OutboundProxyUnavailable("出站拒绝：目标地址不合法："+addr).
			WithDetail("target", addr)
	}
	if !allow(host, port) {
		return nil, status.OutboundProxyUnavailable("出站拒绝：目标不在本任务的授权集内").
			WithDetail("target", addr)
	}
	return p.dialer(network, addr, timeout)
}
