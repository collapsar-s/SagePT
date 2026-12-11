package storage

import (
	"context"
	"database/sql"
	"testing"

	"github.com/sagept/sagept/core/internal/status"
)

// validSkillSchema 一份满足设计 §6.3.3「参数严格校验」的参数约定。
const validSkillSchema = `{"type":"object","properties":{"target":{"type":"string"}},"additionalProperties":false}`

// 技能中心存储层的最短竖切：建 → 读 → 列 → 改状态 → 删，逐字段一致。
func TestSkillRoundTrip(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sk := NewSkill("端口探测", SkillCategoryRecon, "内置 portscan", validSkillSchema, SkillStatusEnabled)
	sk.Description = "对当前项目内的域名/IP 做常用端口探测"
	sk.TimeoutSeconds = 300
	if err := s.CreateSkill(ctx, sk); err != nil {
		t.Fatalf("建技能失败: %v", err)
	}

	got, serr := s.GetSkill(ctx, sk.ID)
	if serr != nil {
		t.Fatalf("读技能失败: %v", serr)
	}
	if got.Name != sk.Name || got.Category != SkillCategoryRecon || got.Tool != "内置 portscan" ||
		got.Status != SkillStatusEnabled || got.InputSchema != validSkillSchema ||
		got.TimeoutSeconds != 300 || got.MaxConcurrency != 1 || got.Version != "1.0.0" {
		t.Fatalf("技能回读不一致: %+v", got)
	}

	rows, total, serr := s.ListSkills(ctx, "", "", "", 0, 0)
	if serr != nil {
		t.Fatalf("列技能失败: %v", serr)
	}
	if total != 1 || len(rows) != 1 || rows[0].ID != sk.ID {
		t.Fatalf("应有 1 条技能，实际 total=%d rows=%d", total, len(rows))
	}

	// keyword 同时匹配技能名与绑定工具（"按绑定工具找能力"是真实用法）。
	for _, kw := range []string{"端口", "portscan"} {
		if _, n, _ := s.ListSkills(ctx, kw, "", "", 0, 0); n != 1 {
			t.Fatalf("关键字 %q 应命中 1 条，实际 %d", kw, n)
		}
	}
	if _, n, _ := s.ListSkills(ctx, "不存在的关键字", "", "", 0, 0); n != 0 {
		t.Fatalf("无关关键字应命中 0 条，实际 %d", n)
	}
}

// 技能名唯一：重名必须当场拒，而且理由是人话。
func TestSkillNameIsUnique(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	first := NewSkill("子域名收集", SkillCategoryRecon, "内置 subdomain", validSkillSchema, SkillStatusEnabled)
	if err := s.CreateSkill(ctx, first); err != nil {
		t.Fatalf("建第一个技能失败: %v", err)
	}
	dup := NewSkill("子域名收集", SkillCategoryRecon, "内置 dnsx", validSkillSchema, SkillStatusEnabled)
	err := s.CreateSkill(ctx, dup)
	if err == nil {
		t.Fatal("重名技能应被拒，实际写进去了")
	}
	if se := status.As(err); se == nil || se.Code != status.CodeAlreadyExists {
		t.Fatalf("重名应报 ALREADY_EXISTS，实际 %v", err)
	}
}

// 参数约定必须带 additionalProperties: false（设计 §6.3.3）—— 三种坏形状都要拦。
func TestSkillInputSchemaStrictness(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	bad := map[string]string{
		"空":                           "",
		"不是 JSON":                     "{不是 json",
		"没有 additionalProperties":     `{"type":"object","properties":{"a":{"type":"string"}}}`,
		"additionalProperties 为 true": `{"type":"object","additionalProperties":true}`,
	}
	for label, schema := range bad {
		sk := NewSkill("坏参数技能-"+label, SkillCategoryRecon, "内置 portscan", schema, SkillStatusEnabled)
		if err := s.CreateSkill(ctx, sk); err == nil {
			t.Fatalf("%s 的参数约定应被拒，实际写进去了", label)
		}
	}

	good := NewSkill("好参数技能", SkillCategoryRecon, "内置 portscan", validSkillSchema, SkillStatusEnabled)
	if err := s.CreateSkill(ctx, good); err != nil {
		t.Fatalf("合法参数约定不该被拒: %v", err)
	}
}

// 分类 / 状态必须落在枚举内：写错当场拒，而不是静静写进去。
func TestSkillCategoryAndStatusValidated(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	badCat := NewSkill("分类错", "不存在的分类", "内置 portscan", validSkillSchema, SkillStatusEnabled)
	if err := s.CreateSkill(ctx, badCat); err == nil {
		t.Fatal("未知分类应被拒")
	}
	badStatus := NewSkill("状态错", SkillCategoryRecon, "内置 portscan", validSkillSchema, "开着的")
	if err := s.CreateSkill(ctx, badStatus); err == nil {
		t.Fatal("未知状态应被拒")
	}
	noTool := NewSkill("没绑工具", SkillCategoryRecon, "  ", validSkillSchema, SkillStatusEnabled)
	if err := s.CreateSkill(ctx, noTool); err == nil {
		t.Fatal("没绑工具的技能应被拒")
	}
}

// 生效链路的核心判据：**只有已启用的技能会被列出来**。
//
// 停用的技能不该出现在"AI 这一轮能用哪些能力"的取数里 ——
// 这正是"关了就真不能调"的第一半（另一半是核心侧按同一份清单拒绝）。
func TestListEnabledSkillsExcludesDisabled(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	on := NewSkill("开着的", SkillCategoryRecon, "内置 portscan", validSkillSchema, SkillStatusEnabled)
	off := NewSkill("关掉的", SkillCategoryRecon, "内置 portscan", validSkillSchema, SkillStatusDisabled)
	for _, sk := range []SkillRow{on, off} {
		if err := s.CreateSkill(ctx, sk); err != nil {
			t.Fatalf("建技能失败: %v", err)
		}
	}

	enabled, serr := s.ListEnabledSkills(ctx)
	if serr != nil {
		t.Fatalf("列已启用技能失败: %v", serr)
	}
	if len(enabled) != 1 || enabled[0].ID != on.ID {
		t.Fatalf("只应列出 1 条已启用技能（%s），实际 %+v", on.Name, enabled)
	}

	// 停用后必须从清单里消失 —— 这是"假开关"与"真开关"的分界。
	var n int64
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		n, e = s.SetSkillStatusTx(ctx, tx, on.ID, SkillStatusDisabled)
		return e
	}); err != nil || n != 1 {
		t.Fatalf("停用失败: n=%d err=%v", n, err)
	}
	enabled, _ = s.ListEnabledSkills(ctx)
	if len(enabled) != 0 {
		t.Fatalf("停用后清单应为空，实际 %d 条", len(enabled))
	}

	// 统计卡要给出全部状态键（某档为 0 也要有一格，否则看着像坏了）。
	counts, serr := s.CountSkillsByStatus(ctx)
	if serr != nil {
		t.Fatalf("统计技能状态失败: %v", serr)
	}
	for _, st := range SkillStatuses() {
		if _, ok := counts[st]; !ok {
			t.Fatalf("统计缺少状态键 %s: %+v", st, counts)
		}
	}
	if counts[SkillStatusEnabled] != 0 || counts[SkillStatusDisabled] != 2 {
		t.Fatalf("状态统计不符: %+v", counts)
	}
}

// 删除：删掉返回 1，再删返回 0（0 = 不存在，调用方据此报 NOT_FOUND，
// 而不是"删除成功"）；读不存在的技能报 NOT_FOUND 而不是"共 0 条"。
func TestSkillDeleteAndNotFound(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sk := NewSkill("待删技能", SkillCategoryOutput, "内置 portscan", validSkillSchema, SkillStatusEnabled)
	if err := s.CreateSkill(ctx, sk); err != nil {
		t.Fatalf("建技能失败: %v", err)
	}
	var n int64
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		n, e = s.DeleteSkillTx(ctx, tx, sk.ID)
		return e
	}); err != nil || n != 1 {
		t.Fatalf("删除应影响 1 行，实际 n=%d err=%v", n, err)
	}
	var n2 int64
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var e error
		n2, e = s.DeleteSkillTx(ctx, tx, sk.ID)
		return e
	}); err != nil || n2 != 0 {
		t.Fatalf("重复删除应影响 0 行，实际 n=%d err=%v", n2, err)
	}
	if _, serr := s.GetSkill(ctx, sk.ID); serr == nil || serr.Code != "NOT_FOUND" {
		t.Fatalf("读不存在的技能应报 NOT_FOUND，实际 %v", serr)
	}
}

// 筛选项写错要当场拒 —— 静默返回空列表会让使用者以为"真的没有"。
func TestSkillFilterRejectsUnknownValues(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	if _, _, serr := s.ListSkills(ctx, "", "不存在的分类", "", 0, 0); serr == nil {
		t.Fatal("未知分类应被拒")
	}
	if _, _, serr := s.ListSkills(ctx, "", "", "不存在的状态", 0, 0); serr == nil {
		t.Fatal("未知状态应被拒")
	}
	if _, _, serr := s.ListSkills(ctx, "", SkillCategoryRecon, SkillStatusEnabled, 0, 0); serr != nil {
		t.Fatalf("合法筛选不该被拒: %v", serr)
	}
}
