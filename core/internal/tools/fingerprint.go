package tools

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"strings"
)

// Fingerprint 计算工具的执行能力指纹（不含展示文案/备注）。
// 外部工具登记的命令或版本变化会改变指纹，从而让旧授权决定失效。
func Fingerprint(spec Spec, entry ExternalEntry) string {
	payload := struct {
		Name             string   `json:"name"`
		Kind             string   `json:"kind"`
		RiskLevel        string   `json:"risk_level"`
		RetrySafe        bool     `json:"retry_safe"`
		FullPorts        bool     `json:"full_ports"`
		InvokeConfigKeys []string `json:"invoke_config_keys"`
		ExternalID       string   `json:"external_id,omitempty"`
		ExternalCommand  string   `json:"external_command,omitempty"`
		ExternalKind     string   `json:"external_kind,omitempty"`
		ExternalVersion  string   `json:"external_version,omitempty"`
	}{
		Name:             spec.Name,
		Kind:             spec.Kind,
		RiskLevel:        spec.RiskLevel,
		RetrySafe:        spec.RetrySafe,
		FullPorts:        spec.FullPorts,
		InvokeConfigKeys: spec.InvokeConfigKeys,
	}
	if spec.Kind == KindExternal {
		payload.ExternalID = entry.ID
		payload.ExternalCommand = strings.TrimSpace(entry.Command)
		payload.ExternalKind = entry.Kind
		payload.ExternalVersion = strings.TrimSpace(entry.Version)
	}
	raw, _ := json.Marshal(payload)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

// Version 返回工具版本标记：内置工具为 builtin，外部工具取登记版本。
func Version(spec Spec, entry ExternalEntry) string {
	if spec.Kind == KindExternal {
		return strings.TrimSpace(entry.Version)
	}
	return "builtin"
}
