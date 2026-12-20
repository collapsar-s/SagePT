-- 0038 · 任务观测（data/database/sagept.db）
--
-- 任务状态流水用于任务详情的时间线。它与审计链分开：
--   * 这里记录业务状态变化，供界面按稳定顺序读取；
--   * 审计仍保存谁在什么上下文下发起了业务动作，并保留自己的链式完整性。
-- 流水只追加，不保存大段日志、结果或敏感参数。

CREATE TABLE task_transitions (
  id          TEXT PRIMARY KEY,
  task_id     TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  seq         INTEGER NOT NULL,
  from_status TEXT NOT NULL,
  to_status   TEXT NOT NULL,
  event       TEXT NOT NULL,          -- created / status_changed / finalized
  occurred_at TEXT NOT NULL           -- RFC 3339 UTC
);

CREATE UNIQUE INDEX idx_task_transitions_task_seq
  ON task_transitions(task_id, seq);
