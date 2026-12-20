// 漏洞扫描执行路径（T-07-B 声明式规则 + T-07-C nuclei 模板，2026-09-20）。
//
// ## 它做什么
//
// 读 POC 库里的规则逐条对目标跑一遍，命中的写一条漏洞
// （`source=scan`、状态 `discovered`、带原始请求/响应与规则来源）。分两条路：
//
//   - **声明式规则**（`declarative-http` / `declarative-tcp`）：核心按步自己执行。
//   - **nuclei 型**：走**外部工具通道**，整批模板交给 `nuclei` 一次进程跑完
//     （`runNucleiPocs`，`-jsonl` 逐行解析成漏洞）。⚠️ **必须先在
//     「工具与集成 → 外部工具」登记 nuclei 并启用** —— 平台不自动下载外部程序、
//     也不从 PATH 猜路径；没登记就**如实跳过并在执行日志里说明**，任务不因此失败。
//
// ## 它不做什么（如实写明，不静默略过）
//
//   - **不跑脚本型 POC** —— 库里根本没有那种类型（裁定 D-10 红线）。
//   - **不自己确认漏洞** —— 只写 `discovered`。扫描只负责"发现"，
//     确认由人走状态流转（那正是证据门槛与人工确认要拦的事）。
//
// ⚠️ **这里原先写着"不跑 nuclei 型 —— 那是 T-07-C（要扩外部工具通道），遇到就跳过"**：
// 那是 T-07-C 落地之前的状态，与**同文件的 `runNucleiPocs` 自相矛盾**，2026-09-21 已改准。
// 核对完成度请看下面的代码，别信文件头。
//
// ## 三条安全边界（**针对声明式这条路的自我执行**，逐条都有落点）
//
//   1. **出站护栏**：HTTP 走 `newGuardedWebClient`（与 HTTP 探测同一份实现），
//      TCP 走 `deps.Proxy.DialChecked`（与端口扫描同一份实现）——
//      目标与端口不在本任务授权集里，**一张包都不发**。
//      ⚠️ nuclei 型跑的是**外部进程**，它的网络行为不受这套授权集约束 ——
//      这是外部工具的既有边界，`runNucleiPocs` 里已如实写明，**不假装拦得住**。
//   2. **POC 转义**（设计 §13.1 Phase 3 的前置门禁）：规则里 `{{变量}}` 取到的值
//      会代进下一步的请求。**值里出现 CR / LF 一律拒绝该步** ——
//      否则目标响应里的内容就能往我们的请求里注入头（"转义"防的就是这个）。
//   3. **硬上限**：每条规则的步数、单步超时、响应体读取量、整次扫描的规则条数
//      都有上限。宁可少扫，不可失控。
//
// ## 一条坏规则不毁整次扫描
//
//   解析失败 / 步骤超限 / 变量缺失都只记日志并**跳过那一条**，
//   继续跑下一条 —— 但**跳过的事会写进执行日志**，不是悄悄没了。

package executor

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"

	"gopkg.in/yaml.v3"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
	"github.com/sagept/sagept/core/internal/vulnerability"
)

// 硬上限：宁可少扫，不可失控。
const (
	pocMaxSteps     = 20        // 单条规则最多几步
	pocMaxPOCs      = 200       // 一次扫描最多跑多少条规则
	pocMaxBodyBytes = 256 << 10 // 单次响应最多读 256KB
	pocStepTimeout  = 8 * time.Second
	pocMaxEvidence  = 8 << 10 // 证据里原始请求 / 响应各自的截断长度
)

// pocDefaults 是不填端口时的默认端口（与 HTTP 探测同一份，常用 Web 端口）。
var pocDefaultPorts = []int{80, 443}

// ---------------------------------------------------------------- YAML 结构
//
// ⚠️ **字段名以设计 §6.2.5 的多步示例为准**（那是真相源里唯一写全的一份）：
//
//	id / type / severity / scope_ports / steps[]
//	step: name / request{method,path,body} / extract{名: {from,pattern}} / match[{type,value}]
//
// ⚠️ **TCP 的字段是"本批定义"的**：设计只给了 HTTP 的示例，`declarative-tcp`
//    只说"声明式 TCP 交互"，没给字段表。这里定成 `send`（发什么）+ `match`
//    （拿什么判断命中），与 HTTP 那套保持同形 —— **若所有者要换写法，改这里一处即可**
//    （解析只有这一份）。

type pocDoc struct {
	ID         string    `yaml:"id"`
	Type       string    `yaml:"type"`
	Severity   string    `yaml:"severity"`
	ScopePorts []int     `yaml:"scope_ports"`
	Steps      []pocStep `yaml:"steps"`
}

type pocStep struct {
	Name    string             `yaml:"name"`
	Request *pocRequest        `yaml:"request"` // declarative-http
	Send    string             `yaml:"send"`    // declarative-tcp
	Extract map[string]pocRule `yaml:"extract"`
	Match   []pocRule          `yaml:"match"`
}

type pocRequest struct {
	Method string `yaml:"method"`
	Path   string `yaml:"path"`
	Body   string `yaml:"body"`
}

// pocRule 同时承载 extract 与 match 两种用法（两者形状一样，只是含义不同）：
//
//	extract: { csrf: { from: body_regex, pattern: '...' } }
//	match:   [ { type: status, value: 200 } ]
type pocRule struct {
	Type    string `yaml:"type"`    // match 用：status / body_regex / contains / header_regex
	From    string `yaml:"from"`    // extract 用：body_regex（从响应体抠）
	Pattern string `yaml:"pattern"` // extract 用
	Value   any    `yaml:"value"`   // match 用（数字或字符串）
	Header  string `yaml:"header"`  // match 用（header_regex 时指定哪个头）
}

// runVulnScan 执行一次漏洞扫描。
func (e *Executor) runVulnScan(ctx context.Context, t storage.TaskRow, spec tools.Spec) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	ports := t.Ports
	if len(ports) == 0 {
		ports = pocDefaultPorts
	}
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，漏洞扫描未发起"})
		return
	}
	host, ports := webTarget(t.Target, ports)

	allowed := make(map[int]bool, len(ports))
	for _, p := range ports {
		allowed[p] = true
	}

	// Background task execution has no project scope; ListPocs then exposes
	// only the platform preset catalog, never unassigned or other projects' POCs.
	pocs, _, serr := e.deps.Store.ListPocs(ctx, "", "", "", pocMaxPOCs, 0)
	if serr != nil {
		e.finalize(t, false, "读 POC 库失败："+serr.Message,
			nil, nil, []string{"读 POC 库失败：" + serr.Message})
		return
	}

	vulns, lines, ok, summary := e.collectVulnScan(
		ctx, t, host, ports, allowed, pocs,
		func(done, total int) {
			if total == 0 {
				return
			}
			progress := done * 100 / total
			e.updateProgress(t, progress)
			e.publish(t, progress, "")
		})
	e.finalize(t, ok, summary, nil, nil, lines, vulns...)
}

// collectVulnScan 逐条规则跑一遍。返回：漏洞行、日志行、任务是否成功、摘要。
func (e *Executor) collectVulnScan(
	ctx context.Context,
	t storage.TaskRow,
	host string,
	ports []int,
	allowed map[int]bool,
	pocs []storage.PocRow,
	onProgress func(done, total int),
) ([]storage.VulnRow, []string, bool, string) {
	lines := []string{
		fmt.Sprintf("开始执行 · 类型 %s · 目标 %s · 端口 %s · POC 库 %d 条",
			t.Type, t.Target, joinPorts(ports), len(pocs)),
	}

	var (
		vulns    []storage.VulnRow
		executed int
		skipped  int
		nuclei   int
		broken   int
	)
	total := len(pocs)
	// nuclei 型**单独一批**跑（见循环后）：先把它们挑出来。
	var nucleiPocs []storage.PocRow

	for i, p := range pocs {
		if ctx.Err() != nil || !e.checkAuthorization(ctx, t) {
			lines = append(lines, "授权已失效或任务已取消，停止后续规则派发")
			break
		}
		if onProgress != nil {
			onProgress(i+1, total)
		}

		// nuclei 型不在这个循环里跑 —— 它们由 `runNucleiPocs` 一次进程跑完。
		// ⚠️ 但**端口相交判断一样要做**：nuclei 型的声明端口在**表列**里
		//    （`pocs.scope_ports`，登记时填的），不在 YAML 定义里
		//    （它的"定义"是模板文件本身）。漏了这一步就会拿只对 6379 有意义的
		//    规则去扫 80 端口 —— 与声明式那条路的判据不一致。
		if p.Type == storage.PocTypeNuclei {
			if !portsIntersect(p.ScopePorts, ports) {
				skipped++
				continue
			}
			nucleiPocs = append(nucleiPocs, p)
			continue
		}
		doc, derr := parsePocDoc(p.Definition)
		if derr != nil {
			broken++
			lines = append(lines, fmt.Sprintf("规则「%s」解析失败，已跳过：%v", p.Name, derr))
			continue
		}
		// 端口相交判断：规则声明了端口就只在这些端口上跑（设计的 scope_ports 用途）。
		if !portsIntersect(doc.ScopePorts, ports) {
			skipped++
			continue
		}

		hit, result, evidence, rerr := e.runPocSteps(ctx, host, ports, allowed, p, doc)
		executed++
		if rerr != nil {
			lines = append(lines, fmt.Sprintf("规则「%s」执行出错，已跳过：%v", p.Name, rerr))
			continue
		}
		if !hit {
			continue
		}

		severity := p.Severity
		if severity == "" {
			// 规则没声明严重程度 → 按「信息」记，并在日志里说明（不编一个更高的档）。
			severity = storage.VulnSeverityInfo
			lines = append(lines, fmt.Sprintf("规则「%s」未声明严重程度，该条命中按「信息」记", p.Name))
		}
		lines = append(lines, fmt.Sprintf("命中：%s → %s", p.Name, result))
		vulns = append(vulns, storage.NewScanVuln(
			t.ProjectID,
			t.ID,   // 溯源（0018）：这条漏洞是哪次任务打出来的
			p.Name, // 标题 = 规则名（人一眼看得懂）
			"",     // vuln_type 留空：VULN_TYPES 是**定稿的中文清单**，规则没声明就不猜
			severity,
			p.Cve,
			host, // 受影响资产：这次扫的是这台目标
			fmt.Sprintf("由 POC 规则「%s」在 %s 上命中。%s", p.Name, t.Target, result),
			evidence,
			p.ID,
			result,
		))
	}

	// nuclei 型：**一次进程跑完所有模板**（它们的输出是**漏洞**，不是资产）。
	if len(nucleiPocs) > 0 {
		nv, nlines, nerr := e.runNucleiPocs(ctx, t, host, ports, nucleiPocs)
		lines = append(lines, nlines...)
		if nerr != nil {
			lines = append(lines, "nuclei 批次出错："+nerr.Error())
		} else {
			vulns = append(vulns, nv...)
			nuclei = len(nucleiPocs)
			executed += len(nucleiPocs)
		}
	}

	ok := true
	if executed == 0 && broken == 0 && len(pocs) > 0 {
		// 一条都没跑成：这不算"成功但没漏洞"，而是**这次扫描没有可用规则**。
		ok = false
	}

	summary := fmt.Sprintf("跑完 %d 条规则，命中 %d 条漏洞", executed, len(vulns))
	if len(vulns) == 0 && ok {
		summary = fmt.Sprintf("跑完 %d 条规则，未发现漏洞", executed)
	}
	if !ok {
		summary = "没有可执行的规则，任务按失败收尾"
	}

	lines = append(lines,
		fmt.Sprintf("规则统计 · 可执行 %d（其中 nuclei %d）· 端口不适用 %d · 解析失败 %d",
			executed, nuclei, skipped, broken))
	if len(pocs) == 0 {
		lines = append(lines, "POC 库里一条规则都没有 —— 先去「漏洞中心 → POC 库」登记")
	}
	return vulns, append(lines, "执行完成 · "+summary), ok, summary
}

// parsePocDoc 解析声明式定义。**严格**：字段认不得就报错（不静默忽略）——
// 一条规则写错了却"跑起来像没命中"，比直接报错难查得多。
func parsePocDoc(definition string) (*pocDoc, error) {
	text := strings.TrimSpace(definition)
	if text == "" {
		return nil, fmt.Errorf("声明式定义为空")
	}
	var doc pocDoc
	dec := yaml.NewDecoder(strings.NewReader(text))
	dec.KnownFields(true) // 未知字段直接报错
	if err := dec.Decode(&doc); err != nil {
		return nil, err
	}
	if len(doc.Steps) == 0 {
		return nil, fmt.Errorf("没有 steps —— 这条规则跑不出任何结果")
	}
	if len(doc.Steps) > pocMaxSteps {
		return nil, fmt.Errorf("步骤数 %d 超过上限 %d", len(doc.Steps), pocMaxSteps)
	}
	// 每一步必须"有得发、有得判"：发什么（request 或 send）+
	// **要么能判命中（match）、要么能给后面留东西（extract）**。
	//
	// ⚠️ 这里一开始写成"必须有 match"，结果**设计 §6.2.5 给的多步示例自己就过不去** ——
	//    它的第 1 步 `get_token` 只有 extract（先取 token 再带 token 请求，
	//    那一步本来就不该判命中）。**判据要按真相源的示例来，不是按我的直觉。**
	for i, s := range doc.Steps {
		if s.Request == nil && strings.TrimSpace(s.Send) == "" {
			return nil, fmt.Errorf("第 %d 步既没有 request 也没有 send", i+1)
		}
		if len(s.Match) == 0 && len(s.Extract) == 0 {
			return nil, fmt.Errorf("第 %d 步既不判命中（match）也不提取变量（extract）—— 这一步等于白跑", i+1)
		}
		for _, m := range s.Match {
			if !knownMatchType(m.Type) {
				return nil, fmt.Errorf("第 %d 步的 match 类型「%s」不认识", i+1, m.Type)
			}
		}
		for name, r := range s.Extract {
			if !knownExtractFrom(r.From) {
				return nil, fmt.Errorf("第 %d 步提取变量「%s」的 from「%s」不认识", i+1, name, r.From)
			}
		}
	}
	return &doc, nil
}

// PocSummary 是从一份声明式定义里解析出来的、**别处也要用**的那几个字段。
type PocSummary struct {
	ID         string
	Type       string
	Severity   string
	ScopePorts []int
}

// DescribePoc 解析一条声明式规则，回出它的关键字段（定义有问题就报错）。
//
// 为什么要有这个出口：**预置规则导入**要知道"这条规则是什么类型、多严重、
// 声明了哪些端口"，而这三样的**唯一出处就是规则本体**（上面那套严格字段表）。
// 让调用方自己再 `yaml.Unmarshal` 一遍 = 出现**第二份解析器** ——
// 两份迟早分叉，而分叉的表现是"导入时按 A 理解、执行时按 B 理解"，极难查。
// （对照：本项目"工具解析只能有一个入口"的教训**已经踩过两次**。）
//
// ⚠️ 只暴露"读"这一件事，**不暴露结构体本身** —— 解析规则仍只有 `parsePocDoc` 一份。
func DescribePoc(definition string) (PocSummary, error) {
	doc, err := parsePocDoc(definition)
	if err != nil {
		return PocSummary{}, err
	}
	return PocSummary{
		ID:         doc.ID,
		Type:       doc.Type,
		Severity:   doc.Severity,
		ScopePorts: doc.ScopePorts,
	}, nil
}

func knownMatchType(t string) bool {
	switch t {
	case "status", "body_regex", "contains", "header_regex":
		return true
	}
	return false
}

func knownExtractFrom(f string) bool {
	switch f {
	case "body_regex", "header", "status":
		return true
	}
	return false
}

// portsIntersect：规则没声明端口 = **对任何端口都试**；声明了就要求与任务端口有交集。
//
// ⚠️ 语义说明：空 `scope_ports` 是"**没写**"，不是"不限端口" —— 但在**扫描**这件事上
// 两者的结果一样（都试）。界面上仍显示「未声明」，那是给"这条规则写没写清楚"看的。
func portsIntersect(scope, ports []int) bool {
	if len(scope) == 0 {
		return true
	}
	for _, s := range scope {
		for _, p := range ports {
			if s == p {
				return true
			}
		}
	}
	return false
}

// runPocSteps 按顺序跑一条规则的各步，返回：是否命中、命中表现、证据 JSON。
func (e *Executor) runPocSteps(
	ctx context.Context,
	host string,
	ports []int,
	allowed map[int]bool,
	p storage.PocRow,
	doc *pocDoc,
) (bool, string, string, error) {
	vars := map[string]string{}
	var (
		lastReq  string
		lastResp string
	)

	for _, step := range doc.Steps {
		if ctx.Err() != nil {
			return false, "", "", ctx.Err()
		}
		var (
			reqText  string
			respText string
			status   int
			headers  http.Header
			body     string
			err      error
		)
		if step.Request != nil {
			reqText, respText, status, headers, body, err =
				e.pocHTTPStep(ctx, host, ports, allowed, step, vars)
		} else {
			reqText, respText, status, headers, body, err =
				e.pocTCPStep(ctx, host, ports, allowed, step, vars)
		}
		if err != nil {
			return false, "", "", err
		}
		lastReq, lastResp = reqText, respText

		// extract：把这一步的响应里抠出来的值留给后面的步骤用。
		for name, rule := range step.Extract {
			value, eerr := extractValue(rule, body, headers)
			if eerr != nil {
				return false, "", "", fmt.Errorf("提取变量 %q 失败：%w", name, eerr)
			}
			vars[name] = value
		}

		// match：全部条件都满足才算命中（AND）。
		matched := true
		for _, m := range step.Match {
			if !matchOne(m, status, headers, body) {
				matched = false
				break
			}
		}
		if !matched {
			return false, "", "", nil
		}
	}

	result := fmt.Sprintf("命中规则 %s（%d 步）", doc.ID, len(doc.Steps))
	evidence := vulnerability.Evidence{
		RawRequest:  truncate(lastReq, pocMaxEvidence),
		RawResponse: truncate(lastResp, pocMaxEvidence),
		Notes:       fmt.Sprintf("由 POC 规则「%s」命中；完整步骤见执行日志。", p.Name),
	}.JSON()
	return true, result, evidence, nil
}

// pocHTTPStep 发一次 HTTP 请求（带出站护栏；不跟随跳转）。
func (e *Executor) pocHTTPStep(
	ctx context.Context,
	host string,
	ports []int,
	allowed map[int]bool,
	step pocStep,
	vars map[string]string,
) (string, string, int, http.Header, string, error) {
	req := step.Request
	scheme := "http"
	port := 80
	if len(ports) == 1 {
		port = ports[0]
	} else {
		// 多端口时优先 443（HTTPS 更常见有内容）；两个都试的复杂度留到后续批次。
		for _, p := range ports {
			if p == 443 {
				port = 443
				break
			}
		}
	}
	if port == 443 {
		scheme = "https"
	}

	path, err := substitute(step.Request.Path, vars)
	if err != nil {
		return "", "", 0, nil, "", fmt.Errorf("路径里的变量不安全：%w", err)
	}
	body, err := substitute(req.Body, vars)
	if err != nil {
		return "", "", 0, nil, "", fmt.Errorf("请求体里的变量不安全：%w", err)
	}
	if path == "" {
		path = "/"
	}
	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}
	method := strings.ToUpper(strings.TrimSpace(req.Method))
	if method == "" {
		method = http.MethodGet
	}

	url := fmt.Sprintf("%s://%s%s", scheme, net.JoinHostPort(host, strconv.Itoa(port)), path)
	httpReq, herr := http.NewRequestWithContext(ctx, method, url, strings.NewReader(body))
	if herr != nil {
		return "", "", 0, nil, "", herr
	}
	httpReq.Header.Set("User-Agent", e.ua())
	if body != "" {
		httpReq.Header.Set("Content-Type", "application/json")
	}

	client := newGuardedWebClient(host, allowed)
	// 限速等待走 `doHTTP`（唯一 HTTP 请求入口）—— 见其注释：
	// 等待必须在**客户端超时之外**，否则"调低速率"会变成"目标不可达"。
	resp, derr := e.doHTTP(client, httpReq)
	if derr != nil {
		return fmt.Sprintf("%s %s", method, url), "", 0, nil, "",
			fmt.Errorf("请求未发出或未应答：%w", derr)
	}
	defer resp.Body.Close()

	raw, _ := io.ReadAll(io.LimitReader(resp.Body, pocMaxBodyBytes))
	reqText := fmt.Sprintf("%s %s\n%s", method, url, body)
	respText := fmt.Sprintf("HTTP %d\n%s", resp.StatusCode, string(raw))
	return reqText, respText, resp.StatusCode, resp.Header, string(raw), nil
}

// pocTCPStep 发一段字节、读一段回来（声明式 TCP 交互）。
//
// 出站走 `deps.Proxy.DialChecked` —— 与端口扫描同一份实现（单点出口）。
func (e *Executor) pocTCPStep(
	ctx context.Context,
	host string,
	ports []int,
	allowed map[int]bool,
	step pocStep,
	vars map[string]string,
) (string, string, int, http.Header, string, error) {
	payload, err := substitute(step.Send, vars)
	if err != nil {
		return "", "", 0, nil, "", fmt.Errorf("要发的字节里变量不安全：%w", err)
	}
	port := 0
	if len(ports) > 0 {
		port = ports[0]
	}
	if port == 0 {
		return "", "", 0, nil, "", fmt.Errorf("没有可用端口")
	}
	addr := net.JoinHostPort(host, strconv.Itoa(port))
	allow := func(h, p string) bool {
		n, cerr := strconv.Atoi(p)
		return cerr == nil && strings.EqualFold(h, host) && allowed[n]
	}
	// 限速等待：与端口扫描同一条路（唯一入口 `limitWait`），且**在拨号之前**，
	// 不计入 `pocStepTimeout`。
	if werr := e.limitWait(); werr != nil {
		return "", "", 0, nil, "", fmt.Errorf("限速等待未获放行：%w", werr)
	}
	conn, derr := e.deps.Proxy.DialChecked("tcp", addr, pocStepTimeout, allow)
	if derr != nil {
		return "", "", 0, nil, "", fmt.Errorf("连接未建立：%w", derr)
	}
	defer conn.Close()

	deadline := time.Now().Add(pocStepTimeout)
	_ = conn.SetDeadline(deadline)
	if _, werr := conn.Write([]byte(payload)); werr != nil {
		return "", "", 0, nil, "", fmt.Errorf("发送失败：%w", werr)
	}
	raw, _ := io.ReadAll(io.LimitReader(conn, pocMaxBodyBytes))
	reqText := fmt.Sprintf("TCP %s\n%s", addr, payload)
	respText := fmt.Sprintf("TCP 应答（%d 字节）\n%s", len(raw), string(raw))
	// TCP 没有 HTTP 状态码，给 0；match 用 contains 判。
	return reqText, respText, 0, http.Header{}, string(raw), nil
}

// substitute 把 {{变量}} 代进文本。
//
// ⚠️ **这就是"POC 转义"那道门禁的落点**：代进去的值来自**目标的响应**，
// 是不可信内容。值里出现 CR / LF 就直接拒绝 —— 否则响应里塞一行
// `\r\nX-Injected: 1` 就能往我们的请求里注入一个头。
func substitute(text string, vars map[string]string) (string, error) {
	if !strings.Contains(text, "{{") {
		return text, nil
	}
	out := text
	for name, value := range vars {
		if strings.ContainsAny(value, "\r\n") {
			return "", fmt.Errorf("变量 %q 的值里有换行（可能是目标响应的注入尝试），已拒绝", name)
		}
		out = strings.ReplaceAll(out, "{{"+name+"}}", value)
	}
	if strings.Contains(out, "{{") {
		return "", fmt.Errorf("还有没被替换的变量占位符")
	}
	return out, nil
}

// extractValue 从响应里抠一个值出来。
func extractValue(rule pocRule, body string, headers http.Header) (string, error) {
	switch rule.From {
	case "body_regex":
		re, err := regexp.Compile(rule.Pattern)
		if err != nil {
			return "", fmt.Errorf("正则不合法：%w", err)
		}
		m := re.FindStringSubmatch(body)
		if m == nil {
			return "", fmt.Errorf("响应里没匹配到")
		}
		if len(m) > 1 {
			return m[1], nil
		}
		return m[0], nil
	case "header":
		return headers.Get(rule.Header), nil
	case "status":
		return "", nil
	}
	return "", fmt.Errorf("extract 的 from「%s」不认识（可用：body_regex / header / status）", rule.From)
}

// matchOne 判断单个条件是否满足。
func matchOne(m pocRule, status int, headers http.Header, body string) bool {
	switch m.Type {
	case "status":
		want, err := strconv.Atoi(fmt.Sprint(m.Value))
		return err == nil && status == want
	case "body_regex":
		re, err := regexp.Compile(fmt.Sprint(m.Value))
		return err == nil && re.MatchString(body)
	case "contains":
		return strings.Contains(body, fmt.Sprint(m.Value))
	case "header_regex":
		// ⚠️ **头不存在时一律不命中**：`regexp` 对空串是可能匹配的
		//    （比如 `.*` 就匹配空串），那样"我要的头根本没有"会被判成命中 ——
		//    这是最危险的一种误报（凭空多一条漏洞）。所以先看头在不在。
		value := headers.Get(m.Header)
		if value == "" {
			return false
		}
		re, err := regexp.Compile(fmt.Sprint(m.Value))
		return err == nil && re.MatchString(value)
	}
	return false
}

// ---------------------------------------------------------------- nuclei（T-07-C）

// nuclei 这一批的预算（与外部工具通道同量级）。
const (
	nucleiTimeout   = 10 * time.Minute
	nucleiMaxOutput = 8 << 20 // 8MB：nuclei 的 JSONL 每行一条，量大
)

// nucleiResult 是 nuclei `-jsonl` 输出里**我们要用的那几个字段**。
//
// ⚠️ **少取不多取**：字段名照 nuclei 的实际输出写；用不上的（curl-command、
//
//	ip、timestamp…）不取 —— 取了就要为"它是什么语义"负责，而本平台用不到。
type nucleiResult struct {
	TemplateID   string `json:"template-id"`
	TemplatePath string `json:"template-path"`
	MatchedAt    string `json:"matched-at"`
	Request      string `json:"request"`
	Response     string `json:"response"`
	Info         struct {
		Name     string `json:"name"`
		Severity string `json:"severity"`
	} `json:"info"`
}

// nucleiTargets 把（主机 + 端口）摊成 nuclei 要的 URL 列表。
// 与内置 HTTP 探测同一口径：443 → https，其余 → http。
func nucleiTargets(host string, ports []int) []string {
	if len(ports) == 0 {
		return []string{host}
	}
	out := make([]string, 0, len(ports))
	for _, p := range ports {
		scheme := "http"
		if p == 443 {
			scheme = "https"
		}
		out = append(out, fmt.Sprintf("%s://%s", scheme, net.JoinHostPort(host, strconv.Itoa(p))))
	}
	return out
}

// runNucleiPocs 跑一批 nuclei 型规则（**一次进程跑完所有模板**）。
//
// ⚠️ **必须先在「工具与集成 → 外部工具」登记 nuclei** —— 平台**不自动下载**任何外部
// 程序，也**不从 PATH 猜路径**（那等于绕过"工具登记校验"这道唯一的执行前门）。
// 没登记就**如实跳过并说明**，任务不因此失败（它只是少跑了一部分）。
//
// ⚠️ **外部进程的网络行为不受 SagePT 出站授权集约束** —— 这是外部工具的**既有边界**
// （见 `tools.ExternalSpecFor` 的说明），这里**不假装**我们拦得住它。
func (e *Executor) runNucleiPocs(
	ctx context.Context, t storage.TaskRow, host string, ports []int, pocs []storage.PocRow,
) ([]storage.VulnRow, []string, error) {
	if !e.checkAuthorization(ctx, t) {
		return nil, []string{"授权状态已失效，nuclei 批次未启动"}, nil
	}
	raw := e.deps.Store.GetSettingWithDefault(ctx, tools.ExternalSettingKey, "")
	entry, ok := tools.ResolveExternalByKind(raw, "nuclei")
	if !ok {
		return nil, []string{fmt.Sprintf(
			"跳过 %d 条 nuclei 规则：没找到**启用中**的 nuclei 登记 —— "+
				"平台不自动下载外部程序，请先自行安装，再到「工具与集成 → 外部工具」登记它",
			len(pocs))}, nil
	}

	args := []string{"-jsonl", "-silent", "-no-color", "-duc"}
	byPath := map[string]storage.PocRow{}
	paths := 0
	for _, p := range pocs {
		path := strings.TrimSpace(p.TemplatePath)
		if path == "" {
			continue
		}
		args = append(args, "-t", path)
		byPath[path] = p
		paths++
	}
	if paths == 0 {
		return nil, []string{fmt.Sprintf(
			"跳过 %d 条 nuclei 规则：这些规则都没登记「模板路径」（nuclei 型必须给）",
			len(pocs))}, nil
	}
	targets := nucleiTargets(host, ports)
	for _, u := range targets {
		args = append(args, "-target", u)
	}

	lines := []string{fmt.Sprintf("nuclei 批次 · 工具 %s（%s）· 模板 %d 个 · 目标 %s",
		entry.Name, entry.Command, paths, strings.Join(targets, " "))}

	runCtx, cancel := context.WithTimeout(ctx, nucleiTimeout)
	defer cancel()
	cmd := exec.CommandContext(runCtx, entry.Command, args...) //nolint:gosec // 登记值本身，不经 shell
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	runErr := cmd.Run()

	out := stdout.String()
	if len(out) > nucleiMaxOutput {
		out = out[:nucleiMaxOutput]
		lines = append(lines, fmt.Sprintf("nuclei 输出超过 %d 字节，已截断", nucleiMaxOutput))
	}
	if runErr != nil && strings.TrimSpace(out) == "" {
		// 一点输出都没有 + 进程非零退出 = 真失败（工具路径写错 / 崩了）
		return nil, lines, fmt.Errorf("nuclei 未产出任何结果（%v）：%s",
			runErr, truncate(strings.TrimSpace(stderr.String()), 400))
	}
	if runErr != nil {
		// 有输出但退出码非零：常见于"部分模板报错"。**不吞**，但也不丢已拿到的结果。
		lines = append(lines, fmt.Sprintf(
			"nuclei 退出码非零（%v），已拿到的结果照常入库：%s",
			runErr, truncate(strings.TrimSpace(stderr.String()), 200)))
	}

	vulns, parsed, bad := parseNucleiJSONL(out, t, byPath)
	lines = append(lines, fmt.Sprintf(
		"nuclei 结果 · 命中 %d 条 · 解析失败 %d 行", parsed, bad))
	return vulns, lines, nil
}

// parseNucleiJSONL 把 nuclei 的 JSONL 输出解析成漏洞行。
//
// 一行一条 JSON；**坏行只计数不中断**（一条畸形输出不该毁掉整批命中）。
// 严重程度：nuclei 用的词与我们同一套（info/low/medium/high/critical），
// 认不得的按 `info` 记（**不猜更高的档**）。
func parseNucleiJSONL(out string, t storage.TaskRow, byPath map[string]storage.PocRow) (
	[]storage.VulnRow, int, int,
) {
	var (
		vulns  []storage.VulnRow
		parsed int
		bad    int
	)
	scanner := bufio.NewScanner(strings.NewReader(out))
	scanner.Buffer(make([]byte, 0, 256*1024), 4*1024*1024)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || !strings.HasPrefix(line, "{") {
			continue
		}
		var r nucleiResult
		if err := json.Unmarshal([]byte(line), &r); err != nil {
			bad++
			continue
		}
		if r.TemplateID == "" && r.Info.Name == "" {
			bad++
			continue
		}
		parsed++

		severity := r.Info.Severity
		if !storage.ValidVulnSeverity(severity) {
			severity = storage.VulnSeverityInfo
		}
		title := strings.TrimSpace(r.Info.Name)
		if title == "" {
			title = r.TemplateID
		}
		// 归属规则：按 nuclei 报的模板路径反查（路径是我们传进去的，一一对应）。
		// 查不到就**留空**，不猜 —— 猜错等于把漏洞挂到别的规则上。
		pocID := ""
		if p := byPath[strings.TrimSpace(r.TemplatePath)]; p.ID != "" {
			pocID = p.ID
		}

		evidence := vulnerability.Evidence{
			RawRequest:  truncate(r.Request, pocMaxEvidence),
			RawResponse: truncate(r.Response, pocMaxEvidence),
			Notes:       fmt.Sprintf("由 Nuclei 模板 %s 命中（%s）。", r.TemplateID, r.MatchedAt),
		}.JSON()
		vulns = append(vulns, storage.NewScanVuln(
			t.ProjectID,
			t.ID, // 溯源（0018）
			title,
			"",
			severity,
			"",
			r.MatchedAt,
			fmt.Sprintf("Nuclei 模板 %s 在 %s 上命中。", r.TemplateID, r.MatchedAt),
			evidence,
			pocID,
			fmt.Sprintf("Nuclei 命中：%s", r.MatchedAt),
		))
	}
	return vulns, parsed, bad
}

func truncate(s string, limit int) string {
	if len(s) <= limit {
		return s
	}
	return s[:limit] + "\n…（已截断）"
}
