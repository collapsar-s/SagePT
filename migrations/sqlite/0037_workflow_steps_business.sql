-- 工作流第一阶段：持久步骤、任务关联、续跑来源与允许纯计算流程无项目。
-- workflow_runs 的 project_id 需要放宽为可空，因此沿用 0017 的重建流程。

DROP TABLE IF EXISTS workflow_run_step_tasks;
DROP TABLE IF EXISTS workflow_run_steps;
DROP TABLE IF EXISTS workflow_runs_new;

CREATE TABLE workflow_runs_new (
  id           TEXT PRIMARY KEY,
  workflow_id  TEXT NOT NULL,
  workflow_def TEXT NOT NULL,
  project_id   TEXT REFERENCES projects(id) ON DELETE CASCADE,
  trigger_type TEXT NOT NULL DEFAULT 'manual',
  status       TEXT NOT NULL DEFAULT 'pending',
  input        TEXT,
  output       TEXT,
  node_states  TEXT,
  error        TEXT,
  created_at   TEXT NOT NULL,
  finished_at  TEXT,
  resumed_from_run_id  TEXT,
  resumed_from_step_id TEXT,
  resume_target_node_id TEXT
);

INSERT INTO workflow_runs_new
  (id, workflow_id, workflow_def, project_id, trigger_type, status,
   input, output, node_states, error, created_at, finished_at)
SELECT id, workflow_id, workflow_def, project_id, trigger_type, status,
       input, output, node_states, error, created_at, finished_at
  FROM workflow_runs;

DROP TABLE workflow_runs;
ALTER TABLE workflow_runs_new RENAME TO workflow_runs;

CREATE TABLE workflow_run_steps (
  id              TEXT PRIMARY KEY,
  run_id          TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
  node_id         TEXT NOT NULL,
  instance_key    TEXT NOT NULL,
  parent_step_id  TEXT REFERENCES workflow_run_steps(id) ON DELETE CASCADE,
  iteration_index INTEGER,
  title           TEXT NOT NULL DEFAULT '',
  type            TEXT NOT NULL DEFAULT '',
  status          TEXT NOT NULL DEFAULT 'pending',
  reason          TEXT,
  error_code      TEXT,
  error           TEXT,
  input_sources   TEXT,
  result_summary  TEXT,
  output_json     TEXT,
  decision_json   TEXT,
  previous_node_id TEXT,
  result_origin   TEXT NOT NULL DEFAULT 'current',
  origin_run_id   TEXT,
  origin_step_id  TEXT,
  origin_time     TEXT,
  started_at      TEXT,
  finished_at     TEXT,
  duration_ms     INTEGER NOT NULL DEFAULT 0,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  UNIQUE(run_id, instance_key)
);

CREATE INDEX idx_workflow_run_steps_run ON workflow_run_steps(run_id, created_at);
CREATE INDEX idx_workflow_run_steps_parent ON workflow_run_steps(parent_step_id);

CREATE TABLE workflow_run_step_tasks (
  step_id            TEXT NOT NULL REFERENCES workflow_run_steps(id) ON DELETE CASCADE,
  task_id            TEXT NOT NULL,
  relation           TEXT NOT NULL,
  cancel_requested_at TEXT,
  cancel_result      TEXT,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL,
  PRIMARY KEY(step_id, task_id, relation)
);

CREATE INDEX idx_workflow_run_step_tasks_task ON workflow_run_step_tasks(task_id);
