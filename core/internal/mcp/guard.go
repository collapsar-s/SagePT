package mcp

import (
	"net"
	"net/http"
	"strconv"
	"strings"
)

// 四道门卫的**短路顺序**（方案 §16）：先看"你是不是找对了门"，再看"你从哪来"，
// 最后才验令牌。顺序不是随意的：
//
//  1. **Host 最先**：它是挡 DNS rebinding 的那道。恶意网页借浏览器打本机端口时，
//     令牌它是拿不到的（在用户剪贴板/配置文件里），但**如果先验令牌再验 Host**，
//     403/401 的区别就变成了"这个端口上有没有服务"的探针 —— 顺序本身就是信息泄露面。
//  2. **Origin 第二**：任何带 Origin 的请求都不可能是本机 MCP 客户端（它们不发这个头），
//     出现即拒，且**不设任何 CORS 响应头**（设了就等于邀请浏览器跨站调用）。
//  3. **令牌最后**：唯一需要做常量时间比较的一步。
const (
	// StatusUnauthorizedBody / StatusForbiddenBody 是拒答正文。
	//
	// 刻意**不写细节**（不说"令牌错了"还是"没带令牌"、不说"Host 应该是多少"）：
	// 拒答的作用是"告诉合法客户端配错了"，不是"告诉探测者哪里不对"。
	// 合法客户端看的是界面上的端点与令牌，不靠猜响应体。
	forbiddenBody    = "forbidden"
	unauthorizedBody = "unauthorized"
)

// 拒答**原因代号**（写进状态、由界面翻译成人话）。
//
// 为什么记原因而不只记"被拒过"：三种原因的处理动作完全不同 ——
// 令牌错要去界面重抄令牌；Host 不对是地址/端口填错；带 Origin 是浏览器发的，
// 说明有人在网页里试。只说"被拒过"等于让人从头猜。
const (
	RejectReasonHost   = "host"
	RejectReasonOrigin = "origin"
	RejectReasonToken  = "token"
)

// Guard 是 MCP 端点的门卫中间件。四个字段都是**函数**而不是值：
// 端口会被使用者改、令牌会被轮换，门卫必须每次都问"现在是多少"，
// 把值拷进门卫的那一刻起，它就开始过期（改端口后全 403 的经典症状）。
type Guard struct {
	token func() string
	port  func() int
	// onReject 在拒答时被调用（nil = 不记录）。只记**事实**：时间与原因代号，
	// 不记对方 IP / 请求头 —— 那不是使用者能行动的信息，反而会让状态里塞满噪音。
	onReject func(reason string)
}

// NewGuard 构造门卫。三个回调由 Service 提供（它持有锁与 atomic 值）。
func NewGuard(token func() string, port func() int, onReject func(reason string)) *Guard {
	return &Guard{token: token, port: port, onReject: onReject}
}

// Wrap 把门卫套在业务 handler 外面。四道检查任一不过即短路返回。
func (g *Guard) Wrap(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !g.hostAllowed(r) {
			g.reject(RejectReasonHost)
			writePlain(w, http.StatusForbidden, forbiddenBody)
			return
		}
		if r.Header.Get("Origin") != "" {
			g.reject(RejectReasonOrigin)
			writePlain(w, http.StatusForbidden, forbiddenBody)
			return
		}
		if !g.tokenAllowed(r) {
			g.reject(RejectReasonToken)
			w.Header().Set("WWW-Authenticate", `Bearer realm="sagept-mcp"`)
			writePlain(w, http.StatusUnauthorized, unauthorizedBody)
			return
		}
		next.ServeHTTP(w, r)
	})
}

// reject 记一笔"被挡在门外"。**不写审计链**：没通过认证的请求没有身份，
// 写进审计会把"谁干的"这件事掺进一个查不清的来源；状态里记最近一条足够排查。
func (g *Guard) reject(reason string) {
	if g.onReject != nil {
		g.onReject(reason)
	}
}

// hostAllowed 校验 Host 头。
//
// **为什么这一条能挡 DNS rebinding**：浏览器先正常访问 evil.com，随后 DNS 被改成
// 127.0.0.1，浏览器仍认为自己在跟 evil.com 说话（同源，不触发跨域限制）→ 放行访问
// 本机端口。但**请求里的 Host 头仍是 evil.com**。所以只要 Host 必须是
// `127.0.0.1:<当前端口>` 或 `localhost:<当前端口>`，这条路就走不通。
//
// ⚠️ **端口必须取当前值**：改端口后如果这里还认 9701，症状是"服务显示运行中、
// 客户端全 403"—— 比服务没起来更难查（方案 §9 / 断言 A-11 专盯这条）。
func (g *Guard) hostAllowed(r *http.Request) bool {
	host, port, err := net.SplitHostPort(r.Host)
	if err != nil {
		// 没带端口 = 不是打给我们的（我们不在 80/443 上）。fail-closed。
		return false
	}
	if port != strconv.Itoa(g.port()) {
		return false
	}
	host = strings.ToLower(host)
	return host == ListenHost || host == "localhost"
}

// tokenAllowed 校验 `Authorization: Bearer <token>`。
//
// ⚠️ **令牌为空时一律拒**（fail-closed）：服务没在跑、或令牌文件还没生成时，
// 内存里的令牌是空串。这时若把"空 == 空"判成通过，等于端口一开就是无认证。
func (g *Guard) tokenAllowed(r *http.Request) bool {
	want := g.token()
	if want == "" {
		return false
	}
	parts := strings.SplitN(strings.TrimSpace(r.Header.Get("Authorization")), " ", 2)
	if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") {
		return false
	}
	return TokenEqual(strings.TrimSpace(parts[1]), want)
}

func writePlain(w http.ResponseWriter, code int, body string) {
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(code)
	_, _ = w.Write([]byte(body))
}
