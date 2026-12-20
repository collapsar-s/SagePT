-- 0005 · 执行器第一批（端口扫描竖切）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- 为什么现在建：执行器落地后，"扫了什么、扫出什么"必须留痕 ——
-- 扫描结果与执行日志是任务详情页「输出结果 / 执行日志」两个页签的数据来源。
-- 在这之前它们如实占位（"没做过"和"做过是 0 条"是两件事）。
--
-- 设计取舍：
--   * 结果按"每次探测尝试"一行（端口 × 状态），不按"开放端口"聚合 ——
--     closed / filtered 也是证据（证明扫过、没扫出来），聚合会丢掉这部分。
--   * 日志按任务追加（seq 保序），GUI 只读不写。

CREATE TABLE scan_results (
    id         TEXT PRIMARY KEY,
    task_id    TEXT NOT NULL REFERENCES tasks(id),
    project_id TEXT NOT NULL,
    host       TEXT NOT NULL,
    port       INTEGER NOT NULL,
    state      TEXT NOT NULL,           -- open / closed / filtered
    scanned_at TEXT NOT NULL            -- RFC 3339 UTC
);

CREATE INDEX idx_scan_results_task ON scan_results(task_id);

CREATE TABLE task_logs (
    id        TEXT PRIMARY KEY,
    task_id   TEXT NOT NULL REFERENCES tasks(id),
    seq       INTEGER NOT NULL,         -- 从 1 递增，保序
    line      TEXT NOT NULL,
    logged_at TEXT NOT NULL             -- RFC 3339 UTC
);

CREATE INDEX idx_task_logs_task ON task_logs(task_id, seq);
