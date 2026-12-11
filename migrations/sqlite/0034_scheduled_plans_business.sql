-- ============================================================================
-- 0034 · scheduled_plans（计划任务，2026-10-26 计划任务批）
--
-- 改什么：新增一张表，存"到点自动发一次扫描任务"的长期定义（登记簿 §102①，
-- 所有者拍板口径见 docs/development/需求_计划任务_双栏清单_V1.0.md）。
--
-- 口径（表结构就是这些口径的落点）：
--   · 周期简单档两式：schedule_kind = daily（schedule_value = "HH:MM"，本机时区）
--     / interval_hours（schedule_value = "N"，1..168）——完整档等真机反馈再议；
--   · next_run_at 保存时即由核心算好落库，调度循环只读不重算（单一真相在行上）；
--   · last_task_id 只存编号，**不存状态快照** —— 上次任务现在什么状态由读取时
--     LEFT JOIN tasks 现查（库是唯一真值，计划行不留第二份状态）；
--   · last_skip_reason 记"到期却没跑"的原因（离线错过 / 上一实例未结束 /
--     建任务被拒原话）—— 错过不补的口径要有落点，列表要看得见为什么没跑；
--   · name UNIQUE（照 agents 表先例：计划是被"选中"的东西，重名只会选错）；
--   · project_id 外键照 tasks 表同款 CASCADE —— 项目删了，挂在它下面的计划
--     没有独立存在的意义（它的历史任务也随项目 CASCADE，口径一致）。
--
-- 删除语义（DeletePlan）：只删本表行，历史任务（tasks）一条不动 ——
-- 删的是"以后不再自动发"，不是抹掉发过的任务。
-- ============================================================================

CREATE TABLE scheduled_plans (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,
    project_id       TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    tool             TEXT NOT NULL,
    target           TEXT NOT NULL,
    ports            TEXT,                 -- JSON 数组（计划扫描的端口；NULL/空 = 仅常用端口，与 tasks 同口径）
    schedule_kind    TEXT NOT NULL,        -- daily / interval_hours
    schedule_value   TEXT NOT NULL,        -- "HH:MM" / "N"
    enabled          INTEGER NOT NULL DEFAULT 1,
    next_run_at      TEXT NOT NULL,        -- RFC 3339 UTC
    last_run_at      TEXT NOT NULL DEFAULT '',   -- RFC 3339 UTC；'' = 从未触发
    last_task_id     TEXT NOT NULL DEFAULT '',
    last_skip_reason TEXT NOT NULL DEFAULT '',
    run_count        INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE INDEX idx_scheduled_plans_enabled_next ON scheduled_plans(enabled, next_run_at);
