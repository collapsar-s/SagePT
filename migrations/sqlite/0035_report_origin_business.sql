-- 0035 · 报告来源（AI 自动报告批，2026-12-13）
--
-- AI 生成的报告必须有稳定的来源标记，不能只靠标题里猜。界面导出仍是
-- `ui`；AI 能力生成的报告由核心写成 `ai`，台账页据此显示「AI 生成」。
--
-- 历史台账没有来源信息，默认归为 `ui`（当时只有界面导出这一条路），
-- 不伪造历史 AI 报告。

ALTER TABLE reports
  ADD COLUMN origin TEXT NOT NULL DEFAULT 'ui'
  CHECK (origin IN ('ui', 'ai'));
