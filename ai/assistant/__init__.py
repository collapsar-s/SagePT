"""ai.assistant · AI 助手会话服务（设计方案 §3.7.3 的 assistant 层）。

职责：**跑一轮对话的循环** —— 组装上下文 → 调模型（流式）→ 若模型要调工具，
经 `tool.invoke`（唯一路径）执行 → 把结果包上不可信标记喂回去 → 再调模型……
直到模型给出最终回答，或任何一级刹车触顶。

边界：
- 不碰账本（落账是核心的事，P1-1 定的唯一写者）；
- 不自己执行工具（tool.invoke 之外的执行路径在结构上不存在）;
- 不自己管密钥（provider 由入口注入 / 构造，密钥留在 ai.core.credentials）。
"""

from .service import Assistant, ChatLimits, ChatOutcome, ToolCallRecord

__all__ = ["Assistant", "ChatLimits", "ChatOutcome", "ToolCallRecord"]
