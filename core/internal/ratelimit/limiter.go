// Package ratelimit 是设计方案 V6.2 §5.1 执行链中「Rate Limit」一环的骨架。
//
// 四层限速（§5.3 原文）：
//
//	L1 任务   每个任务自身的速率上限
//	L2 目标   对同一个目标的速率上限（防止把对方打挂）
//	L3 全局   整个平台的出站总速率上限
//	L4 模型   对 LLM / Embedding 服务的调用上限
//
// 本期只落**令牌桶算法与四层结构**，真实档位取值等出站配置定稿后再填。
// 之所以现在就写：执行链上的每一环都必须"先存在、再调参"，
// 否则接入执行器时会出现"这一环先跳过、以后再补"——而"以后再补"从来不发生。
//
// ## 2026-10-13 第四批：这一环**接上了**（补记，别按旧的"骨架占位"理解）
//
//   - **L3 全平台**：已接进执行链 —— 档位来自设置项 `scan.rate.global`
//     （`app/core/core_settings.py` / `core/internal/executor/executor.go` 两端同值），
//     等待入口 `executor.(*Executor).limitWait`，覆盖全部内置扫描的出站；
//   - **L1 任务 / L2 目标 / L4 模型**：结构保留，**仍未接线路**（界面上也还没开口子）；
//   - **外挂工具**（nmap / nuclei / subfinder / httpx）：**不受本包约束** ——
//     它们是子进程自己发包，要限速得给各自传限速参数（属另一批）。
//
// ⚠️ 使用侧的一条硬约定：**"关闭限速"必须用 nil 闸门表达，不许传 rate=0** ——
// 本包里 `rate <= 0` 是**全禁**（`allowAt` 直接返回 false），语义正好相反。
// 转换点只有一处：`executor.RateLimitGate`。
package ratelimit

import (
	"sync"
	"time"
)

// Level 是限速层级。
type Level int

const (
	LevelTask   Level = iota + 1 // L1 任务
	LevelTarget                  // L2 目标
	LevelGlobal                  // L3 全局
	LevelModel                   // L4 模型
)

func (l Level) String() string {
	switch l {
	case LevelTask:
		return "L1_task"
	case LevelTarget:
		return "L2_target"
	case LevelGlobal:
		return "L3_global"
	case LevelModel:
		return "L4_model"
	default:
		return "unknown"
	}
}

// Config 是一层的限速参数。Burst = 0 表示不允许突发（严格匀速）。
type Config struct {
	Rate  float64 // 每秒允许的请求数
	Burst int     // 允许的突发额度
}

// bucket 是一个令牌桶。
type bucket struct {
	mu       sync.Mutex
	rate     float64
	burst    float64
	tokens   float64
	lastFill time.Time
}

func newBucket(c Config, now time.Time) *bucket {
	burst := float64(c.Burst)
	if burst < 1 {
		burst = 1
	}
	return &bucket{rate: c.Rate, burst: burst, tokens: burst, lastFill: now}
}

// allowAt 判断在 now 时刻是否放行，并在放行时扣掉一个令牌。
//
// 传入 now 而不是内部取 time.Now()，是为了让测试能确定性地推进时间 ——
// 限速逻辑"看起来对"和"确实对"之间的差距，只有靠确定性测试才看得出来。
func (b *bucket) allowAt(now time.Time) bool {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.rate <= 0 {
		return false // 速率为 0 = 全禁，不是"不限速"
	}
	elapsed := now.Sub(b.lastFill).Seconds()
	if elapsed > 0 {
		b.tokens += elapsed * b.rate
		if b.tokens > b.burst {
			b.tokens = b.burst
		}
		b.lastFill = now
	}
	if b.tokens < 1 {
		return false
	}
	b.tokens--
	return true
}

// Registry 管理四层限速桶。
type Registry struct {
	mu      sync.Mutex
	configs map[Level]Config
	byKey   map[Level]map[string]*bucket // L1/L2/L4 按 key 分桶；L3 用空 key 的全局桶
	now     func() time.Time
}

// New 构造限速注册表。
func New(configs map[Level]Config) *Registry {
	cfg := map[Level]Config{}
	for k, v := range configs {
		cfg[k] = v
	}
	return &Registry{
		configs: cfg,
		byKey:   map[Level]map[string]*bucket{},
		now:     time.Now,
	}
}

// Allow 判断某一层、某个键是否放行。
//
// key 的选取：L1 用 task_id，L2 用规范化后的目标，L4 用模型名；
// L3 是全局的，key 传空串即可。
func (r *Registry) Allow(level Level, key string) bool {
	cfg, ok := r.configs[level]
	if !ok {
		// 没有配置这一层 = 不放行。
		// 这是刻意取严的一侧：限速是保护**被扫方**的，漏配一层就少一层保护，
		// 而"默认放行"会让漏配变得毫无察觉。
		return false
	}

	r.mu.Lock()
	keys, ok := r.byKey[level]
	if !ok {
		keys = map[string]*bucket{}
		r.byKey[level] = keys
	}
	b, ok := keys[key]
	if !ok {
		b = newBucket(cfg, r.now())
		keys[key] = b
	}
	r.mu.Unlock()

	return b.allowAt(r.now())
}

// AllowAll 依次检查多层，任一层不放行即拒绝。
// 返回第一个拦住它的层级（0 表示全部放行）。
func (r *Registry) AllowAll(checks []Check) (Level, bool) {
	for _, c := range checks {
		if !r.Allow(c.Level, c.Key) {
			return c.Level, false
		}
	}
	return 0, true
}

// Check 是一次层级检查的入参。
type Check struct {
	Level Level
	Key   string
}

// SetNow 替换时钟，仅供测试使用。
func (r *Registry) SetNow(f func() time.Time) { r.now = f }
