-- 0021 · ai_messages 补 thinking 列（第十一批·思考折叠）
--
-- 思考过程 = 模型在给出答案前先想的那段话（各轮模型调用的思考累计，
-- 以空行分隔）。只有 assistant 行非空；模型没吐思考就是 NULL ——
-- 与 content/title 同一条约定：可空列 + 读取时 COALESCE('')，不造默认值。
--
-- 为什么存：原话需求"结束后默认收缩、可展开" —— 要能展开就得有内容留下来，
-- 只存内存的话重开会话思考就没了。思考随回复行同事务落账（审计三段式照旧，
-- 不另开一条链）。
ALTER TABLE ai_messages ADD COLUMN thinking TEXT;
