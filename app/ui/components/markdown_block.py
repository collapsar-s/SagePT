"""AI 回复正文的 Markdown 富文本块。

只接管助手消息，不碰用户输入与系统过程提示。渲染采用“解析 token →
类型化控件”的方式：表格、代码块、引用块各自是独立控件，既便于主题化，
也不会把模型输出里的原始 HTML 直接交给 Qt 解释。
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from .code_block import CodeBlock


_MD = (
    MarkdownIt("commonmark", {"html": False, "breaks": False})
    .enable("table")
    .enable("strikethrough")
)
_LANG = re.compile(r"^[A-Za-z0-9_+.#-]{1,24}$")
_ALIGN = re.compile(r"text-align:\s*(left|center|right)")
_TAG = re.compile(r"<[^>]+>")
_SAFE_LINK_SCHEMES = {"http", "https", "mailto"}


def _safe_href(raw: str) -> str:
    """只放行可点击的常规协议；其他链接保留文字、不保留目标。"""
    value = (raw or "").strip()
    try:
        scheme = urlsplit(value).scheme.lower()
    except ValueError:
        return ""
    return value if scheme in _SAFE_LINK_SCHEMES else ""


def _inline_html(children: Sequence[Token] | None) -> str:
    """把 inline token 序列转成安全的 QLabel 富文本。"""
    parts: list[str] = []
    link_open: list[bool] = []
    mono = html.escape(tokens.mono_family(), quote=True)
    code_style = (
        f"font-family:'{mono}';"
        f"background-color:{tokens.PALETTE['code_inline_bg']};"
        f"color:{tokens.PALETTE['text_primary']};"
    )
    for token in children or ():
        kind = token.type
        if kind == "text":
            parts.append(html.escape(token.content).replace("\n", "<br/>"))
        elif kind == "code_inline":
            parts.append(f'<span style="{code_style}">{html.escape(token.content)}</span>')
        elif kind == "strong_open":
            parts.append("<b>")
        elif kind == "strong_close":
            parts.append("</b>")
        elif kind == "em_open":
            parts.append("<i>")
        elif kind == "em_close":
            parts.append("</i>")
        elif kind == "s_open":
            parts.append("<s>")
        elif kind == "s_close":
            parts.append("</s>")
        elif kind == "link_open":
            href = _safe_href(dict(token.attrs or {}).get("href", ""))
            allowed = bool(href)
            link_open.append(allowed)
            if allowed:
                parts.append(
                    f'<a href="{html.escape(href, quote=True)}" '
                    f'style="color:{tokens.PALETTE["text_link"]};">'
                )
        elif kind == "link_close":
            if link_open and link_open.pop():
                parts.append("</a>")
        elif kind in {"softbreak", "hardbreak"}:
            # 模型常用单换行分隔短句；保留换行比按 CommonMark 折成空格更易读。
            parts.append("<br/>")
        elif kind == "html_inline":
            parts.append(html.escape(token.content))
        elif kind == "image":
            alt = (token.content or "图片").strip()
            parts.append(f'<span style="color:{tokens.PALETTE["text_tertiary"]};">'
                         f'［{html.escape(alt)}］</span>')
    return "".join(parts)


def _find_close(tokens: Sequence[Token], index: int, end: int) -> int:
    """找与 tokens[index] 配对的闭合 token；格式合法时总能命中。"""
    tag = tokens[index].tag
    level = tokens[index].level
    for pos in range(index + 1, end):
        token = tokens[pos]
        if token.nesting == -1 and token.level == level and token.tag == tag:
            return pos
    return end


def _inline_in_range(tokens: Sequence[Token], start: int, end: int) -> Token | None:
    for token in tokens[start:end]:
        if token.type == "inline":
            return token
    return None


def _code_height(text: str) -> int:
    """按行数给正文一个合适高度；超长时由 CodeBlock 自己滚动。"""
    lines = max(1, text.count("\n") + 1)
    return max(72, min(360, lines * 20 + 24))


def _plain_length(cell_html: str) -> int:
    """表格列宽权重只看实际文字，不数标签。"""
    return len(html.unescape(_TAG.sub("", cell_html or "")).strip())


def _label(
    text: str,
    object_name: str,
    *,
    top_margin: int = 0,
) -> QLabel:
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
        | Qt.TextInteractionFlag.LinksAccessibleByMouse
    )
    label.setOpenExternalLinks(True)
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    if top_margin:
        label.setContentsMargins(0, top_margin, 0, 0)
    return label


class _TableScroll(QScrollArea):
    """表格的横向溢出层。

    表格本身按可用宽度换行；列多到最小内容宽度仍放不下时出现横向滚动条。
    高度按当前宽度实时计算，因此不会在纵向再套一层滚动区。
    """

    def __init__(self, table: QFrame):
        super().__init__()
        self._table = table
        self._sync_pending = False
        self.setObjectName("ChatMarkdownTableScroll")
        self.setWidget(table)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(max(table.sizeHint().height() + 2, 1))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._schedule_height_sync()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._schedule_height_sync()

    def _schedule_height_sync(self) -> None:
        if self._sync_pending:
            return
        self._sync_pending = True
        QTimer.singleShot(0, self._sync_height)

    def _sync_height(self) -> None:
        self._sync_pending = False
        viewport_width = self.viewport().width()
        if viewport_width <= 0:
            return
        min_width = self._table.minimumSizeHint().width()
        table_width = max(viewport_width, min_width)
        if self._table.hasHeightForWidth():
            content_height = self._table.heightForWidth(table_width)
        else:
            content_height = self._table.sizeHint().height()
        scrollbar_height = (
            self.horizontalScrollBar().sizeHint().height()
            if min_width > viewport_width else 0
        )
        target = max(1, content_height + scrollbar_height + 2)
        if self.height() != target:
            self.setFixedHeight(target)


class MarkdownBlock(QWidget):
    """一条助手回复的 Markdown 视图。

    支持标题、段落、列表、表格、代码围栏、引用块、分隔线与常用行内样式。
    原始 HTML 一律转成可见文字，图片只显示替代文字，避免对话内容触发网络或脚本。
    """

    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ChatMarkdown")
        self._raw = text or ""
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)
        self._render()

    def source_text(self) -> str:
        """返回模型原文（复制与测试都以它为准，不用渲染后的富文本）。"""
        return self._raw

    def _render(self) -> None:
        tokens = _MD.parse(self._raw)
        self._add_blocks(tokens, 0, len(tokens), self._lay)

    def _add_blocks(
        self,
        tokens: Sequence[Token],
        start: int,
        end: int,
        layout: QVBoxLayout,
    ) -> None:
        pos = start
        while pos < end:
            token = tokens[pos]
            if token.type == "heading_open":
                close = _find_close(tokens, pos, end)
                inline = _inline_in_range(tokens, pos + 1, close)
                if inline is not None:
                    raw_level = token.tag[1:] if token.tag[1:].isdigit() else "3"
                    level = str(min(max(int(raw_level), 1), 4))
                    layout.addWidget(_label(
                        _inline_html(inline.children),
                        f"ChatMarkdownH{level}",
                        top_margin=4,
                    ))
                pos = close + 1
                continue
            if token.type == "paragraph_open":
                close = _find_close(tokens, pos, end)
                inline = _inline_in_range(tokens, pos + 1, close)
                if inline is not None and inline.content.strip():
                    layout.addWidget(_label(
                        _inline_html(inline.children),
                        "ChatMarkdownParagraph",
                    ))
                pos = close + 1
                continue
            if token.type == "fence":
                info = (token.info or "").strip().split(maxsplit=1)
                language = info[0] if info and _LANG.fullmatch(info[0]) else ""
                title = f"代码 · {language}" if language else "代码"
                code = token.content.rstrip("\n")
                layout.addWidget(CodeBlock(
                    code,
                    title=title,
                    height=_code_height(code),
                    variant="chat",
                ))
                pos += 1
                continue
            if token.type == "code_block":
                code = token.content.rstrip("\n")
                layout.addWidget(CodeBlock(
                    code,
                    title="代码",
                    height=_code_height(code),
                    variant="chat",
                ))
                pos += 1
                continue
            if token.type == "table_open":
                close = _find_close(tokens, pos, end)
                table = self._build_table(tokens, pos, close)
                if table is not None:
                    layout.addWidget(table)
                pos = close + 1
                continue
            if token.type in {"bullet_list_open", "ordered_list_open"}:
                close = _find_close(tokens, pos, end)
                layout.addWidget(self._build_list(tokens, pos, close))
                pos = close + 1
                continue
            if token.type == "blockquote_open":
                close = _find_close(tokens, pos, end)
                panel = QFrame()
                panel.setObjectName("ChatMarkdownQuote")
                panel_lay = QVBoxLayout(panel)
                panel_lay.setContentsMargins(12, 9, 12, 9)
                panel_lay.setSpacing(6)
                self._add_blocks(tokens, pos + 1, close, panel_lay)
                layout.addWidget(panel)
                pos = close + 1
                continue
            if token.type == "hr":
                rule = QFrame()
                rule.setObjectName("ChatMarkdownRule")
                rule.setFixedHeight(1)
                layout.addWidget(rule)
                pos += 1
                continue
            if token.type == "html_block":
                text = html.escape(token.content.strip()).replace("\n", "<br/>")
                if text:
                    layout.addWidget(_label(text, "ChatMarkdownParagraph"))
                pos += 1
                continue
            if token.type == "inline" and token.content.strip():
                layout.addWidget(_label(
                    _inline_html(token.children),
                    "ChatMarkdownParagraph",
                ))
            pos += 1

    def _build_list(
        self,
        tokens: Sequence[Token],
        open_pos: int,
        close_pos: int,
    ) -> QWidget:
        token = tokens[open_pos]
        ordered = token.type == "ordered_list_open"
        try:
            number = int(dict(token.attrs or {}).get("start", 1)) if ordered else 1
        except (TypeError, ValueError):
            number = 1

        panel = QWidget()
        panel.setObjectName("ChatMarkdownList")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        pos = open_pos + 1
        while pos < close_pos:
            if tokens[pos].type != "list_item_open":
                pos += 1
                continue
            item_close = _find_close(tokens, pos, close_pos)
            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(0, 0, 0, 0)
            row_lay.setSpacing(7)

            marker = QLabel(f"{number}." if ordered else "•")
            marker.setObjectName("ChatMarkdownListMarker")
            marker.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            marker.setFixedWidth(22 if ordered else 14)
            row_lay.addWidget(marker, 0, Qt.AlignmentFlag.AlignTop)

            content = QWidget()
            content_lay = QVBoxLayout(content)
            content_lay.setContentsMargins(0, 0, 0, 0)
            content_lay.setSpacing(4)
            self._add_blocks(tokens, pos + 1, item_close, content_lay)
            row_lay.addWidget(content, 1)
            lay.addWidget(row)

            number += 1
            pos = item_close + 1
        return panel

    def _build_table(
        self,
        tokens: Sequence[Token],
        open_pos: int,
        close_pos: int,
    ) -> QWidget | None:
        header_rows: list[list[tuple[str, str]]] = []
        body_rows: list[list[tuple[str, str]]] = []
        current: list[tuple[str, str]] | None = None
        in_header = False
        for token_pos in range(open_pos + 1, close_pos):
            token = tokens[token_pos]
            if token.type == "thead_open":
                in_header = True
            elif token.type == "tbody_open":
                in_header = False
            elif token.type == "tr_open":
                current = []
            elif token.type in {"th_open", "td_open"} and current is not None:
                style = str(dict(token.attrs or {}).get("style", ""))
                align_match = _ALIGN.search(style)
                align = align_match.group(1) if align_match else "left"
                cell_close = _find_close(tokens, token_pos, close_pos)
                inline = _inline_in_range(
                    tokens,
                    token_pos + 1,
                    cell_close,
                )
                current.append(
                    (_inline_html(inline.children) if inline else "", align))
            elif token.type == "tr_close" and current is not None:
                (header_rows if in_header else body_rows).append(current)
                current = None
        if not header_rows and body_rows:
            header_rows.append(body_rows.pop(0))
        rows = [(row, True) for row in header_rows]
        rows.extend((row, False) for row in body_rows)
        if not rows:
            return None

        columns = max((len(row) for row, _header in rows), default=0)
        if columns == 0:
            return None

        panel = QFrame()
        panel.setObjectName("ChatMarkdownTable")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        grid = QGridLayout(panel)
        grid.setContentsMargins(1, 1, 1, 1)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(0)

        for row_index, (row, header) in enumerate(rows):
            for column in range(columns):
                cell = QFrame()
                cell.setObjectName("ChatMarkdownTableCell")
                cell.setProperty("header", "true" if header else "false")
                cell.setProperty(
                    "lastColumn", "true" if column == columns - 1 else "false")
                cell.setProperty(
                    "lastRow", "true" if row_index == len(rows) - 1 else "false")
                cell.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
                cell_lay = QVBoxLayout(cell)
                cell_lay.setContentsMargins(11, 8, 11, 8)
                cell_lay.setSpacing(0)
                value, align = row[column] if column < len(row) else ("", "left")
                cell_label = _label(
                    value,
                    "ChatMarkdownTableHeader"
                    if header else "ChatMarkdownTableCellText",
                )
                horizontal = {
                    "center": Qt.AlignmentFlag.AlignHCenter,
                    "right": Qt.AlignmentFlag.AlignRight,
                }.get(align, Qt.AlignmentFlag.AlignLeft)
                cell_label.setAlignment(
                    horizontal | Qt.AlignmentFlag.AlignTop)
                cell_lay.addWidget(cell_label)
                grid.addWidget(cell, row_index, column)

        for column in range(columns):
            longest = max(
                (_plain_length(row[column][0])
                 for row, _header in rows if column < len(row)),
                default=1,
            )
            grid.setColumnStretch(
                column, max(8, min(48, longest)))
        return _TableScroll(panel)


__all__ = ["MarkdownBlock"]
