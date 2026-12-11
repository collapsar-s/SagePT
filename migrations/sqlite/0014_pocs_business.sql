-- ============================================================================
-- 0014_pocs_business.sql · POC 库（漏洞"自动发现"的素材来源）
--
-- 背景（2026-09-20，T-07-A）：漏洞中心此前只有"人工登记 + 状态流转"，
-- 漏洞**只能被人发现**。要让扫描任务自己扫出漏洞，先得有"检测规则"这个东西，
-- 于是有了这张表。
--
-- 表结构**逐字照抄设计方案 V6.1 §11 的 `pocs` 建表语句**（§6.2.5 是它的业务出处）。
-- 一处没加、一处没减 —— 派生文件与真相源不一致是本项目复发过的缺陷
-- （先例：漏洞状态枚举两套值），所以这里不做"顺手优化"。
--
-- ── 几个字段为什么长这样 ────────────────────────────────────────────────────
--
--   · `type` 只有三种取值（§6.2.5）：nuclei / declarative-http / declarative-tcp。
--     **不做脚本型**（裁定 D-10："允许任意脚本 = 开任意代码执行后门"）——
--     所以这一列**没有** "script" 这个值，而且将来也不加。
--     注：与 `vulns.status` 同一做法，本列是**无约束 TEXT**，取值由代码侧
--     （`core/internal/poc`）把关 —— 加 CHECK 约束会让将来加类型变成一次迁移。
--
--   · `sha256` NOT NULL：**模板哈希登记**（§11「POC 库」风险表的护栏之一）。
--     ⚠️ 哈希由**核心计算**（对 definition 或模板文件），**不接受客户端传** ——
--     客户端自报哈希等于没校验。请求消息里因此**没有**这个字段
--     （见 `proto/core/v1/poc.proto` 的 `InstallPocRequest`）。
--
--   · `definition` / `template_path` 二选一：声明式的本体在 `definition`（YAML）；
--     `type=nuclei` 时本体在使用者磁盘上，这里只登记**路径**，不把模板内容抄进库
--     （模板可能很大，而且它是使用者的文件，抄进来就有了两份会分叉的真相）。
--
--   · `scope_ports`：**声明端口**，供任务参数一致性核对（V6.1 原"门禁校验"）。
--     存 JSON 数组文本（`'[80,443]'`），与 `vulns.tags` 同一做法 ——
--     这一列只被"整取整存"，不需要按元素查询。
--
-- ── 为什么没有索引 ──────────────────────────────────────────────────────────
--
--   设计 §11 没给 `pocs` 建索引，这里也**不擅自加**：POC 的量级在百～千条，
--   全表扫描的代价可以忽略；而"加索引"是个只增不减的决定，等真慢了再加不迟。
--   将来若列表变慢，第一个该加的索引是 `type`（列表页按类型筛）。
-- ============================================================================

CREATE TABLE pocs (
  id            TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  cve           TEXT,
  type          TEXT NOT NULL,             -- nuclei / declarative-http / declarative-tcp
  definition    TEXT,                      -- 声明式定义（YAML）
  template_path TEXT,
  scope_ports   TEXT NOT NULL DEFAULT '[]',-- 声明端口，参与任务参数一致性核对
  severity      TEXT,                      -- critical / high / medium / low / info
  tags          TEXT NOT NULL DEFAULT '[]',
  sha256        TEXT NOT NULL,             -- 核心算的模板哈希，不接受客户端传
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
