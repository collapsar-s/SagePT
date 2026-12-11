// datasources.go —— 第三方数据源台账（2026-10-12，本批只做**台账**）。
//
// ⚠️ 本批**没有同步**。设计 §6.4.2 的"第三方查询必须经过限速"、"查询记录进
// 审计链"、"数据可供信息探测 / 资产中心 / 漏洞中心 / AI 助手 / Agent 共用"
// 三条硬约束都**依附在"真去查"这个动作上** —— 那个动作本批不做，所以：
//
//   - 状态只有 `enabled` / `disabled` 两态。设计里的"已同步 / 同步中 /
//     同步失败 / 未同步"本批**产生不出来**，因此界面也**不许留**这些筛选项
//     与统计卡（留一个永远筛不出结果的选项，比没有这个选项更糟）。
//   - `last_sync` 恒为空，界面显示「从未同步」—— 这是"确实没发生过"，
//     不是"核心给不出"（后者才显示「—」）。
//   - 「立即同步」这个入口本批**不声明**（见 proto 文件头）。
//
// 台账存 settings 表的 `data_sources` 键（JSON 数组，量级个位数），
// 与外部工具同一做法。
package tools

import (
	"encoding/json"
	"strings"
)

// DataSourcesSettingKey 是数据源台账在 settings 表里的键。
const DataSourcesSettingKey = "data_sources"

// ThirdPartySettingKey 是"第三方数据源总开关"在 settings 表里的键。
//
// 语义：**键不存在 = 启用**（默认放开）。理由是"登记"这个动作本身就是
// 使用者的显式决定 —— 没登记任何数据源时这个开关没有任何作用；
// 登记了再由使用者去关，才是设计 §6.4.2 硬约束 2 要的"一键禁用"。
const ThirdPartySettingKey = "third_party_enabled"

// DataSourceTypes 是数据源类型的**代号**清单（唯一出处）。
// 对应设计 §6.4.2 的五类：威胁情报 / IP 情报 / 域名情报 / 漏洞情报 / 资产情报。
var DataSourceTypes = []string{"threat", "ip", "domain", "vuln", "asset"}

// ValidDataSourceType 报告 t 是否是已知类型代号。
func ValidDataSourceType(t string) bool {
	for _, v := range DataSourceTypes {
		if v == t {
			return true
		}
	}
	return false
}

// 数据源状态代号。**本批只有这两态**（见文件头）。
const (
	SourceStatusEnabled  = "enabled"
	SourceStatusDisabled = "disabled"
)

// DataSourceEntry 是 settings 表 JSON 数组里的一条数据源台账记录。
type DataSourceEntry struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Type      string `json:"type"`
	Vendor    string `json:"vendor"`
	Enabled   bool   `json:"enabled"`
	Frequency string `json:"frequency"`
	LastSync  string `json:"last_sync,omitempty"`
	Coverage  string `json:"coverage"`
	KeyID     string `json:"key_id,omitempty"`
	UpdatedAt string `json:"updated_at"`
}

// ParseDataSources 把 settings 里的 JSON 解析成台账列表；损坏或为空返回 nil。
func ParseDataSources(raw string) []DataSourceEntry {
	if raw == "" {
		return nil
	}
	var entries []DataSourceEntry
	if err := json.Unmarshal([]byte(raw), &entries); err != nil {
		return nil
	}
	return entries
}

// DataSourceStatus 按启用位派生状态代号。
func DataSourceStatus(e DataSourceEntry) string {
	if e.Enabled {
		return SourceStatusEnabled
	}
	return SourceStatusDisabled
}

// ThirdPartyEnabled 是"第三方数据源总开关"的**唯一判据入口**。
//
// ⚠️ 本批只落地开关本身：平台还没有任何"调用第三方数据源"的代码路径，
// 所以"拒绝调用"这一半要等后续批次有调用方时才真正生效。届时**必须**
// 走本函数判，不许在调用点自己读 settings 键（那是第二个入口）。
func ThirdPartyEnabled(raw string) bool {
	v := strings.TrimSpace(strings.ToLower(raw))
	if v == "" {
		return true // 键不存在 = 启用（见 ThirdPartySettingKey 的注释）
	}
	return v != "false" && v != "0"
}
