"""AI 助手输入框 `@` 能力候选。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, Qt  # noqa: E402
from PyQt6.QtGui import QColor, QKeyEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

from app.services import services  # noqa: E402
from app.ui.components.chat import ChatInput  # noqa: E402
from app.ui.components.mention_menu import MentionItem, MentionMenu  # noqa: E402
from app.ui.pages.ai_assistant.capability_catalog import (  # noqa: E402
    capability_category_mentions,
    capability_mentions,
)
from app.ui.pages.ai_assistant.chat_view import ChatView  # noqa: E402
from app.ui.theme import tokens  # noqa: E402


_CONTEXT = {
    "capabilities": [
        {
            "capability_id": "workflow.list",
            "tool_name": "workflow_list",
            "display_name": "查询工作流列表",
            "description": "查看当前项目与全局工作流",
            "kind": "read",
            "requires_project": True,
        },
        {
            "capability_id": "knowledge.search",
            "tool_name": "knowledge_search",
            "display_name": "检索知识库",
            "description": "按主题检索全局和当前项目资料",
            "kind": "read",
            "requires_project": False,
        },
        {
            "capability_id": "workflow.run",
            "tool_name": "workflow_run",
            "display_name": "运行工作流",
            "description": "运行已启用的低风险工作流",
            "kind": "execute",
            "requires_project": True,
        },
    ],
    "notes": [],
}


class TestCapabilityMentions(unittest.TestCase):
    def test_core_catalog_becomes_grouped_mention_rows(self) -> None:
        items = capability_mentions(_CONTEXT)
        self.assertEqual(
            [item.group for item in items],
            ["知识库", "工作流", "工作流"],
        )
        self.assertEqual(
            [item.label for item in items],
            ["检索知识库", "查询工作流列表", "运行工作流"],
        )
        self.assertEqual(items[0].meta, "只读 · 仅在明确要求时检索")
        self.assertEqual(items[2].meta, "执行 · 限定当前项目")
        self.assertIn("workflow_run", items[2].keywords)
        self.assertIn("低风险工作流", items[2].keywords)

    def test_chat_view_reads_context_once_per_session(self) -> None:
        view = ChatView()
        view._session_id = "s1"
        view.invalidate_mention_catalog()
        try:
            with patch.object(
                services.chat, "capability_context", return_value=_CONTEXT,
            ) as load:
                first, _ = view._mention_items()
                second, _ = view._mention_items()
            self.assertEqual(load.call_count, 1)
            self.assertEqual(first, second)
            self.assertEqual(
                [item.label for item in first], ["知识库", "工作流"])
        finally:
            view.deleteLater()

    def test_at_menu_exposes_only_capability_ranges(self) -> None:
        items = capability_category_mentions(_CONTEXT)
        self.assertEqual([item.label for item in items], ["知识库", "工作流"])
        self.assertEqual([item.meta for item in items], ["1 项能力", "2 项能力"])
        self.assertIn("workflow.run", items[1].keywords)
        self.assertEqual(items[1].insert_name, "工作流")


class TestMentionInput(unittest.TestCase):
    def _input(self) -> ChatInput:
        items = [
            MentionItem(
                label="知识库", meta="6 项能力",
                icon="book", keywords="knowledge.search",
            ),
            MentionItem(
                label="工作流", meta="8 项能力",
                icon="workflow", keywords="workflow.run",
            ),
        ]
        widget = ChatInput("输入 @", mention_provider=lambda: (items, ""))
        widget.resize(640, 130)
        widget.show()
        _APP.processEvents()
        return widget

    def _type_at_end(self, widget: ChatInput, text: str) -> None:
        widget._edit.setPlainText(text)  # noqa: SLF001
        cursor = widget._edit.textCursor()  # noqa: SLF001
        cursor.movePosition(cursor.MoveOperation.End)
        widget._edit.setTextCursor(cursor)  # noqa: SLF001
        widget._sync_mentions()  # noqa: SLF001
        _APP.processEvents()

    def test_typing_at_opens_menu_and_enter_inserts_selected_capability(self) -> None:
        widget = self._input()
        try:
            self._type_at_end(widget, "@")
            menu = widget._mention_menu  # noqa: SLF001
            self.assertIsNotNone(menu)
            self.assertTrue(menu.isVisible())
            self.assertEqual(
                [item.label for item in menu.visible_items()],
                ["知识库", "工作流"],
            )
            down = QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Down,
                Qt.KeyboardModifier.NoModifier)
            self.assertTrue(widget.eventFilter(widget._edit, down))  # noqa: SLF001
            enter = QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Return,
                Qt.KeyboardModifier.NoModifier)
            self.assertTrue(widget.eventFilter(widget._edit, enter))  # noqa: SLF001
            self.assertEqual(widget.text(), "@工作流 ")
            self.assertFalse(menu.isVisible())
            block = widget._edit.document().firstBlock()  # noqa: SLF001
            self.assertTrue(any(
                int(fmt.start) == 0 and int(fmt.length) == 4
                and fmt.format.background().color().name() == QColor(
                    tokens.PALETTE["primary_soft"]).name()
                for fmt in block.layout().formats()
            ))
            second_at = QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_At,
                Qt.KeyboardModifier.NoModifier, "@")
            self.assertTrue(widget.eventFilter(widget._edit, second_at))  # noqa: SLF001
            self.assertEqual(widget.text(), "@工作流 ")
        finally:
            widget.close()
            widget.deleteLater()

    def test_searchable_catalog_filters_all_capabilities(self) -> None:
        menu = MentionMenu(searchable=True)
        menu.set_items([
            MentionItem("检索知识库", "知识库", "只读", "book"),
            MentionItem("运行工作流", "工作流", "执行", "workflow"),
        ])
        menu.show()
        _APP.processEvents()
        try:
            self.assertIsNotNone(menu._search)  # noqa: SLF001
            menu._search.setText("工作")  # noqa: SLF001
            _APP.processEvents()
            self.assertEqual(
                [item.label for item in menu.visible_items()],
                ["运行工作流"],
            )
        finally:
            menu.close()
            menu.deleteLater()

    def test_query_filters_and_email_does_not_trigger(self) -> None:
        widget = self._input()
        try:
            self._type_at_end(widget, "@工作")
            menu = widget._mention_menu  # noqa: SLF001
            self.assertEqual(
                [item.label for item in menu.visible_items()],
                ["工作流"],
            )
            self._type_at_end(widget, "请@工作")
            self.assertTrue(menu.isVisible())
            self._type_at_end(widget, "name@example.com")
            self.assertFalse(menu.isVisible())
            self._type_at_end(widget, "@@@工作")
            self.assertEqual(widget.text(), "@工作")
        finally:
            widget.close()
            widget.deleteLater()


if __name__ == "__main__":
    unittest.main()
