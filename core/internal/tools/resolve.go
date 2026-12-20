// resolve.go —— 工具解析的**唯一入口**（E-1 收口，2026-09-22）。
//
// ## 它为什么存在
//
// 「这个工具名能不能用」是全平台**唯一的执行前校验**（fail-closed）：未登记的
// 工具一律拒绝建任务、拒绝开始执行。这件事此前在**两个地方各写了一遍** ——
// server/task.go 的 resolveToolSpec 与 executor/executor.go 的 resolveSpec，
// 靠人工保持同步。而**同类漏洞已经漏过两次**：一次是 Start() 只查内置注册表
// （外部工具任务被判成未登记），一次是 RetryTask 只查内置注册表（外部工具任务
// 重试被误拒）。复制就会漂移，漂移的后果是闸门静默失效。
//
// 本函数把那份判定收成**结构上的单点**：内置注册表 → 外部工具登记 → 类型白名单。
// 调用方只允许再做两件本层该做的事：
//
//	① 读登记原文（本包是叶子，不认识数据库，见下）；
//	② 把 Verdict 翻成自己那一层的说法（人话提示 / 能不能跑的布尔）。
//
// **不许再写第三个入口。** 入口唯一靠 go 测试 `resolve_guard_test.go` 盯着：
// 谁再写一份「先查内置、再查外部」，那条断言当场变红。
//
// ## 为什么不在这里出人话
//
// 本包是叶子：它不认识 status 包，也不该认识（认识就变成 Server → 反向依赖）。
// 拒绝理由的措辞与场景（"创建任务" / "派生新任务"）留在调用方 ——
// Verdict 只说"为什么不行"，不决定"怎么说"。
//
// ## 范围边界（如实声明，不是遗漏）
//
// `ResolveExternalByKind` **不经过本入口**：它是"手上没有工具名、只有类型"时的
// 另一种问法（漏洞扫描要一个 nuclei 去跑 POC 库里的规则），不产出 Spec、
// 也不充当门禁。它已复用 ParseExternal，与"按名字解析 → Spec"是两条查询轴。

package tools

// Verdict 是工具解析的结论（**只回答"为什么不行"**，不决定怎么措辞）。
type Verdict int

const (
	// VerdictOK：解析成功。内置工具的 Entry 为零值；外部工具（外部登记）非零。
	VerdictOK Verdict = iota
	// VerdictUnknown：内置注册表与外部登记里都没有这个名字。
	VerdictUnknown
	// VerdictDisabled：名字对得上一条外部登记，但那条登记被禁用了。
	// Entry 是那条登记 —— 调用方要能点名说清是哪一个，否则使用者不知道该去启用什么。
	VerdictDisabled
	// VerdictBadKind：登记存在且启用，但类型不在 ExternalKinds 白名单里。
	//
	// 正常写路径拦得住（RegisterExternalTool 会验白名单），只有**手工改库**或
	// **某种类型被下线后的历史登记**才会走到这里 —— 与 VerdictUnknown 同样是
	// "不可用"，按 fail-closed 处理（不给执行器猜一个端口集乱扫的机会）。
	VerdictBadKind
)

// Resolve 解析工具名 —— **全平台唯一的工具解析入口**。
//
// 顺序即判据，一步都不能少、也不能换：
//  1. 内置注册表 Get（编译进核心的静态表）；
//     1b. 内置注册表的**模型侧调用名** GetByAIAlias（2026-09-28 加，见下）；
//  2. 外部工具登记 ResolveExternal（settings 的 external_tools 键，只认启用中）；
//  3. 外部登记的类型必须在 ExternalKinds 白名单里。
//
// ⚠️ 第 1b 步为什么在这里而不是在 AI 那一层做一次"名字换算"：
// 换在调用方做，就等于把"这个名字是什么"拆到两个地方 —— 那是 E-1 要收掉的东西。
// 收进入口，则**任何调用方**（AI / 界面 / 工作流）给别名或给落库代号都能解析，
// 且判定仍然只有一份。别名与落库代号指向**同一个 Spec**，不是两个工具。
//
// raw 是 settings 里 ExternalSettingKey 的原文；读它需要数据库，所以**由调用方
// 读好再传进来** —— 本包不认识存储层（否则就是 Domain → Infra 倒置）。
// ident 是 tasks.tool 的落库值（内置代号，或外部登记的 id / 名称），
// 也可以是内置工具的模型侧调用名（ASCII 别名）。
func Resolve(raw, ident string) (Spec, ExternalEntry, Verdict) {
	if spec, ok := Get(ident); ok {
		return spec, ExternalEntry{}, VerdictOK
	}
	if spec, ok := GetByAIAlias(ident); ok {
		return spec, ExternalEntry{}, VerdictOK
	}
	entry, available := ResolveExternal(raw, ident)
	if !available {
		// ⚠️ ResolveExternal **只对"匹配到但被禁用"的条目返回非零 entry**：
		// 它匹配上过，就说明这个工具名字存在、只是现在不能用 ——
		// 两种情况给使用者的人话完全不同（"去启用它" vs "先去登记它"）。
		if entry.ID != "" || entry.Name != "" {
			return Spec{}, entry, VerdictDisabled
		}
		return Spec{}, ExternalEntry{}, VerdictUnknown
	}
	if !ValidExternalKind(entry.Kind) {
		return Spec{}, entry, VerdictBadKind
	}
	return ExternalSpecFor(entry), entry, VerdictOK
}
