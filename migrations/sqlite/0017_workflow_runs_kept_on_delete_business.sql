-- ============================================================================
-- 0017_workflow_runs_kept_on_delete_business.sql · 删工作流时**留下**它的运行记录
--
-- 背景（2026-09-22，所有者裁定 ②B）：第三批把「删除工作流」放开了。而 0016 建表时
-- 给 `workflow_runs.workflow_id` 写的是 `REFERENCES workflows(id) ON DELETE CASCADE`
-- —— 且运行期**真的开着外键**（`internal/storage/db.go` 的 `_pragma=foreign_keys(1)`）。
-- 两件事合起来的结果是：**删掉一条工作流，它跑过的记录会一起消失**。
--
-- 而裁定 ②B 要的恰恰相反：**记录留、工作流走**。理由与 `pocs` 那条先例同源 ——
-- 「删掉一把尺子，量过的结果不跟着消失」：运行记录回答的是"什么时候对谁跑过、
-- 结论是什么"，那是发生过的事实；工作流只是"照哪张图跑的"。
-- （同理：0016 把 `workflow_def` 存成**定义快照**，也是为了让历史不漂 —— 本文件
--   保住的正是同一样东西：**过去发生过的事，不因为现在的整理动作而改变**。）
--
-- ── 为什么必须新增迁移，而不是改 0016 ──────────────────────────────────────
--
--   `migrations/sqlite/README.md`：**已执行的不再改动**（要改就新增一个文件）。
--   改 0016 对已经存在的库（开发机上的 data/database/sagept.db）完全没有效果 ——
--   那些文件早就被跳过了。
--
-- ── 为什么是"重建表"而不是 ALTER ────────────────────────────────────────────
--
--   SQLite 不能直接删掉一个外键（`ALTER TABLE` 没有 DROP CONSTRAINT）。
--   只能走官方的重建流程：建新表 → 拷数据 → 删旧表 → 改名。
--   ⚠️ 本文件**刻意不用 `PRAGMA foreign_keys=OFF`**：那在事务里是**空操作**
--      （迁移执行器把整份文件放在一个事务里，见 `internal/migrate/migrate.go`），
--      写了会让人以为关掉了，其实没关。而这里**不需要关**：
--      唯一的外键关系是 workflow_runs → 自己引用 projects（不变），
--      而 `workflow_runs` **没有被任何表引用**（全库只有它引用别人），
--      所以删旧表不会触发任何级联。
--
-- ── 新表的取舍：workflow_id **去掉外键，保留原值** ──────────────────────────
--
--   两种做法都能达成"记录留下"：
--     ① 去掉外键、原样保留 id（本文件选的）
--     ② 改成 `ON DELETE SET NULL`（那要求 workflow_id 变成可空）
--
--   选 ① 的理由有三条，都指向同一件事 —— **保留"照哪张图跑的"这个事实**：
--     · `workflow_id` 与 `workflow_def` 回答的是同一类问题（历史引用），
--       一个留下却把另一个抹掉，是自相矛盾的；
--     · 界面要能显示「**该工作流已删除**」而不是一个空值 —— 空值在全站的含义是
--       "查不到"，而这里是"查到过、它的来源已经不在了"，两件事不该长得一样；
--     · 清理运行记录要能**按工作流**做（`PurgeWorkflowRuns(workflow_id)`）——
--       若 id 被置空，一条已删工作流留下的记录就**再也选不中**，
--       只能"全部清掉"，那是把精确操作降级成粗操作。
--
--   ⚠️ 代价如实写明：`workflow_id` 自此是**历史引用**，可能指向一条已不存在的工作流。
--      读取侧必须用 LEFT JOIN（`internal/storage/workflow.go` 的 `workflowRunFrom`），
--      并对"没有对应工作流"的那一行如实显示。**不要**再加回外键：
--      那会把"删工作流"重新变成"删历史"。
--
--   ⚠️ `project_id` 的外键与级联**保持原样**（本文件不动它）：一次运行必须落在
--      某个项目上，删项目时它的运行记录跟着走是这个产品既有的事实。
--      本文件只改"工作流"这一条边。
--
-- 幂等性：新表名带 `_new` 后缀且**先 DROP IF EXISTS**（上一次跑到一半失败的残留），
--   拷贝用 `INSERT INTO ... SELECT`，整份文件在同一个事务里。
-- ============================================================================

DROP TABLE IF EXISTS workflow_runs_new;

CREATE TABLE workflow_runs_new (
  id           TEXT PRIMARY KEY,
  -- ★ 本文件的核心改动：去掉 `REFERENCES workflows(id) ON DELETE CASCADE`。
  --   保留原值是**故意的** —— 见上面"新表的取舍"。
  workflow_id  TEXT NOT NULL,
  workflow_def TEXT NOT NULL,      -- ★ 定义快照：历史运行不因定义变更而漂移
  project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  trigger_type TEXT NOT NULL DEFAULT 'manual',
  status       TEXT NOT NULL DEFAULT 'pending',
               -- pending/running/succeeded/failed/cancelled（界面翻中文，键全小写）
  input        TEXT,
  output       TEXT,
  node_states  TEXT,               -- JSON：各节点执行状态（含逐节点日志）
  error        TEXT,               -- JSON：{code, message, details}
  created_at   TEXT NOT NULL,
  finished_at  TEXT
);

INSERT INTO workflow_runs_new
  (id, workflow_id, workflow_def, project_id, trigger_type, status,
   input, output, node_states, error, created_at, finished_at)
SELECT
   id, workflow_id, workflow_def, project_id, trigger_type, status,
   input, output, node_states, error, created_at, finished_at
  FROM workflow_runs;

DROP TABLE workflow_runs;

ALTER TABLE workflow_runs_new RENAME TO workflow_runs;
