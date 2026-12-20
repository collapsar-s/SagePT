-- sagept:foreign_keys_off
-- ============================================================================
-- 0043 · 项目作用域约束重建
--
-- SQLite 不能原地删除旧表的全局 UNIQUE 约束，因此以下四类表必须重建：
--   * skills / agents：原 name UNIQUE 让两个项目不能各自存在同名对象；
--   * scheduled_plans：原 name UNIQUE 是全局命名空间；
--   * execution_plans：原 (plan_key, version) 与活动批准索引都是全局命名空间。
--
-- 迁移运行器只在本次重建期间关闭外键，并在提交前运行 foreign_key_check。
-- 原数据完整复制；无法归属的旧记录仍以 unassigned / 待归类保留，不删除。
-- ============================================================================

DROP TABLE IF EXISTS skills_new;
CREATE TABLE skills_new (
  id              TEXT PRIMARY KEY,
  owner_kind      TEXT NOT NULL DEFAULT 'unassigned'
                  CHECK (owner_kind IN ('project', 'platform', 'unassigned')),
  project_id      TEXT REFERENCES projects(id) ON DELETE CASCADE,
  name            TEXT NOT NULL,
  category        TEXT NOT NULL,
  description     TEXT,
  version         TEXT NOT NULL DEFAULT '1.0.0',
  status          TEXT NOT NULL DEFAULT 'enabled',
  tool            TEXT NOT NULL,
  input_schema    TEXT NOT NULL,
  timeout_seconds INTEGER,
  max_concurrency INTEGER NOT NULL DEFAULT 1,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  CHECK (
    (owner_kind = 'project'
      AND project_id IS NOT NULL AND TRIM(project_id) <> '')
    OR
    (owner_kind IN ('platform', 'unassigned') AND project_id IS NULL)
  )
);

INSERT INTO skills_new
  (id, owner_kind, project_id, name, category, description, version, status,
   tool, input_schema, timeout_seconds, max_concurrency, created_at, updated_at)
SELECT
  id, owner_kind, project_id, name, category, description, version, status,
  tool, input_schema, timeout_seconds, max_concurrency, created_at, updated_at
FROM skills;

DROP TABLE skills;
ALTER TABLE skills_new RENAME TO skills;

CREATE UNIQUE INDEX idx_skills_name_scoped
  ON skills(owner_kind, COALESCE(project_id, ''), name)
  WHERE owner_kind <> 'unassigned';
CREATE INDEX idx_skills_project ON skills(project_id, status);
CREATE INDEX idx_skills_status ON skills(status);
CREATE INDEX idx_skills_category ON skills(category);

CREATE TRIGGER trg_skills_ownership_insert
BEFORE INSERT ON skills
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'skills 归属不合法：必须显式 project/platform 或待归类');
END;

CREATE TRIGGER trg_skills_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON skills
WHEN NEW.owner_kind NOT IN ('project', 'platform', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind <> 'project' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind <> 'unassigned'
      AND (NEW.owner_kind <> OLD.owner_kind
           OR COALESCE(NEW.project_id, '') <> COALESCE(OLD.project_id, '')))
BEGIN
  SELECT RAISE(ABORT, 'skills 归属不合法或创建后不可变更');
END;

DROP TABLE IF EXISTS agents_new;
CREATE TABLE agents_new (
  id                   TEXT PRIMARY KEY,
  owner_kind           TEXT NOT NULL DEFAULT 'unassigned'
                       CHECK (owner_kind IN ('project', 'unassigned')),
  project_id           TEXT REFERENCES projects(id) ON DELETE CASCADE,
  name                 TEXT NOT NULL,
  description          TEXT,
  system_prompt        TEXT NOT NULL,
  channel_id           TEXT,
  max_iterations       INTEGER NOT NULL DEFAULT 10,
  tool_call_limit      INTEGER NOT NULL DEFAULT 20,
  step_timeout_seconds INTEGER NOT NULL DEFAULT 120,
  run_timeout_seconds  INTEGER NOT NULL DEFAULT 600,
  max_retries          INTEGER NOT NULL DEFAULT 3,
  use_knowledge        INTEGER NOT NULL DEFAULT 0,
  created_at           TEXT NOT NULL,
  updated_at           TEXT NOT NULL,
  CHECK (
    (owner_kind = 'project'
      AND project_id IS NOT NULL AND TRIM(project_id) <> '')
    OR
    (owner_kind = 'unassigned' AND project_id IS NULL)
  )
);

INSERT INTO agents_new
  (id, owner_kind, project_id, name, description, system_prompt, channel_id,
   max_iterations, tool_call_limit, step_timeout_seconds, run_timeout_seconds,
   max_retries, use_knowledge, created_at, updated_at)
SELECT
  id, owner_kind, project_id, name, description, system_prompt, channel_id,
  max_iterations, tool_call_limit, step_timeout_seconds, run_timeout_seconds,
  max_retries, use_knowledge, created_at, updated_at
FROM agents;

DROP TABLE agents;
ALTER TABLE agents_new RENAME TO agents;

CREATE UNIQUE INDEX idx_agents_name_project
  ON agents(project_id, name) WHERE owner_kind = 'project';
CREATE INDEX idx_agents_project ON agents(project_id);

CREATE TRIGGER trg_agents_ownership_insert
BEFORE INSERT ON agents
WHEN NEW.owner_kind NOT IN ('project', 'unassigned')
  OR NEW.owner_kind = 'unassigned'
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind = 'unassigned' AND NEW.project_id IS NOT NULL)
BEGIN
  SELECT RAISE(ABORT, 'agents 只能绑定项目；旧全局智能体保持待归类');
END;

CREATE TRIGGER trg_agents_ownership_update
BEFORE UPDATE OF owner_kind, project_id ON agents
WHEN NEW.owner_kind NOT IN ('project', 'unassigned')
  OR (NEW.owner_kind = 'project'
      AND (NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
           OR NOT EXISTS (SELECT 1 FROM projects p WHERE p.id = NEW.project_id)))
  OR (NEW.owner_kind = 'unassigned' AND NEW.project_id IS NOT NULL)
  OR (OLD.owner_kind = 'project'
      AND (NEW.owner_kind <> 'project' OR NEW.project_id <> OLD.project_id))
BEGIN
  SELECT RAISE(ABORT, 'agents 归属不合法或创建后不可变更');
END;

-- 新绑定只允许同一项目内的智能体与技能；旧绑定行保持原样，因其主体已进入
-- 待归类，不会由项目接口返回。
CREATE TRIGGER trg_agent_skills_project_insert
BEFORE INSERT ON agent_skills
WHEN NOT EXISTS (
  SELECT 1
    FROM agents a JOIN skills s ON s.id = NEW.skill_id
   WHERE a.id = NEW.agent_id
     AND a.owner_kind = 'project'
     AND (
       s.owner_kind = 'platform'
       OR (s.owner_kind = 'project' AND a.project_id = s.project_id)
     )
)
BEGIN
  SELECT RAISE(ABORT, '智能体只能绑定同一项目的技能');
END;

CREATE TRIGGER trg_agent_skills_project_update
BEFORE UPDATE OF agent_id, skill_id ON agent_skills
WHEN NOT EXISTS (
  SELECT 1
    FROM agents a JOIN skills s ON s.id = NEW.skill_id
   WHERE a.id = NEW.agent_id
     AND a.owner_kind = 'project'
     AND (
       s.owner_kind = 'platform'
       OR (s.owner_kind = 'project' AND a.project_id = s.project_id)
     )
)
BEGIN
  SELECT RAISE(ABORT, '智能体只能绑定同一项目的技能');
END;

CREATE TRIGGER trg_agent_runs_project_insert
BEFORE INSERT ON agent_runs
WHEN NOT EXISTS (
  SELECT 1 FROM agents a
   WHERE a.id = NEW.agent_id
     AND a.owner_kind = 'project'
     AND a.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '智能体运行必须引用同一项目的智能体');
END;

CREATE TRIGGER trg_agent_runs_project_update
BEFORE UPDATE OF agent_id, project_id ON agent_runs
WHEN NOT EXISTS (
  SELECT 1 FROM agents a
   WHERE a.id = NEW.agent_id
     AND a.owner_kind = 'project'
     AND a.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, '智能体运行必须引用同一项目的智能体');
END;

DROP TABLE IF EXISTS scheduled_plans_new;
CREATE TABLE scheduled_plans_new (
  id                TEXT PRIMARY KEY,
  name              TEXT NOT NULL,
  project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  tool              TEXT NOT NULL,
  target            TEXT NOT NULL,
  ports             TEXT,
  schedule_kind     TEXT NOT NULL,
  schedule_value    TEXT NOT NULL,
  enabled           INTEGER NOT NULL DEFAULT 1,
  next_run_at       TEXT NOT NULL,
  last_run_at       TEXT NOT NULL DEFAULT '',
  last_task_id      TEXT NOT NULL DEFAULT '',
  last_skip_reason  TEXT NOT NULL DEFAULT '',
  run_count         INTEGER NOT NULL DEFAULT 0,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);

INSERT INTO scheduled_plans_new
  (id, name, project_id, tool, target, ports, schedule_kind, schedule_value,
   enabled, next_run_at, last_run_at, last_task_id, last_skip_reason,
   run_count, created_at, updated_at)
SELECT
  id, name, project_id, tool, target, ports, schedule_kind, schedule_value,
  enabled, next_run_at, last_run_at, last_task_id, last_skip_reason,
  run_count, created_at, updated_at
FROM scheduled_plans;

DROP TABLE scheduled_plans;
ALTER TABLE scheduled_plans_new RENAME TO scheduled_plans;

CREATE UNIQUE INDEX idx_scheduled_plans_scope_name
  ON scheduled_plans(project_id, name);
CREATE INDEX idx_scheduled_plans_enabled_next
  ON scheduled_plans(enabled, next_run_at);

-- 执行计划主表与两个从属表一起重建，确保从属外键最终仍指向同名主表。
DROP TABLE IF EXISTS execution_plan_reviews_new;
DROP TABLE IF EXISTS execution_plan_steps_new;
DROP TABLE IF EXISTS execution_plans_new;

CREATE TABLE execution_plans_new (
  id                TEXT PRIMARY KEY,
  plan_key          TEXT NOT NULL,
  project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  version           INTEGER NOT NULL,
  status            TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN (
                      'draft', 'pending_approval', 'approved', 'rejected',
                      'superseded', 'revoked', 'expired'
                    )),
  title             TEXT NOT NULL,
  goal              TEXT NOT NULL DEFAULT '',
  description       TEXT NOT NULL DEFAULT '',
  baseline_id       TEXT NOT NULL DEFAULT '',
  baseline_version  INTEGER NOT NULL DEFAULT 0,
  content_hash      TEXT NOT NULL,
  budget_json       TEXT NOT NULL DEFAULT '{}',
  created_by        TEXT NOT NULL DEFAULT '',
  created_at        TEXT NOT NULL,
  submitted_by      TEXT NOT NULL DEFAULT '',
  submitted_at      TEXT NOT NULL DEFAULT '',
  decided_by        TEXT NOT NULL DEFAULT '',
  decided_at        TEXT NOT NULL DEFAULT '',
  decision_reason   TEXT NOT NULL DEFAULT '',
  expires_at        TEXT NOT NULL DEFAULT '',
  superseded_by     TEXT NOT NULL DEFAULT '',
  revoked_by        TEXT NOT NULL DEFAULT '',
  revoked_at        TEXT NOT NULL DEFAULT '',
  revoke_reason     TEXT NOT NULL DEFAULT '',
  UNIQUE(project_id, plan_key, version)
);

CREATE TABLE execution_plan_steps_new (
  id                 TEXT PRIMARY KEY,
  plan_id            TEXT NOT NULL REFERENCES execution_plans(id) ON DELETE CASCADE,
  step_key           TEXT NOT NULL,
  step_no            INTEGER NOT NULL,
  title              TEXT NOT NULL DEFAULT '',
  action             TEXT NOT NULL,
  tool_id            TEXT NOT NULL,
  target             TEXT NOT NULL,
  ports              TEXT NOT NULL DEFAULT '[]',
  params_json        TEXT NOT NULL DEFAULT '{}',
  spec_hash          TEXT NOT NULL,
  risk_level         TEXT NOT NULL DEFAULT 'low',
  expected_outputs   TEXT NOT NULL DEFAULT '[]',
  depends_on         TEXT NOT NULL DEFAULT '[]',
  stop_condition     TEXT NOT NULL DEFAULT '',
  content_hash       TEXT NOT NULL,
  created_at         TEXT NOT NULL,
  UNIQUE(plan_id, step_key),
  UNIQUE(plan_id, step_no)
);

CREATE TABLE execution_plan_reviews_new (
  id          TEXT PRIMARY KEY,
  plan_id     TEXT NOT NULL REFERENCES execution_plans(id) ON DELETE CASCADE,
  action      TEXT NOT NULL,
  actor       TEXT NOT NULL DEFAULT '',
  reason      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);

INSERT INTO execution_plans_new
  (id, plan_key, project_id, version, status, title, goal, description,
   baseline_id, baseline_version, content_hash, budget_json, created_by,
   created_at, submitted_by, submitted_at, decided_by, decided_at,
   decision_reason, expires_at, superseded_by, revoked_by, revoked_at,
   revoke_reason)
SELECT
  id, plan_key, project_id, version, status, title, goal, description,
  baseline_id, baseline_version, content_hash, budget_json, created_by,
  created_at, submitted_by, submitted_at, decided_by, decided_at,
  decision_reason, expires_at, superseded_by, revoked_by, revoked_at,
  revoke_reason
FROM execution_plans;

INSERT INTO execution_plan_steps_new
  (id, plan_id, step_key, step_no, title, action, tool_id, target, ports,
   params_json, spec_hash, risk_level, expected_outputs, depends_on,
   stop_condition, content_hash, created_at)
SELECT
  id, plan_id, step_key, step_no, title, action, tool_id, target, ports,
  params_json, spec_hash, risk_level, expected_outputs, depends_on,
  stop_condition, content_hash, created_at
FROM execution_plan_steps;

INSERT INTO execution_plan_reviews_new
  (id, plan_id, action, actor, reason, created_at)
SELECT id, plan_id, action, actor, reason, created_at
  FROM execution_plan_reviews;

DROP TABLE execution_plan_reviews;
DROP TABLE execution_plan_steps;
DROP TABLE execution_plans;

ALTER TABLE execution_plans_new RENAME TO execution_plans;
ALTER TABLE execution_plan_steps_new RENAME TO execution_plan_steps;
ALTER TABLE execution_plan_reviews_new RENAME TO execution_plan_reviews;

CREATE INDEX idx_exec_plans_project
  ON execution_plans(project_id, created_at DESC);
CREATE INDEX idx_exec_plans_key_status
  ON execution_plans(project_id, plan_key, status);
CREATE UNIQUE INDEX idx_exec_plans_active_approved
  ON execution_plans(project_id, plan_key) WHERE status = 'approved';
CREATE INDEX idx_exec_plans_expiry
  ON execution_plans(status, expires_at)
  WHERE status IN ('pending_approval', 'approved') AND expires_at <> '';

CREATE INDEX idx_exec_plan_steps_plan
  ON execution_plan_steps(plan_id, step_no);
CREATE INDEX idx_exec_plan_reviews_plan
  ON execution_plan_reviews(plan_id, created_at);

-- 能力执行幂等表旧主键只有 idempotency_key，会阻止两个项目使用同一个键。
-- 旧行全部移入隔离表保留；新表只接受有项目的执行并以 (project_id, key) 为键。
ALTER TABLE ai_capability_executions RENAME TO quarantined_ai_capability_executions;
DROP TRIGGER IF EXISTS trg_ai_capability_project_insert;
DROP TRIGGER IF EXISTS trg_ai_capability_project_update;

CREATE TABLE ai_capability_executions (
  idempotency_key TEXT NOT NULL,
  capability_id   TEXT NOT NULL,
  operation       TEXT NOT NULL,
  session_id      TEXT NOT NULL,
  project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  user_message_id TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled', 'timeout')),
  result_json     TEXT,
  business_ref    TEXT,
  error_message   TEXT,
  error_code      INTEGER,
  started_at_ms   INTEGER NOT NULL,
  started_at      TEXT NOT NULL,
  finished_at     TEXT,
  PRIMARY KEY(project_id, idempotency_key)
);

INSERT INTO ai_capability_executions
  (idempotency_key, capability_id, operation, session_id, project_id,
   user_message_id, args_hash, status, result_json, business_ref,
   error_message, error_code, started_at_ms, started_at, finished_at)
SELECT
  idempotency_key, capability_id, operation, session_id, project_id,
  user_message_id, args_hash, status, result_json, business_ref,
  error_message, error_code, started_at_ms, started_at, finished_at
FROM quarantined_ai_capability_executions c
WHERE c.project_id IS NOT NULL
  AND TRIM(c.project_id) <> ''
  AND EXISTS (SELECT 1 FROM projects p WHERE p.id = c.project_id)
  AND EXISTS (
    SELECT 1 FROM ai_sessions s
     WHERE s.id = c.session_id AND s.project_id = c.project_id
  );

DROP INDEX IF EXISTS idx_ai_capability_execution_session;
CREATE INDEX idx_ai_capability_execution_session
  ON ai_capability_executions(session_id, started_at_ms DESC);

CREATE TRIGGER trg_ai_capability_session_scope_insert
BEFORE INSERT ON ai_capability_executions
WHEN NOT EXISTS (
  SELECT 1 FROM ai_sessions s
   WHERE s.id = NEW.session_id AND s.project_id = NEW.project_id
)
BEGIN
  SELECT RAISE(ABORT, 'AI 能力执行必须引用同一项目的会话');
END;

CREATE TRIGGER trg_ai_capability_project_update
BEFORE UPDATE OF project_id ON ai_capability_executions
WHEN NEW.project_id IS NULL OR TRIM(NEW.project_id) = ''
  OR NEW.project_id <> OLD.project_id
  OR NOT EXISTS (
    SELECT 1 FROM ai_sessions s
     WHERE s.id = NEW.session_id AND s.project_id = NEW.project_id
  )
BEGIN
  SELECT RAISE(ABORT, 'AI 能力执行的项目归属创建后不可变更且须与会话同项目');
END;
