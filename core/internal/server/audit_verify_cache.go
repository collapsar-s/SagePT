package server

import (
	"context"
	"sync"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
)

// 审计链校验的两级开销护栏（2026-10-25）。
//
// 背景：`HealthCheck` 与 `GetStorageUsage` 都要报审计链三态（共用
// `auditChainHealth` 这一份实现），此前每次调用都 `VerifyChain(ctx, 1)` ——
// 从 seq 1 起逐条重算哈希，O(全部记录)。审计链**只追加、只增不减**，而
// HealthCheck 被仪表盘 / 侧栏随界面事件反复触发（事件节流 1.5s）——链一大，
// 一次健康检查就是一次全表扫描，且扫描结果绝大多数时候和上次一模一样。
//
// 设计（两级，缺一不可）：
//   - **增量**：链头只前进了（= 追加，这是唯一合法变化）→ 从上次校验到的
//     下一条续验，O(新增)。边界的 prev_hash 由 `VerifyChain` 自己从库里重读
//     （fromSeq-1 那条），衔接不靠内存里的记忆。
//   - **限期全量**：距上次**全量**校验超过 `auditFullReverifyEvery` → 强制
//     从 seq 1 全验。⚠️ 这是诚实性边界：增量只覆盖"追加"这一种变化，
//     **改 seq ≤ 水位线的历史记录**只有全量能抓到 —— 所以全量必须限期发生，
//     不能只靠增量。核心重启后缓存为空，第一验必是全量（与启动时的
//     一次性全验 `main.go` 互为补充）。
//
// 链头比对（seq + record_hash）的两个分支：
//   - 头记录**内容**被改（record_hash 字段没改）→ 内存 Head 的 hash 不变 →
//     快路径命中，与改历史记录一样落在"限期全量"的窗口里（改内容者没有
//     密钥、伪造不出新 record_hash，见 audit.ComputeHash —— 但他不用伪造，
//     改了内容不改哈希字段，增量也查不出来）；
//   - 头记录的 record_hash 被改 → hash 对不上 → 快路径失效 → 立刻全量，当场抓到。
//
// 并发：health 串行（持锁做 DB 扫描）。校验在缓存生效后是低频小活，
// 让并发的 HealthCheck / GetStorageUsage 排队等一次扫描，比引入单飞复杂度划算。
var auditFullReverifyEvery = 10 * time.Minute // 测试可置 0 = 每次全量（快路径整个关闭）

// auditVerifyCache 是 `*audit.Log` 之上的校验结论缓存。
// `VerifyChain` 本体保持纯函数（audit 包的篡改测试直调它，不经这里）。
type auditVerifyCache struct {
	log *audit.Log
	now func() time.Time // nil = time.Now（测试把时钟拨过全量期限用）

	mu       sync.Mutex
	filled   bool             // 已经有过一次成功结论吗（false = 下次必全量）
	state    audit.ChainState // 最近一次校验的三态结论
	detail   string           // 非 VALID 时的人话原因
	headSeq  int64            // 结论对应的链头快照（seq + record_hash 成对）
	headHash string
	checked  int64 // 累计校验条数（测试观察增量/全量用）
	fullAt   time.Time
}

// health 返回 auditChainHealth 的三元组（健康 / 人话原因 / 三态）。
func (c *auditVerifyCache) health(ctx context.Context) (bool, string, audit.ChainState) {
	c.mu.Lock()
	defer c.mu.Unlock()

	now := c.now
	if now == nil {
		now = time.Now
	}

	seq, hash := c.log.Head()

	// 快路径：链头没动 + 未到全量期限 → 沿用上次结论，一次 DB 都不碰。
	if c.filled && seq == c.headSeq && hash == c.headHash {
		if auditFullReverifyEvery > 0 && now().Sub(c.fullAt) < auditFullReverifyEvery {
			return chainHealthOf(c.state, c.detail)
		}
	}

	// 真校验：默认从 1 全量；仅当"上次结论 VALID 且链头纯前进"才增量续验。
	// （头 hash 对不上 / 链头倒退 / 上次非 VALID → 一律全量，宁可重扫不可错报。）
	fromSeq := int64(1)
	if c.filled && c.state == audit.StateValid && seq > c.headSeq {
		fromSeq = c.headSeq + 1
	}
	res, err := c.log.VerifyChain(ctx, fromSeq)
	if err != nil {
		// 读不出结论按 TAMPERED 处置（与原 auditChainHealth 同一口径），
		// 且**不留缓存** —— 不把一次读失败固化成"健康"。
		c.filled = false
		return false, err.Error(), audit.StateTampered
	}
	c.filled = true
	c.state = res.State
	c.detail = res.Detail
	c.headSeq, c.headHash = seq, hash
	if fromSeq == 1 {
		c.checked = res.Checked
		c.fullAt = now()
	} else {
		c.checked += res.Checked
	}
	// 已知偏差（无害）：Head() 快照与 VerifyChain 实扫之间若又追加了新记录，
	// 多出的那几条下次会随增量重复验一遍、checked 重复计一次 —— 校验结论不受影响。
	return chainHealthOf(res.State, res.Detail)
}

// chainHealthOf 把三态结论折成 auditChainHealth 的返回口径（健康时原因留空）。
func chainHealthOf(state audit.ChainState, detail string) (bool, string, audit.ChainState) {
	if state == audit.StateValid {
		return true, "", state
	}
	return false, detail, state
}
