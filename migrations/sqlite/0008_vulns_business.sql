-- ============================================================================
-- 0008_vulns_business.sql · 漏洞记录（data/database/sagept.db）
--
-- 来源：设计方案 V6.0 漏洞中心域；枚举依据
--       `app/infrastructure/providers/specs/vulns.py`（界面侧产品定义：
--       严重程度代号 SEVERITY_KEY / 状态中文名 VULN_STATUSES / 生命周期 LIFECYCLE）
--       与 `proto/core/v1/vuln.proto` 文件头的状态代号对照。
--
-- 本批（漏洞手动录入）只落"人工登记 + 列表"需要的最小字段集；
-- 扫描来源、检测证据、验证 / 复测记录等属后续批次，另起新文件，不改本表。
-- ============================================================================

CREATE TABLE vulns (
  id             TEXT PRIMARY KEY,
  project_id     TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  title          TEXT NOT NULL,
  vuln_type      TEXT,             -- 类型**显示名**直接落库：中文名清单是定稿的（specs/vulns.py
                                   -- VULN_TYPES），但落库代号未定稿，不擅自造（待所有者确认）
  severity       TEXT NOT NULL,    -- critical / high / medium / low / info（SEVERITY_KEY 定稿）
  status         TEXT NOT NULL DEFAULT 'discovered',
                                   -- 九值，见 proto/core/v1/vuln.proto 文件头对照
  cve_id         TEXT,
  affected_asset TEXT,             -- 受影响资产标识；第一批是录入文本，不外键关联资产表
  description    TEXT,
  source         TEXT NOT NULL DEFAULT 'manual',  -- manual / scan（扫描来源属后续批次）
  found_at       TEXT NOT NULL,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);
CREATE INDEX idx_vuln_project ON vulns(project_id);
CREATE INDEX idx_vuln_status ON vulns(status, found_at);
CREATE INDEX idx_vuln_severity ON vulns(severity);
