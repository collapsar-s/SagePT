package server

import (
	"context"
	"database/sql"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/storage"
	"github.com/sagept/sagept/core/internal/tools"
)

// 预置清单本身必须自洽 —— 它随二进制发布，写错一条的后果是
// "使用者点了导入、界面上少了一条，而他不知道为什么"。
func TestPresetSkillListIsSelfConsistent(t *testing.T) {
	list, err := LoadPresetSkills()
	if err != nil {
		t.Fatalf("预置清单不合法: %v", err)
	}
	if len(list) == 0 {
		t.Fatal("预置清单是空的 —— 那「开箱可用」就是句空话")
	}

	covered := make(map[string]bool, len(list))
	for _, ps := range list {
		spec, _, v := tools.Resolve("", ps.Tool)
		if v != tools.VerdictOK {
			t.Errorf("「%s」绑的工具 %q 解析不了", ps.Name, ps.Tool)
			continue
		}
		// 预置只放**开箱安全**的能力（2026-09-28 裁定）：破坏性工具要用的自己建一条
		// （建出来默认停用，还要再手动打开一次）。
		if spec.RiskLevel == tools.RiskDestructive {
			t.Errorf("「%s」绑的是破坏性工具 %s —— 预置清单里不该有它", ps.Name, spec.DisplayName)
		}
		// 没有模型侧调用名 = 模型叫不出它，而失败方式是**静默的**。
		if spec.AIAlias == "" {
			t.Errorf("「%s」绑的工具没有 AIAlias，模型叫不出这个名字", ps.Name)
		}
		if ps.Description == "" {
			t.Errorf("「%s」没有说明 —— 界面上那一列会空着", ps.Name)
		}
		covered[spec.Name] = true
	}

	// 每个非破坏性内置工具都该有一条预置技能：少一条 = 开箱就少一项能力。
	// （加了新工具却忘了加预置，这条会红 —— 那正是要提醒的事。）
	// ⚠️ 豁免 `KindHTTPRequest`（内置 httpreq）：**不再是因为带不了参数** ——
	// tool.invoke 已全参数化（2026-10-26，InvokeConfigKeys 放行
	// method/headers/body），自建技能绑定它即可带全参数调用。
	// 仍不预置的原因是**种子契约**：预置只装一次（settings 落标记），
	// 现在加预置只对全新数据根生效、老数据根永远吃不到 —— 同一平台两种
	// 开箱形态比"少一条预置"更糟。要放开得连"补装机制"一起做（待所有者裁定）。
	for _, spec := range tools.List() {
		if spec.RiskLevel == tools.RiskDestructive {
			continue
		}
		if spec.Kind == tools.KindHTTPRequest {
			continue
		}
		if !covered[spec.Name] {
			t.Errorf("内置工具 %s 没有对应的预置技能 —— 「开箱可用」就少了一项", spec.Name)
		}
	}

	// 参数约定与工具那一份是**同一份**：技能能填的参数不该比它绑的工具接受的更多，
	// 写第二份必然分叉（而模型会照着旧的那份填）。
	if got := presetSkillInputSchema(); got != string(tools.AIToolParameters()) {
		t.Errorf("预置技能的参数约定应与工具那一份逐字一致，实际 %q", got)
	}
	if serr := storage.ValidateSkillInputSchema(presetSkillInputSchema()); serr != nil {
		t.Errorf("预置技能的参数约定不合法: %s", serr.Message)
	}
}

// 导入预置：第一次装齐、第二次全跳过（幂等）；装完每条都带得出派生字段。
func TestImportPresetSkillsIsIdempotent(t *testing.T) {
	h := newHarness(t)
	conn := dialWithToken(t, h.addr)
	ctx := context.Background()
	cli := pb.NewSkillServiceClient(conn)

	first, err := cli.ImportPresetSkills(ctx, &pb.ImportPresetSkillsRequest{})
	if err != nil {
		t.Fatalf("ImportPresetSkills 失败: %v", err)
	}
	if code := first.GetStatus().GetCode(); code != "" {
		t.Fatalf("导入预置返回错误 [%s] %s", code, first.GetStatus().GetMessage())
	}
	if len(first.GetFailed()) != 0 {
		t.Fatalf("预置不该有装不进去的: %v", first.GetFailed())
	}
	if first.GetTotal() == 0 || first.GetInstalled() != first.GetTotal() || first.GetSkipped() != 0 {
		t.Fatalf("首次导入应装齐：total=%d installed=%d skipped=%d",
			first.GetTotal(), first.GetInstalled(), first.GetSkipped())
	}

	// 再点一次：全跳过。**不覆盖**使用者改过的那条，也不报错。
	second, err := cli.ImportPresetSkills(ctx, &pb.ImportPresetSkillsRequest{})
	if err != nil {
		t.Fatalf("重复导入的 RPC 失败: %v", err)
	}
	if second.GetInstalled() != 0 || second.GetSkipped() != second.GetTotal() {
		t.Fatalf("重复导入应全部跳过：installed=%d skipped=%d total=%d",
			second.GetInstalled(), second.GetSkipped(), second.GetTotal())
	}

	// 列表：条数 = 预置条数；每条都能算得出派生字段（界面靠它们显示风险级别）。
	listed, err := cli.ListSkills(ctx, &pb.ListSkillsRequest{})
	if err != nil {
		t.Fatalf("ListSkills 失败: %v", err)
	}
	if int(listed.GetPage().GetTotal()) != int(first.GetTotal()) {
		t.Fatalf("列表条数应等于预置条数 %d，实际 %d", first.GetTotal(), listed.GetPage().GetTotal())
	}
	for _, sk := range listed.GetSkills() {
		if !sk.GetToolResolved() || sk.GetRiskLevel() == "" {
			t.Errorf("「%s」的派生字段没算出来: resolved=%v risk=%q",
				sk.GetName(), sk.GetToolResolved(), sk.GetRiskLevel())
		}
		// 预置只放非破坏性工具，所以每一条都该是**默认启用**的
		// （破坏性那条默认停用，而它不在预置里）。
		if sk.GetStatus() != storage.SkillStatusEnabled {
			t.Errorf("预置技能应默认启用，「%s」实际 %q", sk.GetName(), sk.GetStatus())
		}
	}

	// 每条预置都走了审计三段式（写入与留痕同时成立，红线 R-3）。
	_, total, qerr := h.auditLg.QueryRecords(ctx,
		audit.QueryFilter{EventType: "skill_created_intent", Limit: 100})
	if qerr != nil {
		t.Fatalf("查审计记录失败: %v", qerr)
	}
	if total < int64(first.GetTotal()) {
		t.Fatalf("每条预置都该留 intent 记录：应有 %d 条，实际 %d", first.GetTotal(), total)
	}
	verify, verr := h.auditLg.VerifyChain(ctx, 1)
	if verr != nil {
		t.Fatalf("校验审计链失败: %v", verr)
	}
	if verify.State != audit.StateValid {
		t.Fatalf("审计链应保持完整，实际 %s（%s）", verify.State, verify.Detail)
	}
}

// 首次启动装一次；之后**永不再装** —— 包括使用者把预置技能删掉之后。
//
// 这是"删掉是使用者的决定，不是数据丢了"与审计自愈那种"补回没发生的事"
// 的分界线：预置只在"从没装过"时补，不负责把删掉的东西变回来。
func TestSeedPresetSkillsRunsOnceAndNeverReseeds(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()

	n, serr := SeedPresetSkills(ctx, h.deps)
	if serr != nil {
		t.Fatalf("首次装预置失败: %s", serr.Message)
	}
	if n == 0 {
		t.Fatal("首次应装入预置技能（空表 = AI 一个工具都拿不到）")
	}
	// 标记已落：再调一次不该再装。
	if n2, serr := SeedPresetSkills(ctx, h.deps); serr != nil || n2 != 0 {
		t.Fatalf("第二次不该再装，实际 n=%d err=%v", n2, serr)
	}

	// 使用者删掉一条 —— 下次启动也不该把它塞回来。
	rows, _, lerr := h.store.ListSkills(ctx, "", "", "", 100, 0)
	if lerr != nil {
		t.Fatalf("列技能失败: %s", lerr.Message)
	}
	if len(rows) == 0 {
		t.Fatal("刚装完应该有技能")
	}
	if werr := h.store.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := h.store.DeleteSkillTx(ctx, tx, rows[0].ID)
		return e
	}); werr != nil {
		t.Fatalf("删技能失败: %v", werr)
	}
	if n3, serr := SeedPresetSkills(ctx, h.deps); serr != nil || n3 != 0 {
		t.Fatalf("删掉之后不该被塞回来，实际 n=%d err=%v", n3, serr)
	}
	after, _, _ := h.store.ListSkills(ctx, "", "", "", 100, 0)
	if len(after) != len(rows)-1 {
		t.Fatalf("删除的结果应保持（%d → %d），实际 %d", len(rows), len(rows)-1, len(after))
	}
}
