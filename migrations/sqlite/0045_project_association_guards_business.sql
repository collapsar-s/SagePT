-- ============================================================================
-- 0045 · 项目归属不可变与跨对象关联数据库护栏
--
-- 核心仓储仍是主要校验点；这里补数据库级兜底，防止脚本、迁移或遗漏的
-- SQL 路径把一个项目的任务、资产、发现、结果、审批和报告写到另一项目。
-- 既有异常行不删除，触发器只约束之后的写入与修改。
-- ============================================================================

CREATE TRIGGER trg_tasks_project_immutable
BEFORE UPDATE OF project_id ON tasks
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '任务的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_assets_project_immutable
BEFORE UPDATE OF project_id ON assets
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '资产的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_vulns_project_immutable
BEFORE UPDATE OF project_id ON vulns
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '漏洞的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_reports_project_immutable
BEFORE UPDATE OF project_id ON reports
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '报告台账的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_execution_plans_project_immutable
BEFORE UPDATE OF project_id ON execution_plans
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '执行计划的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_scheduled_plans_project_immutable
BEFORE UPDATE OF project_id ON scheduled_plans
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '定时计划的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_scan_results_project_immutable
BEFORE UPDATE OF project_id ON scan_results
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '扫描结果的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_findings_project_immutable
BEFORE UPDATE OF project_id ON findings
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '发现结果的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_asset_changes_project_immutable
BEFORE UPDATE OF project_id ON asset_changes
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '资产变化的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_asset_relations_project_immutable
BEFORE UPDATE OF project_id ON asset_relations
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '资产关系的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_authorization_baselines_project_immutable
BEFORE UPDATE OF project_id ON authorization_baselines
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '授权基线的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_authorization_decisions_project_immutable
BEFORE UPDATE OF project_id ON authorization_decisions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '授权决定的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_approval_requests_project_immutable
BEFORE UPDATE OF project_id ON approval_requests
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '审批单的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_task_retry_jobs_project_immutable
BEFORE UPDATE OF project_id ON task_retry_jobs
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '自动重试任务的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_reports_project_exists_insert
BEFORE INSERT ON reports
WHEN NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, '报告必须关联存在的项目');
END;

CREATE TRIGGER trg_task_retry_jobs_scope_insert
BEFORE INSERT ON task_retry_jobs
WHEN NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.origin_task_id AND t.project_id = NEW.project_id)
  OR (NEW.derived_task_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.derived_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '自动重试任务与原任务/派生任务必须属于同一项目');
END;

CREATE TRIGGER trg_task_retry_jobs_scope_update
BEFORE UPDATE OF project_id, origin_task_id, derived_task_id ON task_retry_jobs
WHEN NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.origin_task_id AND t.project_id = NEW.project_id)
  OR (NEW.derived_task_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.derived_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '自动重试任务与原任务/派生任务必须属于同一项目');
END;

CREATE TRIGGER trg_workflow_step_tasks_scope_insert
BEFORE INSERT ON workflow_run_step_tasks
WHEN NOT EXISTS (
  SELECT 1
    FROM workflow_run_steps s
    JOIN workflow_runs r ON r.id = s.run_id
    JOIN tasks t ON t.id = NEW.task_id
   WHERE s.id = NEW.step_id
     AND t.project_id = r.project_id
)
BEGIN
  SELECT RAISE(ABORT, '工作流步骤任务必须属于同一项目');
END;

CREATE TRIGGER trg_workflow_step_tasks_scope_update
BEFORE UPDATE OF step_id, task_id ON workflow_run_step_tasks
WHEN NOT EXISTS (
  SELECT 1
    FROM workflow_run_steps s
    JOIN workflow_runs r ON r.id = s.run_id
    JOIN tasks t ON t.id = NEW.task_id
   WHERE s.id = NEW.step_id
     AND t.project_id = r.project_id
)
BEGIN
  SELECT RAISE(ABORT, '工作流步骤任务必须属于同一项目');
END;

CREATE TRIGGER trg_tasks_project_refs_insert
BEFORE INSERT ON tasks
WHEN (NEW.parent_task_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.parent_task_id AND p.project_id = NEW.project_id))
  OR (NEW.retry_of IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.retry_of AND p.project_id = NEW.project_id))
  OR (NEW.previous_task_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.previous_task_id AND p.project_id = NEW.project_id))
  OR (NEW.plan_version_id <> '' AND NOT EXISTS (
        SELECT 1 FROM execution_plans p
         WHERE p.id = NEW.plan_version_id AND p.project_id = NEW.project_id))
  OR (NEW.plan_step_id <> '' AND NOT EXISTS (
        SELECT 1 FROM execution_plan_steps s
          JOIN execution_plans p ON p.id = s.plan_id
         WHERE s.id = NEW.plan_step_id
           AND p.id = NEW.plan_version_id
           AND p.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '任务关联对象必须属于同一项目');
END;

CREATE TRIGGER trg_tasks_project_refs_update
BEFORE UPDATE OF parent_task_id, retry_of, previous_task_id,
                 plan_version_id, plan_step_id ON tasks
WHEN (NEW.parent_task_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.parent_task_id AND p.project_id = NEW.project_id))
  OR (NEW.retry_of IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.retry_of AND p.project_id = NEW.project_id))
  OR (NEW.previous_task_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM tasks p
         WHERE p.id = NEW.previous_task_id AND p.project_id = NEW.project_id))
  OR (NEW.plan_version_id <> '' AND NOT EXISTS (
        SELECT 1 FROM execution_plans p
         WHERE p.id = NEW.plan_version_id AND p.project_id = NEW.project_id))
  OR (NEW.plan_step_id <> '' AND NOT EXISTS (
        SELECT 1 FROM execution_plan_steps s
          JOIN execution_plans p ON p.id = s.plan_id
         WHERE s.id = NEW.plan_step_id
           AND p.id = NEW.plan_version_id
           AND p.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '任务关联对象必须属于同一项目');
END;

CREATE TRIGGER trg_scan_results_project_insert
BEFORE INSERT ON scan_results
WHEN NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '扫描结果必须属于来源任务所在项目');
END;

CREATE TRIGGER trg_scan_results_project_update
BEFORE UPDATE OF task_id, project_id ON scan_results
WHEN NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '扫描结果必须属于来源任务所在项目');
END;

CREATE TRIGGER trg_findings_project_insert
BEFORE INSERT ON findings
WHEN NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '发现结果必须属于来源任务所在项目');
END;

CREATE TRIGGER trg_findings_project_update
BEFORE UPDATE OF task_id, project_id ON findings
WHEN NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '发现结果必须属于来源任务所在项目');
END;

CREATE TRIGGER trg_asset_changes_project_insert
BEFORE INSERT ON asset_changes
WHEN NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.asset_id AND a.project_id = NEW.project_id)
  OR (NEW.source_task_id <> '' AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.source_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '资产变化必须属于同一项目');
END;

CREATE TRIGGER trg_asset_changes_project_update
BEFORE UPDATE OF asset_id, project_id, source_task_id ON asset_changes
WHEN NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.asset_id AND a.project_id = NEW.project_id)
  OR (NEW.source_task_id <> '' AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.source_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '资产变化必须属于同一项目');
END;

CREATE TRIGGER trg_asset_relations_project_insert
BEFORE INSERT ON asset_relations
WHEN NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.from_asset_id AND a.project_id = NEW.project_id)
  OR NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.to_asset_id AND a.project_id = NEW.project_id)
  OR (NEW.source_task_id <> '' AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.source_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '资产关系两端与来源任务必须属于同一项目');
END;

CREATE TRIGGER trg_asset_relations_project_update
BEFORE UPDATE OF project_id, from_asset_id, to_asset_id, source_task_id
ON asset_relations
WHEN NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.from_asset_id AND a.project_id = NEW.project_id)
  OR NOT EXISTS (
       SELECT 1 FROM assets a
        WHERE a.id = NEW.to_asset_id AND a.project_id = NEW.project_id)
  OR (NEW.source_task_id <> '' AND NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.source_task_id AND t.project_id = NEW.project_id))
BEGIN
  SELECT RAISE(ABORT, '资产关系两端与来源任务必须属于同一项目');
END;

CREATE TRIGGER trg_vulns_task_project_insert
BEFORE INSERT ON vulns
WHEN NEW.task_id <> '' AND NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '漏洞来源任务必须属于同一项目');
END;

CREATE TRIGGER trg_vulns_task_project_update
BEFORE UPDATE OF task_id, project_id ON vulns
WHEN NEW.task_id <> '' AND NOT EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '漏洞来源任务必须属于同一项目');
END;

CREATE TRIGGER trg_approval_requests_project_insert
BEFORE INSERT ON approval_requests
WHEN NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id)
  OR NOT EXISTS (
       SELECT 1 FROM authorization_decisions d
        WHERE d.id = NEW.decision_id AND d.project_id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, '审批单、任务与授权决定必须属于同一项目');
END;

CREATE TRIGGER trg_approval_requests_project_update
BEFORE UPDATE OF project_id, task_id, decision_id ON approval_requests
WHEN NOT EXISTS (
       SELECT 1 FROM tasks t
        WHERE t.id = NEW.task_id AND t.project_id = NEW.project_id)
  OR NOT EXISTS (
       SELECT 1 FROM authorization_decisions d
        WHERE d.id = NEW.decision_id AND d.project_id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, '审批单、任务与授权决定必须属于同一项目');
END;

CREATE TRIGGER trg_authorization_decisions_project_ref
BEFORE INSERT ON authorization_decisions
WHEN NEW.task_id <> '' AND EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id <> NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '授权决定引用的任务属于其他项目');
END;

CREATE TRIGGER trg_authorization_decisions_project_ref_update
BEFORE UPDATE OF project_id, task_id ON authorization_decisions
WHEN NEW.task_id <> '' AND EXISTS (
  SELECT 1 FROM tasks t
   WHERE t.id = NEW.task_id AND t.project_id <> NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '授权决定引用的任务属于其他项目');
END;

CREATE TRIGGER trg_workflow_runs_scope_insert
BEFORE INSERT ON workflow_runs
WHEN NOT EXISTS (
  SELECT 1 FROM workflows w
   WHERE w.id = NEW.workflow_id
     AND w.owner_kind <> 'unassigned'
     AND (
       w.owner_kind = 'platform'
       OR (w.owner_kind = 'project' AND w.project_id = NEW.project_id)
     )
)
BEGIN
  SELECT RAISE(ABORT, '工作流运行只能引用本项目定义或平台模板');
END;

CREATE TRIGGER trg_workflow_runs_scope_update
BEFORE UPDATE OF workflow_id, project_id ON workflow_runs
WHEN NOT EXISTS (
  SELECT 1 FROM workflows w
   WHERE w.id = NEW.workflow_id
     AND w.owner_kind <> 'unassigned'
     AND (
       w.owner_kind = 'platform'
       OR (w.owner_kind = 'project' AND w.project_id = NEW.project_id)
     )
)
BEGIN
  SELECT RAISE(ABORT, '工作流运行只能引用本项目定义或平台模板');
END;
