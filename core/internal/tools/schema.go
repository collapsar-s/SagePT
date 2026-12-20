// schema.go —— 工具节点**产出字段表**（Output Schema）的唯一出处。
//
// ## 它回答什么问题
//
// 下游节点引用上游产出时写 `{{n2.output.count}}`。设计 §5.6.4 ① 明文要求：
// 「每个节点必须有 Output Schema，表达式引擎按 Schema 做类型检查，类型不符
// **在保存时**报错」。要按 Schema 判类型，就得先有一份"每个工具产出哪些字段、
// 各是什么类型"的登记 —— 就是这张表。
//
// ## 它和 server 层 `toolOutput` 的关系（谁说了算）
//
// **本表说了算**：`toolOutput` 负责把库里读回的产出**折成这份契约的形状**；
// 运行期（workflow 包）会拿实际信封逐字段对照本表 —— 多字段、缺必填字段、
// 类型不对，节点都判失败（WORKFLOW_SCHEMA_MISMATCH）。也就是说：
// 登记错了会**当场暴露**，而不是悄悄错下去 —— 这正是把表立起来的目的。
//
// ## 类型词与表达式引擎的关系
//
// 类型词（string / number / bool / list）与 `workflow.kindOf` 的类别
// **一一对应**，两边不能各起一套名字（那边叫"数字"这边叫 int 的话，
// 对照逻辑就得写猜测）。数组一律记 list（不区分元素类型 —— 现在的
// 表达式语法也没有"取列表第 i 项"，到了那一天再扩）。
package tools

import "sort"

// 产出字段的类型词（与 workflow.kindOf 的类别一一对应，**不许另起一套**）。
const (
	OutString = "string" // 字符串
	OutNumber = "number" // 数字（整数 / 浮点都算 —— 表达式引擎也不区分）
	OutBool   = "bool"   // 判断（真 / 假）
	OutList   = "list"   // 列表（不区分元素类型）
)

// OutputField 是产出信封里的一个字段。
type OutputField struct {
	Name string // 字段名（引用写法里的最后一段：{{节点.output.这里}}）
	Type string // string / number / bool / list
	Desc string // 人话说明（界面"可引用字段"清单里显示的就是它）
	// Optional 这个字段**可能缺席**（例如 summary 只在任务有收尾摘要时才有）。
	// 缺席不算"实际输出与登记不符"；但一旦出现，类型必须对。
	Optional bool
}

// baseToolOutput 是**所有**工具节点产出信封的公共字段。
//
// countDesc 按工具给：`count` 在端口扫描里是"开放端口数"、在子域名收集里是
// "发现的子域名数" —— 同一个字段名，语义随工具变，说明也必须跟着变
// （界面把这句话显示在"可引用字段"清单里，写错了会误导使用者）。
func baseToolOutput(countDesc string) []OutputField {
	return []OutputField{
		{Name: "count", Type: OutNumber, Desc: countDesc},
		{Name: "tool", Type: OutString, Desc: "工具代号（落库值）"},
		{Name: "target", Type: OutString, Desc: "这次对谁执行的（任务上的目标）"},
		{Name: "task_id", Type: OutString, Desc: "任务中心里那条任务的编号"},
		{Name: "status", Type: OutString, Desc: "任务的终态（succeeded / failed / cancelled）"},
		{Name: "ports", Type: OutList, Desc: "涉及的端口列表（没有端口语义的工具为空列表）"},
		{Name: "hosts", Type: OutList, Desc: "涉及 / 发现的主机与目标值列表"},
		{Name: "results", Type: OutList, Desc: "逐条明细（每条是 host / port / state 或 value / type）"},
		{Name: "summary", Type: OutString, Desc: "任务的收尾摘要原话", Optional: true},
	}
}

// portScanOutput 在公共信封上补端口扫描特有的字段。
func portScanOutput() []OutputField {
	out := baseToolOutput("开放端口数")
	return append(out, OutputField{
		Name: "open_count", Type: OutNumber, Desc: "开放端口数（与 count 同值，端口扫描的惯用名）",
	})
}

// httpRequestOutput 是 HTTP / API 调用的产出字段表（2026-10-11）。
//
// ⚠️ 公共信封字段（tool/target/…）一个不少 —— 信封是统一形状，缺登记的字段
// 会被工作流的运行期 Schema 校验当场点名（"产出里出现了没登记的字段"）。
// count 在这里恒为 0（HTTP 调用不产发现），desc 如实写明，不冒充有语义。
func httpRequestOutput() []OutputField {
	out := baseToolOutput("发现数（HTTP 调用不产发现，恒为 0）")
	return append(out,
		OutputField{Name: "status_code", Type: OutNumber, Desc: "HTTP 状态码（2xx 与否交下游判断）"},
		OutputField{Name: "body", Type: OutString, Desc: "响应体（最多 64KB，超长截断）"},
		OutputField{Name: "content_type", Type: OutString, Desc: "响应 Content-Type", Optional: true},
		OutputField{Name: "body_truncated", Type: OutBool, Optional: true,
			Desc: "响应体超 64KB 被截断（true 时 body 只是被截的前 64KB）"},
		OutputField{Name: "elapsed_ms", Type: OutNumber, Desc: "请求耗时（毫秒）"},
		OutputField{Name: "method", Type: OutString, Desc: "实际使用的请求方法"},
	)
}

// outputByKind 是外部工具按**类型**取字段表的判据 —— 4 类外部工具的产出
// 解析结果与同名内置能力同口径（见 executor.parseExternalOutput）。
var outputByKind = map[string][]OutputField{
	"subfinder": baseToolOutput("发现的子域名数"),
	"httpx":     baseToolOutput("发现的 Web 端点数"),
	"nmap":      portScanOutput(),
	"nuclei":    baseToolOutput("命中的漏洞数"),
}

// OutputOf 按工具代号取产出字段表；没登记返回 false。
//
// 兼容语义（**这是特性**）：没登记 ≠ 拒绝 —— 引用没登记工具的字段时，
// 保存时跳过静态类型检查（运行期实际类型仍然严格判）。
// 这样旧的图、以及将来忘了登记的新工具，都不会"突然保存不了"。
func OutputOf(tool string) ([]OutputField, bool) {
	if spec, ok := Get(tool); ok && len(spec.Output) > 0 {
		return spec.Output, true
	}
	entry, available := ResolveExternal("", tool)
	if available {
		if fields, ok := outputByKind[entry.Kind]; ok {
			return fields, true
		}
	}
	return nil, false
}

// SortOutputFields 把字段表按字段名排稳（给界面列表与测试断言用 ——
// map 迭代是乱的，slice 才有稳定顺序）。
func SortOutputFields(fields []OutputField) {
	sort.SliceStable(fields, func(i, j int) bool { return fields[i].Name < fields[j].Name })
}
