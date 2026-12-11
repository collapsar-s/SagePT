-- ============================================================================
-- 0016_workflows_business.sql · 工作流（Phase 4 第一批：能存、能读回、能校验）
--
-- 来源：设计方案 V6.2 §7.3.5「工作流与插件（规划，未建表）」的 DDL，
--       §5.6「工作流引擎」的语义。
--
-- ⚠️ **建了这两张表不等于"工作流会跑"**：判定与调度（`internal/workflow` 的
--    调度器）属第二批。本批只让「工作流」这块数据**有地方放**，并让画布能
--    「新建 / 保存 / 读回 / 保存前校验」。**点「运行」仍然如实说「该功能尚未实现」**。
--
-- ── 本轮的两处增补（都不是"顺手加的"，各有一条裁定）────────────────────────
--
--   ① `workflows.status`：设计原表**没有**这一列，但界面需要「已启用 / 已停用 /
--      草稿」三态（`app/infrastructure/providers/specs/workflows.py` 的
--      `WORKFLOW_STATUS_TONE`）与按状态筛选（`list_view.py`）。
--      取值：`draft`（草稿）/ `enabled`（已启用）/ `disabled`（已停用），默认 `draft`。
--      为什么不复用别的列：`trigger_type` 与 `version` 都与"启停"无关；而"草稿"是
--      一个**真实存在的产品状态**（画了但没画完），不能省。
--
--   ② `workflow_runs.trigger_type`：设计原表**没有**这一列，但执行记录页有
--      「触发方式」一列 —— 它是**运行期的事实**（同一个工作流这次是手动跑的、
--      下次可能是定时跑的），落在工作流定义上答不出来。
--
--   ⚠️ 两处增补已按项目文档纪律登记裁定（2026-09-22，所有者裁定：只加这两列）。
--      **不加** `started_at`（用 `created_at` 代 —— 运行记录一创建就开始跑）与
--      `progress`（由 `node_states` 算出来，不落冗余列：存一个可能算不准的数字，
--      不如算不出来就显示「—」）。
--      ⚠️ 施工图 V1.0 §4.4 的 DDL 曾多出这两列，与它自己那句"除 status 外逐字段
--      照抄、一处不加一处不减"矛盾 —— 本文件按裁定收回到两列。
--
-- ── 几个字段为什么长这样 ────────────────────────────────────────────────────
--
--   · `definition` 整图存一个 JSON 字段（不拆 nodes / edges 两张表）：
--     读写总是整图读写；且节点配置是**各类型自定**的（工具节点要 tool、
--     条件节点要 expression），拆表就得为每类节点加列 —— 加一类节点改一次表。
--
--   · `workflow_runs.workflow_def` 是**定义快照**（§5.6.6）：历史运行不因定义
--     变更而漂移。运行期只读这份快照，**绝不回读 `workflows.definition`** ——
--     否则会出现"前半程按旧图跑、后半程按新图跑"的自相矛盾运行记录。
--
--   · `node_states` 存 JSON（不是独立明细表）：与设计一致，且本批不做
--     "跨运行查失败节点"这类统计。⚠️ 属"越晚越难迁"的形态（裁定记录见
--     `.workbuddy-ai/memory/待办与未接入.md`）：将来若要搬成独立表，
--     要连同「任务如何回溯到工作流运行」**一次搬完**，别分两次动同一片区域。
--
--   · 时间列一律 TEXT（RFC 3339 UTC），与 tasks / assets / pocs 同款。
--
--   · `workflows.project_id` 可为 NULL：NULL = **全局模板**（平台级工作流）。
--     本批界面没有项目选择器（列表页也没有项目列），所以新建的一律是全局模板。
--
-- ── 为什么没有索引 ──────────────────────────────────────────────────────────
--
--   设计 §7.3.5 没给索引，这里**不擅自加**（照 `0014_pocs_business.sql` 先例）。
--   工作流量级是个位到十位条，运行记录量级取决于使用频率 —— 全表扫描可以忽略。
--   将来第一个该加的索引是 `workflow_runs(workflow_id, created_at)`
--   （"这个工作流跑过几次"那条查询）；登记为候选，**不预埋**。
-- ============================================================================

CREATE TABLE workflows (
  id           TEXT PRIMARY KEY,
  project_id   TEXT REFERENCES projects(id) ON DELETE CASCADE,  -- NULL = 全局模板
  name         TEXT NOT NULL,
  description  TEXT,
  trigger_type TEXT NOT NULL DEFAULT 'manual',  -- manual/schedule/event/ai（§7.3.5）
  definition   TEXT NOT NULL,                   -- JSON：nodes/edges/variables（整图）
  version      INTEGER NOT NULL DEFAULT 1,
  status       TEXT NOT NULL DEFAULT 'draft',   -- ★ 增补①：draft/enabled/disabled
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
);

CREATE TABLE workflow_runs (
  id           TEXT PRIMARY KEY,
  workflow_id  TEXT NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
  workflow_def TEXT NOT NULL,      -- ★ 定义快照：历史运行不因定义变更而漂移
  project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  trigger_type TEXT NOT NULL DEFAULT 'manual',   -- ★ 增补②：本次运行是怎么触发的
  status       TEXT NOT NULL DEFAULT 'pending',
               -- pending/running/succeeded/failed/cancelled（界面翻中文，键全小写）
  input        TEXT,               -- JSON：运行入参
  output       TEXT,               -- JSON：汇总输出
  node_states  TEXT,               -- JSON：各节点执行状态（含逐节点日志）
  error        TEXT,               -- JSON：{code, message, details}
  created_at   TEXT NOT NULL,
  finished_at  TEXT
);
