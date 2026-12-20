package workflow

import "testing"

func TestNormalizeRunInputsLegacyAndDeclared(t *testing.T) {
	legacy, issues := ParseDefinition(`{"nodes":[],"edges":[]}`)
	if legacy == nil || len(issues) != 0 {
		t.Fatalf("旧定义应可解析: %v", issues)
	}
	got, err := NormalizeRunInputs(legacy, map[string]any{
		"target": "example.com", "ports": []any{80, 443},
	})
	if err != nil {
		t.Fatalf("旧输入应兼容: %v", err.Message)
	}
	if got["target"] != "example.com" || len(got["ports"].([]any)) != 2 {
		t.Fatalf("旧输入解析错误: %#v", got)
	}
	if _, err := NormalizeRunInputs(legacy, map[string]any{"unknown": 1}); err == nil {
		t.Fatal("旧流程不应接受任意未声明输入")
	}

	declared, issues := ParseDefinition(`{
	  "inputs":[
	    {"name":"host","type":"string","required":true,"description":"目标"},
	    {"name":"count","type":"number","default":3},
	    {"name":"deep","type":"boolean","required":true},
	    {"name":"ports","type":"string_list"}
	  ],
	  "nodes":[],"edges":[]}`)
	if declared == nil || len(issues) != 0 || !declared.InputsDeclared() {
		t.Fatalf("显式输入定义解析失败: %v", issues)
	}
	values, err := NormalizeRunInputs(declared, map[string]any{
		"host": "127.0.0.1", "deep": true, "ports": []any{"80", 443},
	})
	if err != nil {
		t.Fatalf("显式输入应通过: %v", err.Message)
	}
	if values["count"] != float64(3) || len(values["ports"].([]any)) != 2 {
		t.Fatalf("默认值/类型转换错误: %#v", values)
	}
	if _, err := NormalizeRunInputs(declared, map[string]any{"deep": true}); err == nil {
		t.Fatal("缺少必填输入应被拒绝")
	}
}

func TestDeclaredInputsDoNotInjectLegacyFields(t *testing.T) {
	def, _ := ParseDefinition(`{"inputs":[],"nodes":[
	  {"id":"n1","type":"start"},{"id":"n2","type":"end"}],
	  "edges":[["n1","n2"]]}`)
	if !def.InputsDeclared() || len(def.InputDeclarations()) != 0 {
		t.Fatal("显式空数组必须与未声明区分")
	}
	if def.RequiresProject() {
		t.Fatal("纯计算流程不应强制项目")
	}
	if _, err := NormalizeRunInputs(def, map[string]any{"target": "x"}); err == nil {
		t.Fatal("显式声明后不应偷偷接受旧 target")
	}
}

func TestValidateInputDefinitions(t *testing.T) {
	def, _ := ParseDefinition(`{"inputs":[
	  {"name":"project_id","type":"string"},
	  {"name":"bad.name","type":"string"},
	  {"name":"n","type":"number","default":"x"},
	  {"name":"n","type":"boolean"}
	],"nodes":[],"edges":[]}`)
	issues := ValidateInputDefinitions(def)
	if len(issues) < 4 {
		t.Fatalf("应报告保留名、非法名、默认值不匹配与重复名，实际 %#v", issues)
	}
}

func TestRequiresProjectDerivedFromNodes(t *testing.T) {
	for _, typ := range []string{NodeTool, NodeSkill, NodeHTTP, NodeLoop} {
		def := &Definition{Nodes: []Node{{ID: "n", Type: typ}}}
		if !def.RequiresProject() {
			t.Errorf("%s 应要求项目", typ)
		}
	}
	def := &Definition{Nodes: []Node{{ID: "a", Type: NodeStart}, {ID: "b", Type: NodeTransform}}}
	if def.RequiresProject() {
		t.Fatal("纯计算流程不应要求项目")
	}
}
