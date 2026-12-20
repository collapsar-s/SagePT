-- ============================================================================
-- 0004_tasks_business.sql · 任务（data/database/sagept.db）
--
-- 来源：设计方案 V6.0 §7.3.4 的 tasks 表（逐字段照抄）+ 索引。
--
-- ⚠️ 建了这张表不等于"任务会跑"。执行器属 Phase 1（§13.1），本期没做。
-- 现在的语义是：新建任务 = 进入「等待中」队列，不会自动开始。
-- 界面如实显示"等待中"，不假装在跑。
--
-- 2026-09-20：「安全策略」模块整体移除。下面 approval_id 这一列**保留在建表语句里**
-- 是有意的 —— 0011_drop_security_policy_business.sql 靠"先摘这一列、再删
-- approval_requests 表"的顺序来解除外键；如果这里先拿掉，那一步就会在做全新安装的
-- 库上报"没有这一列"。列的真正移除由 0011 完成。
-- ============================================================================

CREATE TABLE tasks (
  id                TEXT PRIMARY KEY,
  project_id        TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  parent_task_id    TEXT REFERENCES tasks(id) ON DELETE SET NULL,
  retry_of          TEXT REFERENCES tasks(id) ON DELETE SET NULL,
  type              TEXT NOT NULL,
  tool              TEXT NOT NULL,
  target            TEXT NOT NULL,
  ports             TEXT,                 -- JSON 数组（计划扫描的端口；空 = 仅常用端口）
  source            TEXT NOT NULL,        -- ui/ai/mcp/workflow/scheduler
  idem_key          TEXT,                 -- 幂等键
  approval_id       TEXT REFERENCES approval_requests(id) ON DELETE SET NULL,
  status            TEXT NOT NULL DEFAULT 'pending',
                    -- pending/queued/running/paused/succeeded/failed/cancelled/interrupted
  progress          INTEGER NOT NULL DEFAULT 0,
  config            TEXT,                 -- JSON
  result_summary    TEXT,                 -- JSON：端口数 / 服务数 / 漏洞数
  committed_batches INTEGER NOT NULL DEFAULT 0,   -- ★ 已成功提交的批次数
  total_batches     INTEGER,                      -- ★ 总批次数（运行时确定）
  result_complete   INTEGER NOT NULL DEFAULT 0,   -- ★ 1 = 全部批次提交完成
  error             TEXT,                 -- JSON：{code, message, details}
  created_at        TEXT NOT NULL,
  started_at        TEXT,
  finished_at       TEXT
);
CREATE INDEX idx_task_project ON tasks(project_id);
CREATE INDEX idx_task_status  ON tasks(project_id, status);
CREATE INDEX idx_task_parent  ON tasks(parent_task_id) WHERE parent_task_id IS NOT NULL;

-- 幂等键：同一项目下同一个 idem_key 只允许存在一条任务。
-- 依据 §13.1 Phase 1 的验收标准「幂等去重生效」—— 幂等必须由**数据库约束**兜底，
-- 不能只靠"提交前先查一次"：两个并发请求会同时查到"不存在"，然后各插一条。
-- 用部分唯一索引（WHERE idem_key IS NOT NULL）：没传幂等键的任务不受约束。
CREATE UNIQUE INDEX idx_task_idem ON tasks(project_id, idem_key)
  WHERE idem_key IS NOT NULL;
