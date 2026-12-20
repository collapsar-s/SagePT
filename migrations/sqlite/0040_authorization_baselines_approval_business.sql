-- 0040 · 授权基线、授权决定与审批绑定一期（data/database/sagept.db）
--
-- 说明：
--   * 授权基线与授权决定是只追加/版本化事实，不重写历史任务、尝试链或来源；
--   * 历史任务没有授权依据：新列保持空串，不伪造授权决定或审批单；
--   * 停止控制状态与执行状态分开记录：stop_requested / stop_confirmed /
--     stop_unconfirmed 三个时间戳各自独立，不把“已请求”写成“已停止”。

ALTER TABLE tasks ADD COLUMN authorization_decision_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN approval_request_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN stop_requested_at TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN stop_confirmed_at TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN stop_unconfirmed_at TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN stop_reason TEXT NOT NULL DEFAULT '';

CREATE TABLE authorization_baselines (
  id                     TEXT PRIMARY KEY,
  project_id             TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  version                INTEGER NOT NULL,
  status                 TEXT NOT NULL DEFAULT 'active'
                         CHECK (status IN ('active', 'superseded', 'revoked', 'expired')),
  allowed_actions        TEXT NOT NULL DEFAULT '[]',  -- JSON array
  allowed_targets        TEXT NOT NULL DEFAULT '[]',  -- JSON array；目标 / CIDR / 通配域名 / *
  allowed_ports          TEXT NOT NULL DEFAULT '',    -- 端口列表/范围；空或 * = 不限端口
  approval_required_risks TEXT NOT NULL DEFAULT '[]', -- JSON array：low/high/destructive
  not_before             TEXT NOT NULL DEFAULT '',    -- RFC 3339 UTC；空 = 立即生效
  expires_at             TEXT NOT NULL DEFAULT '',    -- RFC 3339 UTC；空 = 不过期
  budget_json            TEXT NOT NULL DEFAULT '{}',  -- {"max_tasks":N,"max_attempts":M}
  created_by             TEXT NOT NULL DEFAULT '',
  created_at             TEXT NOT NULL,
  superseded_by          TEXT NOT NULL DEFAULT '',
  revoked_by             TEXT NOT NULL DEFAULT '',
  revoked_at             TEXT NOT NULL DEFAULT '',
  revoke_reason          TEXT NOT NULL DEFAULT '',
  UNIQUE(project_id, version)
);

CREATE UNIQUE INDEX idx_auth_baselines_active
  ON authorization_baselines(project_id) WHERE status = 'active';
CREATE INDEX idx_auth_baselines_project_version
  ON authorization_baselines(project_id, version DESC);
CREATE INDEX idx_auth_baselines_expiry
  ON authorization_baselines(status, expires_at)
  WHERE status = 'active' AND expires_at <> '';

CREATE TABLE authorization_decisions (
  id                TEXT PRIMARY KEY,
  project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  baseline_id       TEXT NOT NULL DEFAULT '',
  baseline_version  INTEGER NOT NULL DEFAULT 0,
  task_id           TEXT NOT NULL DEFAULT '',  -- 被拒的提交记候选任务编号；不建死任务
  attempt_group_id  TEXT NOT NULL DEFAULT '',
  attempt_no        INTEGER NOT NULL DEFAULT 0,
  action            TEXT NOT NULL,             -- initial/manual_retry/auto_retry/re_execute/start
  trigger_kind      TEXT NOT NULL DEFAULT '',
  tool_id           TEXT NOT NULL DEFAULT '',
  tool_version      TEXT NOT NULL DEFAULT '',
  tool_fingerprint  TEXT NOT NULL DEFAULT '',
  risk_level        TEXT NOT NULL DEFAULT '',
  target            TEXT NOT NULL DEFAULT '',
  ports_json        TEXT NOT NULL DEFAULT '[]',
  spec_hash         TEXT NOT NULL DEFAULT '',
  origin_summary    TEXT NOT NULL DEFAULT '{}', -- 仅引用与标签，不含日志/正文/密钥
  decision          TEXT NOT NULL
                    CHECK (decision IN ('allowed', 'denied', 'approval_required')),
  reason_code       TEXT NOT NULL DEFAULT '',
  reason_message    TEXT NOT NULL DEFAULT '',
  expires_at        TEXT NOT NULL DEFAULT '',
  created_by        TEXT NOT NULL DEFAULT '',
  created_at        TEXT NOT NULL,
  plan_ref          TEXT NOT NULL DEFAULT '',
  step_ref          TEXT NOT NULL DEFAULT ''
);

CREATE INDEX idx_auth_decisions_task ON authorization_decisions(task_id);
CREATE INDEX idx_auth_decisions_group ON authorization_decisions(attempt_group_id);
CREATE INDEX idx_auth_decisions_baseline ON authorization_decisions(baseline_id);
CREATE INDEX idx_auth_decisions_created ON authorization_decisions(created_at);

CREATE TABLE approval_requests (
  id                TEXT PRIMARY KEY,
  project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  decision_id       TEXT NOT NULL UNIQUE REFERENCES authorization_decisions(id) ON DELETE CASCADE,
  task_id           TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  attempt_group_id  TEXT NOT NULL DEFAULT '',
  attempt_no        INTEGER NOT NULL DEFAULT 0,
  spec_hash         TEXT NOT NULL DEFAULT '',
  scope_snapshot    TEXT NOT NULL DEFAULT '{}', -- 脱敏后的动作/目标/端口/工具/预算摘要
  status            TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'revoked', 'consumed')),
  requested_by      TEXT NOT NULL DEFAULT '',
  requested_at      TEXT NOT NULL,
  decided_by        TEXT NOT NULL DEFAULT '',
  decided_at        TEXT NOT NULL DEFAULT '',
  decision_reason   TEXT NOT NULL DEFAULT '',
  expires_at        TEXT NOT NULL DEFAULT '',
  consumed_at       TEXT NOT NULL DEFAULT '',
  consumed_by       TEXT NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX idx_approval_task ON approval_requests(task_id);
CREATE INDEX idx_approval_status ON approval_requests(status, requested_at);
CREATE INDEX idx_approval_project ON approval_requests(project_id, requested_at);
