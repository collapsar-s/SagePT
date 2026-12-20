package capability

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestRegistryMetadataAndSchemasAreValid(t *testing.T) {
	if err := ValidateRegistry(); err != nil {
		t.Fatalf("能力注册表不合法: %v", err)
	}
	if len(All()) != 29 {
		t.Fatalf("P2 应保留原有 7 项并新增 22 项能力，共 29 项，实际 %d 项", len(All()))
	}
	for _, spec := range All() {
		if !spec.Enabled {
			t.Fatalf("能力 %s 应默认启用", spec.ID)
		}
		if spec.Category == "" || spec.Operation == "" || spec.RiskLevel == "" {
			t.Fatalf("能力 %s 缺 category/operation/risk_level: %+v", spec.ID, spec)
		}
	}
}

func TestValidateArgumentsEnforcesSchema(t *testing.T) {
	spec, ok := Get(KnowledgeSearch)
	if !ok {
		t.Fatal("knowledge.search 未登记")
	}
	valid := []string{
		`{"query":"nmap"}`,
		`{"query":"nmap","top_k":5}`,
	}
	for _, raw := range valid {
		if err := spec.ValidateArguments(json.RawMessage(raw)); err != nil {
			t.Fatalf("合法参数被拒 %s: %v", raw, err)
		}
	}

	bad := map[string]string{
		"必填字段缺失": `{"top_k":5}`,
		"未知字段":   `{"query":"nmap","project_id":"p-other"}`,
		"字段类型错误": `{"query":123}`,
		"数值越界":   `{"query":"nmap","top_k":51}`,
		"字符串过长":  `{"query":"` + strings.Repeat("a", 2001) + `"}`,
		"非对象参数":  `null`,
	}
	for label, raw := range bad {
		if err := spec.ValidateArguments(json.RawMessage(raw)); err == nil {
			t.Fatalf("%s 应被 Schema 拒绝: %s", label, raw)
		}
	}
}

func TestArrayConstraintsAndEnumerationAreValidated(t *testing.T) {
	spec, ok := Get(ProjectDataRead)
	if !ok {
		t.Fatal("project.data.read 未登记")
	}
	bad := []string{
		`{"sections":["project","unknown"]}`,
		`{"sections":["project","project"]}`,
		`{"sections":["project","assets","tasks","findings","vulns","reports","project"]}`,
	}
	for _, raw := range bad {
		if err := spec.ValidateArguments(json.RawMessage(raw)); err == nil {
			t.Fatalf("数组约束应拒绝 %s", raw)
		}
	}
	if err := spec.ValidateArguments(json.RawMessage(
		`{"sections":["project","assets"],"keyword":"web","limit":10}`)); err != nil {
		t.Fatalf("合法项目读取参数被拒: %v", err)
	}
}

func TestEvaluationSeparatesEnabledAvailabilityAndCaller(t *testing.T) {
	spec, _ := Get(WorkflowDraftCreate)
	env := Environment{
		ProjectBound: true,
		ProjectFound: true,
		AIReady:      true,
	}
	got := spec.Evaluate(CallerAIChat, env)
	if !got.Enabled || got.Availability != AvailabilityReady ||
		!got.CallerAllowed || got.RiskLevel != RiskMedium || got.Reason != "" {
		t.Fatalf("完整环境下的能力判定不对: %+v", got)
	}

	got = spec.Evaluate(CallerUI, env)
	if got.Availability != AvailabilityReady || got.CallerAllowed ||
		got.Reason != ReasonCallerNotAllowed {
		t.Fatalf("调用方限制必须独立于 availability: %+v", got)
	}

	got = spec.Evaluate(CallerAIChat, Environment{ProjectBound: true, ProjectFound: true})
	if got.Availability != AvailabilityUnavailable || got.Reason != ReasonAIUnavailable {
		t.Fatalf("AI 未就绪时 availability 必须不可用: %+v", got)
	}

	disabled := spec
	disabled.Enabled = false
	got = disabled.Evaluate(CallerAIChat, env)
	if got.Enabled || got.Availability != AvailabilityUnavailable ||
		got.Reason != ReasonCapabilityDisabled {
		t.Fatalf("disabled 必须真实阻断且与环境原因区分: %+v", got)
	}

	read, _ := Get(ProjectDataRead)
	got = read.Evaluate(CallerAIChat, Environment{
		ProjectBound: true, ProjectFound: true, ProjectArchived: true,
	})
	if got.Availability != AvailabilityReady {
		t.Fatalf("归档项目仍应允许只读能力: %+v", got)
	}
}
