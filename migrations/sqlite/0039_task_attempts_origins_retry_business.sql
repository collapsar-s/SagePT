-- 0039 · 任务尝试、来源追溯与持久化自动重试（data/database/sagept.db）
--
-- tasks 的一行仍代表“一次实际执行尝试”；attempt_group_id 把人工重试、
-- 自动重试和重新执行串成同一逻辑任务。旧 retry_of 链按根任务归组并按
-- 创建时间排序回填，不重写 ID、不伪造历史来源或状态流水。

ALTER TABLE tasks ADD COLUMN attempt_group_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN attempt_no INTEGER NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN previous_task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL;
ALTER TABLE tasks ADD COLUMN trigger_kind TEXT NOT NULL DEFAULT 'initial';
ALTER TABLE tasks ADD COLUMN spec_hash TEXT NOT NULL DEFAULT '';

-- 旧数据只有 config 里的显式标记可证明自动重试 / 重新执行；其余 retry_of
-- 是旧界面的手动重试。没有 retry_of 的旧行仍为首次提交。
UPDATE tasks
SET trigger_kind = CASE
  WHEN retry_of IS NULL THEN 'initial'
  WHEN (CASE WHEN json_valid(config)
             THEN json_extract(config, '$.auto_retry_index') IS NOT NULL
             ELSE 0 END) THEN 'auto_retry'
  WHEN (CASE WHEN json_valid(config)
             THEN COALESCE(json_extract(config, '$.re_execute'), 0)
             ELSE 0 END) IN (1, 1.0, 'true') THEN 're_execute'
  ELSE 'manual_retry'
END;

-- 根任务 = 自身，沿 retry_of 向下传递；UNION 让异常环也能安全停住。
-- 找不到根（断链 / 环）的行各自归组，至少保住主键、attempt_no 与可查询性。
WITH RECURSIVE task_tree(id, root_id) AS (
  SELECT id, id FROM tasks WHERE retry_of IS NULL
  UNION
  SELECT t.id, tree.root_id
    FROM tasks t
    JOIN task_tree tree ON t.retry_of = tree.id
),
ranked AS (
  SELECT t.id,
         COALESCE(tree.root_id, t.id) AS root_id,
         ROW_NUMBER() OVER (
           PARTITION BY COALESCE(tree.root_id, t.id)
           ORDER BY t.created_at ASC, t.id ASC
         ) AS attempt_no
    FROM tasks t
    LEFT JOIN task_tree tree ON tree.id = t.id
)
UPDATE tasks
SET attempt_group_id = (SELECT root_id FROM ranked WHERE ranked.id = tasks.id),
    attempt_no = (SELECT attempt_no FROM ranked WHERE ranked.id = tasks.id),
    previous_task_id = retry_of;

-- spec_hash 对旧任务保持空串（升级前没有可信的参数摘要），不伪造摘要。
CREATE UNIQUE INDEX idx_task_attempt_no ON tasks(attempt_group_id, attempt_no);
CREATE INDEX idx_task_attempt_parent ON tasks(previous_task_id)
  WHERE previous_task_id IS NOT NULL;

CREATE TABLE task_origins (
  task_id    TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  channel    TEXT NOT NULL,
  root_ref   TEXT NOT NULL DEFAULT '',
  parent_ref TEXT NOT NULL DEFAULT '',
  item_ref   TEXT NOT NULL DEFAULT '',
  label      TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE INDEX idx_task_origins_channel ON task_origins(channel, created_at);
CREATE INDEX idx_task_origins_root ON task_origins(root_ref)
  WHERE root_ref <> '';
CREATE INDEX idx_task_origins_item ON task_origins(item_ref)
  WHERE item_ref <> '';

CREATE TABLE task_retry_jobs (
  id              TEXT PRIMARY KEY,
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
  UNIQUE(origin_task_id, retry_round),
  UNIQUE(idem_key)
);

CREATE INDEX idx_task_retry_jobs_due ON task_retry_jobs(status, due_at);
CREATE INDEX idx_task_retry_jobs_group ON task_retry_jobs(attempt_group_id, created_at);
