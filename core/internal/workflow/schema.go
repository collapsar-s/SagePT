// schema.go —— 节点产出 Schema：静态检查与运行期校验的**同一份判据**。
//
// ## 数据从哪来
//
// 工具节点的字段表登记在工具注册表（`tools.Spec.Output` / `tools.OutputOf`，
// 唯一出处）。本包**直接引用**那份表，不复制一份 —— 复制就会漂移，
// 而"两边对不上的校验"比没有校验更糟（它会用错误的判据拦下正确的东西）。
// `tools` 是纯登记的叶子包（只有静态表，不碰 DB / gRPC / 审计 / 事件），
// 本包引用它不破"纯逻辑包"的边界。
//
// ## 两种用法，同一份表
//
//   - **静态检查**（保存时）：解析表达式里的 `{{节点.output.字段}}`，
//     字段不在表里 → WORKFLOW_REF_UNKNOWN；类型对不上 → WORKFLOW_TYPE_MISMATCH。
//   - **运行期校验**（跑完每个工具节点）：实际产出信封逐字段对照 ——
//     多字段 / 缺必填 / 类型不对 → WORKFLOW_SCHEMA_MISMATCH，节点判失败。
//
// ## 兼容语义（**这是裁定 ③A，不是偷懒**）
//
// 工具没登记字段表（将来忘了登记的新工具 / 外部类型没有对应表）时，
// 静态检查**跳过**、运行期校验**跳过** —— 旧行为。理由：登记是这一批
// 刚立起来的约定，让它追溯性地弄坏所有旧图（"上线当天全保存不了"）
// 比暂缺保护糟得多。运行期实际参数类型的严格判定（"0" > 0 那类）
// **不依赖本表**，始终生效 —— 本表补的是"引用与形状"那一半。
package workflow

import (
	"fmt"
	"sort"
	"strings"

	"github.com/sagept/sagept/core/internal/tools"
)

// schemaField 是产出信封里一个字段的登记信息（tools.OutputField 的本包视图）。
type schemaField struct {
	Name     string
	Type     string // tools.OutString / OutNumber / OutBool / OutList
	Desc     string
	Optional bool
}

// NodeOutputFields 取**一个节点**的产出字段表。
//
// 覆盖七类节点（工具/技能节点按工具登记取；其余节点的产出在 nodes.go/loop.go 里
// 构造，形状稳定，就地登记 —— 与构造代码同文件同源，改一处必看另一处）：
//
//	start     → started (bool)
//	condition → matched (bool)
//	end       → finished (bool)
//	transform → 它的 key（存值字段名）—— **类型未知**（运行期才知道取出来的是什么），
//	            登记为 Type:"" ，静态检查遇到它一律放过（判不了 ≠ 判错了）
//	tool      → 按工具查注册表；没登记返回 false（调用方跳过检查）
//	skill     → 绑定工具的字段表（解析结果在 g.SkillTools，技能批）；
//	            解析失败 / 绑定工具没登记 → false（同上跳过）
//	http      → 内置 httpreq 的字段表（固定一份，HTTP 批）
//
// 第二个返回值 false = 这个节点没有可用字段表（工具未登记 / 未知节点类型）。
func NodeOutputFields(g *Graph, nodeID string) ([]schemaField, bool) {
	n, ok := g.Nodes[nodeID]
	if !ok {
		return nil, false
	}
	switch n.Type {
	case NodeStart:
		return []schemaField{{Name: "started", Type: tools.OutBool, Desc: "流程已开始"}}, true
	case NodeEnd:
		return []schemaField{{Name: "finished", Type: tools.OutBool, Desc: "流程已走到出口"}}, true
	case NodeCondition:
		return []schemaField{{Name: "matched", Type: tools.OutBool, Desc: "条件成立与否"}}, true
	case NodeTransform:
		key := strings.TrimSpace(n.ConfigString("key"))
		if key == "" {
			key = "value" // 与 nodes.go 的 transform 执行同款默认名
		}
		// Type 留空 = 类型未知：静态检查放过、运行期不校验（取值类型运行期才知道）。
		return []schemaField{{Name: key, Type: "", Desc: "取出的值（类型由表达式决定，运行期才知道）"}}, true
	case NodeTool:
		tool := strings.TrimSpace(n.ConfigString("tool"))
		if tool == "" {
			return nil, false
		}
		return fieldsOfTool(tool)
	case NodeSkill:
		// 技能的产出 = 绑定工具的产出（skill.go 的同构论断在字段表上的落点）。
		// 没解析到（技能不可用 / 没绑定工具）→ false：静态检查跳过，
		// 该拦的由校验的 WORKFLOW_UNKNOWN_SKILL 拦。
		return fieldsOfTool(g.SkillTools[nodeID])
	case NodeHTTP:
		// HTTP 节点的产出 = 内置 httpreq 的登记表（固定一份，与节点配置无关）。
		return fieldsOfTool(tools.BuiltinHTTPRequest)
	case NodeLoop:
		// 循环节点的聚合产出（loop.go 的 loopEnvelope 与这里**同文件同源**）。
		return []schemaField{
			{Name: "items", Type: tools.OutList, Desc: "逐项产出（每项是那次工具调用的产出信封，带 loop_index/loop_item）"},
			{Name: "count", Type: tools.OutNumber, Desc: "实际跑了的项数"},
			{Name: "covered", Type: tools.OutNumber, Desc: "覆盖的项数（与 count 同值；截断时 < total）"},
			{Name: "total", Type: tools.OutNumber, Desc: "遍历清单的原始项数"},
			{Name: "truncated", Type: tools.OutBool, Desc: "是否被截断（true = 有项没跑到，§5.6.4② 覆盖说明的依据）"},
		}, true
	}
	return nil, false
}

// fieldsOfTool 按工具落库代号取字段表（tool / skill 两类节点共用的收口）。
func fieldsOfTool(tool string) ([]schemaField, bool) {
	fields, ok := tools.OutputOf(tool)
	if !ok {
		return nil, false
	}
	out := make([]schemaField, 0, len(fields))
	for _, f := range fields {
		out = append(out, schemaField{Name: f.Name, Type: f.Type, Desc: f.Desc, Optional: f.Optional})
	}
	return out, true
}

// fieldInSchema 在字段表里找一个字段（找不到返回 false）。
func fieldInSchema(fields []schemaField, name string) (schemaField, bool) {
	for _, f := range fields {
		if f.Name == name {
			return f, true
		}
	}
	return schemaField{}, false
}

// describeFields 把字段表折成一句话（报错里"它有：count / hosts / …"用）。
// 排序后输出 —— 报错要可复现，不能随 map / slice 顺序跳。
func describeFields(fields []schemaField) string {
	names := make([]string, 0, len(fields))
	for _, f := range fields {
		names = append(names, f.Name)
	}
	sort.Strings(names)
	return strings.Join(names, " / ")
}

// schemaTypeName 把登记类型词翻成人话（报错文案用）。
func schemaTypeName(t string) string {
	switch t {
	case tools.OutString:
		return "字符串"
	case tools.OutNumber:
		return "数字"
	case tools.OutBool:
		return "判断（真/假）"
	case tools.OutList:
		return "列表"
	case "":
		return "未知类型"
	}
	return t
}

// checkOutputAgainstSchema 把实际产出信封逐字段对照登记表。
// 返回人话问题清单（空 = 通过）。三查：
//
//  1. 信封里多出的字段（登记没有的）→ 登记与实现漂移了，暴露它；
//  2. 必填字段缺席 → 同上（Optional 字段缺席是合法的）；
//  3. 出现的字段类型与登记不符 → 同上。
//
// ⚠️ 这份校验**只在节点成功时跑**：失败 / 被取消的节点产出只有 error 一个
// 字段（见 nodes.go），拿它对照工具字段表只会制造噪音。
func checkOutputAgainstSchema(output map[string]any, fields []schemaField) []string {
	var problems []string
	registered := map[string]bool{}
	for _, f := range fields {
		registered[f.Name] = true
		v, present := output[f.Name]
		if !present {
			if !f.Optional {
				problems = append(problems, fmt.Sprintf(
					"产出缺少登记的字段「%s」（%s）", f.Name, f.Desc))
			}
			continue
		}
		if f.Type == "" {
			continue // 类型未知的字段（transform 的 key）：只查存在性
		}
		if actual := kindOf(v); actual != "unknown" && kindMatchesSchema(actual, f.Type) == false {
			problems = append(problems, fmt.Sprintf(
				"字段「%s」登记为%s，实际是%s", f.Name, schemaTypeName(f.Type), kindName(v)))
		}
	}
	for k := range output {
		if !registered[k] {
			problems = append(problems, fmt.Sprintf(
				"产出里出现了没登记的字段「%s」（登记表只有：%s）", k, describeFields(fields)))
		}
	}
	sort.Strings(problems)
	return problems
}

// kindMatchesSchema 判实际类别是否与登记类型相容。
// 单独一个函数：相容规则只在这里写一份（number 登记对 int/float 都成立等）。
func kindMatchesSchema(actualKind, schemaType string) bool {
	switch schemaType {
	case tools.OutString:
		return actualKind == "string"
	case tools.OutNumber:
		return actualKind == "number"
	case tools.OutBool:
		return actualKind == "bool"
	case tools.OutList:
		return actualKind == "list" || actualKind == "other"
		// "other" 放过：未知形状宁可漏判也别误伤（运行期类型仍由表达式严格判）
	}
	return true
}
