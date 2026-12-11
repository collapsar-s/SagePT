-- 0024 · agents / agent_skills / agent_runs（智能体批次：定义、绑定与执行轨迹）
--
-- 智能体 = 能根据目标自主规划、调用技能、观察结果、决定下一步的执行单元（设计方案 §6.3.4）。
-- 三张表与建表口径见设计 §7.3.8.2（2026-09-28 补章，裁定 C-41 / C-42）。
--
-- ★ 四条落地决定（对应所有者拍板的 P0-1 ~ P0-4）：
--
-- 1) agents 表**没有**「权限等级 / 作用范围 / 出站策略」三样（P0-1）：
--    授权范围门禁与出站白名单已按 C-30/C-31 整体移除；"权限等级"与"技能多选"
--    是同一件事的两种说法 —— 绑定哪些技能（agent_skills），Agent 就只能用哪些能力。
--
-- 2) agents 表**没有**「绑定知识库」列（P0-3）：知识库未建，放假列/假下拉都是
--    "先建着"的形态（§八）。将来补是一列的事。
--
-- 3) agent_runs.status 比工作流运行多一档 **waiting_confirmation**（P0-2）：
--    迭代触顶 → 停下等使用者确认；「继续跑」把 max_iterations 再抬一轮并回到 running
--    —— 所以 max_iterations 落库、不只在内存。终态三档：succeeded / failed / aborted。
--
-- 4) agent_runs.project_id **必填**（与对话账本 ai_sessions 的可空不同）：
--    Agent 要动手建任务，任务必须挂项目 —— 没有"跨项目自主作业"这回事。
--
-- 没有外键（全库同口径，逻辑关联）：项目只归档不删除，agent 无删除方法（§6.3.4
-- 功能清单没有删除；T-17 的口径同样适用于这里——入口在、事不成立的东西不做）。

CREATE TABLE agents (
  id             TEXT PRIMARY KEY,
  name           TEXT NOT NULL UNIQUE,        -- 智能体名（人话，如「资产侦察」）
  description    TEXT,
  system_prompt  TEXT NOT NULL,               -- 目标与硬约束（使用者写；安全纪律由运行时基座叠加，不进库）
  channel_id     TEXT,                        -- 模型服务通道；空 = 默认通道（配置事实源在 AI 层，核心不校验）
  max_iterations INTEGER NOT NULL DEFAULT 10, -- 迭代上限（§6.3.4 默认 10）
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE TABLE agent_skills (
  agent_id TEXT NOT NULL,
  skill_id TEXT NOT NULL,
  PRIMARY KEY (agent_id, skill_id)
);

CREATE TABLE agent_runs (
  id             TEXT PRIMARY KEY,
  agent_id       TEXT NOT NULL,
  goal           TEXT NOT NULL,
  project_id     TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'running', -- running / waiting_confirmation / succeeded / failed / aborted
  finish_reason  TEXT,
  iterations     INTEGER NOT NULL DEFAULT 0,
  max_iterations INTEGER NOT NULL,
  model          TEXT,
  text           TEXT,
  thinking       TEXT,
  tool_calls     TEXT,                        -- JSON 数组：执行轨迹（照 ai_messages.tool_calls 口径）
  untrusted      INTEGER NOT NULL DEFAULT 0,  -- 本轮是否出现过不可信内容（L3 跨轮判据的另一半）
  prompt_tokens  INTEGER NOT NULL DEFAULT 0,
  token_used     INTEGER NOT NULL DEFAULT 0,
  error          TEXT,
  elapsed_ms     INTEGER,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);
CREATE INDEX idx_agent_runs_agent ON agent_runs(agent_id, created_at);
