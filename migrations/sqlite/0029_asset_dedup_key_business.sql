-- ============================================================================
-- 0029_asset_dedup_key_business.sql · 资产去重键**按类型分派**（2026-10-02 定案）
-- 目标库：业务总账（文件名后缀 *_business 决定，见 README）
--
-- ── 改什么 ──────────────────────────────────────────────────────────────────
--
--   `assets` 的去重键从**固定三列** `UNIQUE(project_id, host, port)` 改成
--   **一列 `dedup_key`** `UNIQUE(project_id, dedup_key)`，并新增 `value` 列
--   （资产本身的值：域名 / IP / 指纹名 / URL）。这是设计 §5.9.2「去重键按类型
--   分派」的目标态，本文件先落已采集的四路（端口 / 子域名 / 域名 / IP）。
--
-- ── 为什么现在必须改（"越晚定越贵"的具体内容）────────────────────────────────
--
--   现状 `assets.port INTEGER NOT NULL` —— 没有端口语义的资产只能拿 `0` 占位，
--   `storage/assets.go` 的注释原话就是「没有端口语义，port 恒为 0」。
--   于是 `UNIQUE(project_id, host, port)` 对"没有端口"的类型是**失效的**：
--   同一个 host 的「子域名」与「域名」两条记录的 (project_id, host, 0) 完全撞键，
--   只能有一条能落库。再加类型就必须先把去重键拆出来。
--   ⚠️ 改表要给**已有每一条资产**重算去重键 —— 数据越少越便宜，所以早改。
--
-- ── 去重键格式（设计 §5.9.2；`|` 分隔，前缀 = 类型槽）────────────────────────
--
--     port|<host>|<port>       端口      —— host 原样（IP 不做小写化）
--     subdomain|<host 小写>    子域名
--     domain|<域名 小写>       域名      —— DNS 记录带来的域名（含裸域名与子域）
--     ip|<IP 归一化>           存活主机
--
--   ⚠️ **不做全局小写化**（设计 §5.9.2「关键」那一段）：`js` 的路径区分大小写、
--      `certificate` 的 SHA-256 区分大小写 —— 小写化只能由**各类型自己**决定。
--      本文件里只有"域名类"小写化，端口与 IP 保持原值。
--   ⚠️ IP 归一化（`::1` 与 `0:0:0:0:0:0:0:1` 是同一条）**不在本文件做**：
--      SQL 里做不了可靠的 IPv6 归一化，由写入侧（Go）负责，回填时旧数据里
--      只有端口类资产，没有 IP 资产，故不涉及。
--
-- ── 回填口径 ────────────────────────────────────────────────────────────────
--
--   存量只有两类：`端口`（扫描自动入库）与 `子域名`（人工确认入库）。
--     · 端口   → dedup_key = 'port|' || host || '|' || port，value = 'host:port'
--     · 子域名 → dedup_key = 'subdomain|' || lower(host)，value = host
--     · 其它（不该存在）→ 兜底 'legacy|' || id：**保证回填后键唯一**，
--       不让一条来历不明的行把整份迁移卡死；它的键明显是兜底形态，一眼可查。
--
-- ── 为什么是"重建表"，以及 ⚠️ **为什么绝不能用 `ALTER TABLE ... RENAME`** ────
--
--   SQLite 的 `ALTER TABLE` 删不掉表定义里的 `UNIQUE(...)`。只能走重建流程：
--   造新表 → 拷数据 → 删旧表 → 让新表顶上正式名字。
--
--   ⚠️ **本文件与 0017 的关键差别：`assets` 被 `asset_changes.asset_id` 引用**
--      （0017 重建的 workflow_runs 没有任何表引用它，所以那边不用管）。
--      `foreign_keys` 在运行期是真开着的（`storage/db.go` 的 `_pragma=foreign_keys(1)`），
--      而迁移执行器把**整份文件放在一个事务里**（`migrate.go`）——
--      所以 `PRAGMA foreign_keys=OFF` 在这里是**空操作**（0017 已登记过这个坑）。
--      改用 `PRAGMA defer_foreign_keys=ON`：它**在事务内生效**，把外键检查
--      推迟到事务提交时统一裁决。
--
--   ⚠️⚠️ **真实数据上踩到的坑（2026-10-02，已实测钉住，勿回退）**：
--      本文件第一版用的是 `DROP TABLE assets` + `ALTER TABLE assets_new RENAME TO assets`。
--      它在**数据量少的测试库**上通过，却在**有 asset_changes 记录的真实库**上
--      提交时报 `FOREIGN KEY constraint failed`（核心因此起不来）。
--      根因：`DROP TABLE assets` 的隐式删除会让 `asset_changes` 变成"孤儿引用"，
--      这条延迟违例记在事务上；而 `ALTER TABLE ... RENAME` **让该违例无法在提交时
--      被消除** —— 此时 `PRAGMA foreign_key_check` 明明报空（数据其实完全对得上），
--      提交照样失败。实测对照（三选一，本文件取第 2 种）：
--        ① `DROP` + `RENAME`                                  → 提交失败 ❌
--        ② `DROP` + 建**同名**表 + 灌回数据                    → 通过 ✅ ← 本文件
--        ③ `DROP` + `RENAME`（先搬空 asset_changes 再搬回）      → 也通过，但要动使用者
--                                                                的流水数据，不取
--      ⇒ 所以本文件**不用 RENAME**：删掉旧表后**重新建一张同名表**，再把数据灌回去。
--      代价：表定义在文件里出现两次（`assets_new` 与 `assets`），
--      **两处必须逐字一致**，改一处就得同改另一处。
--
--   幂等性：中转表 `assets_new` 先 DROP IF EXISTS（应对上一次跑到一半的残留）；
--      整份文件在同一事务里，跑一半不会留下半成品。
-- ============================================================================

PRAGMA defer_foreign_keys = ON;

DROP TABLE IF EXISTS assets_new;

CREATE TABLE assets_new (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id),
    host           TEXT NOT NULL,
    -- ★ 允许 0：没有端口语义的资产（子域名 / 域名 / IP）不再需要靠 0 冒充端口，
    --   但列仍然保留 —— 台账要显示"这个口"，端口类资产也靠它排序。
    port           INTEGER NOT NULL DEFAULT 0,
    type           TEXT NOT NULL DEFAULT '端口',
    name           TEXT NOT NULL,            -- 台账的资产名称列
    -- ★ 新增：资产本身的值（域名 / IP / 指纹名 / URL）。端口类的 value = 「host:port」，
    --   没有端口语义的类型则与 name 同值；关系链将来按它连节点。
    value          TEXT NOT NULL DEFAULT '',
    -- ★ 新增：按类型分派的去重键（设计 §5.9.2）。格式见文件头。
    dedup_key      TEXT NOT NULL,
    state          TEXT NOT NULL,            -- open=活跃 / closed=不活跃
    risk           TEXT NOT NULL DEFAULT '', -- 无风险来源，恒为空
    tags           TEXT NOT NULL DEFAULT '', -- 无标签来源，恒为空
    source_task_id TEXT NOT NULL,            -- 最近一次确认它的任务
    first_seen_at  TEXT NOT NULL,            -- RFC 3339 UTC（首次发现，更新不改）
    last_seen_at   TEXT NOT NULL,            -- RFC 3339 UTC（最近确认，重扫刷新）
    UNIQUE(project_id, dedup_key)            -- ★ 去重键：一列，按类型分派
);

INSERT INTO assets_new
  (id, project_id, host, port, type, name, value, dedup_key, state, risk, tags,
   source_task_id, first_seen_at, last_seen_at)
SELECT
   id, project_id, host, port, type, name,
   CASE WHEN type = '端口' THEN host || ':' || port ELSE host END,
   CASE
     WHEN type = '端口'   THEN 'port|' || host || '|' || port
     WHEN type = '子域名' THEN 'subdomain|' || lower(host)
     ELSE 'legacy|' || id
   END,
   state, risk, tags, source_task_id, first_seen_at, last_seen_at
  FROM assets;

-- 删旧表：此刻 `asset_changes` 的引用暂时成为孤儿 → 延迟违例，提交时统一裁决
DROP TABLE assets;

-- ★ 重新建**同名**表（**绝不能用 ALTER TABLE ... RENAME**，原因见文件头）。
--   结构与上面的 `assets_new` **逐字一致**。
CREATE TABLE assets (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id),
    host           TEXT NOT NULL,
    port           INTEGER NOT NULL DEFAULT 0,
    type           TEXT NOT NULL DEFAULT '端口',
    name           TEXT NOT NULL,
    value          TEXT NOT NULL DEFAULT '',
    dedup_key      TEXT NOT NULL,
    state          TEXT NOT NULL,
    risk           TEXT NOT NULL DEFAULT '',
    tags           TEXT NOT NULL DEFAULT '',
    source_task_id TEXT NOT NULL,
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    UNIQUE(project_id, dedup_key)
);

INSERT INTO assets SELECT * FROM assets_new;

DROP TABLE assets_new;

CREATE INDEX idx_assets_project ON assets(project_id, state);
