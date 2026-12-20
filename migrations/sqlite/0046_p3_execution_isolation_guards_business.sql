-- P3 project-isolation guards for execution records and cross-object links.
-- Historical unbound rows remain quarantined; these triggers apply to new writes.

CREATE TRIGGER trg_ai_messages_session_project_insert
BEFORE INSERT ON ai_messages
WHEN NOT EXISTS (
  SELECT 1
    FROM ai_sessions s
    JOIN projects p ON p.id = s.project_id
   WHERE s.id = NEW.session_id
     AND TRIM(COALESCE(s.project_id, '')) <> ''
)
BEGIN
  SELECT RAISE(ABORT, 'AI 消息必须属于绑定有效项目的会话');
END;

CREATE TRIGGER trg_ai_messages_session_project_update
BEFORE UPDATE OF session_id ON ai_messages
WHEN NOT EXISTS (
  SELECT 1
    FROM ai_sessions s
    JOIN projects p ON p.id = s.project_id
   WHERE s.id = NEW.session_id
     AND TRIM(COALESCE(s.project_id, '')) <> ''
)
BEGIN
  SELECT RAISE(ABORT, 'AI 消息必须属于绑定有效项目的会话');
END;

CREATE TRIGGER trg_ai_capability_session_immutable
BEFORE UPDATE OF session_id ON ai_capability_executions
WHEN NEW.session_id <> OLD.session_id
  OR NOT EXISTS (
    SELECT 1 FROM ai_sessions s
     WHERE s.id = NEW.session_id AND s.project_id = NEW.project_id
  )
BEGIN
  SELECT RAISE(ABORT, 'AI 能力执行的会话关系创建后不可变更且必须同项目');
END;

CREATE TRIGGER trg_agent_runs_project_required_insert
BEFORE INSERT ON agent_runs
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)
BEGIN
  SELECT RAISE(ABORT, '智能体运行必须绑定有效项目');
END;

CREATE TRIGGER trg_agent_runs_project_immutable
BEFORE UPDATE OF project_id ON agent_runs
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
BEGIN
  SELECT RAISE(ABORT, '智能体运行的项目归属创建后不可变更');
END;

CREATE TRIGGER trg_workflow_run_steps_parent_same_run_insert
BEFORE INSERT ON workflow_run_steps
WHEN (NEW.parent_step_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM workflow_run_steps p
         WHERE p.id = NEW.parent_step_id AND p.run_id = NEW.run_id
      ))
  OR (NEW.origin_run_id IS NOT NULL AND TRIM(NEW.origin_run_id) <> ''
      AND NOT EXISTS (
        SELECT 1
          FROM workflow_runs r
          JOIN workflow_runs origin ON origin.id = NEW.origin_run_id
         WHERE r.id = NEW.run_id AND origin.project_id = r.project_id
      ))
BEGIN
  SELECT RAISE(ABORT, '工作流步骤的父步骤与来源运行必须属于同一运行项目');
END;

CREATE TRIGGER trg_workflow_run_steps_parent_same_run_update
BEFORE UPDATE OF run_id, parent_step_id, origin_run_id ON workflow_run_steps
WHEN (NEW.parent_step_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM workflow_run_steps p
         WHERE p.id = NEW.parent_step_id AND p.run_id = NEW.run_id
      ))
  OR (NEW.origin_run_id IS NOT NULL AND TRIM(NEW.origin_run_id) <> ''
      AND NOT EXISTS (
        SELECT 1
          FROM workflow_runs r
          JOIN workflow_runs origin ON origin.id = NEW.origin_run_id
         WHERE r.id = NEW.run_id AND origin.project_id = r.project_id
      ))
BEGIN
  SELECT RAISE(ABORT, '工作流步骤的父步骤与来源运行必须属于同一运行项目');
END;

CREATE TRIGGER trg_workflow_runs_resume_same_project_insert
BEFORE INSERT ON workflow_runs
WHEN NEW.resumed_from_run_id IS NOT NULL
 AND TRIM(NEW.resumed_from_run_id) <> ''
 AND NOT EXISTS (
   SELECT 1 FROM workflow_runs source
    WHERE source.id = NEW.resumed_from_run_id
      AND source.project_id = NEW.project_id
 )
BEGIN
  SELECT RAISE(ABORT, '续跑工作流必须引用同一项目的来源运行');
END;

CREATE TRIGGER trg_workflow_runs_resume_same_project_update
BEFORE UPDATE OF project_id, resumed_from_run_id ON workflow_runs
WHEN NEW.resumed_from_run_id IS NOT NULL
 AND TRIM(NEW.resumed_from_run_id) <> ''
 AND NOT EXISTS (
   SELECT 1 FROM workflow_runs source
    WHERE source.id = NEW.resumed_from_run_id
      AND source.project_id = NEW.project_id
 )
BEGIN
  SELECT RAISE(ABORT, '续跑工作流必须引用同一项目的来源运行');
END;
