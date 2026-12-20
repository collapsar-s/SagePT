-- 0028 · 智能体运行健壮性（二批：失败重试 / 工具调用上限 / 两级超时）
--
-- 依据：《需求_智能体二批_双栏清单 V1.0》（2026-10-02 所有者确认：P0-1~P0-3 + P1-1
-- 按推荐栏落地，P1-2 绑知识库裁定延后）。设计方案 §6.3.4 功能清单的剩余三条。
--
-- ★ 四列决定：
--
-- 1) agents 表加三格（P1-1 配置入库）：工具调用上限（默认 20，可配 1..100）/
--    单步超时秒（默认 120）/ 整跑超时秒（默认 600）。NOT NULL 带设计默认值 ——
--    存量智能体（含 0024 以来建的）原地获得默认刹车，行为只变好。
--    API 层 0 = "用默认"（服务端在写入前解析成具体值），落库值永远是正数。
--
-- 2) CHECK 约束是红线③的**数据库级**兜底：超时配 0 = 关掉刹车，不许任何写路
--    （绕过界面直改库也不行）把 0 塞进来。人话校验在 Go 存储层（单点强制），
--    这里是第二道闸 —— 两道都是同一句话：刹车不许被关。
--
-- 3) agent_runs.max_tool_calls（NOT NULL）：本次运行的**生效**工具调用上限。
--    与 max_iterations 同一套语义：触顶进 waiting_confirmation，「继续跑」
--    同事务再抬一轮 —— 抬升要落在运行行上（引用不复制），所以必须是列。
--
-- 4) 重试不建列：每次重试走审计（agent_step_retried）+ 运行流事件，耗尽时
--    原因落在 agent_runs.error —— 重试是过程不是配置，台账在审计链不在业务库。

ALTER TABLE agents ADD COLUMN tool_call_limit INTEGER NOT NULL DEFAULT 20
  CHECK (tool_call_limit > 0);
ALTER TABLE agents ADD COLUMN step_timeout_seconds INTEGER NOT NULL DEFAULT 120
  CHECK (step_timeout_seconds > 0);
ALTER TABLE agents ADD COLUMN run_timeout_seconds INTEGER NOT NULL DEFAULT 600
  CHECK (run_timeout_seconds > 0);

ALTER TABLE agent_runs ADD COLUMN max_tool_calls INTEGER NOT NULL DEFAULT 20
  CHECK (max_tool_calls > 0);
