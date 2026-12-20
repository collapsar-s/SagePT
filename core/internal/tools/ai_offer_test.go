package tools

import (
	"encoding/json"
	"regexp"
	"strings"
	"testing"
)

// aiAliasRe 是模型侧工具名的合法形状。
//
// ⚠️ 这不是风格要求：OpenAI 与 Anthropic 都只接受 `^[a-zA-Z0-9_-]{1,64}$`，
// 名字里带空格或中文时请求会被服务端**直接拒**（400）。而本表的 Name 是
// 历史在用值（"内置 portscan" 这类，不能改名），所以才要一个 ASCII 别名。
var aiAliasRe = regexp.MustCompile(`^[a-zA-Z0-9_-]{1,64}$`)

// 每个内置工具都得有合法且唯一的别名 —— 否则它永远给不了 AI，
// 而失效方式是"模型叫不出这个名字"（不报错、不崩）。
func TestEveryBuiltinToolHasLegalUniqueAIAlias(t *testing.T) {
	seen := make(map[string]string, len(registry))
	for _, spec := range List() {
		if spec.AIAlias == "" {
			t.Errorf("%s 没有 AIAlias —— 模型叫不出名字，这个工具就永远给不了 AI", spec.Name)
			continue
		}
		if !aiAliasRe.MatchString(spec.AIAlias) {
			t.Errorf("%s 的 AIAlias %q 不是合法工具名（只允许字母 / 数字 / 下划线 / 连字符，≤64）",
				spec.Name, spec.AIAlias)
		}
		if prev, dup := seen[spec.AIAlias]; dup {
			t.Errorf("别名 %q 被两个工具共用了：%s 与 %s（模型会调错工具）",
				spec.AIAlias, prev, spec.Name)
		}
		seen[spec.AIAlias] = spec.Name
	}
}

// 清单**按已启用技能派生**（2026-09-28 切换）：给什么工具标识，就给什么清单。
//
// 期望值从传进去的列表自己数出来（不写死数字）—— 将来加工具时这条断言不会假红，
// 但"悄悄少给一个"或"混进没绑的"都会红。
func TestAIToolsDerivesFromBoundTools(t *testing.T) {
	bound := []AISkillBinding{
		{Tool: BuiltinPortScan},
		{Tool: BuiltinSubdomain},
		{Tool: BuiltinVulnScan},
		{Tool: "  " + BuiltinHttpProbe + " "}, // 前后空白要能容忍（技能表里的值来自使用者输入）
		{Tool: BuiltinPortScan},               // 重复：两个技能绑了同一个工具
		{Tool: "内置 不存在的工具"},                   // 解析不出来 → 不给（给了模型会调一个必然失败的工具）
		{Tool: ""},                            // 空值 → 不给
	}
	got := AITools("", bound)

	// 去重 + 按别名稳定排序：同样的技能集合永远得到同一份清单。
	want := []string{"http_probe", "port_scan", "subdomain_enum", "vuln_scan"}
	if len(got) != len(want) {
		t.Fatalf("清单应为 %v，实际 %v", want, aliasesOf(got))
	}
	for i, alias := range want {
		if got[i].Alias != alias {
			t.Fatalf("清单顺序应稳定（按别名升序）: 期望 %v，实际 %v", want, aliasesOf(got))
		}
	}

	// 清单里带的必须是**事实**：落库代号 / 显示名 / 风险级别逐项对上登记表，
	// 参数表非空（模型要按它填参）。
	byAlias := make(map[string]AITool, len(got))
	for _, tl := range got {
		byAlias[tl.Alias] = tl
	}
	for _, spec := range List() {
		tl, ok := byAlias[spec.AIAlias]
		if !ok {
			continue
		}
		if tl.Name != spec.Name || tl.DisplayName != spec.DisplayName ||
			tl.RiskLevel != spec.RiskLevel || tl.Description != spec.Description {
			t.Errorf("%s 的清单项与登记表不一致: %+v vs %+v", spec.Name, tl, spec)
		}
		if len(tl.Parameters) == 0 {
			t.Errorf("%s 的参数表是空的 —— 模型没有参数表就只能瞎猜", spec.Name)
		}
	}

	// 没绑的**一个都不能有**（多给 = 模型能调一个使用者没开的能力）。
	if _, ok := byAlias["port_scan_full"]; ok {
		t.Errorf("没绑全端口扫描，清单里不该有它，实际 %v", aliasesOf(got))
	}
	if _, ok := byAlias["dns_records"]; ok {
		t.Errorf("没绑 DNS 记录解析，清单里不该有它，实际 %v", aliasesOf(got))
	}

	// 一个技能都没启用 → 清单是**空的**（不是"退回全部工具"）：
	// 空表 = AI 没有能力可用，这是技能中心生效链路的正确表现。
	if n := len(AITools("", nil)); n != 0 {
		t.Errorf("没有已启用技能时清单应为空，实际 %d 项", n)
	}
}

// ⚠️ **这里不再按风险级别过滤**（2026-09-28 所有者裁定）：
// 破坏性工具的护栏是「破坏性技能默认停用」（`server.initialSkillStatus`），
// 不是清单侧硬拦 —— 硬拦会让界面上的那个开关变成"打开了也没用"的假开关，
// 而"假开关"正是这个模块最要防的形态。这条断言把该裁定钉住。
func TestAIToolsDoesNotFilterByRiskLevel(t *testing.T) {
	got := AITools("", []AISkillBinding{{Tool: FullPortScan}})
	if len(got) != 1 || got[0].Alias != "port_scan_full" {
		t.Fatalf("破坏性工具被技能显式绑定时应进清单（护栏在\"默认停用\"那一侧），实际 %v",
			aliasesOf(got))
	}
	// 风险级别如实带上 —— 模型据此判断要不要先问一句。
	if got[0].RiskLevel != RiskDestructive {
		t.Errorf("风险级别应如实带上 %q，实际 %q", RiskDestructive, got[0].RiskLevel)
	}
}

// 外部工具：只给**启用中 + 类型在白名单里**的登记。
// 判据不在这里 —— 这里只是调 `Resolve`（唯一解析入口），
// 所以这条断言同时也是"技能绑外部工具"这条路的回归。
func TestAIToolsTakesOnlyEnabledWhitelistedExternal(t *testing.T) {
	raw := `[` +
		`{"id":"t-aaaa","name":"我的 nmap","kind":"nmap","command":"/usr/bin/nmap","enabled":true},` +
		`{"id":"t-bbbb","name":"停用的那个","kind":"nmap","command":"/x/nmap","enabled":false},` +
		`{"id":"t-cccc","name":"白名单外的","kind":"sqlmap","command":"/y/sqlmap","enabled":true}` +
		`]`
	got := make(map[string]AITool)
	for _, tl := range AITools(raw, []AISkillBinding{{Tool: "t-aaaa"}, {Tool: "t-bbbb"}, {Tool: "t-cccc"}}) {
		got[tl.Alias] = tl
	}
	if _, ok := got["t-aaaa"]; !ok {
		t.Errorf("启用中的外部登记该给 AI，实际清单 %v", got)
	}
	if _, ok := got["t-bbbb"]; ok {
		t.Errorf("停用的外部登记不该给 AI（给了模型会调一个跑不了的工具）")
	}
	if _, ok := got["t-cccc"]; ok {
		t.Errorf("类型不在 ExternalKinds 白名单里的登记不该给 AI")
	}
	if tl, ok := got["t-aaaa"]; ok && !aiAliasRe.MatchString(tl.Alias) {
		t.Errorf("外部工具的别名 %q 不是合法工具名", tl.Alias)
	}
}

func aliasesOf(list []AITool) []string {
	out := make([]string, 0, len(list))
	for _, tl := range list {
		out = append(out, tl.Alias)
	}
	return out
}

// ── C-42：参数约定按绑定技能的 input_schema 下发 ─────────────────────────────

// 单技能绑定 → 技能自己的约定**原样**下发（不重新序列化，避免无谓的形状漂移）。
func TestAIToolsUsesSkillSchemaVerbatim(t *testing.T) {
	schema := `{"type":"object","properties":{"target":{"type":"string","description":"只准填项目内域名"}},` +
		`"required":["target"],"additionalProperties":false}`
	got := AITools("", []AISkillBinding{{Tool: BuiltinPortScan, Schema: schema}})
	if len(got) != 1 {
		t.Fatalf("清单应恰 1 项，实际 %v", aliasesOf(got))
	}
	if string(got[0].Parameters) != schema {
		t.Errorf("单技能约定应原样下发：\n期望 %s\n实际 %s", schema, string(got[0].Parameters))
	}
}

// 同一工具被两个技能绑定 → 合并成"更严的那份"：
// 必填取并集、属性取交集、定义取第一份、additionalProperties 恒 false。
func TestAIToolsMergesSkillSchemasStrictly(t *testing.T) {
	first := `{"type":"object","properties":{` +
		`"target":{"type":"string","description":"项目内域名"},` +
		`"ports":{"type":"array","items":{"type":"integer"},"description":"只许这几个端口"}},` +
		`"required":["target"],"additionalProperties":false}`
	second := `{"type":"object","properties":{` +
		`"target":{"type":"string","description":"项目内域名"},` +
		`"ports":{"type":"array","items":{"type":"integer"},"description":"只许这几个端口"},` +
		`"extra":{"type":"string","description":"第二份独有的属性"}},` +
		`"required":["target","ports"],"additionalProperties":false}`
	got := AITools("", []AISkillBinding{
		{Tool: BuiltinPortScan, Schema: first},
		{Tool: BuiltinPortScan, Schema: second}, // 两个技能绑同一个工具
	})
	if len(got) != 1 {
		t.Fatalf("同一工具应去重为 1 项，实际 %v", aliasesOf(got))
	}
	var merged struct {
		Type                 string                     `json:"type"`
		Properties           map[string]json.RawMessage `json:"properties"`
		Required             []string                   `json:"required"`
		AdditionalProperties bool                       `json:"additionalProperties"`
	}
	if err := json.Unmarshal(got[0].Parameters, &merged); err != nil {
		t.Fatalf("合并后的约定不是合法 JSON：%v（%s）", err, string(got[0].Parameters))
	}
	// 属性交集：ports（两边都有）留下；extra（只有第二份有）必须消失 ——
	// 留着它，模型按它填参数就会被某个技能的 additionalProperties:false 拒掉。
	if _, ok := merged.Properties["ports"]; !ok {
		t.Errorf("两边都声明的属性 ports 应保留，实际 %v", merged.Properties)
	}
	if _, ok := merged.Properties["extra"]; ok {
		t.Errorf("只有第二份声明的属性 extra 应被交集删掉，实际 %v", merged.Properties)
	}
	// 定义取第一份。
	if string(merged.Properties["ports"]) != `{"type":"array","items":{"type":"integer"},"description":"只许这几个端口"}` {
		t.Errorf("属性定义应取第一份，实际 %s", string(merged.Properties["ports"]))
	}
	// 必填并集：second 要求 ports 必填 → 合并后也必填。
	found := false
	for _, r := range merged.Required {
		if r == "ports" {
			found = true
		}
	}
	if !found {
		t.Errorf("必填应取并集（ports 在第二份里必填），实际 %v", merged.Required)
	}
	if merged.AdditionalProperties {
		t.Errorf("additionalProperties 必须恒为 false")
	}
}

// 技能没写约定 → 退回工具默认那份（宁可宽一点，不给模型残缺的参数表）。
func TestAIToolsFallsBackToToolDefaultsWhenSchemaEmpty(t *testing.T) {
	got := AITools("", []AISkillBinding{{Tool: BuiltinPortScan}})
	if len(got) != 1 {
		t.Fatalf("清单应恰 1 项，实际 %v", aliasesOf(got))
	}
	if !strings.Contains(string(got[0].Parameters), `"target"`) {
		t.Errorf("空约定应退回工具默认参数表（含 target），实际 %s", string(got[0].Parameters))
	}
}

// 别名解析必须落在**同一个 Spec** 上（不是第二个工具）：落库代号不变，
// 于是 tasks.tool 的历史值不受影响、不需要迁移任何数据。
func TestResolveAcceptsAIAliasAndKeepsTheSameSpec(t *testing.T) {
	byAlias, _, v := Resolve("", "port_scan")
	if v != VerdictOK {
		t.Fatalf("按别名解析应成功，实际 verdict=%v", v)
	}
	if byAlias.Name != BuiltinPortScan {
		t.Errorf("别名解析应指向同一个工具（落库代号 %q），实际 %q", BuiltinPortScan, byAlias.Name)
	}
	byName, _, v2 := Resolve("", BuiltinPortScan)
	if v2 != VerdictOK {
		t.Fatalf("按落库代号解析应照旧成功（不能回归），实际 verdict=%v", v2)
	}
	if byAlias.Name != byName.Name || byAlias.Kind != byName.Kind ||
		byAlias.RiskLevel != byName.RiskLevel {
		t.Errorf("别名与落库代号应解析到同一份定义: %+v vs %+v", byAlias, byName)
	}
	// 差一个字符不许"差不多就认了" —— 认错工具等于调错工具
	if _, _, v := Resolve("", "port_scan_"); v == VerdictOK {
		t.Errorf("不存在的别名不该解析成功")
	}
	if _, _, v := Resolve("", ""); v == VerdictOK {
		t.Errorf("空名字不该解析成功")
	}
}

// 参数表是**严格**对象：必填 target、不许模型自己发明参数（设计 §6.3.3 对
// input_schema 的要求）。表坏了不会崩，只会让模型填错 —— 所以在这里钉住形状。
//
// ⚠️ 预置技能的参数约定**直接复用这一份**（`server/preset_skills.go`），
// 所以这条断言同时也是"预置技能的参数约定合法"的一半。
func TestAIToolParametersIsStrictObjectSchema(t *testing.T) {
	var schema struct {
		Type                 string                     `json:"type"`
		Required             []string                   `json:"required"`
		AdditionalProperties *bool                      `json:"additionalProperties"`
		Properties           map[string]json.RawMessage `json:"properties"`
	}
	if err := json.Unmarshal(AIToolParameters(), &schema); err != nil {
		t.Fatalf("参数表不是合法 JSON: %v", err)
	}
	if schema.Type != "object" {
		t.Errorf("参数表顶层应是 object，实际 %q", schema.Type)
	}
	if len(schema.Required) != 1 || schema.Required[0] != "target" {
		t.Errorf("只有 target 必填（其余由 AI 层从上下文补齐），实际 required=%v", schema.Required)
	}
	if schema.AdditionalProperties == nil || *schema.AdditionalProperties {
		t.Errorf("additionalProperties 必须显式为 false（否则模型可以自己发明参数）")
	}
	for _, key := range []string{"target", "ports"} {
		if _, ok := schema.Properties[key]; !ok {
			t.Errorf("参数表缺 %q", key)
		}
	}
}
