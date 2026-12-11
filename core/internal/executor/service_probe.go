// 服务识别（2026-10-08 服务识别批）。
//
// ## 它做什么
//
// 端口扫描**已经为每个端口打开了一条连接**，本文件在那条**同一条连接**上
// 多做一件事：读一次 Banner，与一张**保守**签名表比对，认出这是什么服务
// （`ssh` / `ftp` / `mysql` …）。设计 §「能力实现对照」的原话是
// 「服务识别 = Banner 匹配 + 指纹表 —— **服务通常主动报名字**」，本文件就是它。
//
// ⚠️ **不新增出站动作**：读的是端口扫描那条已经打开的连接，不是再拨一次端口。
// 这比"新起一个探测能力"便宜得多，也不扩大授权面（目标与端口仍在本任务声明内）。
//
// ## 一个字节都读不到时：试一次 TLS 握手
//
// 绝大多数 Web 端口**等服务先开口**，被动读只会等到超时。对这种端口再试一次
// TLS 握手 —— 握手成功即记为「https / tls」。
//
// ⚠️ 为什么值得做这一步：否则最常见的 443 反而认不出来。而"看端口号就说是
// https"是**猜**（界面侧明文拒绝"按端口号猜服务名"）—— 握手成功是**观测**。
//
// ## 边界（如实写在代码里）
//
//   - **只做常见服务端口**（`servicePorts`）且有硬上限（`maxServiceProbes`）：
//     全端口扫描可能有几百个 open，逐个读 Banner 会把一次扫描拖成几十分钟。
//     **超出范围的端口如实不识别**，不假装扫过；
//   - **不发任何应用层数据**：只读，外加一次 TLS 握手（协议握手，不是提交数据）。
//     所以**明文 HTTP 端口认不出来** —— 那要发请求，是「HTTP 探测」那条路的活；
//   - 认不出就是认不出：**宁可不认出不乱猜**（与指纹识别同一条纪律）。

package executor

import (
	"crypto/tls"
	"net"
	"strings"
	"time"
)

const (
	// serviceReadTimeout 被动读 Banner 的等待上限。服务"主动报名字"是立刻的，
	// 等不到就是等不到 —— 这个值同时决定了**每个待识别端口**多花的墙钟时间。
	serviceReadTimeout = 800 * time.Millisecond
	// serviceTLSTimeout TLS 回退那一步的握手上限（跨网握手比读本地 Banner 慢）。
	serviceTLSTimeout = 2 * time.Second
	// serviceBannerMax 最多读多少字节。Banner 是首行，256 足够；
	// 读满即止，不会把一个大响应体读进来。
	serviceBannerMax = 256
	// serviceProductMax 落到资产「识别产品」列的原话上限（超长截断）。
	serviceProductMax = 120
	// maxServiceProbes 一次扫描最多对几个端口做识别（硬上限，防全端口扫描被拖垮）。
	maxServiceProbes = 32
)

// servicePorts 做服务识别的端口集合 —— **只在这些端口上读**。
//
// 判据有两条，缺一不可：
//   - 明文那一类：这些端口上的服务**通常自己先说话**（ssh / ftp / smtp / mysql…）；
//   - 加密那一类：这些端口**几乎必然是加密服务**，走 TLS 回退那条路。
//
// ⚠️ **刻意不含 80 / 8080 / 8000**：明文 HTTP 服务不主动说话，要认出它必须
// 发一个请求 —— 而"发请求"是「HTTP 探测」那条路的职责，端口扫描不该顺手做。
// 所以这些端口如实不识别（界面显示「—」），别以为是漏了。
var servicePorts = map[int]bool{
	21:    true, // ftp
	22:    true, // ssh
	25:    true, // smtp
	110:   true, // pop3
	143:   true, // imap
	587:   true, // smtp（提交口，同样主动报名字）
	1433:  true, // mssql
	3306:  true, // mysql
	5900:  true, // vnc
	11211: true, // memcached
	443:   true, // https（TLS 回退）
	465:   true, // smtps（TLS 回退）
	993:   true, // imaps（TLS 回退）
	995:   true, // pop3s（TLS 回退）
	8443:  true, // https 备选（TLS 回退）
}

// serviceSignature 一条保守签名：**匹配的是服务自己说出口的特征**。
type serviceSignature struct {
	name   string
	marker string // 必须出现在 Banner 首行里的特征串（大小写不敏感）
}

// serviceSignatures 签名表。
//
// ⚠️ 纪律与 `fingerprint.go` 相同：**宁可不认出不乱猜**。
// 特征串都取"几乎不可能是正常业务内容"的形态（协议自报名），
// 所以误报率极低；代价是覆盖窄 —— 这是有意的取舍。
var serviceSignatures = []serviceSignature{
	{name: "ssh", marker: "SSH-"},
	{name: "ftp", marker: "FTP"},
	{name: "smtp", marker: "SMTP"},
	{name: "smtp", marker: "ESMTP"},
	{name: "pop3", marker: "POP3"},
	{name: "imap", marker: "IMAP"},
	{name: "mysql", marker: "MYSQL"},
	{name: "mssql", marker: "MICROSOFT SQL SERVER"},
	{name: "mongodb", marker: "MONGODB"},
	{name: "vnc", marker: "RFB"},
	{name: "memcached", marker: "MEMCACHED"},
	{name: "telnet", marker: "TELNET"},
}

// probeService 在**一条已经打开的连接**上识别服务，返回 (服务名, 产品原话)。
// 认不出返回两个空串 —— **不猜**。
//
// 调用方（`runPortScan`）负责在识别完成后关闭连接。
func probeService(conn net.Conn, host string) (string, string) {
	banner := readBanner(conn)
	if banner != "" {
		// 对端已经说过话了 → 它是"主动报名字"那一类；认不出就是认不出，
		// **不再试 TLS**（再握手也没有意义，反而多花 2 秒）。
		name := matchServiceSignature(banner)
		if name == "" {
			return "", ""
		}
		return name, clipProduct(banner)
	}
	// 一个字节都没读到 → 可能是加密服务（它在等我们先发 ClientHello）
	return tryTLSHandshake(conn, host)
}

// readBanner 在连接上被动读一次，返回首行原文（去空白）。读不到返回空串。
//
// ⚠️ 只 `Read` 一次：Banner 是首行，一次读通常就够；读不满也**不重试** ——
// 重试会把"这个端口话少"拖成"每个端口都要等满超时"。这条边界写在交付说明里。
func readBanner(conn net.Conn) string {
	if err := conn.SetReadDeadline(time.Now().Add(serviceReadTimeout)); err != nil {
		return ""
	}
	buf := make([]byte, serviceBannerMax)
	n, err := conn.Read(buf)
	if n <= 0 {
		_ = err // 超时 / 对端关闭 / 无数据：都算"没读到"，不是错误
		return ""
	}
	return strings.TrimSpace(string(buf[:n]))
}

// matchServiceSignature 按签名表认服务名；认不出返回空串。
func matchServiceSignature(banner string) string {
	upper := strings.ToUpper(banner)
	for _, sig := range serviceSignatures {
		if strings.Contains(upper, sig.marker) {
			return sig.name
		}
	}
	return ""
}

// clipProduct 把 Banner 首行收拾成能放进「识别产品」列的原话。
//
// **原话直出、不做解析** —— 从 "SSH-2.0-OpenSSH_9.0" 里抠"产品名 + 版本号"
// 需要每个服务写一套解析规则，而规则一多就会开始猜。宁可显示原话。
func clipProduct(banner string) string {
	line := banner
	if i := strings.IndexAny(line, "\r\n"); i >= 0 {
		line = line[:i]
	}
	line = strings.Join(strings.Fields(line), " ")
	if r := []rune(line); len(r) > serviceProductMax {
		line = string(r[:serviceProductMax]) + "…"
	}
	return line
}

// tryTLSHandshake 在**同一条连接**上试一次 TLS 握手。
//
// 成功返回 (服务名, 产品原话)：协商出 HTTP 协议（h2 / http/1.1）→ `https`，
// 其余 → `tls`（握手成功本身就是"这是加密服务"的观测事实，不是猜端口号）。
// 失败返回两个空串。
func tryTLSHandshake(conn net.Conn, host string) (string, string) {
	// 上一步的读超时会把 deadline 留在过去，这里必须重设，否则握手立刻超时。
	if err := conn.SetDeadline(time.Now().Add(serviceTLSTimeout)); err != nil {
		return "", ""
	}
	// 探测方不是浏览器：证书链问题不该把"这是加密服务"这个事实藏掉。
	cfg := &tls.Config{ //nolint:gosec // InsecureSkipVerify：识别语义需要
		InsecureSkipVerify: true,
		// ⚠️ **必须由我们主动提出 ALPN**：服务端只能在客户端提出的协议里挑一个，
		// 不报就协商不出任何协议 → `https` 那条分支**永远走不到**（本批写测试时
		// 当场抓到的：用例里服务端明明配了 h2，客户端没报，结果只认出 `tls`）。
		NextProtos: []string{"h2", "http/1.1"},
	}
	if net.ParseIP(host) == nil {
		cfg.ServerName = host
	}
	tc := tls.Client(conn, cfg)
	if err := tc.Handshake(); err != nil {
		return "", ""
	}
	cs := tc.ConnectionState()

	product := tlsVersionName(cs.Version)
	if cs.NegotiatedProtocol != "" {
		product = cs.NegotiatedProtocol + " · " + product
	}
	if cs.NegotiatedProtocol == "h2" || strings.HasPrefix(cs.NegotiatedProtocol, "http/") {
		return "https", product
	}
	return "tls", product
}

// tlsVersionName TLS 版本号 → 人话。认不出返回空串（**不编一个版本号**）。
func tlsVersionName(v uint16) string {
	switch v {
	case tls.VersionTLS13:
		return "TLS 1.3"
	case tls.VersionTLS12:
		return "TLS 1.2"
	case tls.VersionTLS11:
		return "TLS 1.1"
	case tls.VersionTLS10:
		return "TLS 1.0"
	}
	return ""
}
