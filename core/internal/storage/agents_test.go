package storage

import (
	"context"
	"database/sql"
	"sort"
	"testing"

	"github.com/sagept/sagept/core/internal/agent"
	"github.com/sagept/sagept/core/internal/status"
)

// 智能体三张表的存储层用例（0024）。判据集中在三件事：
//  1. 写入前校验（缺目标 / 缺项目的运行写不进去 —— fail-closed）；
//  2. 运行状态机的 WHERE 守卫（先到的人赢、进度只在 running、续跑只接等待确认）；
//  3. 启动收尾（FailStaleAgentRuns：上次进程留下的运行不会永远挂在运行中）。
func TestAgentAndRunsPersistence(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	project := mustProject(t, s, "智能体项目")

	// withTx 把"要事务的 Tx 方法"包成一行调用（照 skills_test.go 的写法）。
	withTx := func(fn func(tx *sql.Tx) (int64, error)) (int64, error) {
		var m int64
		e := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			m2, e2 := fn(tx)
			m = m2
			return e2
		})
		return m, e
	}

	ag := NewAgentForProject(project.ID, "资产侦察", "目标：发现资产")
	if err := s.CreateAgent(ctx, ag); err != nil {
		t.Fatalf("建智能体失败: %v", err)
	}

	// 绑定整组替换：换一组后旧的不留、新的按序进。
	sk1 := NewSkill("技能-B", SkillCategoryRecon, "内置 portscan", presetLikeSchema(), SkillStatusEnabled)
	sk2 := NewSkill("技能-A", SkillCategoryQuery, "内置 httpx", presetLikeSchema(), SkillStatusEnabled)
	for _, sk := range []*SkillRow{&sk1, &sk2} {
		if err := s.CreateSkill(ctx, *sk); err != nil {
			t.Fatalf("建技能失败: %v", err)
		}
	}
	ag.SkillIDs = []string{sk1.ID, sk2.ID}
	if n, err := withTx(func(tx *sql.Tx) (int64, error) { return s.UpdateAgentTx(ctx, tx, ag) }); err != nil || n != 1 {
		t.Fatalf("更新智能体失败: n=%d err=%v", n, err)
	}
	got, gerr := s.GetAgent(ctx, ag.ID)
	// 读出按 skill_id 升序 —— 不能赌"后建技能的 UUID 一定更大"（那是随机数，
	// 赌了就是 50% 概率翻车的 flaky 断言）；断言"等于排序后的整组"即可。
	wantIDs := []string{sk1.ID, sk2.ID}
	sort.Strings(wantIDs)
	if gerr != nil || len(got.SkillIDs) != 2 ||
		got.SkillIDs[0] != wantIDs[0] || got.SkillIDs[1] != wantIDs[1] {
		t.Fatalf("绑定应整组替换且按技能 id 排序: got=%v want=%v err=%v", got.SkillIDs, wantIDs, gerr)
	}

	// 名字唯一约束：重名报 ALREADY_EXISTS（不是静默成功）。
	dup := NewAgentForProject(project.ID, "资产侦察", "目标")
	if status.As(s.CreateAgent(ctx, dup)).Code != status.CodeAlreadyExists {
		t.Fatalf("重名应 ALREADY_EXISTS")
	}

	// 写不进去的运行：缺项目（Agent 要动手建任务，任务必须挂项目）。
	noProject := NewAgentRun(ag.ID, "目标", "", 10, 20)
	if err := s.CreateRun(ctx, noProject); err == nil {
		t.Fatalf("缺项目的运行应写不进去")
	}

	run := NewAgentRun(ag.ID, "扫一遍", project.ID, 10, 20)
	if err := s.CreateRun(ctx, run); err != nil {
		t.Fatalf("建运行失败: %v", err)
	}

	// 进度落库只在 running：这是"半路崩了轨迹还在"的机制。
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.UpdateRunProgressTx(ctx, tx, run.ID, 1, `[{"name":"t"}]`, true)
	}); err != nil || n != 1 {
		t.Fatalf("进度应写入: n=%d err=%v", n, err)
	}
	cur, _ := s.GetRun(ctx, run.ID)
	if cur.Iterations != 1 || !cur.Untrusted || cur.ToolCalls == "" {
		t.Fatalf("进度应如实落库: %+v", cur)
	}

	// 续跑只接 waiting_confirmation：running 状态续不动。
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.ResumeRunTx(ctx, tx, run.ID, 20, 40)
	}); err != nil || n != 0 {
		t.Fatalf("running 续跑应 0 行: n=%d err=%v", n, err)
	}

	// 先到的人赢：aborted 落定后，迟到的终态写不进去（0 行）。
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.AbortRunTx(ctx, tx, run.ID)
	}); err != nil || n != 1 {
		t.Fatalf("中止应恰好 1 行: n=%d err=%v", n, err)
	}
	final := cur
	final.Status = agent.RunSucceeded
	final.FinishReason = "stop"
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.FinishRunTx(ctx, tx, final)
	}); err != nil || n != 0 {
		t.Fatalf("终态后的覆盖应 0 行: n=%d err=%v", n, err)
	}
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.ResumeRunTx(ctx, tx, run.ID, 20, 40)
	}); err != nil || n != 0 {
		t.Fatalf("终态后续跑应 0 行: n=%d err=%v", n, err)
	}
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.AbortRunTx(ctx, tx, run.ID)
	}); err != nil || n != 0 {
		t.Fatalf("终态后中止应 0 行: n=%d err=%v", n, err)
	}

	// 触顶 → 等待确认（FinishRunTx 允许从 running 进 waiting）→ 续跑抬上限。
	run2 := NewAgentRun(ag.ID, "目标二", project.ID, 10, 20)
	if err := s.CreateRun(ctx, run2); err != nil {
		t.Fatalf("建运行二失败: %v", err)
	}
	wait := run2
	wait.Status = agent.RunWaitingConfirmation
	wait.FinishReason = "iteration_limit"
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.FinishRunTx(ctx, tx, wait)
	}); err != nil || n != 1 {
		t.Fatalf("触顶应落 waiting_confirmation: n=%d err=%v", n, err)
	}
	if n, err := withTx(func(tx *sql.Tx) (int64, error) {
		return s.ResumeRunTx(ctx, tx, run2.ID, 20, 40)
	}); err != nil || n != 1 {
		t.Fatalf("等待确认的续跑应恰好 1 行: n=%d err=%v", n, err)
	}
	resumed, _ := s.GetRun(ctx, run2.ID)
	if resumed.Status != agent.RunRunning || resumed.MaxIterations != 20 ||
		resumed.MaxToolCalls != 40 || resumed.FinishReason != "" {
		t.Fatalf("续跑后应 running、清掉旧结论且两级上限都抬升（迭代 20 / 工具 40）: %+v", resumed)
	}

	// untrusted 跨轮判据（L3 的另一半）。
	if has, serr := s.AgentRunHasUntrusted(ctx, run.ID); serr != nil || !has {
		t.Fatalf("运行一应查到 untrusted: %v err=%v", has, serr)
	}
	if has, serr := s.AgentRunHasUntrusted(ctx, run2.ID); serr != nil || has {
		t.Fatalf("运行二没有 untrusted: %v err=%v", has, serr)
	}

	// 启动收尾：把没到终态的收成 failed（运行不会永远挂在运行中）。
	stale, serr := s.FailStaleAgentRuns(ctx)
	if serr != nil || stale != 1 {
		t.Fatalf("收尾应恰好 1 条，实际 n=%d err=%v", stale, serr)
	}
	after, _ := s.GetRun(ctx, run2.ID)
	if after.Status != agent.RunFailed {
		t.Fatalf("收尾后应是 failed: %+v", after)
	}
}

// presetLikeSchema 是测试用参数约定（带 additionalProperties: false 的合法 JSON）。
func presetLikeSchema() string {
	return `{"type":"object","properties":{"target":{"type":"string"}},` +
		`"required":["target"],"additionalProperties":false}`
}

// TestAgentLimitValidationRejectsZero —— 红线③的存储层单点强制：API 层的 0 在
// 服务端解析成默认后才落库，存储层看到 0 一定是绕过界面的直写（0 = 关掉刹车），
// 当场拒。与 0028 的 CHECK 约束同一句话的两道闸（应用层 + 数据库层）。
func TestAgentLimitValidationRejectsZero(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	project := mustProject(t, s, "校验项目")

	base := func(name string) AgentRow {
		ag := NewAgentForProject(project.ID, name, "目标：验证刹车校验")
		return ag
	}

	// 三格全默认：能建。
	if err := s.CreateAgent(ctx, base("默认三格")); err != nil {
		t.Fatalf("默认三格应可建: %v", err)
	}
	// 0 / 负数 = 关刹车：拒。
	zero := base("零步超时")
	zero.StepTimeoutSeconds = 0
	if err := s.CreateAgent(ctx, zero); err == nil {
		t.Fatalf("单步超时 0 必须被存储层拒绝（0 = 关掉刹车）")
	}
	neg := base("负整跑")
	neg.RunTimeoutSeconds = -1
	if err := s.CreateAgent(ctx, neg); err == nil {
		t.Fatalf("整跑超时负数必须被拒")
	}
	// 工具上限越界：拒（清单口径 1..100）。
	over := base("工具超上限")
	over.ToolCallLimit = MaxAgentToolCallLimit + 1
	if err := s.CreateAgent(ctx, over); err == nil {
		t.Fatalf("工具上限 %d 必须被拒", MaxAgentToolCallLimit+1)
	}
	under := base("工具零次")
	under.ToolCallLimit = 0
	if err := s.CreateAgent(ctx, under); err == nil {
		t.Fatalf("工具上限 0 必须被拒（0 次的智能体不能动手）")
	}
	// 边界内全部合法：1 / 100 / 上限秒数。
	edge := base("边界合法")
	edge.ToolCallLimit = MinAgentToolCallLimit
	edge.StepTimeoutSeconds = MaxAgentStepTimeoutSeconds
	edge.RunTimeoutSeconds = MaxAgentRunTimeoutSeconds
	if err := s.CreateAgent(ctx, edge); err != nil {
		t.Fatalf("边界值应合法: %v", err)
	}
	// 更新路径同闸：把合法行改出 0 也拒。
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, e := s.UpdateAgentTx(ctx, tx, func() AgentRow {
			ag := edge
			ag.StepTimeoutSeconds = 0
			return ag
		}())
		return e
	}); err == nil {
		t.Fatalf("更新把单步超时改成 0 也必须被拒")
	}
}

// 删除智能体（2026-10-26 所有者裁定）：主体与**它自己的**技能绑定一起删，
// 运行记录**一条都不动**；"还有几条没跑完"的判据从状态机派生。
func TestDeleteAgentClearsBindingsKeepsRunsAndCountsOpen(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	project := mustProject(t, s, "删除项目")
	withTx := func(fn func(tx *sql.Tx) (int64, error)) (int64, error) {
		var m int64
		e := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			m2, e2 := fn(tx)
			m = m2
			return e2
		})
		return m, e
	}

	sk := NewSkill("技能-删除用", SkillCategoryRecon, "内置 portscan", presetLikeSchema(), SkillStatusEnabled)
	if err := s.CreateSkill(ctx, sk); err != nil {
		t.Fatalf("建技能失败: %v", err)
	}
	ag := NewAgentForProject(project.ID, "待删的智能体", "目标：验证删除")
	ag.SkillIDs = []string{sk.ID}
	if err := s.CreateAgent(ctx, ag); err != nil {
		t.Fatalf("建智能体失败: %v", err)
	}

	// 两条运行：一条还在跑（running），一条已经跑完（succeeded）。
	running := NewAgentRun(ag.ID, "还没跑完", project.ID, 10, 20)
	if err := s.CreateRun(ctx, running); err != nil {
		t.Fatalf("建运行失败: %v", err)
	}
	done := NewAgentRun(ag.ID, "已经跑完", project.ID, 10, 20)
	if err := s.CreateRun(ctx, done); err != nil {
		t.Fatalf("建运行失败: %v", err)
	}
	final := done
	final.Status = agent.RunSucceeded
	final.FinishReason = "stop"
	if n, err := withTx(func(tx *sql.Tx) (int64, error) { return s.FinishRunTx(ctx, tx, final) }); err != nil || n != 1 {
		t.Fatalf("落终态失败: n=%d err=%v", n, err)
	}

	// 未结束的运行 = 1（running 那条；已跑完的不算）。
	// ⚠️ 判据必须**从状态机派生**：将来加一个中间态，这里要自动跟上。
	if n, serr := s.AgentOpenRunCount(ctx, ag.ID); serr != nil || n != 1 {
		t.Fatalf("未结束运行应 1 条: n=%d err=%v", n, serr)
	}

	// 删除：主体 1 行。
	if n, err := withTx(func(tx *sql.Tx) (int64, error) { return s.DeleteAgentTx(ctx, tx, ag.ID) }); err != nil || n != 1 {
		t.Fatalf("删除应 1 行: n=%d err=%v", n, err)
	}
	if _, gerr := s.GetAgent(ctx, ag.ID); gerr == nil || gerr.Code != status.CodeNotFound {
		t.Fatalf("删完应查不到（NOT_FOUND）: %v", gerr)
	}

	// 运行记录一条不少（删的是"以后不能用"，不是抹掉它干过什么）。
	if _, total, rerr := s.ListRuns(ctx, ag.ID, 10, 0); rerr != nil || total != 2 {
		t.Fatalf("运行记录应保留 2 条: total=%d err=%v", total, rerr)
	}

	// 它自己的绑定行必须跟着没了。直接读关联表（本包内可直接调私有读方法）——
	// ⚠️ 别用"按同一个 id 重建一条再读"来验：CreateAgent 本来就会先清绑定，
	// 那样即使残留也能被清掉，断言会**永远绿**（第一版就是这么写的，反向对照没咬红）。
	if ids, serr := s.agentSkillIDs(ctx, ag.ID); serr != nil || len(ids) != 0 {
		t.Fatalf("旧绑定行应随主体一起删掉: %v err=%v", ids, serr)
	}

	// 删不存在的：0 行（调用方据此报 NOT_FOUND，而不是"删好了"）。
	if n, err := withTx(func(tx *sql.Tx) (int64, error) { return s.DeleteAgentTx(ctx, tx, "nope") }); err != nil || n != 0 {
		t.Fatalf("删不存在应 0 行: n=%d err=%v", n, err)
	}
}
