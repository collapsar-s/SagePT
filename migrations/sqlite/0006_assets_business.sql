-- 0006 · 资产入库第一批（2026-09-19 定案）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- 为什么现在建：执行器落地后扫描结果有了留痕，但它只是"每次探测尝试"的历史。
-- 资产是扫描结果的**沉淀形态**：资产中心是设计方案 §3.8 定位的
-- 「探测 → 漏洞」中转层，漏洞将来要挂在资产上。
--
-- 设计取舍（所有者定案 2026-09-19）：
--   * P0-1 扫描收尾**自动**入库（与结果/日志同一事务，不设手动"入资产库"按钮）；
--   * P0-2 颗粒度 = 一条「项目 + IP + 端口」= 一条资产（类型「端口」）——
--     漏洞挂在"某个服务的口"上，不挂在整台机器上；
--   * P0-3 同键重扫**更新**而非新增：开着门 → 刷新最近确认时间；
--     扫到关闭 → 标「不活跃」但**不删除**（"这个口曾经开过"是安全上要知道的事）；
--     无响应（filtered）→ 不动（说不清开还是关，不能凭"没回应"改账）。
--   * P0-4 风险 / 标签第一批没有数据来源：字段先占位（恒为空），
--     界面显示「—」而不是编造的 0。

CREATE TABLE assets (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id),
    host           TEXT NOT NULL,
    port           INTEGER NOT NULL,
    type           TEXT NOT NULL DEFAULT '端口',
    name           TEXT NOT NULL,            -- 「host:port」，台账的资产名称列
    state          TEXT NOT NULL,            -- open=活跃 / closed=不活跃
    risk           TEXT NOT NULL DEFAULT '', -- 第一批无风险来源，恒为空
    tags           TEXT NOT NULL DEFAULT '', -- 第一批无标签来源，恒为空
    source_task_id TEXT NOT NULL,            -- 最近一次确认它的任务
    first_seen_at  TEXT NOT NULL,            -- RFC 3339 UTC（首次发现，更新不改）
    last_seen_at   TEXT NOT NULL,            -- RFC 3339 UTC（最近确认，重扫刷新）
    UNIQUE(project_id, host, port)
);

CREATE INDEX idx_assets_project ON assets(project_id, state);
