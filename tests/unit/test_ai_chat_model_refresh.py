"""对话页模型下拉的刷新口径（2026-12-11）。

对话页是路由缓存实例：只在 `load()`（切换会话）时读模型配置，会导致用户
在「工具与集成 → 模型配置」新增模型后回到对话页，下拉框仍是旧列表。
这里钉住两条接线：
1. `refresh_model_options()` = 重读配置 + 按当前会话模型恢复选中项；
2. 页面 `on_enter()` 必须调用它（返回对话页时刷新）。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from app.ui.pages.ai_assistant.chat_view import ChatView
from app.ui.pages.ai_assistant.page import AIAssistantPage


class TestChatModelRefresh(unittest.TestCase):
    def test_refresh_reloads_then_restores_session_model(self) -> None:
        calls: list[object] = []
        fake = SimpleNamespace(
            _session_model="deepseek-flash",
            _reload_model_options=lambda: calls.append("reload"),
            _sync_model_select=lambda model: calls.append(("sync", model)),
        )
        ChatView.refresh_model_options(fake)
        self.assertEqual(calls, ["reload", ("sync", "deepseek-flash")])

    def test_page_enter_refreshes_cached_options(self) -> None:
        calls: list[str] = []
        chat = SimpleNamespace(
            refresh_model_options=lambda: calls.append("refresh"),
            input=SimpleNamespace(focus=lambda: calls.append("focus")),
        )
        context = SimpleNamespace(refresh=lambda: calls.append("context"))
        AIAssistantPage.on_enter(SimpleNamespace(
            chat_view=chat, context_panel=context))
        self.assertEqual(calls, ["refresh", "context", "focus"])


if __name__ == "__main__":
    unittest.main()
