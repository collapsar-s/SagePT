package workflow

import (
	"fmt"
	"math"
	"strings"
)

const (
	InputTypeString     = "string"
	InputTypeNumber     = "number"
	InputTypeBoolean    = "boolean"
	InputTypeStringList = "string_list"
)

// InputDefinition 是工作流自己声明的运行输入。
type InputDefinition struct {
	Name        string `json:"name"`
	Type        string `json:"type"`
	Required    bool   `json:"required,omitempty"`
	Default     any    `json:"default,omitempty"`
	Description string `json:"description,omitempty"`
}

// InputDeclarations 返回显式声明；nil 表示旧流程的兼容模式。
func (d *Definition) InputDeclarations() []InputDefinition {
	if d == nil || d.Inputs == nil {
		return nil
	}
	return *d.Inputs
}

func (d *Definition) InputsDeclared() bool {
	return d != nil && d.Inputs != nil
}

// ValidateInputDefinitions 校验输入声明自身；不合法时返回人话问题。
func ValidateInputDefinitions(def *Definition) []Issue {
	if def == nil || def.Inputs == nil {
		return nil
	}
	var issues []Issue
	seen := map[string]bool{}
	for i, in := range *def.Inputs {
		name := strings.TrimSpace(in.Name)
		prefix := fmt.Sprintf("第 %d 个输入", i+1)
		if name == "" {
			issues = append(issues, Issue{Code: CodeMissingParam, Level: LevelError,
				Message: prefix + "没有名称"})
			continue
		}
		if name != in.Name || strings.ContainsAny(name, " \t\r\n.") {
			issues = append(issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: fmt.Sprintf("输入名称「%s」不合法：不能含空白或点号", in.Name)})
		}
		if name == "project_id" {
			issues = append(issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: "project_id 是系统项目上下文，不能再声明为普通输入"})
		}
		if seen[name] {
			issues = append(issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: fmt.Sprintf("输入名称「%s」重复", name)})
		}
		seen[name] = true
		switch in.Type {
		case InputTypeString, InputTypeNumber, InputTypeBoolean, InputTypeStringList:
		default:
			issues = append(issues, Issue{Code: CodeInvalid, Level: LevelError,
				Message: fmt.Sprintf("输入「%s」的类型「%s」不支持（可用 string / number / boolean / string_list）", name, in.Type)})
		}
		if in.Default != nil {
			if _, err := coerceInputValue(in.Type, in.Default); err != nil {
				issues = append(issues, Issue{Code: CodeInvalid, Level: LevelError,
					Message: fmt.Sprintf("输入「%s」的默认值不合法：%s", name, err.Error())})
			}
		}
	}
	return issues
}

// NormalizeRunInputs 校验并补齐一次正式运行/试运行的输入。
func NormalizeRunInputs(def *Definition, supplied map[string]any) (map[string]any, *Error) {
	if def == nil {
		return nil, Errorf(CodeInvalid, "工作流定义不存在")
	}
	if !def.InputsDeclared() {
		out := map[string]any{}
		if v, ok := supplied["target"]; ok {
			if s, ok := v.(string); ok && strings.TrimSpace(s) != "" {
				out["target"] = strings.TrimSpace(s)
			} else if !ok {
				return nil, Errorf(CodeInvalid, "运行输入 target 必须是文本")
			}
		}
		if v, ok := supplied["ports"]; ok {
			list, err := coerceInputValue(InputTypeStringList, v)
			if err != nil {
				return nil, Errorf(CodeInvalid, "运行输入 ports 必须是端口列表：%s", err.Error())
			}
			if len(list.([]any)) > 0 {
				out["ports"] = list
			}
		}
		for key := range supplied {
			if key != "target" && key != "ports" {
				return nil, Errorf(CodeInvalid, "旧流程不认识运行输入「%s」", key)
			}
		}
		return out, nil
	}

	declared := map[string]InputDefinition{}
	out := map[string]any{}
	for _, in := range *def.Inputs {
		declared[in.Name] = in
		v, present := supplied[in.Name]
		if present && v == nil {
			present = false
		}
		if present && in.Type == InputTypeString {
			if text, ok := v.(string); ok && text == "" {
				present = false
			}
		}
		if !present {
			if in.Default != nil {
				v = in.Default
				present = true
			}
		}
		if !present || v == nil {
			if in.Required {
				return nil, Errorf(CodeMissingParam, "缺少必填输入「%s」", in.Name)
			}
			continue
		}
		coerced, err := coerceInputValue(in.Type, v)
		if err != nil {
			return nil, Errorf(CodeInvalid, "输入「%s」的值不合法：%s", in.Name, err.Error())
		}
		if in.Type == InputTypeStringList {
			if list, ok := coerced.([]any); ok && len(list) == 0 && in.Required {
				return nil, Errorf(CodeMissingParam, "必填输入「%s」不能为空列表", in.Name)
			}
		}
		out[in.Name] = coerced
	}
	for key := range supplied {
		if _, ok := declared[key]; !ok && key != "project_id" {
			return nil, Errorf(CodeInvalid, "流程没有声明输入「%s」", key)
		}
	}
	return out, nil
}

func coerceInputValue(typ string, raw any) (any, error) {
	switch typ {
	case InputTypeString:
		s, ok := raw.(string)
		if !ok {
			return nil, fmt.Errorf("应为文本")
		}
		return s, nil
	case InputTypeNumber:
		switch n := raw.(type) {
		case float64:
			if math.IsNaN(n) || math.IsInf(n, 0) {
				return nil, fmt.Errorf("应为有限数字")
			}
			return n, nil
		case float32:
			return coerceInputValue(typ, float64(n))
		case int:
			return float64(n), nil
		case int64:
			return float64(n), nil
		case int32:
			return float64(n), nil
		default:
			return nil, fmt.Errorf("应为数字")
		}
	case InputTypeBoolean:
		b, ok := raw.(bool)
		if !ok {
			return nil, fmt.Errorf("应为布尔值")
		}
		return b, nil
	case InputTypeStringList:
		list, ok := raw.([]any)
		if !ok {
			if typed, ok2 := raw.([]string); ok2 {
				list = make([]any, len(typed))
				for i, v := range typed {
					list[i] = v
				}
			} else {
				return nil, fmt.Errorf("应为文本列表")
			}
		}
		out := make([]any, 0, len(list))
		for i, item := range list {
			switch v := item.(type) {
			case string:
				out = append(out, v)
			case float64:
				out = append(out, fmt.Sprintf("%.0f", v))
			case int:
				out = append(out, fmt.Sprintf("%d", v))
			case int32:
				out = append(out, fmt.Sprintf("%d", v))
			default:
				return nil, fmt.Errorf("第 %d 项不是文本", i+1)
			}
		}
		return out, nil
	default:
		return nil, fmt.Errorf("类型「%s」不支持", typ)
	}
}

// RequiresProject 判断流程是否可能创建平台任务。判断来自节点类型本身，
// 不在界面或服务入口各写一份清单。
func (d *Definition) RequiresProject() bool {
	if d == nil {
		return false
	}
	for _, n := range d.Nodes {
		switch n.Type {
		case NodeTool, NodeSkill, NodeHTTP, NodeLoop:
			return true
		}
	}
	return false
}
