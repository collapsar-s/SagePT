package ratelimit

import (
	"errors"
	"testing"
	"time"
)

// fakeClock 把"等待"变成确定性的：睡多久，时钟就走多久，并记下每一拍。
type fakeClock struct {
	now   time.Time
	slept []time.Duration
}

func (c *fakeClock) Now() time.Time { return c.now }

func (c *fakeClock) Sleep(d time.Duration) {
	c.slept = append(c.slept, d)
	c.now = c.now.Add(d)
}

// 关闭限速 = nil 闸门，必须**当场放行、一次都不睡**。
func TestNilGateNeverWaits(t *testing.T) {
	var g *Gate
	if err := g.Wait(time.Second, Global()); err != nil {
		t.Fatalf("nil 闸门（不限速）应直接放行，实际 %v", err)
	}
}

// 有令牌 → 不睡；令牌用尽 → 按速率睡够再放行。
func TestGateWaitsExactlyUntilTokenRefills(t *testing.T) {
	g := NewGate(map[Level]Config{LevelGlobal: {Rate: 2, Burst: 1}})
	c := &fakeClock{now: time.Now()}
	g.SetClock(c.Now, c.Sleep)

	if err := g.Wait(time.Second, Global()); err != nil {
		t.Fatalf("首次应立刻放行，实际 %v", err)
	}
	if len(c.slept) != 0 {
		t.Fatalf("有令牌时不该睡，实际睡了 %d 拍", len(c.slept))
	}

	// 速率 2/s → 补一个令牌要 0.5 秒 = 100 拍 × 5ms
	if err := g.Wait(time.Second, Global()); err != nil {
		t.Fatalf("半秒后应放行，实际 %v", err)
	}
	if len(c.slept) != 100 {
		t.Fatalf("应恰好等 100 拍（0.5s ÷ 5ms），实际 %d 拍", len(c.slept))
	}
}

// ⚠️ 最关键的一条：**等不到就报错，绝不静默放行**。
// 传了没配置的层级 → 它永远不放行 → 必须报 ErrWaitExhausted。
// （若这里改成"放行"，漏配一层保护就毫无察觉 —— 与本包的 fail-closed 取向相反。）
func TestGateReportsExhaustionInsteadOfLettingThrough(t *testing.T) {
	g := NewGate(map[Level]Config{LevelGlobal: {Rate: 100, Burst: 100}})
	c := &fakeClock{now: time.Now()}
	g.SetClock(c.Now, c.Sleep)

	err := g.Wait(100*time.Millisecond, Check{Level: LevelTarget, Key: "10.0.0.1"})
	if !errors.Is(err, ErrWaitExhausted) {
		t.Fatalf("未配置的层级必须报 ErrWaitExhausted，实际 %v", err)
	}
	if len(c.slept) == 0 {
		t.Fatal("预算内应先睡够再报错，不能一次都不等就放弃")
	}
}

// 速率为 0 = 全禁（不是不限速）→ 必须报错，而不是当作"不限速"放过去。
// 这条钉的是"关闭限速只能用 nil 表达"这条约定。
func TestGateZeroRateIsBlockedNotUnlimited(t *testing.T) {
	g := NewGate(map[Level]Config{LevelGlobal: {Rate: 0, Burst: 5}})
	c := &fakeClock{now: time.Now()}
	g.SetClock(c.Now, c.Sleep)

	if err := g.Wait(50*time.Millisecond, Global()); !errors.Is(err, ErrWaitExhausted) {
		t.Fatalf("速率为 0 必须报错（那是全禁），实际 %v", err)
	}
}

// 预算耗尽的边界：必须先把手里的令牌用掉，之后才谈得上"等不到"。
// （令牌桶的突发额度最小是 1，所以"速率极低"不等于"第一次就等"——
//
//	第一版没先消耗令牌，断言当场变红，记在这里免得下一位再踩。）
func TestGateBudgetIsRespected(t *testing.T) {
	g := NewGate(map[Level]Config{LevelGlobal: {Rate: 0.001, Burst: 0}})
	c := &fakeClock{now: time.Now()}
	g.SetClock(c.Now, c.Sleep)

	if err := g.Wait(time.Second, Global()); err != nil {
		t.Fatalf("首次用的是突发额度，应立刻放行，实际 %v", err)
	}

	// 速率 0.001/s → 下一个令牌要 1000 秒，而预算只有 1 秒
	start := c.now
	if err := g.Wait(time.Second, Global()); !errors.Is(err, ErrWaitExhausted) {
		t.Fatalf("速率极低时应在预算用尽后报错，实际 %v", err)
	}
	if elapsed := c.now.Sub(start); elapsed < time.Second {
		t.Fatalf("等待时长不应短于预算，实际 %v", elapsed)
	}
}
