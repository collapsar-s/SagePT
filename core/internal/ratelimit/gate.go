package ratelimit

import (
	"errors"
	"time"
)

// Gate 是执行链上的「限速闸门」—— 把层级检查包成一次**可阻塞的等待**。
//
// ## 与 Registry 的分工（两者不可互相替代）
//
//   - `Registry.Allow` 是**非阻塞**判定：放行 / 不放行，问一次就出结论；
//   - `Gate.Wait` 是**阻塞**等待：等不到就睡一会儿再问，直到放行或预算用尽。
//
// 扫描执行链必须用后者。理由是一条实测过的教训：在扫描路径上，
// "被限速拒绝"会被上层误读成**目标的结果**（端口无响应 / 路径不存在），
// 于是"本机自己踩了刹车"被伪造成"目标的状态"—— 那是假数据，
// 比"没做限速"更糟。所以限速在扫描链上的唯一正确形态是**等**。
//
// ## ⚠️ nil Gate = 不限速
//
// `(*Gate)(nil).Wait(...)` 直接返回 nil。**"关闭限速"用 nil 表达，不许用 rate=0** ——
// 本包里 `rate <= 0` 的语义是**全禁**（见 limiter.go 的 `allowAt`），
// 两者含义正好相反，混用会把"使用者关掉了限速"变成"全平台卡死发不出包"。
type Gate struct {
	reg   *Registry
	now   func() time.Time
	sleep func(time.Duration)
}

// waitPoll 是闸门两次询问之间的间隔。
//
// 取值的取舍：太小 → 多个并发等待者空转抢锁（端口扫描有 8 个 worker）；
// 太大 → 低速档位下放行被拖到下一拍。5ms 在两者之间，且远小于
// 任何"有意义"的速率周期（1/s 时是 2% 的误差）。
const waitPoll = 5 * time.Millisecond

// ErrWaitExhausted 表示等待超过了调用方给的预算仍未放行。
//
// 出现它只有两种可能，两种都该**报错而不是默许放行**：
//  1. 速率配置低到不合理（例如"每 5 分钟 1 次"，而预算只有 60 秒）；
//  2. 调用方检查了一个**没有被配置**的层级 —— `Allow` 对未配置的层一律拒绝
//     （刻意取严的一侧：漏配一层就少一层保护）。
var ErrWaitExhausted = errors.New("限速等待超过预算")

// NewGate 构造闸门。configs 的语义与 `New` 完全一致（只配置真正要管的层）。
func NewGate(configs map[Level]Config) *Gate {
	return &Gate{
		reg:   New(configs),
		now:   time.Now,
		sleep: time.Sleep,
	}
}

// Wait 阻塞到 `checks` 全部放行；超过 budget 仍未放行则返回 ErrWaitExhausted。
//
// checks 的语义与 `AllowAll` 一致：**从左到右**依次检查，任一不放行就继续等。
// ⚠️ 只许传**已经配置过**的层级 —— 传了没配的层，它会永远不放行（见 ErrWaitExhausted）。
//
// nil 闸门（= 不限速）直接返回 nil，不睡、不检查。
func (g *Gate) Wait(budget time.Duration, checks ...Check) error {
	if g == nil {
		return nil
	}
	deadline := g.now().Add(budget)
	for {
		if _, ok := g.reg.AllowAll(checks); ok {
			return nil
		}
		if !g.now().Before(deadline) {
			return ErrWaitExhausted
		}
		g.sleep(waitPoll)
	}
}

// SetClock 替换时钟与睡眠 —— **仅供测试**。
//
// 拆成两个可替换点是为了让"等了多少拍、放行了没有"可以确定性断言：
// 真实时钟下"看起来对"和"确实对"之间的差距，只有确定性测试看得出来
// （与 `Registry.SetNow` 同一条理由）。
//
// ⚠️ **两个时钟必须一起换**：闸门自己的 `now` 用来算预算，桶里的 `now`
//
//	用来算补令牌。只换一个的症状是"令牌永远补不上"—— 表现为明明睡了很久
//	却一路报 ErrWaitExhausted（第一版就踩了这个，测试当场抓出）。
func (g *Gate) SetClock(now func() time.Time, sleep func(time.Duration)) {
	g.now = now
	g.sleep = sleep
	g.reg.SetNow(now)
}

// Global 返回"全平台总闸"这一层的检查项（L3 是全局桶，键固定为空串）。
func Global() Check { return Check{Level: LevelGlobal, Key: ""} }
