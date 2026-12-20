package workflow

import (
	"encoding/json"
	"testing"
)

// TestNodePositionRoundTrip 钉住"摆放坐标是定义的正式字段"这件事
// （自由画布批③，2026-10-09）：
//
//   - 带坐标的定义解析后 Position 在；**重新序列化（保存时的规范化路径）后
//     坐标仍在** —— 这正是"不能夹带成额外字段"的由来：核心保存时会把定义
//     重新序列化，不进结构的字段会被丢掉；
//   - 旧图（没有 position）解析后是 nil，序列化回去**不出现** position 键 ——
//     "没有坐标"与"摆在 (0,0)"是两件事，不能互相冒充。
func TestNodePositionRoundTrip(t *testing.T) {
	raw := `{"nodes":[
		{"id":"n1","type":"start","title":"开始","position":{"x":40,"y":26}},
		{"id":"n2","type":"end","title":"结束"}
	],"edges":[["n1","n2"]]}`

	def, issues := ParseDefinition(raw)
	if def == nil {
		t.Fatalf("定义解析失败：%v", issues)
	}
	if def.Nodes[0].Position == nil || def.Nodes[0].Position.X != 40 ||
		def.Nodes[0].Position.Y != 26 {
		t.Fatalf("带坐标的节点解析后 Position 不对：%+v", def.Nodes[0].Position)
	}
	if def.Nodes[1].Position != nil {
		t.Fatalf("旧图节点（没有 position）不该解析出坐标：%+v", def.Nodes[1].Position)
	}

	// 保存路径的规范化：json.Marshal(def) 后坐标必须还在（这正是本字段
	// 存在的理由 —— 见 server/workflow.go 的"规范化后存"注释）。
	out, err := json.Marshal(def)
	if err != nil {
		t.Fatalf("序列化失败：%v", err)
	}
	var back map[string]any
	if err := json.Unmarshal(out, &back); err != nil {
		t.Fatalf("回读失败：%v", err)
	}
	nodes := back["nodes"].([]any)
	first := nodes[0].(map[string]any)
	pos, ok := first["position"].(map[string]any)
	if !ok {
		t.Fatalf("规范化后坐标丢了：%s", out)
	}
	if pos["x"].(float64) != 40 || pos["y"].(float64) != 26 {
		t.Fatalf("规范化后坐标不对：%v", pos)
	}
	second := nodes[1].(map[string]any)
	if _, exists := second["position"]; exists {
		t.Fatalf("旧图节点不该被补出 position：%v", second)
	}
}

// TestNodeWidthRoundTrip 钉住"节点宽度是定义的正式字段"这件事
// （2026-10-12，真机反馈"手动拉缩节点长度"要能存下来）：
//
//   - 与 Position 同一条纪律：界面元数据、引擎不读，但保存时的重序列化
//     不许把它丢掉 —— 否则拖完宽一保存就打回原形；
//   - 旧图 / 没拖过的节点（width 缺席）序列化回去**不出现** width 键 ——
//     "没设过宽"与"宽为 0"是两件事，不能互相冒充（界面以 0 = 按内容自适应）。
func TestNodeWidthRoundTrip(t *testing.T) {
	raw := `{"nodes":[
		{"id":"n1","type":"start","title":"开始","width":320},
		{"id":"n2","type":"end","title":"结束"}
	],"edges":[["n1","n2"]]}`

	def, issues := ParseDefinition(raw)
	if def == nil {
		t.Fatalf("定义解析失败：%v", issues)
	}
	if def.Nodes[0].Width != 320 {
		t.Fatalf("带宽度定义的节点解析后 Width 不对：%d", def.Nodes[0].Width)
	}
	if def.Nodes[1].Width != 0 {
		t.Fatalf("没设宽的节点 Width 应为零值：%d", def.Nodes[1].Width)
	}

	out, err := json.Marshal(def)
	if err != nil {
		t.Fatalf("序列化失败：%v", err)
	}
	var back map[string]any
	if err := json.Unmarshal(out, &back); err != nil {
		t.Fatalf("回读失败：%v", err)
	}
	nodes := back["nodes"].([]any)
	first := nodes[0].(map[string]any)
	if w, ok := first["width"].(float64); !ok || w != 320 {
		t.Fatalf("规范化后宽度丢了或不对：%s", out)
	}
	second := nodes[1].(map[string]any)
	if _, exists := second["width"]; exists {
		t.Fatalf("没设宽的节点不该被补出 width 键：%v", second)
	}
}
