package task

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strconv"
	"strings"
)

const (
	TriggerInitial     = "initial"
	TriggerManualRetry = "manual_retry"
	TriggerAutoRetry   = "auto_retry"
	TriggerReExecute   = "re_execute"
)

var ValidTriggerKinds = []string{
	TriggerInitial, TriggerManualRetry, TriggerAutoRetry, TriggerReExecute,
}

func ValidTriggerKind(value string) bool {
	for _, item := range ValidTriggerKinds {
		if item == value {
			return true
		}
	}
	return false
}

// accountingConfigKeys 是任务账务/派生标记，不属于“这次执行要做什么”。
// 它们会被重试复制剥离，也不进入 spec_hash。
var accountingConfigKeys = map[string]bool{
	"derived_from":           true,
	"retry_of":               true,
	"previous_task_id":       true,
	"re_execute":             true,
	"retry_index":            true,
	"auto_retry_index":       true,
	"auto":                   true,
	"origin_config_snapshot": true,
	"attempt_group_id":       true,
	"attempt_no":             true,
	"trigger_kind":           true,
	"spec_hash":              true,
}

// provenanceConfigKeys 是来源关系的历史 config 镜像；新任务以 task_origins
// 为结构事实，摘要只关心“这次要执行什么”，不因来源会话/节点变化而改变。
var provenanceConfigKeys = map[string]bool{
	"workflow_run_id":   true,
	"workflow_node_id":  true,
	"workflow_skill_id": true,
	"plan_id":           true,
	"plan_name":         true,
	"ai_session_id":     true,
}

// SpecHash 对一次执行尝试的语义参数做稳定 SHA-256。
//
// 覆盖项目、类型、工具、目标、端口和规范化后的执行配置；账务元数据不参与。
// JSON 对象的键序和常见等价数字/空白形式归一，避免同一份参数得到不同摘要。
func SpecHash(projectID, typ, tool, target string, ports []int, config string) string {
	normalizedPorts := append([]int(nil), ports...)
	sort.Ints(normalizedPorts)
	deduped := normalizedPorts[:0]
	for _, port := range normalizedPorts {
		if len(deduped) == 0 || deduped[len(deduped)-1] != port {
			deduped = append(deduped, port)
		}
	}
	if deduped == nil {
		deduped = []int{}
	}

	payload := map[string]any{
		"project_id": strings.TrimSpace(projectID),
		"type":       strings.TrimSpace(typ),
		"tool":       strings.TrimSpace(tool),
		"target":     strings.TrimSpace(target),
		"ports":      deduped,
		"config":     normalizedSpecConfig(config),
	}
	raw, _ := json.Marshal(payload)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func normalizedSpecConfig(raw string) any {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return map[string]any{}
	}
	decoder := json.NewDecoder(strings.NewReader(trimmed))
	decoder.UseNumber()
	var value any
	if err := decoder.Decode(&value); err != nil {
		return map[string]any{"__invalid_config": trimmed}
	}
	if obj, ok := value.(map[string]any); ok {
		for key := range accountingConfigKeys {
			delete(obj, key)
		}
		for key := range provenanceConfigKeys {
			delete(obj, key)
		}
	}
	return normalizeJSONValue(value)
}

// CanonicalJSON 把任意 JSON 文本归一化为稳定形态（对象键排序、数字与空白归一）。
// 空文本按 fallback 序列化；非法 JSON 返回错误，不静默吞掉。
func CanonicalJSON(raw string, fallback any) (string, error) {
	trimmed := strings.TrimSpace(raw)
	var value any
	if trimmed == "" {
		value = fallback
	} else {
		decoder := json.NewDecoder(strings.NewReader(trimmed))
		decoder.UseNumber()
		if err := decoder.Decode(&value); err != nil {
			return "", fmt.Errorf("不是合法 JSON: %w", err)
		}
	}
	encoded, err := json.Marshal(normalizeJSONValue(value))
	if err != nil {
		return "", fmt.Errorf("规范化 JSON 失败: %w", err)
	}
	return string(encoded), nil
}

func normalizeJSONValue(value any) any {
	switch v := value.(type) {
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, item := range v {
			out[key] = normalizeJSONValue(item)
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, item := range v {
			out[i] = normalizeJSONValue(item)
		}
		return out
	case json.Number:
		text := strings.TrimSpace(v.String())
		if integer, err := strconv.ParseInt(text, 10, 64); err == nil {
			return json.Number(strconv.FormatInt(integer, 10))
		}
		number, err := strconv.ParseFloat(text, 64)
		if err != nil || math.IsInf(number, 0) || math.IsNaN(number) {
			return text
		}
		if number == 0 {
			return json.Number("0")
		}
		return json.Number(strconv.FormatFloat(number, 'g', -1, 64))
	default:
		return value
	}
}

// CopyExecutionConfig 复制一次执行的语义配置，剥除旧版累积在 config 里的
// 派生账务字段。核心字段已经迁到 tasks / task_origins，不能再复制一遍。
func CopyExecutionConfig(raw string) (string, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "", nil
	}
	var value any
	decoder := json.NewDecoder(bytes.NewBufferString(trimmed))
	decoder.UseNumber()
	if err := decoder.Decode(&value); err != nil {
		return "", fmt.Errorf("任务配置不是合法 JSON，不能安全派生新尝试")
	}
	if obj, ok := value.(map[string]any); ok {
		for key := range accountingConfigKeys {
			delete(obj, key)
		}
		if len(obj) == 0 {
			return "", nil
		}
	}
	encoded, err := json.Marshal(value)
	if err != nil {
		return "", fmt.Errorf("复制任务配置失败: %w", err)
	}
	return string(encoded), nil
}
