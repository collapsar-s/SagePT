-- ============================================================================
-- 0011_drop_security_policy_business.sql · 移除「安全策略」模块的库内残留
--
-- 背景（2026-09-20）：「安全策略」整套模块已被移除 —— 授权范围（门禁）、
-- 审批（人在环）、五条审批硬规则全部不再存在。代码侧已删干净；
-- 本文件负责把**已经建出来的库对象**也一并清掉，避免留下无人使用的空壳。
--
-- 为什么用"新增迁移"而不是改 0001/0003/0004：
--   migrate 包的约定是**已执行的迁移文件不再改动**（`migrations/sqlite/README.md`），
--   而且改历史对已存在的库完全没有效果（那些文件早就被跳过）。
--   所以移除动作只能作为一个新文件追加进来。
--
-- 为什么必须先摘 tasks.approval_id、再删 approval_requests（顺序不可调换）：
--   tasks.approval_id 上有指向 approval_requests(id) 的外键。SQLite 在
--   `foreign_keys=ON` 下，**父表不存在时连 NULL 子键的 INSERT 都会报
--   「no such table」** —— 也就是说，先删表会让**所有新建任务直接失败**。
--   实测结论（sqlite 3.46 + modernc 驱动）：
--     ALTER TABLE ... DROP COLUMN 会连带移除外键定义；
--     按"摘列 → 删表"的顺序执行后，新建任务一切正常。
--
-- 幂等性：DROP TABLE IF EXISTS 对不存在的表是空操作；
--   ALTER ... DROP COLUMN 对本库必然成功（tasks 由 0004 建出，必含该列）。
-- ============================================================================

PRAGMA foreign_keys = ON;

-- ① 先摘掉 tasks 上的审批外键列（连带移除该外键定义）
ALTER TABLE tasks DROP COLUMN approval_id;

-- ② 再删两张纯安全策略表
DROP TABLE IF EXISTS approval_requests;   -- 审批记录（权限与审批）
DROP TABLE IF EXISTS target_scopes;       -- 授权范围（范围与 RoE 的门禁判据）
