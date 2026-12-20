-- sagept:foreign_keys_off
-- ============================================================================
-- 0044 · 自动重试任务的项目命名空间与尝试唯一键
--
-- 旧 task_retry_jobs.idem_key 是全局 UNIQUE，两个项目使用同一个幂等键时
-- 第二个项目会被误判为已有自动重试。这里从来源任务补出 project_id，并把
-- 幂等与轮次唯一性改为项目内唯一；无法追溯到有效项目的异常行会使外键检查
-- 失败并回滚整份迁移，不静默丢弃。
-- ============================================================================

DROP INDEX IF EXISTS idx_task_attempt_no;
CREATE UNIQUE INDEX idx_task_attempt_scope_no
  ON tasks(project_id, attempt_group_id, attempt_no);

DROP TABLE IF EXISTS task_retry_jobs_new;
CREATE TABLE task_retry_jobs_new (
  id              TEXT PRIMARY KEY,
  project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  origin_task_id  TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  attempt_group_id TEXT NOT NULL,
  retry_round     INTEGER NOT NULL,
  due_at          TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'scheduled'
                  CHECK (status IN ('scheduled', 'claimed', 'done', 'skipped', 'failed')),
  claim_until     TEXT,
  idem_key        TEXT NOT NULL,
  derived_task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
  last_error      TEXT NOT NULL DEFAULT '',
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  UNIQUE(project_id, origin_task_id, retry_round),
  UNIQUE(project_id, idem_key)
);

INSERT INTO task_retry_jobs_new
  (id, project_id, origin_task_id, attempt_group_id, retry_round, due_at,
   status, claim_until, idem_key, derived_task_id, last_error, created_at,
   updated_at)
SELECT
  j.id, t.project_id, j.origin_task_id, j.attempt_group_id, j.retry_round,
  j.due_at, j.status, j.claim_until, j.idem_key, j.derived_task_id,
  j.last_error, j.created_at, j.updated_at
FROM task_retry_jobs j
JOIN tasks t ON t.id = j.origin_task_id;

DROP TABLE task_retry_jobs;
ALTER TABLE task_retry_jobs_new RENAME TO task_retry_jobs;

CREATE INDEX idx_task_retry_jobs_due
  ON task_retry_jobs(status, due_at);
CREATE INDEX idx_task_retry_jobs_group
  ON task_retry_jobs(project_id, attempt_group_id, created_at);
