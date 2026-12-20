-- 0041 · 执行计划版本、计划步骤与计划审批记录（data/database/sagept.db）
--
-- 说明：
--   * 本表域是 V8 §6.7 的“已批准执行计划”，与 0034 的 scheduled_plans
--     （定时计划任务）是两个不同概念，存在独立表中，互不改写；
--   * 计划版本按 plan_key + version 追加保留；approved 版本不可原地修改，
--     修改计划必须创建新版本；
--   * 计划审批是高层版本审批，不写入 approval_requests，不构成任何任务许可；
--   * 历史任务的两个计划关联列保持空串，不伪造计划关系。

ALTER TABLE tasks ADD COLUMN plan_version_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN plan_step_id TEXT NOT NULL DEFAULT '';

CREATE TABLE execution_plans (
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
  UNIQUE(plan_key, version)
);

CREATE INDEX idx_exec_plans_project ON execution_plans(project_id, created_at DESC);
CREATE INDEX idx_exec_plans_key_status ON execution_plans(plan_key, status);
CREATE UNIQUE INDEX idx_exec_plans_active_approved
  ON execution_plans(plan_key) WHERE status = 'approved';
CREATE INDEX idx_exec_plans_expiry
  ON execution_plans(status, expires_at)
  WHERE status IN ('pending_approval', 'approved') AND expires_at <> '';

CREATE TABLE execution_plan_steps (
  id                 TEXT PRIMARY KEY,
  plan_id            TEXT NOT NULL REFERENCES execution_plans(id) ON DELETE CASCADE,
  step_key           TEXT NOT NULL,
  step_no            INTEGER NOT NULL,
  title              TEXT NOT NULL DEFAULT '',
  action             TEXT NOT NULL,
  tool_id            TEXT NOT NULL,
  target             TEXT NOT NULL,
  ports              TEXT NOT NULL DEFAULT '[]',  -- JSON 数组；[] = 默认端口语义
  params_json        TEXT NOT NULL DEFAULT '{}',  -- 规范化参数；不保存密钥/凭据
  spec_hash          TEXT NOT NULL,
  risk_level         TEXT NOT NULL DEFAULT 'low',
  expected_outputs   TEXT NOT NULL DEFAULT '[]',  -- JSON 数组
  depends_on         TEXT NOT NULL DEFAULT '[]',  -- JSON 数组（step_key 列表）
  stop_condition     TEXT NOT NULL DEFAULT '',
  content_hash       TEXT NOT NULL,
  created_at         TEXT NOT NULL,
  UNIQUE(plan_id, step_key),
  UNIQUE(plan_id, step_no)
);

CREATE INDEX idx_exec_plan_steps_plan ON execution_plan_steps(plan_id, step_no);

CREATE TABLE execution_plan_reviews (
  id          TEXT PRIMARY KEY,
  plan_id     TEXT NOT NULL REFERENCES execution_plans(id) ON DELETE CASCADE,
  action      TEXT NOT NULL,  -- submitted / approved / rejected / revoked / expired / superseded
  actor       TEXT NOT NULL DEFAULT '',
  reason      TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL
);

CREATE INDEX idx_exec_plan_reviews_plan
  ON execution_plan_reviews(plan_id, created_at);

CREATE INDEX idx_tasks_plan_version ON tasks(plan_version_id) WHERE plan_version_id <> '';
CREATE INDEX idx_tasks_plan_step ON tasks(plan_step_id) WHERE plan_step_id <> '';
