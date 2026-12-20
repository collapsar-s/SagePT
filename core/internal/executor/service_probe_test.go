// 服务识别的用例（2026-10-08 服务识别批）。
//
// 用真本地服务（只听 127.0.0.1 随机端口）验"真的读到了 Banner / 真的握手成功"；
// 签名表与产品原话用纯函数用例覆盖。
package executor

import (
	"crypto/tls"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

// 签名表是**保守**的：只认"服务自己说出口"的特征，认不出就是认不出。
//
// 这条同时钉住一个刻意的取舍：**不认 HTTP** —— 明文 HTTP 服务不主动说话，
// 要认出它必须发请求，那是 HTTP 探测那条路的活（见 `service_probe.go` 文件头）。
func TestServiceSignatureTableIsConservative(t *testing.T) {
	cases := map[string]string{
		"SSH-2.0-OpenSSH_9.0":                            "ssh",
		"ssh-2.0-libssh_0.9.6":                           "ssh", // 大小写不敏感
		"220 ProFTPD 1.3.5 Server ready.":                "ftp",
		"220 mail.example.com ESMTP Postfix":             "smtp",
		"+OK POP3 ready":                                 "pop3",
		"* OK IMAP4rev1 ready":                           "imap",
		"J\x00\x00\x00\n5.7.42\x00mysql_native_password": "mysql",
		"RFB 003.008":                                    "vnc",
		"HTTP/1.1 200 OK":                                "", // 明文 HTTP：不发请求就认不出，**不猜**
		"hello there":                                    "",
		"":                                               "",
	}
	for banner, want := range cases {
		if got := matchServiceSignature(banner); got != want {
			t.Errorf("matchServiceSignature(%q) = %q，应为 %q", banner, got, want)
		}
	}
}

// 产品列取**首行原话**（不解析、不拼"产品名 + 版本"），超长截断。
func TestClipProductKeepsFirstLineAndTruncates(t *testing.T) {
	if got := clipProduct("SSH-2.0-OpenSSH_9.0\r\n余下内容"); got != "SSH-2.0-OpenSSH_9.0" {
		t.Fatalf("应只取首行，实际 %q", got)
	}
	if got := clipProduct("  a   b  "); got != "a b" {
		t.Fatalf("应折叠空白，实际 %q", got)
	}
	long := strings.Repeat("长", 300)
	got := clipProduct(long)
	if n := len([]rune(got)); n != serviceProductMax+1 { // 截断 + 省略号
		t.Fatalf("超长应截断到 %d 字，实际 %d", serviceProductMax, n)
	}
	if !strings.HasSuffix(got, "…") {
		t.Fatalf("截断应有省略号: %q", got)
	}
}

// 识别表**刻意不含明文 HTTP 端口**（认出它们必须发请求，那是另一条路的职责）。
//
// 这条把那个决定钉住 —— 谁"顺手"把 80 加回来就会红。
// 后半段是**反向对照**：该在表里的端口不在，整批就白做了，也要红。
func TestServicePortsExcludesPlainHTTPPorts(t *testing.T) {
	for _, p := range []int{80, 8080, 8000, 8888, 3000, 5000} {
		if servicePorts[p] {
			t.Errorf("端口 %d 是明文 HTTP，不该做被动识别（那要发请求）", p)
		}
	}
	for _, p := range []int{22, 25, 3306, 443, 8443} {
		if !servicePorts[p] {
			t.Errorf("端口 %d 应在识别表里（不在就认不出任何服务）", p)
		}
	}
}

// 真建连：服务主动报名字 → 认出服务名，产品列是它说的原话。
func TestProbeServiceReadsBannerOnOpenConnection(t *testing.T) {
	addr := bannerServer(t, "SSH-2.0-OpenSSH_9.0\r\n")
	name, product := probeService(dialTo(t, addr), "127.0.0.1")
	if name != "ssh" {
		t.Fatalf("应认出 ssh，实际 %q", name)
	}
	if product != "SSH-2.0-OpenSSH_9.0" {
		t.Fatalf("产品应是服务说的原话，实际 %q", product)
	}
}

// 读到了内容但认不出 → **不猜**（返回空串），且**不再试 TLS**（对端已经说过话，
// 它不是"等服务先开口"那一类）。
func TestProbeServiceDoesNotGuessUnknownBanner(t *testing.T) {
	addr := bannerServer(t, "hello there, this is not a known service\n")
	name, product := probeService(dialTo(t, addr), "127.0.0.1")
	if name != "" || product != "" {
		t.Fatalf("认不出就该返回空串，实际 (%q, %q)", name, product)
	}
}

// 一个字节都读不到时试一次 TLS 握手：协商出 HTTP 协议 → `https`。
func TestProbeServiceFallsBackToTLSForEncryptedPorts(t *testing.T) {
	addr := tlsService(t, []string{"h2"})
	name, product := probeService(dialTo(t, addr), "127.0.0.1")
	if name != "https" {
		t.Fatalf("协商出 h2 应认成 https，实际 %q", name)
	}
	if !strings.Contains(product, "h2") || !strings.Contains(product, "TLS ") {
		t.Fatalf("产品原话应带 ALPN 与 TLS 版本，实际 %q", product)
	}
}

// 握手成功但没协商出 HTTP 协议 → 只说 `tls`，**不猜成 https**。
func TestProbeServiceTLSWithoutALPNIsGenericTLS(t *testing.T) {
	addr := tlsService(t, nil)
	name, product := probeService(dialTo(t, addr), "127.0.0.1")
	if name != "tls" {
		t.Fatalf("没协商出 HTTP 协议时应认成 tls，实际 %q", name)
	}
	if !strings.Contains(product, "TLS ") {
		t.Fatalf("产品原话应带 TLS 版本，实际 %q", product)
	}
}

// 对端什么都不说、也不是 TLS（例如明文 HTTP 服务）→ 两个空串（如实"没认出来"）。
func TestProbeServiceSilentPortIsNotIdentified(t *testing.T) {
	addr := bannerServer(t, "") // 连上但不说话
	name, product := probeService(dialTo(t, addr), "127.0.0.1")
	if name != "" || product != "" {
		t.Fatalf("既不说话也不握手 → 认不出，实际 (%q, %q)", name, product)
	}
}

// ---- 小工具 ----

// bannerServer 起一个本地 TCP 服务：连上就写 `banner`（空串 = 什么都不写）。
// 返回监听地址；连接由 t.Cleanup 关。
func bannerServer(t *testing.T, banner string) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("起本地服务失败: %v", err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				if banner != "" {
					_, _ = c.Write([]byte(banner))
				}
				// 写完保持住（读到对端关闭为止）：立刻关会让客户端读到 EOF，
				// 那与"服务报完名字继续服务"的真实行为不符。
				_, _ = io.Copy(io.Discard, c)
				_ = c.Close()
			}(c)
		}
	}()
	return ln.Addr().String()
}

// tlsService 起一个本地 TLS 服务（证书借用 httptest 的自签证书），
// `nextProtos` 决定协商出什么协议（nil = 不协商 ALPN）。
func tlsService(t *testing.T, nextProtos []string) string {
	t.Helper()
	base := httptest.NewTLSServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	t.Cleanup(base.Close)

	cfg := &tls.Config{
		Certificates: []tls.Certificate{base.TLS.Certificates[0]},
		NextProtos:   nextProtos,
	}
	ln, err := tls.Listen("tcp", "127.0.0.1:0", cfg)
	if err != nil {
		t.Fatalf("起本地 TLS 服务失败: %v", err)
	}
	t.Cleanup(func() { _ = ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func(c net.Conn) {
				if tc, ok := c.(*tls.Conn); ok {
					_ = tc.Handshake()
				}
				_, _ = io.Copy(io.Discard, c)
				_ = c.Close()
			}(c)
		}
	}()
	return ln.Addr().String()
}

// dialTo 连本地服务（识别跑在"已经打开的连接"上，所以用例自己先拨一条）。
func dialTo(t *testing.T, addr string) net.Conn {
	t.Helper()
	conn, err := net.DialTimeout("tcp", addr, 2*time.Second)
	if err != nil {
		t.Fatalf("连本地服务失败: %v", err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	return conn
}
