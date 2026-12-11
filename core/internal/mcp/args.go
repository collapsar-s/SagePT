package mcp

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strings"
)

// 参数层（方案 §14.1）：**缺参数必须在建任务之前拒，且立刻返回人话**。
//
// 三个"必须"（写在这里，因为这里是唯一的落点）：
//  1. 必须在 `createTaskCore` 之前 —— 晚一步就留一条永远跑不起来的死任务；
//  2. 必须用 `isError`（由上层拼），**不能**用 JSON-RPC 协议错误 ——
//     协议错误在客户端看来像"连接坏了"，模型拿不到可纠正的内容；
//  3. 必须**立即**返回 —— 参数错误和"超时"是两回事，绝不能让人白等 30 分钟。
//
// ⚠️ **SDK 不替我们校验**：`go-sdk@v1.3.1` 的 `AddTool`（低层 `ToolHandler` 路径）
// 只检查工具名与 schema 形状，**不校验入参**，handler 拿到的是原始 JSON。
// 所以这道校验只能自己写（方案 §14.1 的原话）。
type callArgs struct {
	Project string
	Target  string
	Ports   []int
	IdemKey string
}

// parseCallArgs 解析并校验 tools/call 的入参。第二个返回值非空 = 参数错误的人话。
func parseCallArgs(raw json.RawMessage) (callArgs, string) {
	var m map[string]json.RawMessage
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || string(trimmed) == "null" {
		m = map[string]json.RawMessage{}
	} else if err := json.Unmarshal(trimmed, &m); err != nil {
		return callArgs{}, "参数必须是一个 JSON 对象（形如 {\"project\":\"内部演练\",\"target\":\"example.com\"}）"
	}

	var out callArgs

	project, present, bad := stringField(m, "project")
	if bad != "" {
		return callArgs{}, bad
	}
	if !present || strings.TrimSpace(project) == "" {
		return callArgs{}, "缺少必填参数 `project`：这次任务记到哪个项目？" +
			"可以填项目名称或项目编号。示例：`{\"project\":\"内部演练\",\"target\":\"example.com\"}`"
	}
	out.Project = strings.TrimSpace(project)

	target, present, bad := stringField(m, "target")
	if bad != "" {
		return callArgs{}, bad
	}
	if !present {
		return callArgs{}, "缺少必填参数 `target`：要对哪个目标执行？" +
			"示例：`{\"project\":\"内部演练\",\"target\":\"example.com\"}`"
	}
	if strings.TrimSpace(target) == "" {
		return callArgs{}, "`target` 不能为空：要对哪个目标执行？"
	}
	out.Target = strings.TrimSpace(target)

	if rawPorts, ok := m["ports"]; ok && len(bytes.TrimSpace(rawPorts)) > 0 &&
		string(bytes.TrimSpace(rawPorts)) != "null" {
		var ports []int
		if err := json.Unmarshal(rawPorts, &ports); err != nil {
			return callArgs{}, fmt.Sprintf("参数 `ports` 应是整数数组，收到的是%s", jsonTypeName(rawPorts))
		}
		for _, p := range ports {
			if p < 1 || p > 65535 {
				return callArgs{}, fmt.Sprintf("端口 `%d` 不合法（允许 1–65535）", p)
			}
		}
		out.Ports = ports
	}

	if key, present, bad := stringField(m, "idem_key"); bad == "" && present {
		out.IdemKey = strings.TrimSpace(key)
	}

	return out, ""
}

// stringField 取一个字符串字段，并区分"没传"与"传了但不是字符串"。
//
// 区分这两件事是刻意的：前者要提示"缺什么"，后者要提示"类型不对"——
// 合成一句"参数错误"，模型就不知道该补还是该改。
func stringField(m map[string]json.RawMessage, key string) (value string, present bool, bad string) {
	raw, ok := m[key]
	if !ok {
		return "", false, ""
	}
	if err := json.Unmarshal(raw, &value); err != nil {
		return "", true, fmt.Sprintf("参数 `%s` 应是字符串，收到的是%s", key, jsonTypeName(raw))
	}
	return value, true, ""
}

// jsonTypeName 把原始 JSON 片段翻成人话类型名（错误提示用）。
func jsonTypeName(raw json.RawMessage) string {
	t := bytes.TrimSpace(raw)
	if len(t) == 0 {
		return "空值"
	}
	switch t[0] {
	case '{':
		return "对象"
	case '[':
		return "数组"
	case '"':
		return "字符串"
	case 't', 'f':
		return "布尔值"
	case 'n':
		return "null"
	}
	return "数字"
}
