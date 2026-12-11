-- 0010 · 发现结果表（2026-09-19 定案）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- 它存什么：**非端口类**的标准化发现产出（第一批只有子域名）。
-- 端口发现不在这里 —— 端口的"每次探测尝试"留痕在 scan_results（0005），
-- 其 open 行即端口发现，入库状态由 LEFT JOIN assets 推导（见 ListScanFindings）。
-- 两者在读接口（发现结果页签）合并展示，写路径各自独立。
--
-- 入库状态（ingest_state）的语义与边界：
--   * pending  待确认 —— 子域名等非端口产出的初始状态：发现了，但"要不要入库、
--              入到哪"没有自动规则（资产颗粒度 = 项目+IP+端口，是 2026-09-19 定案，
--              域名不落资产）；人工确认 / 忽略的**写入口属后续批次**，
--              现在没有任何东西能改这个状态 —— 如实停在待确认。
--   * ingested 已入库 —— 预留（端口发现走 scan_results 路径，不经本表）。
--   * ignored  已忽略 —— 预留（人工忽略写入口属后续批次）。

CREATE TABLE findings (
    id            TEXT PRIMARY KEY,
    task_id       TEXT NOT NULL REFERENCES tasks(id),
    project_id    TEXT NOT NULL,
    finding_type  TEXT NOT NULL,             -- subdomain（第一批唯一；后续 dns_record 等另加）
    value         TEXT NOT NULL,             -- 发现值，如 www.example.com
    source_target TEXT NOT NULL,             -- 来源任务的目标
    ingest_state  TEXT NOT NULL DEFAULT 'pending',
    found_at      TEXT NOT NULL              -- RFC 3339 UTC
);

CREATE INDEX idx_findings_task ON findings(task_id);
CREATE INDEX idx_findings_project ON findings(project_id, found_at);
