-- 0019 · AI 对话账本：ai_sessions / ai_messages（2026-09-26，AI 层 P1-1 批）
--
-- ## 为什么现在建表
--
-- AI 对话是 ai/ 层落地的第一块。会话与消息是**核心侧唯一写者**的对象
-- （设计方案 §8.2 铁律 1：Python 层不得直连 SQLite，否则审计链会出现
-- 未记录的操作）—— 界面与 AI 层都只能通过核心读写这两张表。
-- 表先于"能对话"存在：账本是地基，对话主流程（ai_bridge 那根线）是后一批。
--
-- ## 设计取舍（逐条对照设计方案 §7.3.6，字段一字不差）
--
--   1. project_id 允许为空 —— 支持不绑项目的跨项目分析（§7.3.6 原文注释）。
--   2. 大正文外置：消息正文 > 32KB 时 content 只存前 500 字符摘要，
--      全文进 content_ref（data/ai_attachments/）。外置策略由写消息的
--      对话主流程执行（后续批次），表结构先把位置留出来。
--   3. untrusted 列是 L3 提示注入防护的判据来源 —— 本条含不可信内容时
--      决定"能不能用危险工具"（§5.10.2）。不做成 JSON 里的一点属性、
--      单独成列，因为它要参与的是**工具策略判定**，必须好查。
--   4. 工具执行不另建表（tool_executions）：工具执行 = 任务，已在 tasks 表；
--      时间线事件（tool_call / tool_result / iteration）并进 ai_messages.tool_calls
--      （JSON），不建 process_details 表 —— 对照参考实现少两张表，语义不丢。
--   5. 唯一的索引 idx_aimsg_session 照 §7.3.6 原文保留：消息**永远按会话
--      成批读**（打开一场会话 = 一次 session_id 等值查询），这是最热的读路径，
--      不是"真慢了再加"的那种候选。
--
-- ⚠️ 时间列一律 TEXT（RFC 3339 UTC），全库统一口径。
-- ⚠️ 删除会话 = 硬删行：消息随 ON DELETE CASCADE 一起删。可追溯性不受损 ——
--    审计链在**独立库**（§7.1），删除动作本身走审计三段式并留删除前快照。

CREATE TABLE ai_sessions (
  id         TEXT PRIMARY KEY,
  project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,  -- ★ 允许为空，支持跨项目分析
  title      TEXT,
  model      TEXT,
  token_used INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE ai_messages (
  id          TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES ai_sessions(id) ON DELETE CASCADE,
  role        TEXT NOT NULL,        -- user/assistant/tool/system
  content     TEXT,                 -- ★ 单条 > 32KB 时只存前 500 字符摘要
  content_ref TEXT,                 -- ★ 正文外置引用（data/ai_attachments/）
  tool_calls  TEXT,                 -- JSON
  rag_refs    TEXT,                 -- JSON：引用的切片 ID 与来源
  untrusted   INTEGER NOT NULL DEFAULT 0,   -- ★ 本条是否含不可信内容（决定工具策略）
  token_used  INTEGER DEFAULT 0,
  audit_seq   INTEGER,              -- 关联审计链序号
  created_at  TEXT NOT NULL
);
CREATE INDEX idx_aimsg_session ON ai_messages(session_id, created_at);
