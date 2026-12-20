"""AI 助手 Markdown 回复模板：结构化渲染与安全边界。"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QScrollArea  # noqa: E402

_APP = QApplication.instance() or QApplication([])

from app.ui.components.chat import ChatMessage  # noqa: E402
from app.ui.components.code_block import CodeBlock  # noqa: E402
from app.ui.components.markdown_block import MarkdownBlock  # noqa: E402


def _labels(widget: MarkdownBlock, object_name: str) -> list[QLabel]:
    return [label for label in widget.findChildren(QLabel)
            if label.objectName() == object_name]


class TestMarkdownBlock(unittest.TestCase):
    def test_renders_heading_table_list_quote_and_code(self) -> None:
        text = """# 知识库概览

当前共有 **2 个知识库**。

| 知识库（collection） | 文档数 | 切片数 |
|:---|---:|---:|
| technique_knowledge | 790 | 3226 |
| tool_manual | 378 | 5903 |

> 本次查询不包含索引状态。

- 技术知识
  - 支持按集合筛选
- 工具手册

1. 先选主题
2. 再执行检索

```bash
plugin.path=/usr1/plug/plug_crm
plugin.type=1
```
"""
        block = MarkdownBlock(text)

        self.assertEqual(_labels(block, "ChatMarkdownH1")[0].text(), "知识库概览")
        self.assertTrue(any("<b>2 个知识库</b>" in label.text()
                            for label in _labels(block, "ChatMarkdownParagraph")))

        tables = block.findChildren(QFrame, "ChatMarkdownTable")
        self.assertEqual(len(tables), 1)
        scrolls = block.findChildren(QScrollArea, "ChatMarkdownTableScroll")
        self.assertEqual(len(scrolls), 1)
        self.assertEqual(
            scrolls[0].horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        headers = [label.text() for label in _labels(
            block, "ChatMarkdownTableHeader")]
        self.assertEqual(headers, ["知识库（collection）", "文档数", "切片数"])
        self.assertIn("technique_knowledge", [
            label.text() for label in _labels(block, "ChatMarkdownTableCellText")])
        self.assertFalse(any("|---" in label.text()
                             for label in block.findChildren(QLabel)))

        # 数值列按表格对齐标记右对齐，第一列保持左对齐。
        body = _labels(block, "ChatMarkdownTableCellText")
        self.assertTrue(body[1].alignment() & Qt.AlignmentFlag.AlignRight)
        self.assertTrue(body[0].alignment() & Qt.AlignmentFlag.AlignLeft)

        self.assertEqual(len(block.findChildren(QFrame, "ChatMarkdownQuote")), 1)
        markers = [label.text() for label in _labels(block, "ChatMarkdownListMarker")]
        self.assertEqual(markers, ["•", "•", "•", "1.", "2."])

        codes = block.findChildren(CodeBlock)
        self.assertEqual(len(codes), 1)
        self.assertEqual(codes[0].property("variant"), "chat")
        self.assertEqual(codes[0].text(), "plugin.path=/usr1/plug/plug_crm\nplugin.type=1")
        block.deleteLater()

    def test_inline_markup_is_safe_and_keeps_raw_html_visible(self) -> None:
        block = MarkdownBlock(
            "**重点** 与 `cmd`，[安全](https://example.com) "
            "[危险](javascript:alert(1)) <script>alert(1)</script>"
        )
        paragraph = _labels(block, "ChatMarkdownParagraph")[0].text()
        self.assertIn("<b>重点</b>", paragraph)
        self.assertIn("background-color:", paragraph)
        self.assertIn("https://example.com", paragraph)
        # 不安全协议只留可见原文，不能成为可点击的 href。
        self.assertNotIn('href="javascript:', paragraph)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", paragraph)
        self.assertNotIn("<script>", paragraph)
        block.deleteLater()

    def test_empty_cell_does_not_steal_next_cell_content(self) -> None:
        block = MarkdownBlock(
            "| A | B |\n|---|---|\n|  | 右侧文字 |\n"
        )
        cells = [label.text() for label in _labels(
            block, "ChatMarkdownTableCellText")]
        self.assertEqual(cells, ["", "右侧文字"])
        block.deleteLater()


class TestChatMessageMarkdownIntegration(unittest.TestCase):
    def test_assistant_uses_markdown_but_user_text_stays_literal(self) -> None:
        assistant = ChatMessage("assistant", text="## 标题\n\n| A | B |\n|---|---|\n| 1 | 2 |")
        self.assertEqual(len(assistant.findChildren(MarkdownBlock)), 1)

        user = ChatMessage("user", text="# 这是用户原文")
        self.assertEqual(user.findChildren(MarkdownBlock), [])
        self.assertTrue(any(label.text() == "# 这是用户原文"
                            for label in user.findChildren(QLabel)))
        assistant.deleteLater()
        user.deleteLater()

    def test_stream_finish_promotes_markdown_and_keeps_copy_source(self) -> None:
        source = "## 结果\n\n| 项目 | 数量 |\n|---|---:|\n| 资产 | 3 |"
        message = ChatMessage("assistant", text="", streaming=True)
        message.append_text(source)
        self.assertEqual(message.findChildren(MarkdownBlock), [])
        message.finish_stream()
        blocks = message.findChildren(MarkdownBlock)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].source_text(), source)
        self.assertEqual(message._current_text(), source)  # noqa: SLF001
        message.deleteLater()
