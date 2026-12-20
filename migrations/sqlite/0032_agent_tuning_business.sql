-- 0032 · 智能体增强批（A2，2026-10-26）：失败重试可配 + 绑定知识库
--
-- 背景（2026-09-28 登记的欠账，0028 已交上限/超时两项，本批收尾剩下两项）：
--   · max_retries —— 此前是常量 3（设计默认），清单未把它列为可配项；
--     本批升为每智能体可配（0..5：0=不重试、5=与全局默认同档的上限）。
--   · use_knowledge —— 运行开跑前把知识库相关资料挂在目标前面（与对话路径
--     同一条注入路）；开关默认关（不绑定 = 改造前行为）。

ALTER TABLE agents ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 3
    CHECK (max_retries >= 0 AND max_retries <= 5);

ALTER TABLE agents ADD COLUMN use_knowledge INTEGER NOT NULL DEFAULT 0
    CHECK (use_knowledge IN (0, 1));
