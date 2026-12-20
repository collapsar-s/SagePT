// external.go —— 外部工具执行路径（外部工具批次 B/C，2026-09-19）。
//
// ## 它做什么、不做什么
//
// 做的是：以登记的命令路径启动外部进程，把 stdout 解析成与内置工具
// **同一口径**的产出 —— 子域名 / HTTP 端点进 findings（待人工复核），
// 端口发现进 scan_results（与内置端口扫描同一落账，自动沉淀资产）。
//
// 不做的是：不经过 shell（exec 直启，登记的 command 就是程序本身）；
// 不约束外部进程的网络行为 —— 出站授权集（DialChecked）只管得住内置
// 实现的自建连接，管不住外部进程，这正是外部工具任务一律需要审批
// （P0 定案，RiskLevel=high）的核心原因，审批单 Impact 里已写明。
//
// ## 护栏（与版本探测同一纪律，量级放宽）
//
//   - 超时 10 分钟：拿不到结果就按失败收尾，任务不许永远"运行中"；
//   - 输出截断 1MB：解析只关心前一部分，防异常输出把内存打爆；
//   - 发现条数硬上限 5000：超限的行不再入库，日志里如实说明。
package executor

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// 外部工具执行的统一预算。
const (
	externalTimeout     = 10 * time.Minute
	externalMaxBytes    = 1 << 20 // 1MB
	externalMaxFindings = 5000
	externalMaxLogLines = 50 // 原始输出最多带进执行日志的行数
)

// nmapOpenRe 匹配 nmap 输出的 open 端口行（如 "80/tcp open  http"）。
var nmapOpenRe = regexp.MustCompile(`^(\d{1,5})/tcp\s+open\b`)

// httpxURLRe 从 httpx 输出行里取 URL；状态码行样式如 "http://t [200]"。
var httpxURLRe = regexp.MustCompile(`https?://[^\s\[\]]+`)

// runExternal 执行一次外部工具。
//
// 只吃登记条目（entry），不吃 Spec：真正决定"怎么跑"的是 kind / command，
// 而 Spec 是给门禁与审批看的（风险等级 / 是否需审批 / 全端口标记）——
// 那两件事在 Start() 里已经用 Spec 判过了，这里再拿一份只会让读者以为它有用。
func (e *Executor) runExternal(ctx context.Context, t storage.TaskRow, entry tools.ExternalEntry) {
	defer func() {
		if r := recover(); r != nil {
			e.finalize(t, false, "执行器内部错误："+fmt.Sprint(r),
				nil, nil, []string{"执行器内部错误，任务按失败收尾"})
		}
	}()

	// 参数与目标校验按工具类型定（判据写在白名单分支里，不在调用点猜）。
	if !e.checkAuthorization(ctx, t) {
		e.finalize(t, true, "授权状态已失效，停止执行", nil, nil,
			[]string{"授权状态已失效，外部进程未启动"})
		return
	}
	var args []string
	var stdinLines []string
	switch entry.Kind {
	case "subfinder":
		// 子域名枚举只对域名有意义（与内置 DNS 执行器同一判级）
		if net.ParseIP(t.Target) != nil {
			e.finalize(t, false, "目标不是域名",
				nil, nil, []string{fmt.Sprintf(
					"目标「%s」是 IP 地址，子域名枚举需要域名目标，任务按失败收尾", t.Target)})
			return
		}
		args = []string{"-d", t.Target}
	case "httpx":
		// httpx 从 stdin 读目标列表：填了端口按「host:port」逐行给，
		// 留空交一个裸 host（工具自身的默认 80/443 语义与内置 httpx 一致）
		if len(t.Ports) > 0 {
			for _, p := range t.Ports {
				stdinLines = append(stdinLines, net.JoinHostPort(t.Target, strconv.Itoa(p)))
			}
		} else {
			stdinLines = []string{t.Target}
		}
	case "nmap":
		if len(t.Ports) == 0 {
			// 建任务入口已拦过一次；这里是纵深防御（与"工具未登记"同级）
			e.finalize(t, false, "未指定端口集",
				nil, nil, []string{"外部 nmap 任务必须指定端口集（创建任务时的要求），任务按失败收尾"})
			return
		}
		args = []string{"-p", joinPorts(t.Ports), t.Target}
	case "nuclei":
		// ⚠️ nuclei **不从这里跑**（2026-09-20 T-07-C）：它要带"跑哪些模板"这个参数，
		//    而模板来自 POC 库 —— 那是「漏洞扫描」执行路径的事（`vuln_scan.go`）。
		//    在这里放行的话，nuclei 会用它自己的默认模板扫一遍，
		//    而"用了哪些模板"就没人知道了（审计上等于一条无来源的扫描）。
		e.finalize(t, false, "nuclei 不单独作为外部工具任务运行",
			nil, nil, []string{
				"nuclei 由「漏洞扫描」任务调用（模板来自 POC 库）。" +
					"请在漏洞中心 → POC 库登记 nuclei 型规则，再用「发起扫描」建任务。",
			})
		return
	default:
		e.finalize(t, false, "未知外部工具类型",
			nil, nil, []string{fmt.Sprintf(
				"外部工具「%s」的类型「%s」没有输出解析器，任务按失败收尾", entry.Name, entry.Kind)})
		return
	}

	// 启动进程：不经过 shell；超时与输出上限见文件头。
	ctx, cancel := context.WithTimeout(ctx, externalTimeout)
	defer cancel()

	// ★ 2026-10-26「实时输出」批：外挂工具是**最需要边跑边说**的一类
	// （nmap 扫一个大网段要几分钟，改造前整段静默 —— 任务详情写着
	// "日志将在执行完成后显示"）。有日志缓冲就边收边喂，没有（单测直接
	// 调本函数）就退回老路径：收尾时一次性写进 lines。
	streaming := e.sinkOf(t.ID) != nil
	startLine := fmt.Sprintf("开始执行 · 外部工具 %s（%s）· 目标 %s",
		entry.Name, entry.Command, t.Target)
	var lines []string
	if streaming {
		e.logLine(t, startLine)
	} else {
		lines = append(lines, startLine)
	}

	cmd := exec.CommandContext(ctx, entry.Command, args...) //nolint:gosec // command 是登记值本身，不经 shell
	var stdout, stderr bytes.Buffer
	tee := newLogTee(e.sinkOf(t.ID))
	// 双写：buffer 供解析（解析要全量原文），tee 供实时显示（按行喂）。
	cmd.Stdout = io.MultiWriter(&stdout, tee)
	cmd.Stderr = &stderr
	if len(stdinLines) > 0 {
		cmd.Stdin = strings.NewReader(strings.Join(stdinLines, "\n") + "\n")
	}

	runErr := cmd.Run()
	tee.Flush() // 最后半行（无换行结尾）也要显示
	trimmedOut := truncateExternalOutput(stdout.String(), externalMaxBytes)

	if stderr.Len() > 0 {
		lines = append(lines, "stderr 摘要："+firstLines(stderr.String(), 3))
	}

	if runErr != nil {
		if ctx.Err() == context.DeadlineExceeded {
			lines = append(lines, fmt.Sprintf("外部工具超过 %v 未结束，任务按失败收尾", externalTimeout))
			e.finalize(t, false, "外部工具执行超时", nil, nil, lines)
			return
		}
		var execErr *exec.Error
		var pathErr *os.PathError
		// 路径不存在时 Start 返回 *os.PathError（ENOENT），而不是 *exec.Error ——
		// 与版本探测器同一个坑，两处必须同样处理，否则"没装"会被误报成"执行失败"。
		if errors.As(runErr, &execErr) || errors.Is(runErr, exec.ErrNotFound) ||
			(errors.As(runErr, &pathErr) && errors.Is(pathErr.Err, syscall.ENOENT)) {
			lines = append(lines, "找不到可执行文件（未安装或不在 PATH 上），任务按失败收尾")
			e.finalize(t, false, "外部工具不可用", nil, nil, lines)
			return
		}
		// 二进制存在但退出码非 0：产出仍可能有价值 —— 解析完再判级
		lines = append(lines, fmt.Sprintf("外部工具退出码非 0（%v），尝试解析已有输出", runErr))
	}

	results, findings, parsed, capped := parseExternalOutput(entry.Kind, t, trimmedOut)
	if runErr != nil && len(results) == 0 && len(findings) == 0 && parsed == 0 {
		// 退出失败且什么都解析不出：如实按失败收尾，把输出线索带回
		lines = append(lines, "输出里没有可解析的产出，任务按失败收尾")
		e.finalize(t, false, "外部工具执行失败", nil, nil, lines)
		return
	}

	if streaming {
		// 输出已经在跑的过程中逐行实时落库了（含"输出｜"前缀与条数上限），
		// 收尾**不再重复贴一遍** —— 重复会让同一次执行在日志里出现两段相同的输出。
	} else {
		lines = append(lines, externalLogLines(trimmedOut)...)
	}
	lines = append(lines, fmt.Sprintf("执行完成 · 解析出 %d 条产出", len(results)+len(findings)))
	if capped {
		lines = append(lines, fmt.Sprintf("已达单任务产出上限 %d 条，超限输出未入库", externalMaxFindings))
	}
	e.finalize(t, true, externalSummary(entry, len(results), len(findings)), results, findings, lines)
}

// parseExternalOutput 按工具类型把原始输出解析成与内置工具同口径的产出。
//
// 口径（与内置执行器一一对应）：
//   - subfinder → findings（子域名，待人工复核，不自动进资产）；
//   - httpx    → findings（HTTP 端点，值格式与内置 httpx 同为「状态码 URL」）；
//   - nmap     → scan_results（open 端口，与内置端口扫描同一落账 → 自动沉淀资产）。
//
// 第 4 个返回值 `capped` 表示**是否真的因为触顶而停手**（而不是输出恰好到此为止）——
// 调用方据此决定要不要在日志里说"超限未入库"。只按条数判断会误报：
// 恰好 5000 条的完整输出会被说成"被截断了"，那是假话。
func parseExternalOutput(kind string, t storage.TaskRow, output string) (
	[]storage.ScanResultRow, []storage.FindingRow, int, bool,
) {
	now := time.Now().UTC().Format(time.RFC3339)
	var (
		results  []storage.ScanResultRow
		findings []storage.FindingRow
		parsed   int
		capped   bool
	)
	scanner := bufio.NewScanner(strings.NewReader(output))
	scanner.Buffer(make([]byte, 0, 64*1024), 64*1024)
	statusRe := regexp.MustCompile(`\[(\d{3})\]`)
	for scanner.Scan() {
		if len(results)+len(findings) >= externalMaxFindings {
			capped = true
			break
		}
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		switch kind {
		case "subfinder":
			if looksLikeHostname(line) {
				findings = append(findings, storage.NewFinding(
					t.ID, t.ProjectID, storage.FindingTypeSubdomain,
					line, t.Target, now))
				parsed++
			}
		case "httpx":
			url := httpxURLRe.FindString(line)
			if url == "" {
				continue
			}
			value := url
			if m := statusRe.FindStringSubmatch(line); m != nil {
				value = m[1] + " " + url
			}
			findings = append(findings, storage.NewFinding(
				t.ID, t.ProjectID, storage.FindingTypeHttpEndpoint,
				value, t.Target, now))
			parsed++
		case "nmap":
			if m := nmapOpenRe.FindStringSubmatch(line); m != nil {
				port, err := strconv.Atoi(m[1])
				if err != nil || port < 1 || port > 65535 {
					continue
				}
				results = append(results, storage.ScanResultRow{
					TaskID: t.ID, ProjectID: t.ProjectID,
					Host: t.Target, Port: port, State: "open",
					ScannedAt: now,
				})
				parsed++
			}
		}
	}
	return results, findings, parsed, capped
}

// looksLikeHostname 宽松的域名样式判断：非空、无空白、总长合法、含点。
// 宁可多记一条待人工复核，也不做激进的域名正则把真发现滤掉 ——
// 复核环节（人工确认/忽略）就是为这个存在的。
func looksLikeHostname(s string) bool {
	if len(s) == 0 || len(s) > 253 || strings.ContainsAny(s, " \t/\\") {
		return false
	}
	return strings.Contains(s, ".")
}

func truncateExternalOutput(s string, max int) string {
	if len(s) <= max {
		return s
	}
	return s[:max]
}

// externalLogLines 把原始输出的前若干行带进执行日志（每行截断）。
func externalLogLines(output string) []string {
	var lines []string
	scanner := bufio.NewScanner(strings.NewReader(output))
	scanner.Buffer(make([]byte, 0, 64*1024), 64*1024)
	n := 0
	for scanner.Scan() && n < externalMaxLogLines {
		text := scanner.Text()
		if r := []rune(text); len(r) > 200 {
			text = string(r[:200]) + "…"
		}
		if strings.TrimSpace(text) != "" {
			lines = append(lines, "输出｜"+text)
			n++
		}
	}
	if n == externalMaxLogLines {
		lines = append(lines, "（输出仅展示前 50 行，完整结论见统计）")
	}
	return lines
}

func firstLines(s string, n int) string {
	parts := strings.SplitN(strings.TrimSpace(s), "\n", n+1)
	if len(parts) > n {
		parts = parts[:n]
	}
	out := strings.Join(parts, "；")
	if r := []rune(out); len(r) > 200 {
		out = string(r[:200]) + "…"
	}
	return out
}

func externalSummary(entry tools.ExternalEntry, results, findings int) string {
	switch entry.Kind {
	case "nmap":
		return fmt.Sprintf("外部 %s：发现 %d 个开放端口", entry.Name, results)
	case "httpx":
		return fmt.Sprintf("外部 %s：发现 %d 个 HTTP 端点", entry.Name, findings)
	case "subfinder":
		return fmt.Sprintf("外部 %s：发现 %d 个子域名", entry.Name, findings)
	default:
		return fmt.Sprintf("外部 %s：解析出 %d 条产出", entry.Name, results+findings)
	}
}
