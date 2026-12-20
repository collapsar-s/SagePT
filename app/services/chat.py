"""AI 助手抽屉 —— 会话、消息、上下文、快捷提问、本地模拟回复。

对应设计方案 §3.8 的「工作台 · AI 助手」一行：
页面代码 `app/ui/pages/ai_assistant/`，主要 Core 模块 `ai_bridge/` `task/`，
主要 AI 模块 `assistant/` `llm/` `guard/`。

后端接入后，本抽屉是界面与 AI 层之间**唯一的取数出口** ——
对话流式输出（SSE / chunk）与 RAG 引用来源都从这里进出，界面侧不用改。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class ChatService(Service):
    """AI 助手抽屉。"""

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------
    def session_groups(self) -> list[str]:
        """会话按时间分的组名（今天 / 昨天 / 更早）—— 产品规格，不是后端记录。"""
        return self.provider.chat_session_groups()

    def sessions(self, group: str = "") -> list[dict[str, Any]]:
        """会话列表；给了 group 就只取该组。"""
        return self.provider.chat_sessions(group)

    def session(self, session_id: str) -> dict[str, Any] | None:
        return self.provider.chat_session(session_id)

    def capability_context(self, session_id: str) -> dict[str, Any]:
        """本会话绑定项目与核心实际开放的能力快照（只读）。

        右栏只展示这份清单，不在界面复制“未绑定 / 已归档 / AI 未就绪”
        的权限判断 —— 权限事实源始终是核心的 capability 注册表。
        """
        return self.provider.chat_capability_context(session_id)

    def default_session_id(self) -> str:
        """默认打开哪条会话：优先取标记为「当前」的那条，否则取第一条。

        改前这段判断写在页面里（`AIAssistantPage._default_session_id`）——
        "怎么选"是业务判断，按分层规则应当落在服务层，页面只负责显示。
        """
        sessions = self.sessions()
        for item in sessions:
            if item.get("active"):
                return item["id"]
        return sessions[0]["id"] if sessions else ""

    # ------------------------------------------------------------------
    # 消息
    # ------------------------------------------------------------------
    def messages(self, session_id: str) -> list[dict[str, Any]]:
        return self.provider.chat_messages(session_id)

    def local_reply(self) -> list[dict[str, Any]]:
        """本地模拟回复的内容块（类型化：文本 / 列表 / 代码 / 引用来源 / 操作建议）。

        ⚠️ **后端未接入时返回空列表** —— 调用方必须处理这种情况。
        直接把空列表丢去建气泡，会得到一张「空气泡」：看起来像软件卡住，
        而不是"功能还没做"。界面侧的兜底见 `chat_view._finish_reply()`。
        """
        return self.provider.chat_local_reply()

    # ------------------------------------------------------------------
    # 写路径（界面接入批，2026-09-27）
    # ------------------------------------------------------------------
    def create_session(self, title: str = "") -> dict[str, Any]:
        """在当前项目作用域内新建一场会话；未打开项目时不创建无项目会话。"""
        from ..infrastructure.runtime_context import current_runtime
        from ..infrastructure.rpc.client import CoreUnavailable

        binding = current_runtime()
        if binding is None or not binding.project_id:
            raise CoreUnavailable("请先打开项目，再创建 AI 会话")
        return self.provider.chat_create_session(title)

    def rename_session(self, session_id: str, title: str) -> dict[str, Any]:
        return self.provider.chat_rename_session(session_id, title)

    def delete_session(self, session_id: str) -> dict[str, Any]:
        """删除会话（硬删）。返回值带 `deleted_messages`（连带删掉的消息数），界面如实转述。"""
        return self.provider.chat_delete_session(session_id)

    def send(
        self,
        session_id: str,
        content: str,
        *,
        on_chunk: Any,
        on_note: Any,
        on_thinking: Any = lambda _delta: None,
        channel_id: str = "",
    ) -> dict[str, Any]:
        """发一轮对话，**阻塞到终态** —— 调用方必须放后台线程。

        `channel_id` 指定本轮用哪个模型服务通道（空 = 默认通道）——
        对话内换模型（第九批）就是界面把这个参数随请求带上来。
        增量经 `on_chunk` / 思考经 `on_thinking`（第十一批）/
        过程经 `on_note` 回调送回；终态形状见 provider 实现。
        """
        return self.provider.chat_send(
            session_id, content, on_chunk=on_chunk, on_note=on_note,
            on_thinking=on_thinking, channel_id=channel_id)

    # ------------------------------------------------------------------
    # 上下文 / 快捷提问
    # ------------------------------------------------------------------
    def context(self) -> list[dict[str, Any]]:
        """右栏「当前上下文」的分组（项目 / 安全数据 / AI 能力）。"""
        return self.provider.chat_context()

    def quick_prompts(self) -> list[dict[str, Any]]:
        """空会话时展示的快捷提问模板 —— 产品规格。"""
        return self.provider.chat_quick_prompts()
