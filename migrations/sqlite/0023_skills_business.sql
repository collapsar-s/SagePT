-- 0023 · skills（技能中心第一批：能力单元）
--
-- 技能 = "工具 + 一套参数约定"的打包（设计方案 §6.3.3）：
--     Tool：Nmap  →  Skill：端口探测  →  Agent / Workflow / AI 助手 / 手动 Task
-- 它回答的是"系统具备什么标准化能力"—— 让同一能力可被四处共用，
-- 而不必各自适配工具参数。
--
-- ★ 三条落地决定（对应设计 §7.3.8 补章，2026-09-28 补写）：
--
-- 1) 本表**只指向工具，不抄工具的属性**。
--    技能的风险级别 = 绑定工具的风险级别（§6.3.3 关键约束第 1 条："取绑定工具中
--    最高的那个"，**不用"以读为主"之类的模糊表述**）—— 一个技能只绑一个工具，
--    所以直接取即可。因此本表**没有 risk_level 列**：存一份副本，改工具时就漂移。
--    同理**没有 output_schema 列** —— 产出字段表复用 `tools.Spec.Output` 那一份。
--    （本项目"同一条语义写两处"已复发多次：风险级别表曾有三份副本、
--      漏洞状态三处表示、工具解析入口被重复实现两次。）
--
-- 2) 本表**没有 command 列，而且不打算有**。
--    技能的"执行"只能是「绑定哪个已登记工具 + 传什么参数」，
--    **不允许写自由命令**（红线：命令参数化、禁 shell 拼接；
--    漏洞规则库同样明确"不做脚本型"）。
--    照 T-04 先例：能"传不进去"就别指望"实现里记得忽略" ——
--    列不存在，就没人能顺手接上第二条执行路径。
--
-- 3) `tool` 存的是**工具唯一解析入口认得的标识**（内置落库代号，或外部登记 id）。
--    技能能不能跑，最终仍由 `tools.Resolve` 说了算 —— 本表不复制那份判断。
--
-- 分类与状态存**代号**，中文名在界面侧翻译（`mapping.py`），与风险级别同一套做法。

CREATE TABLE skills (
  id              TEXT PRIMARY KEY,
  name            TEXT NOT NULL UNIQUE,        -- 技能名（人话，如「端口探测」）
  category        TEXT NOT NULL,               -- recon / vuln / query / analysis / output
  description     TEXT,
  version         TEXT NOT NULL DEFAULT '1.0.0',
  status          TEXT NOT NULL DEFAULT 'enabled', -- enabled / disabled（**只有两态**）
  tool            TEXT NOT NULL,               -- ★ 绑定工具：内置落库代号，或外部登记 id
  input_schema    TEXT NOT NULL,               -- JSON Schema，必须带 additionalProperties: false
  timeout_seconds INTEGER,                     -- 空 = 用绑定工具的默认超时
  max_concurrency INTEGER NOT NULL DEFAULT 1,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);

-- 名字唯一：技能名是它在四处（AI 助手 / 智能体 / 工作流 / 人工任务）被选中时的
-- 唯一人话标识，重名会让"刚才用的是哪个"变成要翻记录才能回答的问题。
-- 约束落在**数据库**上而不是"提交前先查一次" —— 两个并发请求会同时查到"不存在"。

CREATE INDEX idx_skills_status ON skills(status);
CREATE INDEX idx_skills_category ON skills(category);
