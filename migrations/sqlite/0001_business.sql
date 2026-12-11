-- ============================================================================
-- 0001_business.sql · 业务总账（data/database/sagept.db）
--
-- 来源：设计方案 V6.0 §7.3.1「项目」；settings 取自 §7.3「核心表结构」的 settings 表。
-- 本文件是这两张表的唯一建表来源，其余任何地方不得再写一份。
--
-- 第一批只建 2 张表：够支撑 P0-1 竖切最短路
--   「新建项目 → 落库 → 关掉重开还在 → 列表里能看到」。
-- 其余业务表随功能上线时以新文件追加，不提前建空表。
--
-- 时间统一 RFC 3339 UTC（TEXT）。
--
-- 2026-09-20：「安全策略」模块整体移除后，原 `target_scopes`（授权范围）表
-- 不再创建。已建过它的库由 0011_drop_security_policy_business.sql 清掉。
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- 项目
CREATE TABLE projects (
  id          TEXT PRIMARY KEY,                  -- UUID
  name        TEXT NOT NULL,
  description TEXT,
  status      TEXT NOT NULL DEFAULT 'active',    -- preparing/active/paused/completed/archived
  roe_level   TEXT NOT NULL DEFAULT 'standard',  -- lenient / standard / strict
  owner_id    TEXT,                              -- V1 单用户，预留多用户
  created_at  TEXT NOT NULL,                     -- RFC 3339 UTC
  updated_at  TEXT NOT NULL
);

-- ---------------------------------------------------------------- 键值配置
CREATE TABLE settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  encrypted  INTEGER NOT NULL DEFAULT 0,   -- 1 = value 是钥匙串引用 keyring://...
  version    INTEGER NOT NULL DEFAULT 1,   -- ★ 乐观锁：并发更新冲突提示
  updated_at TEXT NOT NULL
);
