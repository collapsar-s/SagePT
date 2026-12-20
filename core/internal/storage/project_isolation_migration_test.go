package storage

import (
	"context"
	"database/sql"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/projectscope"
	"github.com/sagept/sagept/core/internal/status"
)

func migrationsThrough(t *testing.T, cutoff string) string {
	t.Helper()
	dir := t.TempDir()
	entries, err := os.ReadDir(testMigrationsDir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		name := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(name, "_business.sql") || name > cutoff {
			continue
		}
		raw, err := os.ReadFile(filepath.Join(testMigrationsDir, name))
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, name), raw, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

func mustExec(t *testing.T, store *Store, query string, args ...any) {
	t.Helper()
	if _, err := store.Writer().ExecContext(context.Background(), query, args...); err != nil {
		t.Fatalf("执行 SQL 失败: %v\n%s", err, query)
	}
}

func countRows(t *testing.T, store *Store, table, where string, args ...any) int64 {
	t.Helper()
	query := "SELECT COUNT(*) FROM " + table
	if where != "" {
		query += " WHERE " + where
	}
	var count int64
	if err := store.Reader().QueryRowContext(context.Background(), query, args...).Scan(&count); err != nil {
		t.Fatalf("计数 %s 失败: %v", table, err)
	}
	return count
}

func TestProjectIsolationMigrationQuarantinesLegacyGlobalData(t *testing.T) {
	ctx := context.Background()
	store, err := Open(filepath.Join(t.TempDir(), "sagept.db"), Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if _, err := Migrate(ctx, store, migrationsThrough(t, "0041")); err != nil {
		t.Fatalf("迁移到旧基线失败: %v", err)
	}

	projectA, serr := NewProject("项目 A", "", "standard")
	if serr != nil {
		t.Fatal(serr)
	}
	projectB, serr := NewProject("项目 B", "", "standard")
	if serr != nil {
		t.Fatal(serr)
	}
	if err := store.CreateProject(ctx, projectA); err != nil {
		t.Fatal(err)
	}
	if err := store.CreateProject(ctx, projectB); err != nil {
		t.Fatal(err)
	}
	now := time.Now().UTC().Format(time.RFC3339)
	mustExec(t, store, `
		INSERT INTO settings (key, value, encrypted, version, updated_at)
		VALUES ('skills_presets_seeded', '1', 0, 1, ?)`, now)

	mustExec(t, store, `
		INSERT INTO skills
		  (id, name, category, description, version, status, tool, input_schema,
		   timeout_seconds, max_concurrency, created_at, updated_at)
		VALUES ('skill-old', '旧全局技能', 'recon', '', '1.0.0', 'enabled',
		        'portscan', '{"type":"object"}', NULL, 1, ?, ?)`, now, now)
	mustExec(t, store, `
		INSERT INTO agents
		  (id, name, description, system_prompt, channel_id, max_iterations,
		   created_at, updated_at)
		VALUES ('agent-old', '旧全局智能体', '', '只做授权范围内的检查', NULL, 10, ?, ?)`,
		now, now)
	mustExec(t, store, `
		INSERT INTO pocs
		  (id, name, cve, type, definition, template_path, scope_ports, severity,
		   tags, sha256, created_at, updated_at)
		VALUES ('poc-old', '未经证实预置', NULL, 'declarative-http', 'id: old',
		        NULL, '[]', 'high', '[]', 'hash-old', ?, ?)`, now, now)
	mustExec(t, store, `
		INSERT INTO workflows
		  (id, project_id, name, description, trigger_type, definition, version,
		   status, created_at, updated_at)
		VALUES ('workflow-global', NULL, '旧全局工作流', '', 'manual',
		        '{"nodes":[],"edges":[]}', 1, 'enabled', ?, ?)`, now, now)
	mustExec(t, store, `
		INSERT INTO workflows
		  (id, project_id, name, description, trigger_type, definition, version,
		   status, created_at, updated_at)
		VALUES ('workflow-a', ?, '项目 A 工作流', '', 'manual',
		        '{"nodes":[],"edges":[]}', 1, 'enabled', ?, ?)`,
		projectA.ID, now, now)
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, file_path,
		   content_hash, updated_at)
		VALUES ('knowledge-global', NULL, 'old', 'sync', 'old-source',
		        '旧无项目知识', NULL, 'hash-k-g', ?)`, now)
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, project_id, collection, source_type, source_id, title, file_path,
		   content_hash, updated_at)
		VALUES ('knowledge-stale-project', 'missing-project', 'old', 'file',
		        NULL, '旧错挂知识', NULL, 'hash-stale', ?)`, now)
	mustExec(t, store, `
		INSERT INTO reports
		  (id, project_id, title, format, file_path, file_sha256, file_hmac, chain_seq, created_at)
		VALUES ('report-old', ?, '旧外部报告', 'md', '/tmp/old-report.md', 'h', 'm', 1, ?)`,
		projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO reports
		  (id, project_id, title, format, file_path, file_sha256, file_hmac, chain_seq, created_at)
		VALUES ('report-missing-project', 'missing-project', '旧错挂报告', 'md',
		        'relative.md', 'h', 'm', 1, ?)`, now)
	mustExec(t, store, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES ('session-unbound', NULL, '无项目会话', NULL, 0, ?, ?)`, now, now)
	mustExec(t, store, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES ('session-a', ?, 'A 会话', NULL, 0, ?, ?)`, projectA.ID, now, now)
	mustExec(t, store, `
		INSERT INTO workflow_runs
		  (id, workflow_id, workflow_def, project_id, trigger_type, status, created_at)
		VALUES ('run-unbound', 'workflow-global', '{}', NULL, 'manual', 'pending', ?)`, now)
	mustExec(t, store, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('cap-unbound', 'cap', 'write', 'session-unbound', NULL,
		        'message', 'args', 'succeeded', 1, ?)`, now)
	mustExec(t, store, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('cap-valid-a', 'cap', 'write', 'session-a', ?, 'message', 'args',
		        'succeeded', 1, ?)`, projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('cap-cross-session', 'cap', 'write', 'session-unbound', ?, 'message', 'args',
		        'succeeded', 1, ?)`, projectA.ID, now)

	if _, err := Migrate(ctx, store, testMigrationsDir); err != nil {
		t.Fatalf("执行项目隔离迁移失败: %v", err)
	}

	state, serr := store.GetIsolationState(ctx)
	if serr != nil {
		t.Fatal(serr)
	}
	if state.State != "pending" || state.LegacyItems < 7 {
		t.Fatalf("含旧全局数据时应进入待归类维护态: %+v", state)
	}
	for _, kind := range []string{
		"skill", "agent", "poc", "workflow", "knowledge_doc",
		"ai_session", "workflow_run", "ai_capability_execution",
	} {
		if countRows(t, store, "quarantine_items", "kind = ? AND status = 'quarantined'", kind) == 0 {
			t.Errorf("待归类区缺少 %s", kind)
		}
	}

	if got := countRows(t, store, "skills", "id = 'skill-old' AND owner_kind = 'unassigned' AND project_id IS NULL"); got != 1 {
		t.Fatal("旧技能必须保留并标记 unassigned")
	}
	if got := countRows(t, store, "workflows", "id = 'workflow-global' AND owner_kind = 'unassigned'"); got != 1 {
		t.Fatal("旧全局工作流必须进入待归类")
	}
	if got := countRows(t, store, "workflows", "id = 'workflow-a' AND owner_kind = 'project' AND project_id = ?", projectA.ID); got != 1 {
		t.Fatal("已有项目的旧工作流应保留原项目归属")
	}
	if got := countRows(t, store, "knowledge_docs", "id = 'knowledge-stale-project' AND owner_kind = 'unassigned'"); got != 1 {
		t.Fatal("指向不存在项目的旧知识必须进入待归类")
	}
	if got := countRows(t, store, "settings", "key = 'skills_presets_seeded'"); got != 0 {
		t.Fatal("旧技能待归类后应清除预置技能一次种子标记，启动时重新装入平台只读预置")
	}
	if countRows(t, store, "quarantine_items", "kind = 'report_external_path' AND legacy_id = 'report-old'") != 1 {
		t.Fatal("旧绝对路径报告必须登记待归类提示")
	}
	if countRows(t, store, "quarantine_items", "kind = 'report' AND legacy_id = 'report-missing-project'") != 1 {
		t.Fatal("指向不存在项目的旧报告必须进入待归类")
	}
	if got := countRows(t, store, "ai_capability_executions", "idempotency_key = 'cap-valid-a' AND project_id = ?", projectA.ID); got != 1 {
		t.Fatal("原有有效项目的能力执行记录应保留")
	}
	if got := countRows(t, store, "quarantined_ai_capability_executions", "idempotency_key = 'cap-unbound' AND project_id IS NULL"); got != 1 {
		t.Fatal("无项目能力执行必须原样保留在隔离表")
	}
	if got := countRows(t, store, "quarantined_ai_capability_executions", "idempotency_key = 'cap-cross-session'"); got != 1 {
		t.Fatal("引用无项目会话的能力执行必须留在隔离表，不能进入项目 A")
	}
	if got := countRows(t, store, "quarantine_items", "kind = 'ai_capability_execution' AND legacy_id = 'cap-cross-session'"); got != 1 {
		t.Fatal("会话归属不明的能力执行必须登记到待归类区")
	}

	// 待归类数据不得出现在任何项目、平台目录或内部默认知识/技能/POC 列表。
	projectACtx := projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectA.ID,
	})
	platformCtx := projectscope.WithContext(context.Background(), projectscope.Resolved{
		Class: projectscope.ClassPlatform,
	})
	for name, ctx := range map[string]context.Context{
		"project-a": projectACtx, "platform": platformCtx, "internal": context.Background(),
	} {
		docs, _, derr := store.ListKnowledgeDocs(ctx, "", "", 100, 0)
		if derr != nil {
			t.Fatalf("%s 列知识失败: %v", name, derr)
		}
		for _, d := range docs {
			if d.ID == "knowledge-global" || d.ID == "knowledge-stale-project" {
				t.Fatalf("%s 不得看到待归类知识 %s", name, d.ID)
			}
		}
		skills, _, skErr := store.ListSkills(ctx, "", "", "", 100, 0)
		if skErr != nil {
			t.Fatalf("%s 列技能失败: %v", name, skErr)
		}
		for _, sk := range skills {
			if sk.ID == "skill-old" {
				t.Fatalf("%s 不得看到待归类技能 skill-old", name)
			}
		}
		pocs, _, pErr := store.ListPocs(ctx, "", "", "", 100, 0)
		if pErr != nil {
			t.Fatalf("%s 列 POC 失败: %v", name, pErr)
		}
		for _, p := range pocs {
			if p.ID == "poc-old" {
				t.Fatalf("%s 不得看到待归类 POC poc-old", name)
			}
		}
	}
	sessions, _, serr := store.ListSessions(projectACtx, projectA.ID, "", 100, 0)
	if serr != nil || len(sessions) != 1 || sessions[0].ID != "session-a" {
		t.Fatalf("项目 A 只能看到自己的会话: %v %+v", serr, sessions)
	}

	done, err := Migrate(ctx, store, testMigrationsDir)
	if err != nil || len(done) != 0 {
		t.Fatalf("隔离迁移必须幂等: done=%v err=%v", done, err)
	}
}

func TestProjectScopedSchemaRejectsLegacyAndCrossProjectWrites(t *testing.T) {
	ctx := context.Background()
	store := openTestStore(t)
	projectA := mustProject(t, store, "A")
	projectB := mustProject(t, store, "B")
	now := time.Now().UTC().Format(time.RFC3339)

	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO skills
		  (id, name, category, version, status, tool, input_schema,
		   max_concurrency, created_at, updated_at)
		VALUES ('bad-skill', 'bad', 'recon', '1.0.0', 'enabled', 'portscan', '{}',
		        1, ?, ?)`,
		now, now); err == nil {
		t.Fatal("不写 owner_kind/project_id 的新技能必须被拒绝")
	}

	mustExec(t, store, `
		INSERT INTO skills
		  (id, owner_kind, project_id, name, category, version, status, tool,
		   input_schema, max_concurrency, created_at, updated_at)
		VALUES ('skill-a', 'project', ?, '同名技能', 'recon', '1.0.0', 'enabled',
		        'portscan', '{}', 1, ?, ?)`, projectA.ID, now, now)
	mustExec(t, store, `
		INSERT INTO skills
		  (id, owner_kind, project_id, name, category, version, status, tool,
		   input_schema, max_concurrency, created_at, updated_at)
		VALUES ('skill-b', 'project', ?, '同名技能', 'recon', '1.0.0', 'enabled',
		        'portscan', '{}', 1, ?, ?)`, projectB.ID, now, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO skills
		  (id, owner_kind, project_id, name, category, version, status, tool,
		   input_schema, max_concurrency, created_at, updated_at)
		VALUES ('skill-a-dup', 'project', ?, '同名技能', 'recon', '1.0.0', 'enabled',
		        'portscan', '{}', 1, ?, ?)`, projectA.ID, now, now); err == nil {
		t.Fatal("同一项目同名技能必须冲突")
	}

	mustExec(t, store, `
		INSERT INTO agents
		  (id, owner_kind, project_id, name, system_prompt, created_at, updated_at)
		VALUES ('agent-a', 'project', ?, '同名智能体', '只做授权检查', ?, ?)`,
		projectA.ID, now, now)
	mustExec(t, store, `
		INSERT INTO agents
		  (id, owner_kind, project_id, name, system_prompt, created_at, updated_at)
		VALUES ('agent-b', 'project', ?, '同名智能体', '只做授权检查', ?, ?)`,
		projectB.ID, now, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO agent_skills (agent_id, skill_id) VALUES ('agent-a', 'skill-b')`); err == nil {
		t.Fatal("跨项目智能体技能绑定必须被数据库拒绝")
	}

	mustExec(t, store, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES ('session-a', ?, 'A 会话', '', 0, ?, ?)`, projectA.ID, now, now)
	mustExec(t, store, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES ('session-b', ?, 'B 会话', '', 0, ?, ?)`, projectB.ID, now, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO ai_sessions
		  (id, project_id, title, model, token_used, created_at, updated_at)
		VALUES ('session-unbound-new', NULL, '非法未绑定', '', 0, ?, ?)`, now, now); err == nil {
		t.Fatal("新 AI 会话必须绑定项目")
	}

	mustExec(t, store, `
		INSERT INTO execution_plans
		  (id, plan_key, project_id, version, title, content_hash, created_at)
		VALUES ('plan-a', 'same-key', ?, 1, 'A 计划', 'hash-a', ?)`, projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO execution_plans
		  (id, plan_key, project_id, version, title, content_hash, created_at)
		VALUES ('plan-b', 'same-key', ?, 1, 'B 计划', 'hash-b', ?)`, projectB.ID, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO execution_plans
		  (id, plan_key, project_id, version, title, content_hash, created_at)
		VALUES ('plan-a-dup', 'same-key', ?, 1, '重复计划', 'hash-dup', ?)`,
		projectA.ID, now); err == nil {
		t.Fatal("同一项目相同计划版本必须冲突")
	}

	mustExec(t, store, `
		INSERT INTO scheduled_plans
		  (id, name, project_id, tool, target, ports, schedule_kind, schedule_value,
		   enabled, next_run_at, created_at, updated_at)
		VALUES ('schedule-a', '同名计划', ?, 'portscan', '10.0.0.1', NULL, 'daily',
		        '09:00', 1, ?, ?, ?)`, projectA.ID, now, now, now)
	mustExec(t, store, `
		INSERT INTO scheduled_plans
		  (id, name, project_id, tool, target, ports, schedule_kind, schedule_value,
		   enabled, next_run_at, created_at, updated_at)
		VALUES ('schedule-b', '同名计划', ?, 'portscan', '10.0.0.2', NULL, 'daily',
		        '09:00', 1, ?, ?, ?)`, projectB.ID, now, now, now)

	mustExec(t, store, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('same-idem', 'cap', 'write', 'session-a', ?, 'message', 'args',
		        'succeeded', 1, ?)`, projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('same-idem', 'cap', 'write', 'session-b', ?, 'message', 'args',
		        'succeeded', 1, ?)`, projectB.ID, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO ai_capability_executions
		  (idempotency_key, capability_id, operation, session_id, project_id,
		   user_message_id, args_hash, status, started_at_ms, started_at)
		VALUES ('cross-session', 'cap', 'write', 'session-a', ?, 'message', 'args',
		        'succeeded', 1, ?)`, projectB.ID, now); err == nil {
		t.Fatal("能力执行不得引用其他项目的会话")
	}

	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, owner_kind, project_id, collection, source_type, source_id, title,
		   content_hash, updated_at)
		VALUES ('know-a', 'project', ?, 'c', 'sync', 'same-source', 'A',
		        'same-hash', ?)`, projectA.ID, now)
	mustExec(t, store, `
		INSERT INTO knowledge_docs
		  (id, owner_kind, project_id, collection, source_type, source_id, title,
		   content_hash, updated_at)
		VALUES ('know-b', 'project', ?, 'c', 'sync', 'same-source', 'B',
		        'same-hash', ?)`, projectB.ID, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO knowledge_docs
		  (id, owner_kind, project_id, collection, source_type, source_id, title,
		   content_hash, updated_at)
		VALUES ('know-dup', 'project', ?, 'c', 'sync', 'same-source', 'dup',
		        'same-hash', ?)`, projectA.ID, now); err == nil {
		t.Fatal("同一项目重复知识来源必须冲突")
	}

	// 跨项目父对象 / 归属修改 / 关联写入必须由 SQLite 触发器拒绝。
	taskA := mustTask(t, store, projectA.ID, "10.0.0.1")
	taskB := mustTask(t, store, projectB.ID, "10.0.0.2")
	if _, err := store.Writer().ExecContext(ctx, `
		UPDATE tasks SET project_id = ? WHERE id = ?`, projectB.ID, taskA.ID); err == nil {
		t.Fatal("任务项目归属创建后不可变更")
	}
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO scan_results (id, task_id, project_id, host, port, state, scanned_at)
		VALUES ('scan-cross', ?, ?, '10.0.0.1', 80, 'open', ?)`,
		taskA.ID, projectB.ID, now); err == nil {
		t.Fatal("扫描结果不得引用其他项目的任务")
	}
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO findings (id, task_id, project_id, finding_type, value, source_target, found_at)
		VALUES ('finding-cross', ?, ?, 'subdomain', 'x.example', 'example.com', ?)`,
		taskA.ID, projectB.ID, now); err == nil {
		t.Fatal("发现结果不得引用其他项目的任务")
	}
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO reports (id, project_id, title, format, file_path, file_sha256, file_hmac, chain_seq, created_at)
		VALUES ('report-missing', 'no-such-project', 'x', 'md', 'reports/x.md', 'h', 'm', 1, ?)`, now); err == nil {
		t.Fatal("报告不得关联不存在的项目")
	}
	mustExec(t, store, `
		INSERT INTO task_retry_jobs
		  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at,
		   status, idem_key, created_at, updated_at)
		VALUES ('retry-a', ?, ?, ?, 1, ?, 'scheduled', 'same-retry-key', ?, ?)`,
		projectA.ID, taskA.ID, taskA.AttemptGroupID, now, now, now)
	mustExec(t, store, `
		INSERT INTO task_retry_jobs
		  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at,
		   status, idem_key, created_at, updated_at)
		VALUES ('retry-b', ?, ?, ?, 1, ?, 'scheduled', 'same-retry-key', ?, ?)`,
		projectB.ID, taskB.ID, taskB.AttemptGroupID, now, now, now)
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO task_retry_jobs
		  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at,
		   status, idem_key, created_at, updated_at)
		VALUES ('retry-a-dup', ?, ?, ?, 1, ?, 'scheduled', 'same-retry-key', ?, ?)`,
		projectA.ID, taskA.ID, taskA.AttemptGroupID, now, now, now); err == nil {
		t.Fatal("同项目内自动重试幂等键必须唯一")
	}
	if _, err := store.Writer().ExecContext(ctx, `
		INSERT INTO task_retry_jobs
		  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at,
		   status, idem_key, created_at, updated_at)
		VALUES ('retry-cross', ?, ?, ?, 2, ?, 'scheduled', 'cross-key', ?, ?)`,
		projectA.ID, taskB.ID, taskB.AttemptGroupID, now, now, now); err == nil {
		t.Fatal("自动重试任务不得引用其他项目的来源任务")
	}
}

func TestProjectScopedPocAndKnowledgeCatalogsDoNotCrossProjects(t *testing.T) {
	store := openTestStore(t)
	ctx := context.Background()
	projectA := mustProject(t, store, "目录隔离 A")
	projectB := mustProject(t, store, "目录隔离 B")
	ctxA := projectscope.WithContext(ctx, projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectA.ID,
	})
	ctxB := projectscope.WithContext(ctx, projectscope.Resolved{
		Class: projectscope.ClassProject, ProjectID: projectB.ID,
	})
	platformCtx := projectscope.WithContext(ctx, projectscope.Resolved{
		Class: projectscope.ClassPlatform,
	})

	pocPlatform := NewPoc("平台预置", "", PocTypeDeclarativeTCP, "id: platform", "",
		nil, VulnSeverityInfo, nil, "hash-platform")
	if err := store.CreatePoc(ctx, pocPlatform); err != nil {
		t.Fatalf("创建平台 POC 失败: %v", err)
	}
	pocA := NewPoc("A POC", "", PocTypeDeclarativeTCP, "id: a", "",
		nil, VulnSeverityHigh, nil, "hash-a")
	pocA.OwnerKind, pocA.ProjectID = "project", projectA.ID
	if err := store.CreatePoc(ctx, pocA); err != nil {
		t.Fatalf("创建 A POC 失败: %v", err)
	}
	pocB := NewPoc("B POC", "", PocTypeDeclarativeTCP, "id: b", "",
		nil, VulnSeverityHigh, nil, "hash-b")
	pocB.OwnerKind, pocB.ProjectID = "project", projectB.ID
	if err := store.CreatePoc(ctx, pocB); err != nil {
		t.Fatalf("创建 B POC 失败: %v", err)
	}
	// 内部/后台执行只看平台目录；项目作用域只看平台 + 自己；绝不跨项目。
	if rows, total, serr := store.ListPocs(ctx, "", "", "", 50, 0); serr != nil || total != 1 ||
		rows[0].ID != pocPlatform.ID {
		t.Fatalf("内部 POC 目录应只见平台目录: %v %+v", serr, rows)
	}
	if rows, total, serr := store.ListPocs(ctxA, "", "", "", 50, 0); serr != nil || total != 2 {
		t.Fatalf("A 应见平台 + A 的 POC: %v %+v", serr, rows)
	}
	if rows, total, serr := store.ListPocs(ctxB, "", "", "", 50, 0); serr != nil || total != 2 {
		t.Fatalf("B 应见平台 + B 的 POC: %v %+v", serr, rows)
	}
	if _, serr := store.GetPoc(ctxA, pocB.ID); serr == nil ||
		serr.Code != "PROJECT_OBJECT_NOT_FOUND" {
		t.Fatalf("A 不得按 ID 读取 B 的 POC: %+v", serr)
	}
	if _, found, serr := store.FindPocBySha256(platformCtx, "hash-a"); serr != nil || found {
		t.Fatalf("平台上下文不得命中项目 POC: %v %t", serr, found)
	}

	docPlatform := NewKnowledgeDoc(KnowledgeCollectionUserNotes, KnowledgeSourceFile, "", "平台文档")
	docPlatform.ContentHash = "doc-platform"
	docA := NewProjectKnowledgeDoc(projectA.ID, KnowledgeCollectionUserNotes,
		KnowledgeSourceFile, "", "A 文档")
	docA.ContentHash = "doc-a"
	docB := NewProjectKnowledgeDoc(projectB.ID, KnowledgeCollectionUserNotes,
		KnowledgeSourceFile, "", "B 文档")
	docB.ContentHash = "doc-b"
	for _, doc := range []KnowledgeDocRow{docPlatform, docA, docB} {
		doc := doc
		if err := store.WithWriteTx(ctx, func(tx *sql.Tx) error {
			return store.CreateKnowledgeDocTx(ctx, tx, doc, ChunkContent(doc.Title))
		}); err != nil {
			t.Fatalf("创建知识文档 %s 失败: %v", doc.ID, err)
		}
	}
	if docs, _, derr := store.ListKnowledgeDocs(ctxA, "", "", 50, 0); derr != nil ||
		len(docs) != 1 || docs[0].ID != docA.ID {
		t.Fatalf("A 只能看到自己的知识文档: %v %+v", derr, docs)
	}
	if docs, _, derr := store.ListKnowledgeDocs(ctxB, "", "", 50, 0); derr != nil ||
		len(docs) != 1 || docs[0].ID != docB.ID {
		t.Fatalf("B 只能看到自己的知识文档: %v %+v", derr, docs)
	}
	if docs, _, derr := store.ListKnowledgeDocs(platformCtx, "", "", 50, 0); derr != nil ||
		len(docs) != 1 || docs[0].ID != docPlatform.ID {
		t.Fatalf("平台目录只能看到平台知识: %v %+v", derr, docs)
	}
	if _, derr := store.GetKnowledgeDoc(ctxA, docB.ID); derr == nil ||
		status.As(derr).Code != status.CodeProjectObjectNotFound {
		t.Fatalf("A 不得按 ID 读取 B 的知识文档: %v", derr)
	}
}
