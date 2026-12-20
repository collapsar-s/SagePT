-- ============================================================================
-- 0002_audit.sql · 操作流水账（data/audit/audit.db）
--
-- 来源：设计方案 V6.0 §5.7.3「表结构」（逐字段照抄）。
-- 独立成库的理由（§7.1）：与业务库分开才能并行写（SQLite 单写者限制）；
-- 审计库损坏不应影响业务；可独立归档。
--
-- 哈希链规则（§5.7.3）：
--   首条   prev_hash = "0" × 64
--   后续   prev_hash = 上一条的 record_hash
--   record_hash = HMAC-SHA256(K, seq || prev_hash || event_type || actor || source
--                              || project_id || target || detail || ts_utc)
--   status / business_ref **不参与哈希** —— 它们要被后续更新（intent → committed），
--   参与哈希就会破坏「只追加不修改」的语义。status 的变化另记一条 audit_committed 事件。
--
-- 链序用单调 seq，不用时间戳（§5.7.2：时钟跳变会让「后写入的记录时间更早」）。
-- ============================================================================

-- ---------------------------------------------------------------- 审计链主表
CREATE TABLE audit_log (
  seq           INTEGER PRIMARY KEY,   -- 单调递增，由唯一写入者分配
  prev_hash     TEXT NOT NULL,         -- 上一条的 record_hash
  event_type    TEXT NOT NULL,
  actor         TEXT NOT NULL,         -- user / ai-agent / system / mcp-client
  source        TEXT NOT NULL,         -- ui / ai / mcp / workflow / scheduler
  project_id    TEXT,
  target        TEXT,
  detail        TEXT,                  -- JSON 详情
  ts_utc        TEXT NOT NULL,         -- RFC 3339 UTC（仅显示与检索）
  record_hash   TEXT NOT NULL,         -- HMAC-SHA256(密钥, seq||prev_hash||...)
  status        TEXT NOT NULL,         -- ★ intent / committed / aborted（不参与哈希）
  business_ref  TEXT                   -- ★ 关联业务主键（不参与哈希）
);
CREATE INDEX idx_audit_event   ON audit_log(event_type);
CREATE INDEX idx_audit_ts      ON audit_log(ts_utc);
CREATE INDEX idx_audit_project ON audit_log(project_id);
-- 启动自愈用：扫 status='intent' 且超 TTL 的记录（§5.7.4 第 ④ 步）
CREATE INDEX idx_audit_intent  ON audit_log(status, seq) WHERE status = 'intent';

-- ---------------------------------------------------------------- 归档段索引
CREATE TABLE audit_segments (
  segment_no      INTEGER PRIMARY KEY,
  from_seq        INTEGER NOT NULL,
  to_seq          INTEGER NOT NULL,
  first_hash      TEXT NOT NULL,
  last_hash       TEXT NOT NULL,
  file_path       TEXT NOT NULL,
  key_fingerprint TEXT NOT NULL,   -- 该段使用的密钥指纹（支持密钥轮换）
  created_at      TEXT NOT NULL
);
