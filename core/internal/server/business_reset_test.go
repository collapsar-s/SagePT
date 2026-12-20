package server

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	pb "github.com/sagept/sagept/core/gen/proto/core/v1"
	"github.com/sagept/sagept/core/internal/audit"
	"github.com/sagept/sagept/core/internal/migrate"
	"github.com/sagept/sagept/core/internal/storage"
)

// 「重置业务库」的测试钉三件事（★ 2026-10-25「危险操作」卡接真）：
//  ① 白名单内的表清空、逐表行数如实回报；
//  ② 白名单外的表**一行不动**（知识库 / 配置 / 技能 / POC / 工作流定义 / AI 会话），
//     尤其是 project_id 带 ON DELETE CASCADE 的 ai_sessions 与 workflows ——
//     直接删 projects 会把它们连坐删掉，实现必须先解绑；
//  ③ 审计链记一笔（business 库清空后这是"发生过什么"的唯一凭据）。
//
// 另有 TestResetBusinessDataScope：白名单与真实 schema 的契约（表名拼错 /
// 迁移改名 → 当场红，而不是跑到使用者的真库上才炸）。

// seedResetData 往 harness 的真迁移库里灌一批跨域数据，返回预期计数。
func seedResetData(t *testing.T, h *harness) map[string]int64 {
	t.Helper()
	ctx := context.Background()
	exec := func(query string, args ...any) {
		t.Helper()
		if _, err := h.store.Writer().ExecContext(ctx, query, args...); err != nil {
			t.Fatalf("seed %q: %v", query[:40], err)
		}
	}
	_, err := h.store.Writer().ExecContext(ctx, `INSERT INTO settings (key, value, encrypted, version, updated_at)
		VALUES ('probe.key', 'v', 0, 1, '2026-10-25T00:00:00Z')`)
	if err != nil {
		t.Fatalf("seed settings: %v", err)
	}

	exec(`INSERT INTO projects (id, name, created_at, updated_at) VALUES
		('p1', '项目一', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z'),
		('p2', '项目二', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO assets (id, project_id, host, name, state, dedup_key, source_task_id, first_seen_at, last_seen_at)
		VALUES ('a1', 'p1', '10.0.0.1', '10.0.0.1:80', 'open', 'host:10.0.0.1', 't1',
			'2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO vulns (id, project_id, title, severity, found_at, created_at, updated_at)
		VALUES ('v1', 'p1', '测试漏洞', 'high', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO tasks (id, project_id, type, tool, target, source, status, created_at)
		VALUES ('t1', 'p1', 'recon', 'port_scan', '10.0.0.1', 'ui', 'succeeded', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO task_logs (id, task_id, seq, line, logged_at)
		VALUES ('tl1', 't1', 1, 'line', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO scan_results (id, task_id, project_id, host, port, state, scanned_at)
		VALUES ('sr1', 't1', 'p1', '10.0.0.1', 80, 'open', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO findings (id, task_id, project_id, finding_type, value, source_target, found_at)
		VALUES ('f1', 't1', 'p1', 'subdomain', 'www.example.com', '10.0.0.1', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO reports (id, project_id, title, format, file_path, file_sha256, file_hmac, chain_seq, created_at)
		VALUES ('r1', 'p1', '报告', 'md', '/tmp/r.md', 'ab', 'hm', 1, '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO workflows (id, owner_kind, name, definition, project_id, created_at, updated_at)
		VALUES ('wf1', 'project', '项目级工作流', '{}', 'p1', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z'),
		       ('wf2', 'platform', '平台模板', '{}', NULL, '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO workflow_runs (id, workflow_id, workflow_def, project_id, status, created_at)
		VALUES ('wr1', 'wf1', '{}', 'p1', 'succeeded', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO ai_sessions (id, project_id, title, created_at, updated_at)
		VALUES ('s1', 'p1', '会话一', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO ai_messages (id, session_id, role, content, created_at)
		VALUES ('m1', 's1', 'user', '你好', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO knowledge_docs (id, owner_kind, collection, source_type, title, content_hash, updated_at)
		VALUES ('kd1', 'platform', 'kb_chunks', 'file', '一篇文档', 'hash', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO skills (id, owner_kind, name, category, tool, input_schema, created_at, updated_at)
		VALUES ('sk1', 'platform', '端口探测', 'recon', 'port_scan', '{}', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	exec(`INSERT INTO pocs (id, owner_kind, name, type, sha256, created_at, updated_at)
		VALUES ('poc1', 'platform', 'POC一', 'nuclei', 'cd', '2026-10-25T00:00:00Z', '2026-10-25T00:00:00Z')`)
	// ★ 2026-10-26（趋势批收口）：首页趋势的每日快照属"业务数据的派生视图"，
	//   普通档**也要清** —— 否则点完「清空业务数据」，首页还挂着清空前的旧曲线。
	exec(`INSERT INTO dashboard_trend (day, assets, vulns, high_risk, tasks, recorded_at) VALUES
		('2026-10-24', 3, 1, 1, 2, '2026-10-24T00:00:00Z'),
		('2026-10-25', 4, 2, 1, 3, '2026-10-25T00:00:00Z')`)

	return map[string]int64{
		"projects": 2, "assets": 1, "vulns": 1,
		"tasks": 1, "task_logs": 1, "scan_results": 1, "findings": 1,
		"reports": 1, "workflow_runs": 1, "dashboard_trend": 2,
	}
}

func TestResetBusinessDataClearsScopeAndKeepsTheRest(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()
	want := seedResetData(t, h)

	resp, err := s.ResetBusinessData(ctx, &pb.ResetBusinessDataRequest{})
	if err != nil {
		t.Fatalf("ResetBusinessData 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("应成功，得到 %v", resp.GetStatus())
	}

	// ① 白名单内的表清空，逐表行数与实删一致
	got := resp.GetDeleted()
	for table, wantN := range want {
		if got[table] != wantN {
			t.Fatalf("表 %s 应删 %d 行，回报 %d", table, wantN, got[table])
		}
		var n int
		if err := h.store.Reader().QueryRowContext(ctx,
			fmt.Sprintf(`SELECT COUNT(*) FROM %s`, table)).Scan(&n); err != nil {
			t.Fatalf("count %s: %v", table, err)
		}
		if n != 0 {
			t.Fatalf("表 %s 应已清空，剩 %d 行", table, n)
		}
	}
	var total int64
	for _, n := range got {
		total += n
	}
	if resp.GetTotal() != total {
		t.Fatalf("total=%d 应等于各表之和 %d", resp.GetTotal(), total)
	}

	// ② 白名单外的表一行不动
	countOf := func(query string) int {
		var n int
		if err := h.store.Reader().QueryRowContext(ctx, query).Scan(&n); err != nil {
			t.Fatalf("count: %v", err)
		}
		return n
	}
	if n := countOf(`SELECT COUNT(*) FROM knowledge_docs`); n != 1 {
		t.Fatalf("知识库必须不受影响，剩 %d 篇", n)
	}
	if n := countOf(`SELECT COUNT(*) FROM skills`); n != 1 {
		t.Fatalf("技能库必须不受影响，剩 %d 条", n)
	}
	if n := countOf(`SELECT COUNT(*) FROM pocs`); n != 1 {
		t.Fatalf("POC 库必须不受影响，剩 %d 条", n)
	}
	if n := countOf(`SELECT COUNT(*) FROM settings`); n != 1 {
		t.Fatalf("配置必须不受影响，剩 %d 条", n)
	}
	if n := countOf(`SELECT COUNT(*) FROM ai_messages`); n != 0 {
		t.Fatalf("项目 AI 消息应随项目一起删除，剩 %d 条", n)
	}

	// ③ 项目归属数据随项目消失；显式属于平台的模板不随项目删除。
	var wfTotal, wfBound int
	if err := h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*), SUM(CASE WHEN project_id IS NOT NULL THEN 1 ELSE 0 END)
		 FROM workflows`).Scan(&wfTotal, &wfBound); err != nil {
		t.Fatalf("count workflows: %v", err)
	}
	if wfTotal != 1 || wfBound != 0 {
		t.Fatalf("只应保留 1 条平台模板且无项目绑定，得到 total=%d bound=%d", wfTotal, wfBound)
	}
	var sessTotal, sessBound int
	if err := h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*), COALESCE(SUM(CASE WHEN project_id IS NOT NULL THEN 1 ELSE 0 END), 0)
		 FROM ai_sessions`).Scan(&sessTotal, &sessBound); err != nil {
		t.Fatalf("count ai_sessions: %v", err)
	}
	if sessTotal != 0 || sessBound != 0 {
		t.Fatalf("项目 AI 会话应随项目删除，得到 total=%d bound=%d", sessTotal, sessBound)
	}

	// ④ 审计链记了一笔，明细带逐表行数
	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{
		EventType: "business_data_reset", Limit: 10,
	})
	if qerr != nil {
		t.Fatalf("查审计失败: %v", qerr)
	}
	if len(recs) != 1 {
		t.Fatalf("应恰好一条 business_data_reset 审计记录，得到 %d", len(recs))
	}
	if !strings.Contains(recs[0].Detail, `"projects":2`) {
		t.Fatalf("审计明细应含逐表行数，得到 %s", recs[0].Detail)
	}
	var detail map[string]any
	if err := json.Unmarshal([]byte(recs[0].Detail), &detail); err != nil {
		t.Fatalf("审计明细应是 JSON: %v", err)
	}
	if _, ok := detail["unbound"]; !ok {
		t.Fatalf("审计明细应含解绑计数（unbound），得到 %s", recs[0].Detail)
	}
}

// 空库重置：不报错、total=0（幂等 —— 没有数据时"重置"也该是能执行的动作）。
func TestResetBusinessDataOnEmptyDatabase(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}

	resp, err := s.ResetBusinessData(context.Background(), &pb.ResetBusinessDataRequest{})
	if err != nil {
		t.Fatalf("ResetBusinessData 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("空库重置应成功，得到 %v", resp.GetStatus())
	}
	if resp.GetTotal() != 0 || len(resp.GetDeleted()) == 0 {
		t.Fatalf("total 应为 0 且逐表回报 0，得到 total=%d n(map)=%d",
			resp.GetTotal(), len(resp.GetDeleted()))
	}
}

// 白名单 ↔ 真实 schema 的契约：每张表名都必须在迁移后的库里真实存在。
// 迁移改名 / 表名拼错时这里当场红 —— 而不是等使用者的真库上 DELETE 报
// "no such table" 才发现。
func TestResetBusinessDataScope(t *testing.T) {
	h := newHarness(t)
	ctx := context.Background()

	for _, table := range resetBusinessTables {
		var n int
		err := h.store.Reader().QueryRowContext(ctx,
			`SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?`, table).Scan(&n)
		if err != nil || n != 1 {
			t.Fatalf("白名单表 %s 不在迁移后的 schema 里（改名了？）：err=%v", table, err)
		}
	}
	for _, table := range resetNullProjectRefs {
		var hasProjectID int
		// PRAGMA table_info 按列序返回；确认 project_id 列真的存在
		rows, err := h.store.Reader().QueryContext(ctx, fmt.Sprintf(`PRAGMA table_info(%s)`, table))
		if err != nil {
			t.Fatalf("table_info(%s): %v", table, err)
		}
		for rows.Next() {
			var cid int
			var name, ctype string
			var notNull, pk int
			var dflt sql.NullString
			if err := rows.Scan(&cid, &name, &ctype, &notNull, &dflt, &pk); err != nil {
				t.Fatalf("scan table_info(%s): %v", table, err)
			}
			if name == "project_id" {
				hasProjectID = 1
			}
		}
		rows.Close()
		if hasProjectID != 1 {
			t.Fatalf("保留表 %s 没有 project_id 列（解绑逻辑失效）", table)
		}
	}
}

// 出厂档（Factory=true）：业务库**全部用户表**清空 —— 包括普通档刻意保留的
// 知识库 / 配置 / 技能 / POC / 工作流 / AI 会话。重启后即是全新工具。
// 审计链是独立库，不在业务库表清单里，天然不碰（合规硬要求）。
func TestResetFactoryWipesEverything(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()
	seedResetData(t, h)

	resp, err := s.ResetBusinessData(ctx, &pb.ResetBusinessDataRequest{Factory: true})
	if err != nil {
		t.Fatalf("ResetBusinessData 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("应成功，得到 %v", resp.GetStatus())
	}

	// 全部用户表都该是 0 行 —— 用 schema 现查核对，不靠白名单记忆
	rows, err := h.store.Reader().QueryContext(ctx,
		`SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'`)
	if err != nil {
		t.Fatalf("读表清单失败: %v", err)
	}
	defer rows.Close()
	// FTS5 影子表（<虚拟表>_ 前缀）由 FTS 自管，里面留的是内部元数据行
	//（不是用户数据）—— 出厂清理不碰它们，这里的核验也跳过。
	var virtuals []string
	virtualRows, verr := h.store.Reader().QueryContext(ctx,
		`SELECT name FROM sqlite_master WHERE type='table' AND rootpage=0`)
	if verr != nil {
		t.Fatalf("读虚拟表清单失败: %v", verr)
	}
	for virtualRows.Next() {
		var v string
		if err := virtualRows.Scan(&v); err != nil {
			t.Fatalf("scan virtual: %v", err)
		}
		virtuals = append(virtuals, v)
	}
	virtualRows.Close()
	isShadow := func(name string) bool {
		for _, v := range virtuals {
			if strings.HasPrefix(name, v+"_") {
				return true
			}
		}
		return false
	}
	var checked int
	for rows.Next() {
		var table string
		if err := rows.Scan(&table); err != nil {
			t.Fatalf("scan: %v", err)
		}
		if isShadow(table) {
			continue
		}
		// 迁移台账是唯一豁免（10-27 bug 审查 #1）：清了它重启就从 0001
		// 重放撞表。台账有行不是"没清干净"—— 行为级判据在
		// TestResetFactoryKeepsMigrationLedger 里。
		if table == migrate.SchemaTableName {
			continue
		}
		if table == "isolation_migration" {
			var state string
			if err := h.store.Reader().QueryRowContext(ctx,
				`SELECT state FROM isolation_migration WHERE id = 1`).Scan(&state); err != nil {
				t.Fatalf("读出厂后隔离状态失败: %v", err)
			}
			if state != "complete" {
				t.Fatalf("恢复出厂后隔离状态应为 complete，实际 %q", state)
			}
			continue
		}
		var n int
		if err := h.store.Reader().QueryRowContext(ctx,
			fmt.Sprintf(`SELECT COUNT(*) FROM %s`, table)).Scan(&n); err != nil {
			t.Fatalf("count %s: %v", table, err)
		}
		if n != 0 {
			t.Fatalf("出厂档后表 %s 应为空，剩 %d 行", table, n)
		}
		checked++
	}
	if checked < 15 {
		t.Fatalf("schema 里用户表应有 15+ 张（迁移产物都算），只核了 %d —— 表清单现查可能坏了", checked)
	}
	if _, ok := resp.GetDeleted()["knowledge_docs"]; !ok {
		t.Fatalf("响应应逐表回报（含 knowledge_docs），得到 %v", resp.GetDeleted())
	}

	// 出厂档审计：事件类型 factory_reset（与普通档区分）
	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{
		EventType: "factory_reset", Limit: 10,
	})
	if qerr != nil {
		t.Fatalf("查审计失败: %v", qerr)
	}
	if len(recs) != 1 {
		t.Fatalf("应恰好一条 factory_reset 审计记录，得到 %d", len(recs))
	}

	// harness 没接 AIBridge → 向量清扫如实报 false（尽力而为，不算失败）
	if resp.GetVectorSwept() {
		t.Fatal("无 AI 时 vector_swept 应为 false")
	}
}

// 出厂档不碰审计链：业务库全空之后，审计库里刚才那条 factory_reset 仍在。
func TestResetFactoryKeepsAuditChain(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	if _, err := s.ResetBusinessData(ctx, &pb.ResetBusinessDataRequest{Factory: true}); err != nil {
		t.Fatalf("ResetBusinessData 失败: %v", err)
	}
	recs, _, qerr := h.deps.Audit.QueryRecords(ctx, audit.QueryFilter{Limit: 100})
	if qerr != nil {
		t.Fatalf("查审计失败: %v", qerr)
	}
	if len(recs) == 0 {
		t.Fatal("审计链必须保留记录（出厂清空不碰独立审计库）")
	}
	found := false
	for _, r := range recs {
		if r.EventType == "factory_reset" {
			found = true
		}
	}
	if !found {
		t.Fatal("factory_reset 记录应能在审计链里查到")
	}
}

// 出厂档**不能清迁移台账**（10-27 bug 审查 #1）：schema_migrations 被清 =
// 重启后迁移从 0001 重放，而出厂只 DELETE 不 DROP、表全都在，0001 的
// CREATE TABLE 当场撞 "already exists"，核心再也起不来（真迁移目录复现过）。
// 判据是行为级的：出厂后对同一库重跑迁移，必须零报错、零重放。
func TestResetFactoryKeepsMigrationLedger(t *testing.T) {
	h := newHarness(t)
	s := &systemServer{deps: h.deps}
	ctx := context.Background()

	seedResetData(t, h)
	resp, err := s.ResetBusinessData(ctx, &pb.ResetBusinessDataRequest{Factory: true})
	if err != nil {
		t.Fatalf("ResetBusinessData 失败: %v", err)
	}
	if code := resp.GetStatus().GetCode(); code != "" {
		t.Fatalf("出厂应成功，得到 %v", resp.GetStatus())
	}

	var ledgerRows int
	if err := h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM `+migrate.SchemaTableName).Scan(&ledgerRows); err != nil {
		t.Fatalf("迁移台账应保留在原地：%v", err)
	}
	if ledgerRows == 0 {
		t.Fatal("迁移台账被清空了 —— 重启将从 0001 重放并撞表")
	}
	// 行为级判据：台账在，重跑迁移必须是 no-op（一份都不重放、一次都不报错）。
	// 台账被清时这里会以 "table projects already exists" 当场炸出来。
	done, err := storage.Migrate(ctx, h.store, testMigrationsDir)
	if err != nil {
		t.Fatalf("出厂后重跑迁移不应报错（这正是重启撞表的核心症状）：%v", err)
	}
	if len(done) != 0 {
		t.Fatalf("出厂后迁移不应重放任何文件，实际重放了 %v", done)
	}
	// 出厂的其他边界不受豁免影响：台账之外的用户表仍应全空。
	var projects int
	if err := h.store.Reader().QueryRowContext(ctx,
		`SELECT COUNT(*) FROM projects`).Scan(&projects); err != nil {
		t.Fatalf("count projects: %v", err)
	}
	if projects != 0 {
		t.Fatalf("出厂后 projects 应为空，剩 %d 行", projects)
	}
}
