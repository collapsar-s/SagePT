package executor

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// runHTTPRequest 是 HTTP / API 调用的执行路径（工作流 HTTP 节点批，2026-10-11）。
//
// ## 出站红线怎么守（与 webclient.go 同一套，一份实现）
//
// 目标必须是 http/https 的**完整 URL**；授权集 = 该 URL 的主机 + 端口（各一个），
// 建连经 `newGuardedWebClient` 的 DialChecked 护栏（对不上的拨号一张包都不发）；
// **不跟随跳转** —— 跳转目标没经过门禁授权，跟出去就是越界请求。
// 这三条与 HTTP 探测 / 指纹识别完全同源，谁都不许在这里另写一份"直连"。
//
// ## 成功语义（如实，写给下游分支用）
//
// **拿到 HTTP 响应 = 任务成功**（哪怕 404/500）：状态码是**产出**，交下游节点
// 判断（`{{n.output.status_code}} == 200`）—— 把 4xx/5xx 判成任务失败，下游就
// 永远没有机会按状态码分岔了。连不上 / 超时 / DNS 解析失败才是失败（请求根本
// 没完成，没有"状态码"可交）。
//
// ## 产出落哪
//
// tasks.result_json（0031 通用 JSON 产出列，与结果/日志/终态**同一事务**）：
// status_code / body（≤64KB，超长截断且如实标注）/ content_type / elapsed_ms /
// method。字段契约 = 登记表 `httpRequestOutput()`，工作流折产出时逐字段对照。
const httpRequestMaxBody = 64 << 10 // 64KB

type httpRequestConfig struct {
	Method string `json:"method"`
	// Headers **两种形状都收**（★ 2026-10-26 AI 全参数化）：
	//   · JSON 对象 —— AI 经 tool.invoke 直传（"headers":{"X-Token":"abc"}）；
	//   · JSON 文本 —— 工作流节点把 headers 配置当字符串渲染进任务 config。
	// `loadHTTPConfig` 归一成 `HeaderMap`；解不出 / 值不是字符串 → **如实失败**，
	// 不能静默丢头（e2e 实测过：类型不符静默丢，服务器收不到 X-Token 而节点
	// "成功" —— 那是假成功）。
	Headers json.RawMessage `json:"headers"`
	Body    string          `json:"body"`
	// HeaderMap 是归一后的请求头（loadHTTPConfig 填，performHTTPRequest 只认它）。
	HeaderMap map[string]string `json:"-"`
}

// loadHTTPConfig 从任务 config 读请求配置；headers 两种形状归一，
// 解不出时返回人话原因 —— 失败比丢头诚实。
func loadHTTPConfig(raw string) (httpRequestConfig, *string) {
	cfg := httpRequestConfig{Method: http.MethodGet}
	if strings.TrimSpace(raw) == "" {
		return cfg, nil
	}
	if err := json.Unmarshal([]byte(raw), &cfg); err != nil {
		bad := "请求配置读不出来（不是合法 JSON）"
		return cfg, &bad
	}
	headerMap, herr := normalizeHTTPHeaders(cfg.Headers)
	if herr != nil {
		return cfg, herr
	}
	cfg.HeaderMap = headerMap
	return cfg, nil
}

// normalizeHTTPHeaders 把两种形状的 headers 归一成键值对：
// JSON 对象直取；JSON 文本（工作流渲染形态）先解引号再取。
// 值不是字符串（{"X": 123}）/ 形状不是对象 → 如实拒绝，不猜不丢。
func normalizeHTTPHeaders(raw json.RawMessage) (map[string]string, *string) {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "null" {
		return map[string]string{}, nil
	}
	if trimmed[0] == '"' {
		var inner string
		if err := json.Unmarshal(raw, &inner); err != nil {
			bad := "请求头文本解不出来（不是合法的 JSON 字符串）"
			return nil, &bad
		}
		trimmed = strings.TrimSpace(inner)
		if trimmed == "" {
			return map[string]string{}, nil
		}
	}
	headerMap := map[string]string{}
	if err := json.Unmarshal([]byte(trimmed), &headerMap); err != nil {
		bad := "请求头必须是字符串键值对（如 {\"X-Token\":\"abc\"}）"
		return nil, &bad
	}
	return headerMap, nil
}

func (e *Executor) runHTTPRequest(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，请求未发出"})
		return
	}
	lines := []string{}

	// ① 目标必须是完整 URL（协议 + 主机一个不少）。这里不是校验的重复 ——
	//    保存校验查的是"写了 URL 没有"，这里查的是"这 URL 真能发"（模板渲染
	//    出来的东西要到运行期才知道）。
	rawTarget := strings.TrimSpace(t.Target)

	// ② 请求配置从任务 config 读（工作流节点渲染后经 ToolArg 带进来）。
	cfg, cfgErr := loadHTTPConfig(t.Config)
	if cfgErr != nil {
		e.finalize(t, false, *cfgErr, nil, nil,
			append(lines, *cfgErr+"，任务按失败收尾"))
		return
	}
	cfg.Method = strings.ToUpper(strings.TrimSpace(cfg.Method))

	result, summary, reqLines, ok := performHTTPRequest(ctx, rawTarget, cfg, e.limitWait)
	lines = append(lines, reqLines...)
	if !ok {
		e.finalize(t, false, summary, nil, nil, lines)
		return
	}
	e.finalizeWithResult(t, true, summary, nil, nil, lines, string(mustJSON(result)))
}

// performHTTPRequest 是 HTTP 调用的**请求本体**（可测：单元测试用 httptest
// 起真服务打它；全路径的落库/审计收尾在 runHTTPRequest，由端到端覆盖）。
// 返回 (产出, 成功摘要, 日志行, 是否成功)。失败时产出为 nil、摘要是人话原因。
func performHTTPRequest(ctx context.Context, rawTarget string, cfg httpRequestConfig,
	// limit = 等限速放行（nil = 不限速）—— 单测直接调本函数时传 nil。
	limit limitGate,
) (map[string]any, string, []string, bool) {
	lines := []string{}
	u, perr := url.Parse(strings.TrimSpace(rawTarget))
	if perr != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return nil, "目标不是可请求的 HTTP/HTTPS 地址",
			append(lines, "目标「"+rawTarget+"」不是 http(s):// 开头的完整地址，任务按失败收尾"), false
	}
	port := 80
	if u.Scheme == "https" {
		port = 443
	}
	if p := u.Port(); p != "" {
		port = parseIntOr(p, port)
	}
	host := u.Hostname()

	// 方法白名单：保存校验已拦一次；这里再拦是防"手工改库 / 旧数据"绕过 —— 不猜。
	switch cfg.Method {
	case "", http.MethodGet:
		cfg.Method = http.MethodGet
	case http.MethodPost, http.MethodPut, http.MethodDelete, http.MethodPatch, http.MethodHead:
	default:
		return nil, "请求方法不被允许",
			append(lines, fmt.Sprintf("方法「%s」不在 GET/POST/PUT/DELETE/PATCH/HEAD 里，任务按失败收尾", cfg.Method)), false
	}
	// headers 已在 loadHTTPConfig 归一成键值对（对象 / 文本两种形状都收）；
	// 这里只做"保留头剥离"。归一失败的任务根本到不了这（按失败收尾）。
	headerMap := cfg.HeaderMap
	// 请求头只挑能安全透传的：这些头由客户端/护栏说了算，调用方配了也不给带
	//（Host 由 URL 定，长度与跳转策略是本工具的护栏参数）。键按**规范形**比。
	reserved := map[string]bool{
		"host": true, "content-length": true, "connection": true, "transfer-encoding": true,
	}
	for k := range headerMap {
		if reserved[strings.ToLower(k)] {
			delete(headerMap, k)
		}
	}

	started := time.Now()
	client := newGuardedWebClient(host, map[int]bool{port: true})
	var body io.Reader
	// 请求体**原样发出**（配置了就发，不按方法挑拣）—— 登记表 Impact 写的是
	// "方法与请求体原样发出"，这里静默丢体就是说谎。
	if cfg.Body != "" {
		body = bytes.NewBufferString(cfg.Body)
	}
	// 任务 ctx 作请求 ctx（★ 2026-10-25 取消接真）：取消时在飞请求即刻中止。
	req, rerr := http.NewRequestWithContext(ctx, cfg.Method, rawTarget, body)
	if rerr != nil {
		return nil, "构造请求失败", append(lines, "请求构造失败："+rerr.Error()), false
	}
	for k, v := range headerMap {
		req.Header.Set(k, v)
	}

	lines = append(lines, fmt.Sprintf("开始执行 · %s %s", cfg.Method, rawTarget))
	// 限速等待走 `doHTTPWith`（唯一 HTTP 请求入口）—— 见其注释：
	// 等待必须在**客户端超时之外**，否则"调低速率"会变成"请求超时"。
	// ⚠️ 下面的 `time.Since(started)` **包含**这段等待 —— 这是对的：
	//    这一项的"耗时"就是"从发起这次请求到拿到应答"，把等待算进去才如实。
	resp, derr := doHTTPWith(client, req, limit)
	elapsed := time.Since(started)
	if derr != nil {
		if isLimitWaitFailure(derr) {
			return nil, "限速等待超时，请求未发出",
				append(lines, fmt.Sprintf("未发出请求：等待「全平台速率上限」放行超过预算（%dms）",
					elapsed.Milliseconds())), false
		}
		return nil, "请求没有完成（连接失败 / 超时）",
			append(lines, fmt.Sprintf("请求失败（%dms）：%s", elapsed.Milliseconds(), derr.Error())), false
	}
	defer func() { _ = resp.Body.Close() }()

	// 响应体最多留 64KB：超长截断**并如实标注**（不说"读全了"）。
	buf, _ := io.ReadAll(io.LimitReader(resp.Body, httpRequestMaxBody+1))
	truncated := len(buf) > httpRequestMaxBody
	if truncated {
		buf = buf[:httpRequestMaxBody]
	}
	bodyText := string(buf)

	result := map[string]any{
		"status_code": resp.StatusCode,
		"body":        bodyText,
		"elapsed_ms":  elapsed.Milliseconds(),
		"method":      cfg.Method,
	}
	if ct := strings.TrimSpace(resp.Header.Get("Content-Type")); ct != "" {
		result["content_type"] = ct
	}
	if truncated {
		result["body_truncated"] = true
	}

	summary := fmt.Sprintf("HTTP %d · %s · %dms · %d 字节",
		resp.StatusCode, cfg.Method, elapsed.Milliseconds(), len(bodyText))
	lines = append(lines,
		fmt.Sprintf("响应：HTTP %d（%s）", resp.StatusCode, http.StatusText(resp.StatusCode)),
		fmt.Sprintf("响应体 %d 字节（Content-Type: %s）", len(bodyText),
			resp.Header.Get("Content-Type")),
		"执行完成 · "+summary+func() string {
			if truncated {
				return "（响应体超 64KB 已截断，登记的产出字段里带 body_truncated 标记）"
			}
			return ""
		}())
	return result, summary, lines, true
}

// mustJSON 序列化产出（字段都是朴素类型，序列化不会失败；失败给空对象不炸执行器）。
func mustJSON(v map[string]any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		return []byte("{}")
	}
	return b
}

// parseIntOr 宽松取端口数字（解析不了用缺省 —— URL 里的怪端口由护栏拒绝，不在这里猜错）。
func parseIntOr(s string, def int) int {
	n := 0
	for _, r := range s {
		if r < '0' || r > '9' {
			return def
		}
		n = n*10 + int(r-'0')
	}
	if n == 0 {
		return def
	}
	return n
}
