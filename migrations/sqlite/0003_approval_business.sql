-- ============================================================================
-- 0003_approval_business.sql · 审批记录（data/database/sagept.db）
--
-- 来源：设计方案 V6.0 §7.3 的 approval_requests 表（逐字段照抄）。
-- 语义来源：§5.4 权限与审批（人在环）。
--
-- 编号排在 tasks 之前是有意的：tasks.approval_id 有外键指向本表。
-- ============================================================================

CREATE TABLE approval_requests (
  id              TEXT PRIMARY KEY,
  project_id      TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,  -- 冗余派生字段，便于按项目统计
  task_id         TEXT,            -- 外键指向 tasks；因两表互相引用，此处不写 REFERENCES 约束，
                                   -- 由 tasks 侧单向声明，避免建表顺序死锁
  session_id      TEXT,
  tool_name       TEXT NOT NULL,
  risk_level      TEXT NOT NULL,
  target          TEXT NOT NULL,
  parameters      TEXT,            -- JSON：审批时展示的完整参数
  param_hash      TEXT NOT NULL,   -- ★ 参数哈希：执行前冻结校验，防 TOCTOU
  expected_impact TEXT,
  ai_reason       TEXT,
  status          TEXT NOT NULL DEFAULT 'pending',  -- pending/approved/rejected/timed_out
  reviewer        TEXT,
  reviewed_at     TEXT,
  review_note     TEXT,
  timeout_seconds INTEGER NOT NULL DEFAULT 300,
  created_at      TEXT NOT NULL
);
CREATE INDEX idx_approval_status ON approval_requests(status, created_at);
CREATE INDEX idx_approval_project ON approval_requests(project_id);
