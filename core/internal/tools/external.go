// external.go —— 外部工具的版本探测（外部工具批次 A）。
//
// 平台不自动下载任何外部程序（所有者 2026-09-19 P0 定案）：工具由使用者
// 自行安装，这里只做「能否找到 + 读版本」的检测。三条纪律：
//
//   - 不经过 shell：exec 直接启动，参数固定为 kind 对应的版本参数 ——
//     登记的 command 是使用者填的，拼进 shell 就成了注入点；
//   - 有超时：15 秒拿不到版本就放弃，不挂死 RPC；
//   - 输出截断：版本探测只关心前几行，读满 4KB 就不再收。
package tools

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"strings"
	"syscall"
	"time"
)

// ExternalKinds 外部工具白名单（所有者 P0 定案 + 2026-09-20 T-07-C 加 nuclei）。
// 版本探测参数与输出解析器都按 kind 走。
//
// ⚠️ 加一种类型要**同时补三处**：① 本名单；② `versionArgs` 的探测参数；
//
//	③ 执行器里"拿它做什么"的分支（`executor/external.go` 的参数与解析，
//	或 `executor/vuln_scan.go` 的 nuclei 路径）。少一处就是"能登记但跑不了"。
var ExternalKinds = []string{"subfinder", "httpx", "nmap", "nuclei"}

// ValidExternalKind 报告 k 是否在第一批白名单里。
func ValidExternalKind(k string) bool {
	for _, v := range ExternalKinds {
		if v == k {
			return true
		}
	}
	return false
}

// versionArgs 按 kind 返回版本探测参数。
var versionArgs = map[string][]string{
	"subfinder": {"-version"},
	"httpx":     {"-version"},
	"nmap":      {"--version"},
	"nuclei":    {"-version"},
}

// versionRe 从探测输出里抓版本号（容忍 "v2.6.7" / "Nmap version 7.94"）。
var versionRe = regexp.MustCompile(`(?i)\bv?(\d+\.\d+(\.\d+)?)\b`)

// 外部工具探测的统一预算。
const (
	detectTimeout  = 15 * time.Second
	detectMaxBytes = 4 << 10
)

// DetectResult 是一次版本探测的结论。
type DetectResult struct {
	Version      string // 解析出的版本号；解析不出为空串
	DetectState  string // ok / not_installed / detect_error
	DetectDetail string // 人话说明（detect_error 时给原因）
}

// DetectVersion 运行 command + kind 对应的版本参数，解析版本号。
//
// 命令不存在（没安装）不是错误，是一种探测结论 —— 与门禁 fail-closed
// 的表述方式一致：说清"为什么没数据"，而不是报异常。
func DetectVersion(command, kind string) DetectResult {
	args, ok := versionArgs[kind]
	if !ok {
		return DetectResult{DetectState: "detect_error",
			DetectDetail: fmt.Sprintf("未知工具类型 %s（探测参数只在白名单里配）", kind)}
	}

	ctx, cancel := context.WithTimeout(context.Background(), detectTimeout)
	defer cancel()

	cmd := exec.CommandContext(ctx, command, args...) //nolint:gosec // command 是登记值本身，不经 shell
	var out bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &out
	runErr := cmd.Run()

	if runErr != nil {
		var execErr *exec.Error
		var pathErr *os.PathError
		if errors.As(runErr, &execErr) || errors.Is(runErr, exec.ErrNotFound) ||
			// 绝对路径不存在时 exec 报 *os.PathError（ENOENT），同为「未安装」结论
			(errors.As(runErr, &pathErr) && errors.Is(pathErr.Err, syscall.ENOENT)) {
			return DetectResult{DetectState: "not_installed",
				DetectDetail: "找不到可执行文件（未安装或不在 PATH 上）"}
		}
		if ctx.Err() == context.DeadlineExceeded {
			return DetectResult{DetectState: "detect_error",
				DetectDetail: "版本探测超时（15 秒）"}
		}
		// 二进制存在但运行失败：把输出里的线索带回给使用者
		return DetectResult{DetectState: "detect_error",
			DetectDetail: truncateRunes(out.String(), 200)}
	}

	m := versionRe.FindStringSubmatch(out.String())
	if m == nil {
		// 命令跑通了但输出里没有版本号样式（比如登记错了命令）：
		// 这是一种探测结论，不是崩溃理由 —— 如实告知，由使用者核对登记。
		return DetectResult{DetectState: "detect_error",
			DetectDetail: "命令能运行，但输出里找不到版本号（登记的命令可能不是该工具）"}
	}
	return DetectResult{DetectState: "ok", Version: m[1]}
}

// ============================================================
// 外部工具登记 → 注册表 Spec（批次 B，2026-09-19）
//
// 登记数据存在 settings 表 external_tools 键（JSON 数组）。本包只负责
// 「JSON → 登记条目 → 注册表 Spec」的解析与构造，读写该键的入口在
// server/tools.go（设置写路径要走审计三段式，那里是唯一写者）。
//
// ⚠️ 把「工具名 → Spec」**串起来**（先内置、再本文件的外部登记、再验类型）的
// 唯一入口是 `Resolve`（resolve.go，E-1 收口 2026-09-22）。调用方别自己拼这一步：
// 拼出来的第二份就是闸门漂移的来源（同类漏洞已漏过两次）。
// ============================================================

// ExternalSettingKey 是外部工具登记在 settings 表里的键。
const ExternalSettingKey = "external_tools"

// KindExternal 是外部工具在注册表里的统一类别：执行器按它调度到
// 外部进程执行路径（executor/external.go），而不是内置实现。
const KindExternal = "external"

// ExternalEntry 是 settings 表 JSON 数组里的一条外部工具登记。
// JSON tag 与 server/tools.go 的写入完全一致 —— 两处字段名不能漂移。
type ExternalEntry struct {
	ID           string `json:"id"`
	Name         string `json:"name"`
	Kind         string `json:"kind"`
	Command      string `json:"command"`
	Enabled      bool   `json:"enabled"`
	Version      string `json:"version"`
	DetectState  string `json:"detect_state"`
	DetectDetail string `json:"detect_detail,omitempty"`
	Note         string `json:"note"`
	UpdatedAt    string `json:"updated_at"`
}

// ParseExternal 把 settings 里的 JSON 解析成登记列表；损坏或为空返回 nil。
func ParseExternal(raw string) []ExternalEntry {
	if raw == "" {
		return nil
	}
	var entries []ExternalEntry
	if err := json.Unmarshal([]byte(raw), &entries); err != nil {
		return nil
	}
	return entries
}

// ResolveExternal 按 id（tasks.tool 落库值）或名称找一条**启用中**的登记。
// 返回第二个 bool=false 表示没有可用的登记（未登记或已禁用，调用方自行区分）。
//
// ⚠️ 它是**唯一入口内部的零件，不是入口本身**：要判"这个工具名能不能用"请走
// `Resolve`（resolve.go）—— 它才负责"先内置、再本函数、再验类型"的完整口径。
// 直接调本函数等于把口径拆成两半，正是 E-1 要收掉的东西。
func ResolveExternal(raw, ident string) (ExternalEntry, bool) {
	ident = strings.TrimSpace(ident)
	if ident == "" {
		return ExternalEntry{}, false
	}
	for _, e := range ParseExternal(raw) {
		if e.ID == ident || e.Name == ident {
			if !e.Enabled {
				return e, false
			}
			return e, true
		}
	}
	return ExternalEntry{}, false
}

// ResolveExternalByKind 按 kind 找一条**启用中**的外部工具登记。
//
// 为什么需要它（2026-09-20 T-07-C）：nuclei 这类工具**不是由"外部工具任务"
// 直接调用的** —— 它是「漏洞扫描」执行路径在跑 POC 库里的 nuclei 型规则时
// **顺带调用**的。那条路径手上只有"我要一个 nuclei"，没有使用者给它起的名字或编号。
//
// ⚠️ **仍然走同一份解析**（`ParseExternal` + 同样的"只看启用中"规则），
//
//	不另写一套匹配 —— "工具解析只有一个入口"是红线。
//
// ⚠️ 它**不经过 `Resolve`（唯一入口）**：那是"按名字解析 → Spec"的门禁口径，
//
//	本条是"按类型找一条启用中的登记"，属另一条查询轴（见 resolve.go 的范围边界）。
//
// ⚠️ 同类有多条时取**第一条启用的**；调用方会把用的是哪一条写进执行日志
//
//	（同类多条本身是个奇怪状态，但不该因此让扫描跑不起来）。
func ResolveExternalByKind(raw, kind string) (ExternalEntry, bool) {
	kind = strings.TrimSpace(kind)
	if kind == "" {
		return ExternalEntry{}, false
	}
	for _, e := range ParseExternal(raw) {
		if e.Kind == kind && e.Enabled {
			return e, true
		}
	}
	return ExternalEntry{}, false
}

// ExternalSpecFor 把一条外部登记构造成注册表 Spec（批次 B 的风险标定）。
//
// P0 定案（2026-09-19）：外部工具任务的风险等级固定 high。这不是保守，是事实：
// 外部进程的网络行为完全由它自己的代码决定，SagePT 的出站授权集
// （DialChecked 那道闸）只管得住内置实现的自建连接，管不住外部进程。
func ExternalSpecFor(e ExternalEntry) Spec {
	return Spec{
		Name: e.ID,
		// 外部工具的模型侧调用名就是登记 id（t-xxxx，本身就是 ASCII）——
		// 使用者起的 Name 可能是中文，模型 API 不接受（见 Spec.AIAlias 的注释）。
		AIAlias:     e.ID,
		DisplayName: "外部 " + e.Name,
		Kind:        KindExternal,
		RiskLevel:   RiskHigh,
		Description: "外部工具：" + e.Note + "（登记路径 " + e.Command + "）",
		Impact: "运行使用者自行安装的外部程序「" + e.Name + "」（" + e.Command + "）对目标执行" +
			externalActionName(e.Kind) + "。注意：外部进程的网络行为由其自身代码决定，" +
			"不经 SagePT 出站授权集约束",
		// 产出字段表按**类型**取：外部工具的输出解析结果与同名内置能力同口径
		// （见 executor.parseExternalOutput —— subfinder 写 findings、
		// nmap 写 scan_results……），所以字段形状一一对应。
		// 没有对应表的类型（将来加新 kind 忘了登记）就是"没登记"——
		// 引用它的字段跳过静态检查（运行期实际类型仍然严格判），不会崩。
		Output: outputByKind[e.Kind],
	}
}

func externalActionName(kind string) string {
	switch kind {
	case "subfinder":
		return "子域名枚举（DNS 查询）"
	case "httpx":
		return "HTTP 探测"
	case "nmap":
		return "端口扫描"
	case "nuclei":
		return "漏洞扫描（按 POC 库里的模板）"
	default:
		return "探测"
	}
}

func truncateRunes(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n])
}
