-- 0026 · Payloader 并批 B2：tool_commands 补 extra 列
--
-- 0025 建表时 tool_commands 只规划了 install/syntax/commands/examples/refs 五个
-- 内容列，漏了工具的**描述**（description）与条目级出处（source/license/
-- upstream_url，R-3）的落点 —— 它们是自由文本/JSON，塞不进那五列的任何一列。
-- B2 导入路径按 payload_items 的同款口径落 extra JSON，两表结构对齐。
--
-- 依赖：0025（payload_items / tool_commands）。

ALTER TABLE tool_commands ADD COLUMN extra TEXT;
-- JSON：description / source / license / upstream_url / default_target
