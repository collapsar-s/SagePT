package server

import (
	"context"
	"testing"

	"google.golang.org/grpc"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/tools"
)

const goodSkillSchema = `{"type":"object","properties":{"target":{"type":"string"}},"additionalProperties":false}`

func upsertSkill(t *testing.T, conn *grpc.ClientConn, req *pb.UpsertSkillRequest) *pb.UpsertSkillResponse {
	t.Helper()
	resp, err := pb.NewSkillServiceClient(conn).UpsertSkill(context.Background(), req)
	if err != nil {
		t.Fatalf("UpsertSkill 的 RPC 本身失败: %v", err)
	}
	return resp
}

// 技能中心的竖切最短路（服务层）：建 → 列 → 改 → 启停 → 删，并核审计链。
//
// 验的是**接线**（服务注册没注册、Status 填没填、派生字段算没算）——
// 这三件事出错的表现都是"界面上一片空白"，包内单测抓不到。
func TestSkillLifecycleOverRPC(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewSkillServiceClient(conn)

	// ① 新建：绑"内置 portscan"（low），初始状态应为**启用**。
	created := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name:           "端口探测",
		Category:       "recon",
		Description:    "对当前项目内的目标做常用端口探测",
		Tool:           tools.BuiltinPortScan,
		InputSchema:    goodSkillSchema,
		TimeoutSeconds: 300,
	})
	if code := created.GetStatus().GetCode(); code != "" {
		t.Fatalf("新建技能返回错误 [%s] %s", code, created.GetStatus().GetMessage())
	}
	if !created.GetCreated() {
		t.Fatal("新建应报 created=true")
	}
	sk := created.GetSkill()
	if sk.GetStatus() != "enabled" {
		t.Fatalf("low 风险工具的技能初始应启用，实际 %q", sk.GetStatus())
	}
	if sk.GetId() == "" {
		t.Fatal("id 必须由核心生成（调用方给不了 id）")
	}
	// 派生字段：风险级别 / 工具显示名 / 工具可用性都从工具注册表算。
	if sk.GetRiskLevel() != tools.RiskLow {
		t.Fatalf("风险级别应派生为 low，实际 %q", sk.GetRiskLevel())
	}
	if !sk.GetToolResolved() || sk.GetToolDisplayName() == "" {
		t.Fatalf("绑定的是已登记内置工具，应解析得到显示名，实际 resolved=%v name=%q",
			sk.GetToolResolved(), sk.GetToolDisplayName())
	}
	// 产出结构同样是派生：直接来自工具的产出字段表（技能这边不存第二份）。
	if len(sk.GetOutputSchema()) == 0 {
		t.Fatal("绑定已登记工具的技能应派生得到产出结构（复用工具那份字段表）")
	}
	for _, f := range sk.GetOutputSchema() {
		if f.GetField() == "" || f.GetType() == "" {
			t.Fatalf("产出结构每栏都要有字段名与类型，实际 %+v", f)
		}
	}

	// ② 列：分类 / 状态过滤都生效。
	list, err := cli.ListSkills(ctx, &pb.ListSkillsRequest{})
	if err != nil {
		t.Fatalf("ListSkills 失败: %v", err)
	}
	if list.GetPage().GetTotal() != 1 || len(list.GetSkills()) != 1 {
		t.Fatalf("应有 1 条技能，实际 total=%d len=%d", list.GetPage().GetTotal(), len(list.GetSkills()))
	}
	byCat, _ := cli.ListSkills(ctx, &pb.ListSkillsRequest{Category: "recon"})
	if len(byCat.GetSkills()) != 1 {
		t.Fatal("按分类筛选应命中 1 条")
	}
	// 未知分类必须被拒 —— 静默返回空列表会让使用者以为"真的没有"。
	badCat, _ := cli.ListSkills(ctx, &pb.ListSkillsRequest{Category: "不存在的分类"})
	if badCat.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("未知分类应报 INVALID_ARGUMENT，实际 %q", badCat.GetStatus().GetCode())
	}

	// ③ 改：编辑**不许碰开关** —— 先停用，再改描述，状态必须还是停用。
	off, err := cli.SetSkillEnabled(ctx, &pb.SetSkillEnabledRequest{Id: sk.GetId(), Enabled: false})
	if err != nil {
		t.Fatalf("SetSkillEnabled 失败: %v", err)
	}
	if off.GetSkill().GetStatus() != "disabled" {
		t.Fatalf("停用后应返回 disabled，实际 %q", off.GetSkill().GetStatus())
	}
	updated := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Id: sk.GetId(), Name: "端口探测（常用）", Category: "recon",
		Tool: tools.BuiltinPortScan, InputSchema: goodSkillSchema,
	})
	if updated.GetStatus().GetCode() != "" {
		t.Fatalf("更新技能返回错误 [%s] %s", updated.GetStatus().GetCode(), updated.GetStatus().GetMessage())
	}
	if updated.GetCreated() {
		t.Fatal("带 id 的更新应报 created=false")
	}
	if got := updated.GetSkill().GetStatus(); got != "disabled" {
		t.Fatalf("编辑不得改变开关状态（启停是另一条路），实际 %q", got)
	}

	// ④ 删：报出删掉的那条名字；再删报 NOT_FOUND（不是"删除成功"）。
	del, err := cli.DeleteSkill(ctx, &pb.DeleteSkillRequest{Id: sk.GetId()})
	if err != nil {
		t.Fatalf("DeleteSkill 失败: %v", err)
	}
	if del.GetStatus().GetCode() != "" || del.GetName() != "端口探测（常用）" {
		t.Fatalf("删除应报出删掉的那条名字，实际 [%s] name=%q", del.GetStatus().GetCode(), del.GetName())
	}
	again, _ := cli.DeleteSkill(ctx, &pb.DeleteSkillRequest{Id: sk.GetId()})
	if again.GetStatus().GetCode() != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("重复删除应报 PROJECT_OBJECT_NOT_FOUND（当前项目内不存在），实际 %q",
			again.GetStatus().GetCode())
	}

	// ⑤ 审计链：四条写路径各一组 intent，链仍然有效。
	for _, et := range []string{
		"skill_created_intent", "skill_status_changed_intent",
		"skill_updated_intent", "skill_deleted_intent",
	} {
		recs, total, qerr := h.auditLg.QueryRecords(ctx, audit.QueryFilter{EventType: et, Limit: 10})
		if qerr != nil {
			t.Fatalf("查审计记录失败: %v", qerr)
		}
		if total < 1 || len(recs) == 0 {
			t.Fatalf("审计链里应有 %s 记录，实际 %d 条", et, total)
		}
	}
	verify, verr := h.auditLg.VerifyChain(ctx, 1)
	if verr != nil {
		t.Fatalf("校验审计链失败: %v", verr)
	}
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应保持完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 绑定一个**不存在的工具**必须当场拒 —— 否则造出来的是一个永远跑不起来的技能。
func TestSkillRejectsUnresolvableTool(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name: "没绑到工具", Category: "recon",
		Tool: "不存在的工具", InputSchema: goodSkillSchema,
	})
	if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("绑定不存在的工具应报 INVALID_ARGUMENT，实际 %q", resp.GetStatus().GetCode())
	}
	if resp.GetStatus().GetMessage() == "" {
		t.Fatal("拒绝理由必须是人话（要告诉使用者想做什么才被拒）")
	}
}

// 参数约定必须带 additionalProperties: false（设计 §6.3.3 参数严格校验）。
func TestSkillRejectsLooseInputSchema(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name: "参数没关门", Category: "recon", Tool: tools.BuiltinPortScan,
		InputSchema: `{"type":"object","properties":{"target":{"type":"string"}}}`,
	})
	if resp.GetStatus().GetCode() != "INVALID_ARGUMENT" {
		t.Fatalf("缺 additionalProperties 应报 INVALID_ARGUMENT，实际 %q", resp.GetStatus().GetCode())
	}
}

// destructive 工具的技能**默认停用**（§7.3.8 派生表）：一键全勾时危险的那些不在里面。
func TestSkillHighRiskToolDefaultsDisabled(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name: "全端口扫描技能", Category: "recon",
		Tool: tools.FullPortScan, InputSchema: goodSkillSchema,
	})
	if resp.GetStatus().GetCode() != "" {
		t.Fatalf("新建返回错误 [%s] %s", resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	if resp.GetSkill().GetRiskLevel() != tools.RiskDestructive {
		t.Fatalf("风险级别应派生为 destructive，实际 %q", resp.GetSkill().GetRiskLevel())
	}
	if resp.GetSkill().GetStatus() != "disabled" {
		t.Fatalf("destructive 技能应默认停用，实际 %q", resp.GetSkill().GetStatus())
	}
}

// 用**模型侧别名**绑定也应落到同一个落库代号（解析入口认别名，不产生第二条记录）。
func TestSkillBindingByAliasNormalizesToStoredName(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)

	resp := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name: "用别名绑", Category: "recon", Tool: "port_scan", InputSchema: goodSkillSchema,
	})
	if resp.GetStatus().GetCode() != "" {
		t.Fatalf("用别名绑定应成功，实际 [%s] %s", resp.GetStatus().GetCode(), resp.GetStatus().GetMessage())
	}
	if got := resp.GetSkill().GetTool(); got != tools.BuiltinPortScan {
		t.Fatalf("别名应归一成落库代号 %q，实际 %q", tools.BuiltinPortScan, got)
	}
}

// 幂等：把已经是该状态的技能再设一次，**不写一条"改了但其实没变"的审计**。
func TestSkillSetEnabledIsIdempotent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewSkillServiceClient(conn)

	created := upsertSkill(t, conn, &pb.UpsertSkillRequest{
		Name: "已经是启用", Category: "recon", Tool: tools.BuiltinPortScan, InputSchema: goodSkillSchema,
	})
	id := created.GetSkill().GetId()
	if _, err := cli.SetSkillEnabled(ctx, &pb.SetSkillEnabledRequest{Id: id, Enabled: true}); err != nil {
		t.Fatalf("SetSkillEnabled 失败: %v", err)
	}
	recs, total, qerr := h.auditLg.QueryRecords(ctx,
		audit.QueryFilter{EventType: "skill_status_changed_intent", Limit: 10})
	if qerr != nil {
		t.Fatalf("查审计记录失败: %v", qerr)
	}
	if total != 0 || len(recs) != 0 {
		t.Fatalf("状态没变不该写审计记录，实际 %d 条", total)
	}
}
