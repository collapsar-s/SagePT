-- 0022 · ai_messages 补 prompt_tokens 列（对话收尾批·会话级总花费）
--
-- 会话级总花费 = Σ(输入单价×输入 tok + 输出单价×输出 tok)，按条折算。
-- 0019 起账本只记输出 token（token_used），只有它算不出总账 —— 补记输入。
-- 旧消息此列为 NULL（当时没记），读取 COALESCE 0，花费如实算不出，不猜。
ALTER TABLE ai_messages ADD COLUMN prompt_tokens INTEGER;
