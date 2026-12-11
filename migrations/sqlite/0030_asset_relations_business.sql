-- ============================================================================
-- 0030_asset_relations_business.sql · 资产关系链（2026-10-08 关系链批）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- ── 改什么 ──────────────────────────────────────────────────────────────────
--
--   新建 `asset_relations`：资产之间的**有向边**（域名 → IP → 端口 → 服务 …）。
--   这是设计方案 §6.2.4「资产关系」那张图的**唯一数据来源** ——
--   在此之前「资产关系」页签如实显示「功能未完成开发」。
--
-- ── 为什么现在能做（这条以前写的是"做不了"）──────────────────────────────────
--
--   设计方案 §13.1 偏离登记 ⑤ 原先记的是「阻塞点在采集侧：关系链需要的
--   域名 / IP / 服务 / Web 等节点尚未被采集」。**那句话现在部分失效了**：
--   2026-10-02 资产类型扩采集起有了 域名 / IP / URL / 技术指纹，
--   2026-10-08 证书批与服务识别批又补上 证书 / 服务 —— **8 类节点齐了**，
--   所以「域名 → IP → 端口 → 服务」这条主干技术上已可做。
--
-- ── 表结构 ──────────────────────────────────────────────────────────────────
--
--   id             主键
--   project_id     所属项目（与其它表一致：跨端读一律按项目筛）
--   from_asset_id  起点资产（外键 → assets.id）
--   to_asset_id    终点资产（外键 → assets.id）
--   relation_type  关系代号（7 种，见下）
--   source_task_id 造成这条边的任务（追溯"这条关系是哪次扫出来的"）
--   first_seen_at  首次连上（RFC 3339 UTC，更新不改）
--   last_seen_at   最近确认（重扫刷新）
--
--   唯一键 `(project_id, from_asset_id, to_asset_id, relation_type)` ——
--   **重扫不堆重复的边**（与 `assets` / `asset_changes` 同一套记账纪律：
--   先查现状再动账，只有真实转换才记流水）。
--
-- ── 关系代号（设计方案 §6.2.4 的关系类型枚举）────────────────────────────────
--
--     domain_to_ip              域名 → IP        同一条 DNS 记录的两个侧面
--     ip_to_port                IP → 端口        这次扫描在这个 IP 上开着的口
--     port_to_service           端口 → 服务      这个口上认出来的服务
--     domain_to_subdomain       域名 → 子域名    子域名的父域（**点分标签严格匹配**）
--     subdomain_to_technology   子域名 → 技术指纹 这个子域上识别到的组件
--     domain_to_cert            域名 → 证书      这个域名的证书
--     ip_to_cert                IP → 证书        这个 IP 上的证书
--
--   ⚠️ 设计的关系枚举里还有 `url_to_web` / `web_to_js` / `js_to_api` 三种 ——
--      **本批不做**：前两种要「网站 / JS 文件」两类资产（还没采集），
--      第三种要 API 节点（设计里属 Phase 7）。**不是漏了**。
--
-- ── 写入时机 ────────────────────────────────────────────────────────────────
--
--   **与资产沉淀同一个事务**（`storage/asset_ingest.go` / `assets.go` 的
--   upsert 之后立刻连边）—— 要么一起入账、要么一起不入账。
--   **不做事后补账扫描**（那会引入"什么时候跑"的第二个问题）。
-- ============================================================================

CREATE TABLE asset_relations (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL,
    from_asset_id  TEXT NOT NULL REFERENCES assets(id),
    to_asset_id    TEXT NOT NULL REFERENCES assets(id),
    relation_type  TEXT NOT NULL,
    source_task_id TEXT NOT NULL,
    first_seen_at  TEXT NOT NULL,             -- RFC 3339 UTC（首次连上，更新不改）
    last_seen_at   TEXT NOT NULL              -- RFC 3339 UTC（最近确认，重扫刷新）
);

-- 重扫不堆重复的边（先查现状再动账的唯一键）
CREATE UNIQUE INDEX idx_asset_relations_key
    ON asset_relations(project_id, from_asset_id, to_asset_id, relation_type);

-- 按项目 + 起点取边（「资产关系」页签与将来的资产树都按这个方向读）
CREATE INDEX idx_asset_relations_from ON asset_relations(project_id, from_asset_id);
