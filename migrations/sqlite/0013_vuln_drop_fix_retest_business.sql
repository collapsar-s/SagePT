-- ============================================================================
-- 0013_vuln_drop_fix_retest_business.sql · 去掉「修复」「复测」环节后归残留状态
--
-- 背景（2026-09-20，所有者裁定 C-35）：漏洞生命周期去掉「修复」与「复测」两个
-- 环节，状态从九态减到五态。`vulns.status` 是**无约束的 TEXT 列**（0008 建的），
-- 所以库里可能留着四个已经没有对应状态的值：
--
--   remediating / remediated / retest_pending / reopened
--
-- 代码侧已经不认识它们了（`vulnerability.Valid()` 返回 false），界面会把它们
-- **原样透出**（`mapping.vuln_status` 认不得就返回代号本身）—— 不会崩，
-- 但列表上会出现 `remediated` 这种英文代号，看起来像坏了。
--
-- 归到「已确认」（`confirmed`）的理由：这四个状态在旧模型里都表示
-- **"已经确认是真漏洞、正在处理/复核中"** —— 去掉修复与复测后，这个语义的
-- 落点就是「已确认」。归到 `closed` 会是**假承诺**（那条漏洞其实还没闭环），
-- 归到 `discovered` 会丢掉"已经确认过"这个事实。
--
-- 为什么用"新增迁移"而不是改 0008：migrate 包的约定是**已执行的迁移文件不再改动**
-- （`migrations/sqlite/README.md`），而且改历史对已存在的库完全没有效果。
--
-- 注：本平台尚未发布，正常不该有这类数据；这条迁移是**兜底**，
-- 保证"任何一台跑过旧版本的机器"升级后界面不会出现认不得的英文代号。
-- ============================================================================

UPDATE vulns
   SET status     = 'confirmed',
       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
 WHERE status IN ('remediating', 'remediated', 'retest_pending', 'reopened');
