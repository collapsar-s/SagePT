package storage

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/sagept/sagept/core/internal/status"
)

func executionPlanTestErr(err *status.Error) error {
	if err == nil {
		return nil
	}
	return err
}

func TestExecutionPlanMigrationFrom0040PreservesAuthorizationFacts(t *testing.T) {
	dir := t.TempDir()
	entries, err := os.ReadDir(testMigrationsDir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".sql") {
			names = append(names, entry.Name())
		}
	}
	sort.Strings(names)
	copyMigration := func(name string) {
		raw, rerr := os.ReadFile(filepath.Join(testMigrationsDir, name))
		if rerr != nil {
			t.Fatal(rerr)
		}
		if werr := os.WriteFile(filepath.Join(dir, name), raw, 0o600); werr != nil {
			t.Fatal(werr)
		}
	}
	for _, name := range names {
		if name < "0040_" {
			copyMigration(name)
		}
	}

	dbPath := filepath.Join(t.TempDir(), "sagept.db")
	s, err := Open(dbPath, Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	ctx := context.Background()
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO projects
		  (id, name, description, status, roe_level, owner_id, created_at, updated_at)
		VALUES ('p1', '0040 项目', '', 'active', 'standard', '',
		        '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO tasks
		  (id, project_id, type, tool, target, source, status, progress, config,
		   created_at, attempt_group_id, attempt_no, previous_task_id, trigger_kind,
		   spec_hash)
		VALUES
		  ('T1', 'p1', 'port_scan', '内置 portscan', '10.0.0.1', 'workflow',
		   'pending', 0, '{}', '2026-01-01T00:00:01Z', 'T1', 1, NULL, 'initial', 'hash-1'),
		  ('T2', 'p1', 'port_scan', '内置 portscan', '10.0.0.1', 'workflow',
		   'failed', 0, '{}', '2026-01-01T00:00:02Z', 'T1', 2, 'T1', 'manual_retry', 'hash-2')`); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO task_origins
		  (task_id, channel, root_ref, parent_ref, item_ref, label, created_at)
		VALUES ('T1', 'workflow', 'run-1', 'node-1', 'step-1', '工作流节点',
		        '2026-01-01T00:00:01Z')`); err != nil {
		t.Fatal(err)
	}

	for _, name := range names {
		if name >= "0040_" && name < "0041_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0039 升级到 0040 失败: %v", err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO authorization_baselines
		  (id, project_id, version, status, allowed_actions, allowed_targets,
		   allowed_ports, approval_required_risks, not_before, expires_at,
		   budget_json, created_by, created_at)
		VALUES ('b1', 'p1', 1, 'active', '["initial","start"]', '["10.0.0.1"]',
		        '80', '["high"]', '', '', '{}', 'user', '2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	futureExpiry := time.Now().UTC().Add(24 * time.Hour).Format(time.RFC3339)
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO authorization_decisions
		  (id, project_id, baseline_id, baseline_version, task_id, attempt_group_id,
		   attempt_no, action, trigger_kind, tool_id, risk_level, target, ports_json,
		   spec_hash, origin_summary, decision, reason_code, reason_message,
		   expires_at, created_by, created_at)
		VALUES ('d1', 'p1', 'b1', 1, 'T1', 'T1', 1, 'initial', 'initial',
		        '内置 portscan', 'low', '10.0.0.1', '[80]', 'hash-1', '{}',
		        'approval_required', 'risk_approval_required', '需要审批',
		        ?, 'user', '2026-01-01T00:00:01Z')`, futureExpiry); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO approval_requests
		  (id, project_id, decision_id, task_id, attempt_group_id, attempt_no,
		   spec_hash, scope_snapshot, status, requested_by, requested_at, expires_at)
		VALUES ('a1', 'p1', 'd1', 'T1', 'T1', 1, 'hash-1', '{}', 'pending',
		        'user', '2026-01-01T00:00:01Z', ?)`, futureExpiry); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		UPDATE tasks
		   SET authorization_decision_id = 'd1', approval_request_id = 'a1',
		       stop_requested_at = '2026-01-01T00:01:00Z', stop_reason = '旧停止请求'
		 WHERE id = 'T1'`); err != nil {
		t.Fatal(err)
	}

	for _, name := range names {
		if name >= "0041_" {
			copyMigration(name)
		}
	}
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatalf("0040 升级到 0041 失败: %v", err)
	}

	t1, gerr := s.GetTask(ctx, "T1")
	if gerr != nil {
		t.Fatal(gerr)
	}
	t2, gerr := s.GetTask(ctx, "T2")
	if gerr != nil {
		t.Fatal(gerr)
	}
	if t1.PlanVersionID != "" || t1.PlanStepID != "" ||
		t2.PlanVersionID != "" || t2.PlanStepID != "" {
		t.Fatalf("历史任务不得伪造计划绑定: T1=%+v T2=%+v", t1, t2)
	}
	if t1.AuthorizationDecisionID != "d1" || t1.ApprovalRequestID != "a1" ||
		t1.AuthorizationState != "approval_required" ||
		t1.StopRequestedAt == "" || t1.StopReason != "旧停止请求" {
		t.Fatalf("0040 授权与停止事实应完整保留: %+v", t1)
	}
	if t2.AttemptNo != 2 || t2.PreviousTaskID != "T1" || t2.SpecHash != "hash-2" {
		t.Fatalf("尝试字段应完整保留: %+v", t2)
	}
	if !t1.HasOrigin || t1.Origin.Channel != "workflow" || t1.Origin.RootRef != "run-1" {
		t.Fatalf("task_origins 应保留: %+v", t1.Origin)
	}
	var count int
	for _, table := range []string{
		"execution_plans", "execution_plan_steps", "execution_plan_reviews",
	} {
		if err := s.Reader().QueryRowContext(ctx, "SELECT COUNT(*) FROM "+table).Scan(&count); err != nil {
			t.Fatal(err)
		}
		if count != 0 {
			t.Fatalf("迁移不得伪造 %s 记录，实际 %d 条", table, count)
		}
	}
	for _, column := range []string{"plan_version_id", "plan_step_id"} {
		var found bool
		rows, qerr := s.Reader().QueryContext(ctx, `PRAGMA table_info(tasks)`)
		if qerr != nil {
			t.Fatal(qerr)
		}
		for rows.Next() {
			var cid int
			var name, typ string
			var notNull, pk int
			var dflt any
			if err := rows.Scan(&cid, &name, &typ, &notNull, &dflt, &pk); err != nil {
				rows.Close()
				t.Fatal(err)
			}
			if name == column {
				found = true
			}
		}
		rows.Close()
		if !found {
			t.Fatalf("0041 未添加 tasks.%s", column)
		}
	}
}

func TestExecutionPlanContentHashAndLifecycleStorage(t *testing.T) {
	dir := t.TempDir()
	entries, err := os.ReadDir(testMigrationsDir)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, entry := range entries {
		if strings.HasSuffix(entry.Name(), ".sql") {
			names = append(names, entry.Name())
		}
	}
	sort.Strings(names)
	for _, name := range names {
		raw, rerr := os.ReadFile(filepath.Join(testMigrationsDir, name))
		if rerr != nil {
			t.Fatal(rerr)
		}
		if werr := os.WriteFile(filepath.Join(dir, name), raw, 0o600); werr != nil {
			t.Fatal(werr)
		}
	}
	dbPath := filepath.Join(t.TempDir(), "sagept.db")
	s, err := Open(dbPath, Options{})
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	ctx := context.Background()
	if _, err := Migrate(ctx, s, dir); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Writer().ExecContext(ctx, `
		INSERT INTO projects
		  (id, name, description, status, roe_level, owner_id, created_at, updated_at)
		VALUES ('p1', '计划存储项目', '', 'active', 'standard', '',
		        '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	now, perr := time.Parse(time.RFC3339, "2026-01-01T00:00:00Z")
	if perr != nil {
		t.Fatal(perr)
	}
	baseline, err := func() (AuthorizationBaselineRow, error) {
		var out AuthorizationBaselineRow
		werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			var cerr error
			out, cerr = s.CreateAuthorizationBaselineTx(ctx, tx, AuthorizationBaselineRow{
				ProjectID: "p1", AllowedActions: []string{"initial", "start"},
				AllowedTargets: []string{"127.0.0.1"}, BudgetJSON: "{}",
				CreatedBy: "user", CreatedAt: "2026-01-01T00:00:00Z",
			})
			return cerr
		})
		return out, werr
	}()
	if err != nil {
		t.Fatal(err)
	}
	makePlan := func(params string) (ExecutionPlanRow, []ExecutionPlanStepRow) {
		var out ExecutionPlanRow
		var stepsOut []ExecutionPlanStepRow
		werr := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
			var cerr error
			out, stepsOut, cerr = s.CreateExecutionPlanTx(ctx, tx, ExecutionPlanRow{
				PlanKey: "plan-key-1", ProjectID: "p1", Status: PlanStatusDraft,
				Title: "基线测试计划", BaselineID: baseline.ID,
				BaselineVersion: baseline.Version, BudgetJSON: `{"max_tasks": 1}`,
				CreatedBy: "user", CreatedAt: "2026-01-01T00:00:00Z",
			}, []ExecutionPlanStepRow{{
				StepKey: "step-1", StepNo: 1, Title: "探测", Action: "port_scan",
				ToolID: "内置 portscan", Target: "127.0.0.1", Ports: []int{80},
				ParamsJSON: params, RiskLevel: "low",
				ExpectedOutputs: "[]", DependsOn: "[]",
				StopCondition: "达到上限停止",
			}})
			return cerr
		})
		if werr != nil {
			t.Fatal(werr)
		}
		return out, stepsOut
	}
	v1, steps1 := makePlan(`{"b": 2, "a": 1}`)
	v2, steps2 := makePlan(`{"a": 1.0, "b": 2}`)
	if v1.Version != 1 || v2.Version != 2 {
		t.Fatalf("同 plan_key 版本应递增: v1=%d v2=%d", v1.Version, v2.Version)
	}
	if v1.ContentHash == "" || v1.ContentHash != v2.ContentHash {
		t.Fatalf("等价 JSON 空白/数字/键序应得到同一计划摘要: %s vs %s",
			v1.ContentHash, v2.ContentHash)
	}
	if steps1[0].SpecHash == "" || steps1[0].SpecHash != steps2[0].SpecHash ||
		steps1[0].ContentHash != steps2[0].ContentHash {
		t.Fatalf("等价步骤参数应得到同一摘要: %+v vs %+v", steps1[0], steps2[0])
	}
	if err := VerifyExecutionPlanIntegrity(v1, steps1); err != nil {
		t.Fatalf("新计划摘要应校验通过: %v", err)
	}
	tampered := append([]ExecutionPlanStepRow(nil), steps1...)
	tampered[0].ParamsJSON = `{"a":9}`
	if err := VerifyExecutionPlanIntegrity(v1, tampered); err == nil {
		t.Fatalf("篡改步骤参数后摘要校验必须失败")
	}

	// 提交/批准 v1；创建 v2 并批准后，v1 变为 superseded。
	var submitted ExecutionPlanRow
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr *status.Error
		submitted, serr = s.SubmitExecutionPlanTx(ctx, tx, v1.ID, "user", now)
		return executionPlanTestErr(serr)
	}); err != nil {
		t.Fatal(err)
	}
	if submitted.Status != PlanStatusPendingApproval {
		t.Fatalf("提交后应 pending_approval: %+v", submitted)
	}
	var approved ExecutionPlanRow
	var superseded []string
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr *status.Error
		approved, superseded, _, serr = s.ApproveExecutionPlanTx(
			ctx, tx, v1.ID, "user", "批准", now)
		return executionPlanTestErr(serr)
	}); err != nil {
		t.Fatal(err)
	}
	if approved.Status != PlanStatusApproved || len(superseded) != 0 {
		t.Fatalf("v1 应批准且无旧版本: %+v %v", approved, superseded)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		_, serr := s.SubmitExecutionPlanTx(ctx, tx, v2.ID, "user", now)
		return executionPlanTestErr(serr)
	}); err != nil {
		t.Fatal(err)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		var serr *status.Error
		approved, superseded, _, serr = s.ApproveExecutionPlanTx(
			ctx, tx, v2.ID, "user", "批准 v2", now)
		return executionPlanTestErr(serr)
	}); err != nil {
		t.Fatal(err)
	}
	if len(superseded) != 1 || superseded[0] != v1.ID {
		t.Fatalf("批准 v2 应替代 v1: %v", superseded)
	}
	old, serr := s.GetExecutionPlan(ctx, v1.ID)
	if serr != nil || old.Status != PlanStatusSuperseded || old.SupersededBy != v2.ID {
		t.Fatalf("v1 应为 superseded 且指向 v2: %+v %v", old, serr)
	}
	reviews, serr := s.ListExecutionPlanReviews(ctx, v1.ID)
	if serr != nil || len(reviews) != 3 {
		t.Fatalf("v1 应有 submitted/approved/superseded 三条记录: %+v %v", reviews, serr)
	}
	if err := s.WithWriteTx(ctx, func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, `
			UPDATE execution_plans SET expires_at = ? WHERE id = ?`,
			now.Add(time.Minute).Format(time.RFC3339), v2.ID); err != nil {
			return err
		}
		expired, _, eerr := s.ExpireExecutionPlansTx(ctx, tx, now.Add(2*time.Minute))
		if eerr != nil {
			return eerr
		}
		if len(expired) != 1 || expired[0] != v2.ID {
			return fmt.Errorf("应过期 v2，实际 %v", expired)
		}
		return nil
	}); err != nil {
		t.Fatal(err)
	}
	got, gerr := s.GetExecutionPlan(ctx, v2.ID)
	if gerr != nil || got.Status != PlanStatusExpired {
		t.Fatalf("v2 应过期: %+v %v", got, gerr)
	}
}
