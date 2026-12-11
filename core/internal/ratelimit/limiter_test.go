package ratelimit

import (
	"testing"
	"time"
)

func TestBucketAllowsUpToBurstThenRefuses(t *testing.T) {
	r := New(map[Level]Config{
		LevelTarget: {Rate: 1, Burst: 3},
	})
	now := time.Now()
	r.SetNow(func() time.Time { return now })

	for i := 0; i < 3; i++ {
		if !r.Allow(LevelTarget, "10.0.0.1") {
			t.Fatalf("第 %d 次应在突发额度内放行", i+1)
		}
	}
	if r.Allow(LevelTarget, "10.0.0.1") {
		t.Fatal("超出突发额度必须拒绝")
	}

	// 推进 1 秒 → 按速率 1/s 补充 1 个令牌
	now = now.Add(time.Second)
	if !r.Allow(LevelTarget, "10.0.0.1") {
		t.Fatal("经过一个速率周期后应恢复放行")
	}
}

// 不同键各自独立计数（对同一个目标限速，不该拖累别的目标）。
func TestBucketsAreIsolatedByKey(t *testing.T) {
	r := New(map[Level]Config{LevelTarget: {Rate: 1, Burst: 1}})
	now := time.Now()
	r.SetNow(func() time.Time { return now })

	if !r.Allow(LevelTarget, "a") {
		t.Fatal("a 首次应放行")
	}
	if !r.Allow(LevelTarget, "b") {
		t.Fatal("b 首次应放行 —— 目标级限速必须按键隔离")
	}
	if r.Allow(LevelTarget, "a") {
		t.Fatal("a 已用尽额度，应拒绝")
	}
}

// 没配这一层 = 不放行。漏配一层就少一层保护，默认放行会让漏配毫无察觉。
func TestUnconfiguredLevelDenies(t *testing.T) {
	r := New(map[Level]Config{LevelGlobal: {Rate: 10, Burst: 10}})
	if r.Allow(LevelModel, "gpt") {
		t.Fatal("未配置的层级必须拒绝，而不是无限放行")
	}
}

// 速率为 0 = 全禁，不是"不限速"。
func TestZeroRateMeansBlocked(t *testing.T) {
	r := New(map[Level]Config{LevelGlobal: {Rate: 0, Burst: 5}})
	if r.Allow(LevelGlobal, "") {
		t.Fatal("速率为 0 表示禁用该层，不是不限速")
	}
}

func TestAllowAllReturnsFirstBlockingLevel(t *testing.T) {
	r := New(map[Level]Config{
		LevelTask:   {Rate: 100, Burst: 100},
		LevelTarget: {Rate: 1, Burst: 1},
	})
	now := time.Now()
	r.SetNow(func() time.Time { return now })

	checks := []Check{
		{Level: LevelTask, Key: "t1"},
		{Level: LevelTarget, Key: "10.0.0.1"},
	}
	if lvl, ok := r.AllowAll(checks); !ok {
		t.Fatalf("首次应全部放行，实际被 %s 拦住", lvl)
	}
	lvl, ok := r.AllowAll(checks)
	if ok {
		t.Fatal("第二次应被目标级限速拦住")
	}
	if lvl != LevelTarget {
		t.Fatalf("应报告是 L2 目标级拦住，实际 %s", lvl)
	}
}
