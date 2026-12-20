package workflow

import (
	"context"
	"testing"
)

func TestResumeExecutesOnlyTargetAndPreservesBranchDecision(t *testing.T) {
	def, issues := ParseDefinition(`{
	  "inputs":[],
	  "nodes":[
	    {"id":"s","type":"start"},
	    {"id":"c","type":"condition","config":{"expression":"{{input.flag}}"}},
	    {"id":"a","type":"transform","config":{"expression":"{{input.value}}"}},
	    {"id":"b","type":"transform","config":{"expression":"'wrong'"}},
	    {"id":"e","type":"end"}
	  ],
	  "edges":[["s","c"],["c","a","是"],["c","b","否"],["a","e"],["b","e"]]
	}`)
	if def == nil || len(issues) != 0 {
		t.Fatalf("定义解析失败: %v", issues)
	}
	st := NewRunState("resume", "", map[string]any{"flag": true, "value": "fresh"})
	reused := []NodeState{
		{NodeID: "s", Type: NodeStart, Title: "开始", Status: NodeSucceeded,
			Output: map[string]any{"started": true}, ResultOrigin: "reused"},
		{NodeID: "c", Type: NodeCondition, Title: "条件", Status: NodeSucceeded,
			Output: map[string]any{"matched": true}, ResultOrigin: "reused"},
		{NodeID: "b", Type: NodeTransform, Title: "错支", Status: NodeSkipped,
			Reason: "条件未走到", ResultOrigin: "reused"},
	}
	var started []string
	res := NewEngine(Deps{Options: Options{
		Resume: &ResumePlan{
			Execute: map[string]bool{"a": true, "e": true},
			Reused:  reused, PreviousByNode: map[string]string{"a": "c"},
		},
	}}).Run(context.Background(), def, st, Hooks{
		OnNodeStarted: func(ns NodeState) { started = append(started, ns.NodeID) },
	})
	if res.Status != RunSucceeded {
		t.Fatalf("续跑应成功，实际 %s: %s", res.Status, res.ErrText)
	}
	if len(started) != 2 || started[0] != "a" || started[1] != "e" {
		t.Fatalf("只应执行 a 与 e，实际 %v", started)
	}
	byID := map[string]NodeState{}
	for _, node := range res.Nodes {
		byID[node.NodeID] = node
	}
	if byID["b"].Status != NodeSkipped {
		t.Fatalf("未走到的分支必须保持跳过: %+v", byID["b"])
	}
	if byID["a"].ResultOrigin == "reused" {
		t.Fatal("本次重新执行的 a 不能标成沿用")
	}
}
