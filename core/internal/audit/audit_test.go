package audit

import (
	"context"
	"database/sql"
	"fmt"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func testKey(b byte) []byte {
	k := make([]byte, keySize)
	for i := range k {
		k[i] = b
	}
	return k
}

// testMigrationsDir 指向仓库里唯一的迁移源（core/internal/audit → 仓库根）。
const testMigrationsDir = "../../../migrations/sqlite"

func openTestLog(t *testing.T, dir string, key []byte) *Log {
	t.Helper()
	l, err := Open(context.Background(), Options{
		Path:            filepath.Join(dir, "audit.db"),
		Key:             key,
		MigrationsDir:   testMigrationsDir,
		CheckpointPath:  filepath.Join(dir, "audit_checkpoints.log"),
		QueueSize:       64,
		CheckpointEvery: 1, // 每条都落检查点，方便测"密钥换了"
	})
	if err != nil {
		t.Fatalf("打开审计链失败: %v", err)
	}
	return l
}

func TestAppendBuildsValidChain(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x11))
	defer l.Close()

	for i := 0; i < 5; i++ {
		if _, err := l.Append(context.Background(), Record{
			EventType: "scope_check_failed",
			Actor:     "user",
			Source:    "ui",
			Detail:    fmt.Sprintf(`{"n":%d}`, i),
		}); err != nil {
			t.Fatalf("第 %d 条追加失败: %v", i, err)
		}
	}

	seq, _ := l.Head()
	if seq != 5 {
		t.Fatalf("链头序号应为 5，实际 %d", seq)
	}

	res, err := l.VerifyChain(context.Background(), 1)
	if err != nil {
		t.Fatalf("校验失败: %v", err)
	}
	if res.State != StateValid {
		t.Fatalf("链应判定为完整，实际 %s（%s）", res.State, res.Detail)
	}
	if res.Checked != 5 {
		t.Fatalf("应校验 5 条，实际 %d", res.Checked)
	}
}

// 首条记录的 prev_hash 必须是 64 个 0（§5.4.3）。
func TestFirstRecordPrevHashIsGenesis(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x12))
	defer l.Close()

	if _, err := l.Append(context.Background(), Record{EventType: "e", Actor: "user", Source: "ui"}); err != nil {
		t.Fatal(err)
	}
	var prev string
	if err := l.db.QueryRow(`SELECT prev_hash FROM audit_log WHERE seq = 1`).Scan(&prev); err != nil {
		t.Fatal(err)
	}
	if prev != GenesisHash {
		t.Fatalf("首条 prev_hash 应为 64 个 0，实际 %s", prev)
	}
}

// 改内容必须被发现。
func TestTamperIsDetected(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x13))

	for i := 0; i < 3; i++ {
		if _, err := l.Append(context.Background(), Record{
			EventType: "e", Actor: "user", Source: "ui", Detail: fmt.Sprintf(`{"n":%d}`, i),
		}); err != nil {
			t.Fatal(err)
		}
	}
	// 绕过本包，直接改库 —— 模拟"有人拿到库文件后改内容"
	if _, err := l.db.Exec(`UPDATE audit_log SET detail = '{"n":999}' WHERE seq = 2`); err != nil {
		t.Fatal(err)
	}
	res, err := l.VerifyChain(context.Background(), 1)
	if err != nil {
		t.Fatal(err)
	}
	if res.State != StateTampered {
		t.Fatalf("改内容应判定为 TAMPERED，实际 %s", res.State)
	}
	if res.BadSeq != 2 {
		t.Fatalf("应定位到第 2 条，实际 %d", res.BadSeq)
	}
	l.Close()
}

// 删中间一条也必须被发现 —— 只验"每条自洽"是抓不到的。
func TestDeletionIsDetected(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x14))

	for i := 0; i < 4; i++ {
		if _, err := l.Append(context.Background(), Record{
			EventType: "e", Actor: "user", Source: "ui",
		}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := l.db.Exec(`DELETE FROM audit_log WHERE seq = 2`); err != nil {
		t.Fatal(err)
	}
	res, err := l.VerifyChain(context.Background(), 1)
	if err != nil {
		t.Fatal(err)
	}
	if res.State != StateTampered {
		t.Fatalf("删记录应判定为 TAMPERED，实际 %s", res.State)
	}
	l.Close()
}

// 换了密钥要和"数据被改了"区分开（三态校验的意义就在这里）。
func TestKeyRotationReportedAsKeyMismatch(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x15))
	if _, err := l.Append(context.Background(), Record{EventType: "e", Actor: "user", Source: "ui"}); err != nil {
		t.Fatal(err)
	}
	if err := l.writeCheckpoint(); err != nil {
		t.Fatal(err)
	}
	l.Close()

	l2 := openTestLog(t, dir, testKey(0x16))
	defer l2.Close()
	res, err := l2.VerifyChain(context.Background(), 1)
	if err != nil {
		t.Fatal(err)
	}
	if res.State != StateKeyMismatch {
		t.Fatalf("换密钥应判定为 KEY_MISMATCH，实际 %s", res.State)
	}
}

// 三段式：预写 intent → 业务写入 → committed。
func TestWriteAheadAuditThreePhase(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x17))
	defer l.Close()
	ctx := context.Background()

	intentSeq, serr := l.Begin(ctx, Record{
		EventType: "project_created_intent", Actor: "user", Source: "ui",
		ProjectID: "p-1", Detail: `{"project_id":"p-1"}`,
	})
	if serr != nil {
		t.Fatalf("预写 intent 失败: %v", serr)
	}

	// intent 阶段：status=intent，business_ref 为空
	var (
		st  string
		ref sql.NullString
	)
	if err := l.db.QueryRow(`SELECT status, business_ref FROM audit_log WHERE seq = ?`, intentSeq).
		Scan(&st, &ref); err != nil {
		t.Fatal(err)
	}
	if st != StatusIntent {
		t.Fatalf("预写后状态应为 intent，实际 %s", st)
	}

	if err := l.Commit(ctx, intentSeq, "p-1"); err != nil {
		t.Fatalf("提交失败: %v", err)
	}

	if err := l.db.QueryRow(`SELECT status, business_ref FROM audit_log WHERE seq = ?`, intentSeq).
		Scan(&st, &ref); err != nil {
		t.Fatal(err)
	}
	if st != StatusCommitted {
		t.Fatalf("提交后状态应为 committed，实际 %s", st)
	}
	if !ref.Valid || ref.String != "p-1" {
		t.Fatalf("business_ref 应写入 p-1，实际 %q", ref.String)
	}

	// 二级链：应多出一条 audit_committed
	var n int
	if err := l.db.QueryRow(`SELECT COUNT(*) FROM audit_log WHERE event_type = ?`, EventCommitted).Scan(&n); err != nil {
		t.Fatal(err)
	}
	if n != 1 {
		t.Fatalf("应追加 1 条 audit_committed，实际 %d", n)
	}

	// status / business_ref 的更新不得破坏哈希链
	res, err := l.VerifyChain(ctx, 1)
	if err != nil {
		t.Fatal(err)
	}
	if res.State != StateValid {
		t.Fatalf("三段式后链仍应完整，实际 %s（%s）", res.State, res.Detail)
	}
}

func TestAbortMarksIntentAsAborted(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x18))
	defer l.Close()
	ctx := context.Background()

	seq, serr := l.Begin(ctx, Record{EventType: "scope_set_intent", Actor: "user", Source: "ui"})
	if serr != nil {
		t.Fatal(serr)
	}
	if err := l.Abort(ctx, seq, "业务写入失败"); err != nil {
		t.Fatalf("中止失败: %v", err)
	}
	var st string
	if err := l.db.QueryRow(`SELECT status FROM audit_log WHERE seq = ?`, seq).Scan(&st); err != nil {
		t.Fatal(err)
	}
	if st != StatusAborted {
		t.Fatalf("应为 aborted，实际 %s", st)
	}
}

// 预写 intent 失败必须让业务直接失败（fail-closed 的那条承诺）。
func TestBeginFailsWhenKeyBroken(t *testing.T) {
	dir := t.TempDir()
	l, err := Open(context.Background(), Options{
		Path: filepath.Join(dir, "audit.db"), Key: testKey(0x19),
		MigrationsDir: testMigrationsDir,
	})
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()

	// 把底层连接关掉，模拟"审计库写不进去"
	l.db.Close()
	if _, serr := l.Begin(context.Background(), Record{EventType: "x", Actor: "user", Source: "ui"}); serr == nil {
		t.Fatal("审计库不可用时，预写 intent 必须返回错误，让业务直接失败")
	}
}

// 启动自愈：业务库有记录 → 补 committed；没有 → 判 aborted。
func TestRecoverStaleIntent(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x1a))
	defer l.Close()
	ctx := context.Background()

	// 两条 intent，且时间戳设为很久以前（超过 TTL）
	old := time.Now().UTC().Add(-time.Hour).Format(time.RFC3339)
	seq1, _ := l.Begin(ctx, Record{
		EventType: "project_created_intent", Actor: "user", Source: "ui",
		ProjectID: "p-found", Detail: `{"project_id":"p-found"}`, TSUtc: old,
	})
	seq2, _ := l.Begin(ctx, Record{
		EventType: "project_created_intent", Actor: "user", Source: "ui",
		ProjectID: "p-missing", Detail: `{"project_id":"p-missing"}`, TSUtc: old,
	})

	probe := func(_ context.Context, r IntentRow) (string, bool, error) {
		if strings.Contains(r.Detail, "p-found") {
			return "p-found", true, nil
		}
		return "", false, nil
	}
	res, err := l.RecoverStale(ctx, time.Minute, probe)
	if err != nil {
		t.Fatal(err)
	}
	if res.Scanned != 2 || res.Committed != 1 || res.Aborted != 1 {
		t.Fatalf("自愈结果应为 扫描2/补记1/中止1，实际 %+v", res)
	}

	assertStatus := func(seq int64, want string) {
		var st string
		if err := l.db.QueryRow(`SELECT status FROM audit_log WHERE seq = ?`, seq).Scan(&st); err != nil {
			t.Fatal(err)
		}
		if st != want {
			t.Fatalf("seq %d 应为 %s，实际 %s", seq, want, st)
		}
	}
	assertStatus(seq1, StatusCommitted)
	assertStatus(seq2, StatusAborted)
}

// 并发追加：seq 不能重复、不能丢、链必须完整（"宁可降速不可断链"）。
func TestConcurrentAppendKeepsChainIntact(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x1b))
	defer l.Close()
	ctx := context.Background()

	const n = 40
	var wg sync.WaitGroup
	errs := make(chan error, n)
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			if _, err := l.Append(ctx, Record{
				EventType: "e", Actor: "user", Source: "ui",
				Detail: fmt.Sprintf(`{"i":%d}`, i),
			}); err != nil {
				errs <- err
			}
		}(i)
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Fatalf("并发追加出现错误: %v", err)
	}

	var count, distinct int
	if err := l.db.QueryRow(`SELECT COUNT(*), COUNT(DISTINCT seq) FROM audit_log`).Scan(&count, &distinct); err != nil {
		t.Fatal(err)
	}
	if count != n || distinct != n {
		t.Fatalf("应写入 %d 条且序号互不相同，实际 count=%d distinct=%d", n, count, distinct)
	}

	res, err := l.VerifyChain(ctx, 1)
	if err != nil {
		t.Fatal(err)
	}
	if res.State != StateValid || res.Checked != n {
		t.Fatalf("并发写入后链应完整且共 %d 条，实际 %s / %d 条", n, res.State, res.Checked)
	}
}

// 空队列时水位为正常档。
func TestAdmissionNormalWhenIdle(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x1c))
	defer l.Close()

	if l.Admission() != AdmissionNormal {
		t.Fatalf("空闲时应为正常档，实际 %s", l.Admission())
	}
	if u := l.QueueUsage(); u != 0 {
		t.Fatalf("空闲时队列水位应为 0，实际 %v", u)
	}
}

// 重开进程后链头必须续上，不能从头开始 —— 否则会覆盖历史。
func TestReopenContinuesChain(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x1d))
	for i := 0; i < 3; i++ {
		if _, err := l.Append(context.Background(), Record{EventType: "e", Actor: "user", Source: "ui"}); err != nil {
			t.Fatal(err)
		}
	}
	head1, hash1 := l.Head()
	l.Close()

	l2 := openTestLog(t, dir, testKey(0x1d))
	defer l2.Close()
	head2, hash2 := l2.Head()
	if head1 != head2 || hash1 != hash2 {
		t.Fatalf("重开后链头应一致：前 %d/%s，后 %d/%s", head1, hash1, head2, hash2)
	}

	seq, err := l2.Append(context.Background(), Record{EventType: "e", Actor: "user", Source: "ui"})
	if err != nil {
		t.Fatal(err)
	}
	if seq != head1+1 {
		t.Fatalf("新记录序号应续为 %d，实际 %d", head1+1, seq)
	}
	res, _ := l2.VerifyChain(context.Background(), 1)
	if res.State != StateValid {
		t.Fatalf("跨进程续写后链应完整，实际 %s（%s）", res.State, res.Detail)
	}
}

// actor=ai-agent 全链路（P1-3 / 缺陷 B-2 的收口）：
// 设计 §8.2 写了四种 actor，代码此前只认 user/system —— 这条用例钉住
// ai-agent 从写入到查询到链校验都要原样成立，不许再退回"只认两种"。
func TestActorAIAgentRoundTrips(t *testing.T) {
	dir := t.TempDir()
	l := openTestLog(t, dir, testKey(0x2a))
	defer l.Close()
	ctx := context.Background()

	seq, serr := l.Begin(ctx, Record{
		EventType: "task_created_intent",
		Actor:     ActorAIAgent,
		Source:    SourceAI,
		ProjectID: "p1",
		Target:    "example.com",
		Detail:    `{"tool":"subfinder"}`,
	})
	if serr != nil {
		t.Fatalf("Begin（actor=ai-agent）失败: %v", serr)
	}
	if err := l.Commit(ctx, seq, "t1"); err != nil {
		t.Fatalf("Commit 失败: %v", err)
	}

	records, total, err := l.QueryRecords(ctx, QueryFilter{Actor: ActorAIAgent, Limit: 10})
	if err != nil {
		t.Fatalf("按 ai-agent 查询失败: %v", err)
	}
	if total != 1 || len(records) != 1 {
		t.Fatalf("应有 1 条 ai-agent 记录，实际 total=%d rows=%d", total, len(records))
	}
	if records[0].Actor != ActorAIAgent || records[0].Source != SourceAI {
		t.Fatalf("actor/source 原样回读: %+v", records[0])
	}
	if records[0].Status != "committed" {
		t.Fatalf("三段式应收尾为 committed: %+v", records[0])
	}

	// 链完整性：新 actor 的加入不许破坏哈希链
	verify, verr := l.VerifyChain(ctx, 1)
	if verr != nil || verify.State != StateValid {
		t.Fatalf("链应保持 VALID: %+v err=%v", verify, verr)
	}
}
