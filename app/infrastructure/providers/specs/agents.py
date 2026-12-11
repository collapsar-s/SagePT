"""SagePT 规格常量 —— agents

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 / 色调
—— 这些是产品预先定好的结构，不随后端数据变化。

⚠️ 2026-09-28 智能体批删掉了一批假规格（它们是"界面没接真时编出来的选项"）：
「权限等级 / 作用范围 / 出站策略」（P0-1：机制已按 C-30/C-31 整体移除，能力范围 =
技能多选）、「绑定知识库」（P0-3：知识库未建，不放假下拉）、本地/远程模型清单
（模型 = 模型配置页的通道，界面读真实通道）、超时/并发/最大目标数（本轮不做，
P0-4 的"如实划界"）。**别把它们加回来** —— 加了就是给不存在的功能站岗
（audit_ui ⑲ 有反向断言盯着）。
"""

from __future__ import annotations

#: 智能体运行状态的徽标色调（键是核心 `agent.AllRunStatuses()` 的代号；
#: 中文名在 `mapping.AGENT_RUN_STATUS_NAME` —— 翻译与配色分两处管，与技能同一套）。
#:
#: ⚠️ `waiting_confirmation`（等待确认）是"迭代触顶、停下等使用者确认"（P0-2）——
#: 它不是失败，配色用警示而不是危险：界面要在这时给「继续跑 / 就地结束」。
AGENT_RUN_STATUS_TONE: dict[str, str] = {
    "running": "primary",
    "waiting_confirmation": "warning",
    "succeeded": "success",
    "failed": "danger",
    "aborted": "neutral",
}
# ⚠️ 这里**曾经**多一条 `"missing": "warning"`，注释还写着"绑定的技能已被删除" ——
# 那是**放错了表**：`missing` 是**技能绑定**的状态，不是运行状态（不在
# `agent.AllRunStatuses()` 里），所以它**从来不会被查到**（运行状态徽标永远
# 拿不到这个值）→ 死条目。2026-10-02 挪到下面 `AGENT_SKILL_BINDING_TONE`。
# 判据：本表的键必须**恰好**是 `AllRunStatuses()` 那五个（有断言盯着）。

#: 智能体「绑定的技能」状态徽标色调（键 = 核心 `server/agent.go` 的
#: `toPBSkillBinding` 可能置的值；中文名在 `mapping.AGENT_SKILL_BINDING_NAME`
#: —— 翻译与配色分两处管，与运行状态同一套）。
#:
#: ⚠️ `missing` = **绑定的技能已被删除**（`agent_skills` 里的残留绑定）。
#: 它不是错误、也不该被隐藏 —— 用警示色如实摆出来（用成功色会让人以为还能用）。
AGENT_SKILL_BINDING_TONE: dict[str, str] = {
    "enabled": "success",
    "disabled": "neutral",
    "missing": "warning",
}

#: 迭代上限的选项（§6.3.4：默认 10 步；P0-4 最小闭环只带这一个执行限制）。
MAX_STEP_OPTIONS: list[str] = ["5", "8", "10", "15", "20", "50"]

#: 迭代上限的默认值（与核心 `storage.DefaultAgentMaxIterations` 同值 ——
#: 表单不填就按它来；核心侧才是单点强制，这里是表单预选）。
DEFAULT_MAX_STEPS = "10"

# ── 二批三格（2026-10-02 运行健壮性，§6.3.4）────────────────────────────────
# 默认值与核心 storage 同值（表单预选，核心才是单点强制）。

#: 工具调用上限的选项（默认 20，可配 1..100）。
TOOL_CALL_LIMIT_OPTIONS: list[str] = ["5", "10", "20", "30", "50", "100"]
DEFAULT_TOOL_CALL_LIMIT = "20"

#: 单步超时的选项（秒）：一次模型往返或一次工具调用的上限，默认 120。
#: ⚠️ 思考型模型的单步可能很长 —— 选小了会把正常思考掐成"步失败"，
#: 提示文案里要说清这一条。
STEP_TIMEOUT_OPTIONS: list[str] = ["60", "120", "180", "300", "600", "1200"]
DEFAULT_STEP_TIMEOUT = "120"

#: 整跑超时的选项（秒）：一次运行的总时长上限，默认 600。
RUN_TIMEOUT_OPTIONS: list[str] = ["300", "600", "900", "1800", "3600"]
DEFAULT_RUN_TIMEOUT = "600"
# 失败重试（★ 0032）：0..5，默认 3 = 核心改造前的常量（与 Go 侧
# DefaultAgentMaxRetries 同一值，词表两侧不各自发明）。
RETRY_OPTIONS = ["0", "1", "2", "3", "4", "5"]
DEFAULT_MAX_RETRIES = "3"

#: 触顶/收尾原因的人话（finish_reason → 界面文案；与核心 agentRunStatusFor
#: 的分支一一对应，缺的原样显示代号 —— 不猜）。
AGENT_FINISH_REASON_NAME: dict[str, str] = {
    "stop": "正常完成",
    "iteration_limit": "到达迭代上限",
    "tool_call_limit": "到达工具调用上限",
    "step_failed": "单步连续失败",
    "timeout": "整跑超时",
    "aborted": "已中止",
    "tool_budget_exceeded": "会话工具刹车",
    "error": "出错",
}
