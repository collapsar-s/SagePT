-- 0009 · 资产变化记录（2026-09-19 定案）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- 为什么是"流水账"而不是从现状推导：台账只存**现在**长什么样，
-- "上次还开着、这次关了"这类安全上最要紧的信息，一旦覆盖就永远丢了。
-- 所以变化在 UpsertAssetsTx 里随沉淀**同步落账**（同一事务）：
-- 资产入账成功而变化没记上，是不允许出现的状态。
--
-- 记什么（P0-3 定案：状态维度的变化全记，属性维度等有来源再加）：
--   * added         首次发现 —— 资产第一次入账（before 为空，界面显示「—」）；
--   * state_changed 状态变化 —— open↔closed 的**真实转换**才记：
--     重扫刷新（open→open）不记、关门后反复扫（closed→closed）不记，
--     否则每扫一次堆一条"没变化的变化"，账本就废了。
--
-- 属性变化（服务名 / 指纹等）：第一批资产没有这些属性，无从对比；
-- 后续批次加属性时在这里追加 change_type，不改已有行。

CREATE TABLE asset_changes (
    id             TEXT PRIMARY KEY,
    asset_id       TEXT NOT NULL REFERENCES assets(id),
    project_id     TEXT NOT NULL,             -- 冗余派生字段，便于按项目统计（同 tasks 先例）
    change_type    TEXT NOT NULL,             -- added / state_changed
    before_value   TEXT NOT NULL DEFAULT '',  -- 状态代号；首次发现为空串
    after_value    TEXT NOT NULL,             -- 状态代号 open / closed
    source_task_id TEXT NOT NULL,             -- 造成这次变化的任务
    changed_at     TEXT NOT NULL              -- RFC 3339 UTC
);

CREATE INDEX idx_asset_changes_project ON asset_changes(project_id, changed_at);
CREATE INDEX idx_asset_changes_asset ON asset_changes(asset_id);
