-- 0036 · AI 能力执行幂等账本（2026-12-14，P3 安全与可靠性）
--
-- 为什么需要独立账本：同一个用户消息里，模型可能因超时或重复决策把同一次
-- 写/执行能力发两遍。只靠处理器内部检查无法覆盖报告、工作流草稿、工作流运行
-- 和智能体启动四条不同业务链；由统一入口在执行业务前占位，才能做到：
--
--   1. 同一会话 + 同一用户消息 + 同一能力 + 同一参数只产生一次副作用；
--   2. 已结束的请求重放原结果，不重新生成报告/草稿或启动运行；
--   3. 并发重复请求看到 running 时明确拒绝，不并发执行。
--
-- running 行带 started_at_ms，超过能力外层上限后可由后续请求接管；这只处理
-- 进程崩溃留下的滞留占位，不会把一次仍在正常执行的能力误判为可重跑。

CREATE TABLE ai_capability_executions (
  idempotency_key TEXT PRIMARY KEY,
  capability_id   TEXT NOT NULL,
  operation       TEXT NOT NULL,
  session_id      TEXT NOT NULL,
  project_id      TEXT,
  user_message_id TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled', 'timeout')),
  result_json     TEXT,
  business_ref    TEXT,
  error_message   TEXT,
  error_code      INTEGER,
  started_at_ms   INTEGER NOT NULL,
  started_at      TEXT NOT NULL,
  finished_at     TEXT
);

CREATE INDEX idx_ai_capability_execution_session
  ON ai_capability_executions(session_id, started_at_ms DESC);
