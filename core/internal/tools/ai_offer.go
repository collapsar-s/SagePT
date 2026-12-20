// ai_offer.go —— 「给智能体模型的能力清单」的**唯一出处**
// （2026-09-28 起：按该智能体绑定的已启用技能派生）。
//
// ## 它解决什么问题
//
// 在此之前，核心把请求发给 AI 层时**不带任何工具**（载荷里没有这一项），
// AI 层也就没有工具可转给模型 —— 智能体虽然有技能绑定，真机上却一步都
// 走不到。现在这份清单只供智能体运行使用；AI 对话自 2026-12-11 起不再
// 下发技能工具，只下发 capability registry 派生的平台能力清单。
//
// ## 清单从哪来（技能中心生效链路，2026-09-28 切换）
//
//	已启用技能（skills.status = enabled）→ 它们绑定的工具 → 本文件给出的清单
//
// ⚠️ **这里是"技能开关"生效的唯一落点**：使用者停用一个技能，它绑定的工具
// 就从清单里消失，模型看不见也叫不出 —— 这是"关了就真不能调"的第一半；
// 另一半是核心 `tool.invoke` 侧按同一份判据拒绝（**清单里没有 ≠ 调不动**，
// 所以两边必须同源）。
//
// ⚠️ **它仍然不是安全边界**：真正拦得住的是 `Resolve`（工具登记校验）与
// L3 权限降级白名单。这里只决定"给不给模型看见"。
//
// ⚠️ **清单只能在这里算**（唯一出处）。AI 层只负责翻成模型看得懂的格式，
// 不许自己拼一份 —— 拼出来的第二份就是"闸门漂移"的来源。
//
// ## 与 `Resolve`（唯一工具解析入口）的关系
//
// 本文件**不是第二个解析入口**：它只回答"有哪些工具可以给模型"（枚举），
// 不回答"这个工具名能不能用"（门禁）。门禁仍然只有 `Resolve` 一个，
// 而且这里的"解析得出来吗"**就是调 `Resolve`** —— 不另写一份判断。
// `GetByAIAlias` 是 `Resolve` 内部的一步，让**模型侧的调用名**（ASCII）
// 能解析到落库代号（可能是中文）。
package tools

import (
	"encoding/json"
	"sort"
	"strings"
)

// AITool 是提供给模型的一个工具（"AI 能力清单"的一项）。
//
// ⚠️ 字段是**事实**，不是给模型看的措辞：把 DisplayName / RiskLevel 拼成人话
// 是 AI 层的事（与"错误措辞留在调用方"同一条分工）。
type AITool struct {
	Alias       string          `json:"alias"`        // 模型侧调用名（ASCII，唯一）
	Name        string          `json:"name"`         // 落库代号（tasks.tool）
	DisplayName string          `json:"display_name"` // 给人看的名字
	Description string          `json:"description"`  // 这个工具做什么
	RiskLevel   string          `json:"risk_level"`   // low / high / destructive
	Parameters  json.RawMessage `json:"parameters"`   // 参数表（JSON Schema）
}

// AISkillBinding 是"技能绑定工具"的一项（调用方从 `skills` 表读出后传进来 ——
// 读库需要数据库，而本包不认识存储层，与 `Resolve` 同一条纪律）。
//
// Schema 是**技能自己的参数约定**（`skills.input_schema`，C-42 起**它才是发给
// 模型的那份**，不再是工具的默认参数表）。调用方要按技能名稳定排序 ——
// 同一工具被多个技能绑定时，合并取"第一个"的字段定义（顺序稳定结果才稳定）。
type AISkillBinding struct {
	Tool   string // 绑定工具的标识
	Schema string // 技能的参数约定（JSON Schema 文本）；空 = 退回工具默认那份
}

// AITools 返回本轮提供给 AI 的工具清单。
//
// bindings 是**已启用技能**与它们参数约定的清单（调用方从 `skills` 表读出后
// 传进来 —— 当前唯一生产调用方是智能体运行，传"它绑定的技能里当前启用的
// 那部分"；筛选在调用方，本包只认清单）。
//
// 四条判据，一条都不能少：
//
//  1. **去重**：两个技能绑同一个工具时只留一条 —— 同一件事给模型说两遍，
//     它会照着其中一份填参数，而两份的措辞迟早分叉。去重时**参数约定取合并**
//     （`mergeAISchemas`，C-42：必取并集、属性交集 —— 两边都必须满足的那份）。
//  2. **解析得出来**：走唯一解析入口 `Resolve`（工具登记校验 + 外部工具启用中 +
//     类型白名单）。绑了一个当前不可用的工具时**不给** —— 给了模型会调一个
//     必然失败的工具，而界面上那条技能还标着"可用"。
//  3. **有模型侧调用名**（`AIAlias`）：没有别名 = 模型叫不出这个名字，
//     失败方式是**静默的**（请求被服务端 400 拒，界面上只看到"AI 不说话"）。
//  4. **参数约定不为空**：技能没写约定（不应该发生，写入时校验过非空）→
//     退回工具默认那份 —— 宁可宽一点，也不给模型一张残缺的参数表。
//
// ⚠️ **这里不再按风险级别过滤**（2026-09-28 所有者裁定）：破坏性工具
// （今天只有"全端口扫描"）的护栏改由「**破坏性技能默认停用**」
// （`server.initialSkillStatus`）承担 —— 使用者手动把那条技能打开，才看得见它。
// 硬性过滤在这里会让那个开关变成一个"打开了也没用"的假开关，
// 而"假开关"正是这个模块最要防的形态。
//
// 输出按别名排序：同样的技能集合永远得到同一份清单（便于比对、断言与排障）。
func AITools(raw string, bindings []AISkillBinding) []AITool {
	type agg struct {
		schema  string // 第一个技能的约定（合并的"属性定义取第一个"的基数）
		schemas []string
	}
	merged := make(map[string]*agg, len(bindings))
	order := make([]string, 0, len(bindings))
	for _, b := range bindings {
		ident := strings.TrimSpace(b.Tool)
		if ident == "" {
			continue
		}
		a, ok := merged[ident]
		if !ok {
			a = &agg{}
			merged[ident] = a
			order = append(order, ident)
		}
		if s := strings.TrimSpace(b.Schema); s != "" {
			a.schemas = append(a.schemas, s)
			if a.schema == "" {
				a.schema = s
			}
		}
	}

	out := make([]AITool, 0, len(order))
	for _, ident := range order {
		spec, _, verdict := Resolve(raw, ident)
		if verdict != VerdictOK || spec.AIAlias == "" {
			continue
		}
		params := AIToolParameters()
		if m, ok := mergeAISchemas(merged[ident].schemas); ok {
			params = m
		}
		out = append(out, aiToolOf(spec, params))
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Alias < out[j].Alias })
	return out
}

func aiToolOf(spec Spec, params json.RawMessage) AITool {
	return AITool{
		Alias:       spec.AIAlias,
		Name:        spec.Name,
		DisplayName: spec.DisplayName,
		Description: spec.Description,
		RiskLevel:   spec.RiskLevel,
		Parameters:  params,
	}
}

// mergeAISchemas 把同一工具的多个技能参数约定合并成"更严的那份"（C-42）。
//
// 规则：
//   - **必填取并集**：任何一个技能要求必填的，模型就必须给（只保留仍在交集里的
//     必填项 —— 必填一个被交集删掉的属性没有意义）；
//   - **属性取交集**：只有所有约定都声明的属性才保留 —— 多出来的属性在某个
//     技能那里是要被 `additionalProperties: false` 拒掉的，给了只会白试错；
//   - 属性定义取**第一份**（调用方按技能名稳定排序，结果才稳定）；
//   - `type: object` 与 `additionalProperties: false` 恒在（写入侧校验已保证
//     每份都带，这里再钉一次是防将来放开写入校验时清单侧漏气）。
//
// 属性输出顺序按名字排（第一份的定义、全集的名序）—— 合并结果不依赖 map 遍历
// 的随机顺序，同一批技能永远得到同一份约定。
//
// 一份约定 → 原样（不重新序列化，避免无谓的形状漂移）；零份 → false，
// 调用方退回工具默认那份。个别约定是坏 JSON / 不是 object → 跳过那一份
// （约定在写入时校验过，走到这里还坏属于存储被旁路改写 —— 少给一份约定
// 好过整个清单不可用）。
func mergeAISchemas(schemas []string) (json.RawMessage, bool) {
	if len(schemas) == 0 {
		return nil, false
	}
	if len(schemas) == 1 {
		return json.RawMessage(schemas[0]), true
	}

	type parsed struct {
		props    map[string]json.RawMessage
		required map[string]bool
	}
	all := make([]parsed, 0, len(schemas))
	for _, raw := range schemas {
		var obj struct {
			Type       string                     `json:"type"`
			Properties map[string]json.RawMessage `json:"properties"`
			Required   []string                   `json:"required"`
		}
		if json.Unmarshal([]byte(raw), &obj) != nil || obj.Type != "object" {
			continue // 坏约定跳过（见函数注释）
		}
		p := parsed{props: obj.Properties, required: map[string]bool{}}
		if p.props == nil {
			p.props = map[string]json.RawMessage{}
		}
		for _, r := range obj.Required {
			p.required[r] = true
		}
		all = append(all, p)
	}
	if len(all) == 0 {
		return nil, false
	}

	// 属性交集：所有份都声明的属性才保留；定义取第一份。
	keys := make([]string, 0, len(all[0].props))
	for name := range all[0].props {
		keys = append(keys, name)
	}
	sort.Strings(keys)
	props := make(map[string]json.RawMessage, len(keys))
	for _, name := range keys {
		inAll := true
		for _, p := range all[1:] {
			if _, ok := p.props[name]; !ok {
				inAll = false
				break
			}
		}
		if inAll {
			props[name] = all[0].props[name]
		}
	}

	// 必填并集（只保留仍在交集里的）。
	requiredSet := map[string]bool{}
	for _, p := range all {
		for name := range p.required {
			if _, ok := props[name]; ok {
				requiredSet[name] = true
			}
		}
	}
	required := make([]string, 0, len(requiredSet))
	for _, name := range keys {
		if requiredSet[name] {
			required = append(required, name)
		}
	}

	buf, err := json.Marshal(map[string]any{
		"type":                 "object",
		"properties":           props,
		"required":             required,
		"additionalProperties": false,
	})
	if err != nil {
		return nil, false
	}
	return buf, true
}

// GetByAIAlias 按模型侧调用名取工具定义（`Resolve` 内部的一步，不是第二个入口）。
//
// 先走 listOrder、再兜底遍历 registry：正常情况顺序确定，
// 兜底那一趟只在"有人加了登记却忘了加进 listOrder"时走到 ——
// 那时**宁可查得到**（列表里会显形，`tools_test.go` 有断言盯着），
// 也不要让模型给了一个明明登记过的名字却被判成未登记。
func GetByAIAlias(alias string) (Spec, bool) {
	alias = strings.TrimSpace(alias)
	if alias == "" {
		return Spec{}, false
	}
	for _, name := range listOrder {
		if s, ok := registry[name]; ok && s.AIAlias == alias {
			return s, true
		}
	}
	for _, s := range registry {
		if s.AIAlias == alias {
			return s, true
		}
	}
	return Spec{}, false
}

// AIToolParameters 是所有工具**共用**的参数表。
//
// 为什么共用一份（而不是每个工具各写一份）：模型真正能填的只有"对谁做"和
// "端口是哪些"，其余（项目 / 会话 / 幂等键）由 AI 层从上下文补齐 ——
// 模型根本选不了"在哪个项目里干活"（见 `ai/assistant/service.py` 的 `_invoke_tool`）。
// 各写一份只会多出一堆要同步的地方。
//
// ⚠️ **导出**：预置技能的参数约定（`server/preset_skills.go`）直接复用它 ——
// 技能能填的参数不该比工具接受的更多，写第二份必然分叉。
//
// `additionalProperties: false` 照设计 §6.3.3 对 `input_schema` 的要求：
// 未知参数一律不许模型自己发明。
func AIToolParameters() json.RawMessage {
	return json.RawMessage(`{"type":"object","properties":{` +
		`"target":{"type":"string","description":"执行目标：域名、IP 或 URL（须属于当前项目）"},` +
		`"ports":{"type":"array","items":{"type":"integer"},` +
		`"description":"仅端口扫描类工具有意义：要探测的端口号列表；留空则用常用端口"}},` +
		`"required":["target"],"additionalProperties":false}`)
}
