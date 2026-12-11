package server

import (
	"context"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/audit"
)

// 两级校验缓存（audit_verify_cache.go）的行为钉子：
//  1. 首验必全量；
//  2. 纯追加 → 增量续验，只把新增的算进累计；
//  3. 链头没动 + 窗口期内 → 快路径（此时改历史记录"看不见"——这是设计的
//     诚实边界，不是缺陷：改 seq ≤ 水位线的历史记录只有全量能抓到）；
//  4. 时钟推过全量期限 → 强制全量 → 历史篡改当场抓到。
func TestAuditVerifyCacheIncrementalAndBounded(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	v := &auditVerifyCache{log: h.deps.Audit}

	ok, _, st := v.health(ctx)
	if !ok || st != audit.StateValid {
		t.Fatalf("空链应 VALID，实际 %s（%s）", st, v.detail)
	}
	first := v.checked // harness 可能自带若干条，不假设为 0

	// 纯追加 → 增量：只把新增的算进累计。
	for i := 0; i < 3; i++ {
		if _, err := h.deps.Audit.Append(ctx, audit.Record{
			EventType: "e", Actor: "user", Source: "ui",
		}); err != nil {
			t.Fatal(err)
		}
	}
	if ok, _, _ = v.health(ctx); !ok {
		t.Fatalf("纯追加后应仍 VALID")
	}
	if v.checked != first+3 {
		t.Fatalf("纯追加应只增量校验 3 条（%d → %d），实际 %d", first, first+3, v.checked)
	}

	// 快路径窗口内的诚实边界：链头没动就不重扫历史。
	// 篡改手法与 audit 包 TestTamperIsDetected 相同 —— 绕过写入协程直改库，
	// 模拟"有人拿到库文件后改内容"（DB() 的检验用途）。
	var seq int64
	if err := h.deps.Audit.DB().QueryRow(
		`SELECT seq FROM audit_log ORDER BY seq LIMIT 1`).Scan(&seq); err != nil {
		t.Fatal(err)
	}
	if _, err := h.deps.Audit.DB().Exec(
		`UPDATE audit_log SET detail = '{"tampered":true}' WHERE seq = ?`, seq); err != nil {
		t.Fatal(err)
	}
	if ok, _, st = v.health(ctx); !ok || st != audit.StateValid {
		t.Fatalf("链头没动时不应重扫历史（限期全量兜底），实际 %s（%s）", st, v.detail)
	}

	// 时钟推过全量期限 → 全量重验 → 当场抓到。
	v.now = func() time.Time { return time.Now().Add(auditFullReverifyEvery + time.Minute) }
	ok, detail, st := v.health(ctx)
	if ok || st != audit.StateTampered {
		t.Fatalf("限期全量应抓到历史篡改，实际 %s（%s）", st, detail)
	}
}

// 链头 record_hash 被改 → 快路径立即失效 → 当场抓到（不必等全量期限）。
// 这是"链头比对"分支的钉子：改头记录的哈希字段与追加一样会动链头，
// 但 hash 对不上时绝不许沿用旧结论。
func TestAuditVerifyCacheHeadHashMismatchForcesFullVerify(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()
	v := &auditVerifyCache{log: h.deps.Audit}

	if ok, _, st := v.health(ctx); !ok || st != audit.StateValid {
		t.Fatalf("空链应 VALID，实际 %s", st)
	}
	if _, err := h.deps.Audit.Append(ctx, audit.Record{
		EventType: "e", Actor: "user", Source: "ui",
	}); err != nil {
		t.Fatal(err)
	}
	// 改链头记录的 record_hash 字段（伪造哈希 —— 正常使用者没有密钥做不出
	// 自洽的伪造，这里直接改字段本身来验证"hash 对不上必须触发全量"）。
	var head int64
	if err := h.deps.Audit.DB().QueryRow(
		`SELECT seq FROM audit_log ORDER BY seq DESC LIMIT 1`).Scan(&head); err != nil {
		t.Fatal(err)
	}
	if _, err := h.deps.Audit.DB().Exec(
		`UPDATE audit_log SET record_hash = 'deadbeef' WHERE seq = ?`, head); err != nil {
		t.Fatal(err)
	}
	ok, _, st := v.health(ctx)
	if ok || st != audit.StateTampered {
		t.Fatalf("链头 hash 被改应立即全量并判 TAMPERED，实际 %s", st)
	}
}
