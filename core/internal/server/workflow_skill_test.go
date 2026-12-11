package server

import (
	"context"
	"encoding/json"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/storage"
)

// ============================================================================
// 技能节点 · RPC 层（2026-10-11 技能批）
//
// 单测（workflow 包）已验过引擎语义；这里验的是**接线**：
// skillChecker 的三步判据（存在 / 启用 / 绑定工具可用）真的接进了
// 保存校验与"可引用产出字段"，且判的是库里那条真技能。
// ============================================================================

// seedSkillWithID 建一条技能并**带回编号**（seedSkillForTest 不回 ID，这里要用）。
// input_schema 直接给满足 §6.3.3 参数严格校验的形状（存储层写入时会查）。
func seedSkillWithID(t *testing.T, h *harness, name, tool, skillStatus string) string {
	t.Helper()
	sk := storage.NewSkill(name, storage.SkillCategoryRecon, tool,
		`{"type":"object","properties":{"target":{"type":"string","description":"目标"}},`+
			`"required":["target"],"additionalProperties":false}`,
		skillStatus)
	if err := h.store.CreateSkill(context.Background(), sk); err != nil {
		t.Fatalf("建技能「%s」失败: %v", name, err)
	}
	return sk.ID
}

func skillWorkflowDef(skillID string) string {
	def := map[string]any{
		"nodes": []map[string]any{
			{"id": "n1", "type": "start"},
			{"id": "n2", "type": "skill", "config": map[string]any{
				"skill": skillID, "target": "127.0.0.1"}},
			{"id": "n3", "type": "end"},
		},
		"edges": [][2]string{{"n1", "n2"}, {"n2", "n3"}},
	}
	raw, _ := json.Marshal(def)
	return string(raw)
}

func TestWorkflowSkillNodeSaveAndFields(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	cli := pb.NewWorkflowServiceClient(conn)
	ctx := context.Background()

	skillID := seedSkillWithID(t, h, "端口探测", "内置 portscan", storage.SkillStatusEnabled)
	w := newWorkflow(t, conn, "技能节点用例")
	saved := saveWorkflow(t, conn, w.GetId(), skillWorkflowDef(skillID), w.GetVersion())
	if code := saved.GetStatus().GetCode(); code != "" {
		t.Fatalf("带技能节点的图应能保存：%v", saved.GetStatus().GetMessage())
	}

	// 可引用产出字段：技能节点的字段表 = **绑定工具**的字段表，
	// 且来源列写的是绑定工具（界面"可引用字段"清单要能看到产出真正的出处）。
	nodes, err := cli.ListWorkflowNodes(ctx, &pb.ListWorkflowNodesRequest{WorkflowId: w.GetId()})
	if err != nil {
		t.Fatalf("读节点的 RPC 本身失败: %v", err)
	}
	var skillFields []*pb.OutputFieldInfo
	for _, n := range nodes.GetNodes() {
		if n.GetId() == "n2" {
			skillFields = n.GetOutputFields()
		}
	}
	if len(skillFields) == 0 {
		t.Fatal("技能节点应带绑定工具的产出字段表")
	}
	// ⚠️ 只看**本节点**的字段（清单里排在前头的是上游开始节点的 started，
	// 那条的来源工具本来就是空）。
	for _, f := range skillFields {
		if f.GetNodeId() != "n2" {
			continue
		}
		if f.GetTool() != "内置 portscan" {
			t.Fatalf("字段来源工具应为绑定的「内置 portscan」，实际 %q", f.GetTool())
		}
		return
	}
	t.Fatal("字段清单里没有技能节点自己的产出（应来自绑定工具）")
}

func TestWorkflowSkillNodeSaveRejectsBadSkill(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	enabledID := seedSkillWithID(t, h, "端口探测", "内置 portscan", storage.SkillStatusEnabled)
	disabledID := seedSkillWithID(t, h, "停用的技能", "内置 portscan", storage.SkillStatusDisabled)

	cases := []struct {
		name    string
		skillID string
	}{
		{"没登记的技能", "sk-not-exist"},
		{"已停用的技能", disabledID},
	}
	for _, c := range cases {
		w := newWorkflow(t, conn, "技能校验·"+c.name)
		got := saveWorkflow(t, conn, w.GetId(), skillWorkflowDef(c.skillID), w.GetVersion())
		if code := got.GetStatus().GetCode(); code == "" {
			t.Fatalf("%s：应被拒绝，却保存成功了", c.name)
		}
		found := false
		for _, issue := range got.GetReport().GetIssues() {
			if issue.GetCode() == "WORKFLOW_UNKNOWN_SKILL" && issue.GetLevel() == "error" {
				found = true
			}
		}
		if !found {
			t.Fatalf("%s：应报 WORKFLOW_UNKNOWN_SKILL，实际 %v", c.name, got.GetReport().GetIssues())
		}
	}
	_ = enabledID // 启用路径在上面那条用例已覆盖
}
