// Package tools 是工具注册表（Phase 1「插件框架最小版」的内置部分）。
//
// ## 它为什么存在
//
// 工具的存在性、类别与调度判据必须是**唯一事实源**：散在各调用点的判断
// 一定会被漏掉。本包就是那份定义的唯一出处。
//
// ## 第一批的边界（如实声明）
//
//   - 只做**内置登记**（Go 代码里的静态表），不做配置文件 / 插件动态加载 ——
//     动态加载属插件框架的后续批次。表里只登记**真实存在**的工具：
//     登记一个连实现都没有的工具，等于在调度链上开一个空转的洞。
//   - 未登记的工具名在建任务时直接拒绝（fail-closed，与 ToolRouter.Dispatch 的
//     ErrUnknownTool 同语义）—— 不能"先建着任务，工具以后再说"。
//
// ## 与相邻模块的分工
//
//   - **谁都不直接查本表判"能不能用"**：建任务（server/task.go）与开始执行
//     （internal/executor）统一走 `Resolve` —— **唯一的工具解析入口**（resolve.go）。
//     它把内置注册表与外部工具登记串成一份判定（E-1 收口前那两份各写一遍的
//     逻辑已删）；
//   - 界面的工具显示名走 app/infrastructure/rpc/mapping.py 的镜像表（登记
//     新工具时两处要同步 —— 数量少，同步成本低于为此加一条 RPC）。
package tools

import "sort"

// 风险等级取值（设计方案 §6.4.2 的「风险级别」列）。
const (
	RiskLow         = "low"
	RiskHigh        = "high"
	RiskDestructive = "destructive"
)

// 已登记工具的落库代号。BuiltinPortScan 是**历史在用值**（早期批次直接把
// 显示名写进了 tasks.tool），不能改名 —— 与 port_scan 任务类型同理。
// BuiltinSubdomain 与 specs/recon.py 预留的工具代号一致（该能力早先以
// enabled=False 挂在表单里，等的就是这个登记）。
const (
	BuiltinPortScan    = "内置 portscan"
	FullPortScan       = "port_scan_full"
	BuiltinSubdomain   = "内置 subdomain"
	BuiltinDnsRecords  = "内置 dnsx"
	BuiltinHttpProbe   = "内置 httpx"
	BuiltinIpSweep     = "内置 ipsweep"
	BuiltinFingerprint = "内置 fingerprint"
	BuiltinDirscan     = "内置 dirscan"
	// 漏洞扫描：读 POC 库里的声明式规则，逐条对目标跑一遍（T-07-B，2026-09-20）。
	BuiltinVulnScan = "内置 vulnscan"
	// HTTP / API 调用（工作流 HTTP 节点批，2026-10-11）：按配置发一次 HTTP 请求。
	// ⚠️ 仍**不预置技能** —— 预置种子每个数据根只装一次，往清单里加新预置
	// 只对全新沙箱生效（老数据根吃不到），且"给 AI 开任意 HTTP 请求能力"
	// 必须是使用者在技能中心的显式动作（建技能 + 启用）。
	// 2026-10-26 起 tool.invoke 已全参数化（InvokeConfigKeys 放行
	// method/headers/body）：使用者自建技能绑定它，模型就能带全参数调用。
	BuiltinHTTPRequest = "内置 httpreq"
)

// 工具类别（执行器按它调度 —— 判据写在工具定义里，不在执行器里猜）。
const (
	KindPortScan        = "port_scan"
	KindSubdomain       = "subdomain"
	KindDnsRecords      = "dns_records"
	KindHttpProbe       = "http_probe"
	KindIpSweep         = "ip_sweep"
	KindFingerprint     = "fingerprint"
	KindContentDiscover = "content_discovery"
	KindVulnScan        = "vuln_scan"
	// KindHTTPRequest 是 HTTP / API 调用的调度类别（2026-10-11）。
	KindHTTPRequest = "http_request"
)

// Spec 是一份工具定义。字段即调度与执行的判据，一个都不能少。
type Spec struct {
	Name string // 落库代号（tasks.tool）
	// AIAlias 是**模型侧的调用名**（ASCII，^[a-zA-Z0-9_-]{1,64}$）。
	//
	// 为什么需要它（2026-09-28）：两家模型服务都要求工具名只能由字母 / 数字 /
	// 下划线 / 连字符组成，而本表的 Name 是**历史在用值**（"内置 portscan" 这类
	// 带空格与中文的落库代号，不能改名）。所以给模型一个别名，
	// **别名只走线上、落库仍然是 Name** —— 于是不需要迁移任何历史数据。
	//
	// ⚠️ 它是 API 名字、Kind 是调度判据：两者语义不同，不要因为"现在恰好长得像"
	// 就合并（Kind 不唯一 —— 常用端口扫描与全端口扫描同属 KindPortScan）。
	// 唯一性与合法性由 `ai_offer_test.go` 钉住。
	// 外部工具留空：它们的登记 id（t-xxxx）本身就是 ASCII，直接当别名用。
	AIAlias     string
	DisplayName string // 界面显示名
	Kind        string // 类别（执行器调度判据）：port_scan / subdomain
	RiskLevel   string // low / high / destructive
	// RetrySafe 明确表示重复执行不会产生调用方可见的状态变更；未登记为安全
	// 的工具（包括所有外部工具）在续跑前必须要求使用者确认。
	RetrySafe   bool
	FullPorts   bool // true = 扫描 1-65535 全部端口
	Description string
	Impact      string // 该工具对目标做什么（人话说明）
	// Output 是工具节点的**产出字段表**（Output Schema，设计 §5.6.4 ①）。
	// 逐字段说明见 schema.go —— 表与 `toolOutput` 的折装逻辑不符时，
	// 运行期严格校验会当场让节点失败，所以这里登记错了藏不住。
	Output []OutputField
	// InvokeConfigKeys 是 tool.invoke 允许放进任务 config 的**参数键白名单**
	// （★ 2026-10-26 全参数化）。AI 调工具时除 target/ports 外还能带的参数，
	// 逐键核对后才进 tasks.Config —— 白名单**为空 = 这个工具不接受任何额外
	// 参数**（此前所有工具的默认形态；args 一律拒，fail-closed）。
	// ⚠️ 这是"AI 能配什么"的唯一出处：模型侧看得见的参数表由技能的
	// input_schema 声明（ai_offer.go），而**核心侧真正放行什么**由这里管 ——
	// 两边都必须收口，单边声明就是"清单说有、调不动"或"调得动、没登记"。
	InvokeConfigKeys []string
}

// registry 是内置工具的静态登记表。
var registry = map[string]Spec{
	BuiltinPortScan: {
		Name:        BuiltinPortScan,
		AIAlias:     "port_scan",
		DisplayName: "端口扫描（内置）",
		Kind:        KindPortScan,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "TCP 连接探测：常用端口或任务指定的端口集",
		Impact:      "对目标主机的指定端口逐个发起 TCP 连接（2 秒超时），不开即记为关闭",
		Output:      portScanOutput(),
	},
	FullPortScan: {
		Name:        FullPortScan,
		AIAlias:     "port_scan_full",
		DisplayName: "全端口扫描",
		Kind:        KindPortScan,
		RiskLevel:   RiskDestructive,
		FullPorts:   true,
		Description: "对目标主机 1-65535 全部端口逐一发起 TCP 连接探测",
		Impact: "对目标主机的全部 65535 个端口逐一发起 TCP 连接（2 秒超时）——" +
			"流量与耗时远超常用端口扫描，且可能触发目标的防护机制或告警",
		Output: portScanOutput(),
	},
	BuiltinSubdomain: {
		Name:        BuiltinSubdomain,
		AIAlias:     "subdomain_enum",
		DisplayName: "子域名收集（内置）",
		Kind:        KindSubdomain,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "DNS 字典枚举：对内置常用前缀逐个做域名解析，解析成功即记为发现",
		Impact:      "仅向系统 DNS 解析器发起域名查询，不与目标主机建立任何连接（发现结果不自动进资产）",
		Output:      baseToolOutput("发现的子域名数"),
	},
	BuiltinDnsRecords: {
		Name:        BuiltinDnsRecords,
		AIAlias:     "dns_records",
		DisplayName: "DNS 记录解析（内置）",
		Kind:        KindDnsRecords,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "解析目标域名的常见记录：A / AAAA / CNAME / MX / TXT / NS",
		Impact:      "仅向系统 DNS 解析器发起域名记录查询，不与目标主机建立任何连接（发现结果不自动进资产）",
		Output:      baseToolOutput("解析出的记录条数"),
	},
	BuiltinHttpProbe: {
		Name:        BuiltinHttpProbe,
		AIAlias:     "http_probe",
		DisplayName: "HTTP 探测（内置）",
		Kind:        KindHttpProbe,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "HTTP/HTTPS 探测：对目标 Web 端口发少量 GET 请求，取状态码与页面标题",
		Impact: "对目标 Web 端口发起少量 HTTP GET 请求（每端口先 HTTPS 后 HTTP 各至多一次，" +
			"不跟随跳转、不提交任何数据），超出任务授权端口与目标的请求一律不发出",
		Output: baseToolOutput("探测成功的 Web 端点数"),
	},
	BuiltinIpSweep: {
		Name:        BuiltinIpSweep,
		AIAlias:     "ip_sweep",
		DisplayName: "IP 存活探测（内置）",
		Kind:        KindIpSweep,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "ICMP 存活探测：对授权的 IP / 网段逐个 ping，有回应记为存活（支持网段扩展）",
		Impact: "向目标网段内的每个地址发一枚 ICMP Echo（走系统 ping 命令，" +
			"每地址至多 1 次、2 秒超时）；不扫描端口、不建立连接",
		Output: baseToolOutput("存活主机数"),
	},
	BuiltinFingerprint: {
		Name:        BuiltinFingerprint,
		AIAlias:     "fingerprint",
		DisplayName: "指纹识别（内置）",
		Kind:        KindFingerprint,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "Web 指纹与技术栈识别：从响应头、页面特征与 Cookie 识别已知组件",
		Impact: "对目标 Web 端口发起少量 HTTP GET 请求（每端口先 HTTPS 后 HTTP 各至多一次，" +
			"不跟随跳转、不提交任何数据），仅根据响应内容做被动识别",
		Output: baseToolOutput("识别出的指纹条数"),
	},
	BuiltinDirscan: {
		Name:        BuiltinDirscan,
		AIAlias:     "content_discovery",
		DisplayName: "内容发现（内置）",
		Kind:        KindContentDiscover,
		RiskLevel:   RiskLow,
		RetrySafe:   true,
		Description: "内容发现：按内置常用路径字典探测目录与文件（软 404 识别，去假发现）",
		Impact: "按内置字典（50 条常用路径）对目标 Web 端口发 GET 请求，" +
			"每端口至多约 50 次、不跟随跳转、不提交任何数据；请求量有硬上限",
		Output: baseToolOutput("发现的路径条数"),
	},
	BuiltinVulnScan: {
		Name:        BuiltinVulnScan,
		AIAlias:     "vuln_scan",
		DisplayName: "漏洞扫描（内置）",
		Kind:        KindVulnScan,
		// ⚠️ **高危**（档位由本实现定，落在设计方案 §6.4.2 的「风险级别」列）：
		// 它发的是**带攻击载荷的请求**（POC 定义里的内容），不是被动探测。
		// 档位在这里是"如实标注"（界面按它标红），不是"开关" ——
		// 审批机制已随安全策略移除，执行前唯一要过的门是**工具登记校验**。
		RiskLevel: RiskHigh,
		Description: "漏洞扫描：读 POC 库里的声明式规则，逐条对目标跑一遍，" +
			"命中即写一条漏洞（带原始请求/响应与规则来源）",
		Impact: "按 POC 库里的规则对目标发起请求（每条规则可能多步），" +
			"**会把规则里写的载荷真实发出去**；命中结果直接落漏洞列表（状态为「新发现」）",
		Output: baseToolOutput("命中的漏洞数"),
	},
	BuiltinHTTPRequest: {
		Name:        BuiltinHTTPRequest,
		AIAlias:     "http_request",
		DisplayName: "HTTP / API 调用（内置）",
		Kind:        KindHTTPRequest,
		// ⚠️ **高危**：请求方法与请求体是**使用者配置的** —— 它能把任意内容
		// 发给授权目标（能力上与漏洞扫描同一档），如实标注，不做低标。
		RiskLevel: RiskHigh,
		Description: "HTTP / API 调用：对配置的 URL 发一次请求（方法 / 请求头 / " +
			"请求体可配），拿到响应即成功（状态码交下游判断）",
		Impact: "对授权目标发一次使用者配置的 HTTP 请求（方法与请求体原样发出），" +
			"不跟随跳转（跳转目标没经过授权，跟出去就是越界请求）；" +
			"响应体最多留 64KB，完整交互见任务日志",
		Output: httpRequestOutput(),
		// AI 调用可带的参数（★ 2026-10-26 全参数化）：请求方法 / 请求头 / 请求体。
		// 键名与执行器 `httpRequestConfig` 的 config 键一一对应 —— 这里多写或
		// 少写一个，AI 建的任务就会带不上（或带错）请求配置。
		InvokeConfigKeys: []string{"method", "headers", "body"},
	},
}

// Get 按落库代号取工具定义；未登记返回 false。
func Get(name string) (Spec, bool) {
	s, ok := registry[name]
	return s, ok
}

// listOrder 是 registry 的**稳定输出顺序**。
//
// ⚠️ 不能直接遍历 map 输出：Go 的 map 迭代顺序是随机的，同一份登记表
// 每次跑出来的行序都不一样 —— 界面列表会"自己跳"，验收断言也没法逐行比对。
// 顺序按**能力批次**排（端口 → 子域 → DNS/HTTP → IP/指纹/内容 → 漏洞扫描）。
var listOrder = []string{
	BuiltinPortScan, FullPortScan,
	BuiltinSubdomain, BuiltinDnsRecords,
	BuiltinHttpProbe, BuiltinIpSweep,
	BuiltinFingerprint, BuiltinDirscan,
	BuiltinVulnScan, BuiltinHTTPRequest,
}

// List 返回全部内置工具登记（按 listOrder 稳定排序）。
//
// 这是本包对外的**第二个**出口，与 Get 分工：
// Get 回答"这个工具登记了吗、怎么调度"（建任务与执行器用），
// List 回答"平台一共内置了哪些能力"（界面只读展示用）。
// 两者读的是**同一张表** —— 不存在第二份清单可以对不上。
//
// 兜底：万一有人往 registry 加了工具却忘了加进 listOrder，这里按名字排序补在
// 末尾，**不让它静默消失** —— 登记了却列不出来，等于在调度链上留一个看不见的洞。
// （`tools_test.go` 里有断言盯着这件事，正常情况走不到这个分支。）
func List() []Spec {
	out := make([]Spec, 0, len(registry))
	seen := make(map[string]bool, len(registry))
	for _, name := range listOrder {
		if s, ok := registry[name]; ok {
			out = append(out, s)
			seen[name] = true
		}
	}
	if len(out) != len(registry) {
		rest := make([]string, 0, len(registry)-len(out))
		for name := range registry {
			if !seen[name] {
				rest = append(rest, name)
			}
		}
		sort.Strings(rest)
		for _, name := range rest {
			out = append(out, registry[name])
		}
	}
	return out
}
