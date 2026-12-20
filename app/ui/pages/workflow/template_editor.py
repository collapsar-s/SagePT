"""工作流 · 带可读变量标签的模板输入框。

界面里把 ``{{input.host}}`` 显示成「运行输入 · 目标主机」这样的可读标签，
底层序列化仍然是原来的 ``{{...}}`` 写法；数据库、协议和 Core 都不需要改。
"""

from __future__ import annotations

import re
from typing import Any

from PyQt6.QtCore import QMimeData, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QTextCharFormat,
    QTextCursor,
    QTextFormat,
)
from PyQt6.QtWidgets import QSizePolicy, QTextEdit, QWidget

from ...theme import tokens
from .editor_support import reference_label

_REF_PATTERN = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_REF_PATH_PROPERTY = int(QTextFormat.Property.UserProperty) + 1
_TOKEN_ID_PROPERTY = _REF_PATH_PROPERTY + 1


def _normalize_single_line(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


class TemplateEditor(QTextEdit):
    """展示可读变量标签，同时对外保持原始 ``{{...}}`` 文本语义。"""

    def __init__(
        self,
        *,
        refs: list[dict[str, Any]] | None = None,
        placeholder: str = "",
        height: int = 86,
        single_line: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._refs_by_path = {
            str(item.get("path", "") or "").strip(): dict(item)
            for item in (refs or [])
            if str(item.get("path", "") or "").strip()
        }
        self._single_line = bool(single_line)
        self._token_seq = 0

        self.setObjectName("TemplateEditor")
        self.setProperty(
            "singleLine", "true" if self._single_line else "false")
        self.setAcceptRichText(False)
        self.setTabChangesFocus(True)
        self.setFixedHeight(max(34, int(height)))
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if placeholder:
            self.setPlaceholderText(placeholder)
        self.setToolTip(
            "蓝色标签是可引用的变量；保存时会自动还原为内部引用，不需要手写花括号。")

        if self._single_line:
            self.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
            self.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        else:
            self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
            self.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded)

    # -----------------------------------------------------------------
    # 对外文本接口（保持 TextInput / TextArea 的调用习惯）
    # -----------------------------------------------------------------
    def template_text(self) -> str:
        return self._serialize_document()

    def toPlainText(self) -> str:  # noqa: N802
        return self._serialize_document()

    def text(self) -> str:
        return self._serialize_document()

    def display_text(self) -> str:
        """当前界面实际显示的文字（变量为可读标签）；供测试和验收使用。"""
        return super().toPlainText()

    def setPlainText(self, text: str) -> None:  # noqa: N802
        self._replace_document(str(text or ""))

    def setText(self, text: str) -> None:  # noqa: N802
        self._replace_document(str(text or ""))

    def set_template_text(self, text: str) -> None:
        self._replace_document(str(text or ""))

    def insert_template_reference(self, reference: str) -> None:
        """插入变量（兼容仅传入单个引用或带空白的批量文本）。"""
        text = str(reference or "")
        if not text:
            return
        self._insert_text_at_cursor(text)
        self.setFocus()

    # -----------------------------------------------------------------
    # 文档渲染与序列化
    # -----------------------------------------------------------------
    def _display_label(self, path: str) -> str:
        ref = self._refs_by_path.get(path)
        if ref is not None:
            label = reference_label(ref)
            if label:
                return label
        return path

    @staticmethod
    def _make_token_format(path: str, token_id: int) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(tokens.PALETTE["primary"]))
        fmt.setBackground(QColor(tokens.PALETTE["primary_soft"]))
        fmt.setFontWeight(QFont.Weight.Medium)
        fmt.setProperty(_REF_PATH_PROPERTY, str(path))
        fmt.setProperty(_TOKEN_ID_PROPERTY, int(token_id))
        return fmt

    def _insert_token(self, cursor: QTextCursor, path: str) -> None:
        self._token_seq += 1
        cursor.insertText(
            self._display_label(path),
            self._make_token_format(path, self._token_seq),
        )
        cursor.setCharFormat(QTextCharFormat())

    def _insert_parsed(self, cursor: QTextCursor, text: str) -> None:
        if self._single_line:
            text = _normalize_single_line(text)
        position = 0
        for match in _REF_PATTERN.finditer(text):
            path = str(match.group(1) or "").strip()
            if not path:
                continue
            if match.start() > position:
                cursor.insertText(text[position:match.start()], QTextCharFormat())
            self._insert_token(cursor, path)
            position = match.end()
        if position < len(text):
            cursor.insertText(text[position:], QTextCharFormat())

    def _replace_document(self, text: str) -> None:
        old_text = self.toPlainText()
        was_blocked = self.blockSignals(True)
        try:
            self.clear()
            cursor = QTextCursor(self.document())
            cursor.beginEditBlock()
            self._insert_parsed(cursor, text)
            cursor.endEditBlock()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.setTextCursor(cursor)
            self.setCurrentCharFormat(QTextCharFormat())
        finally:
            self.blockSignals(was_blocked)
        if not was_blocked and self.toPlainText() != old_text:
            self.textChanged.emit()

    def _serialize_document(self) -> str:
        parts: list[str] = []
        block = self.document().begin()
        first_block = True
        while block.isValid():
            if not first_block:
                parts.append("\n")
            first_block = False
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                path = fragment.charFormat().property(_REF_PATH_PROPERTY)
                if path:
                    parts.append("{{" + str(path) + "}}")
                else:
                    parts.append(fragment.text())
                iterator += 1
            block = block.next()
        return "".join(parts)

    def _canonical_for_cursor(self, cursor: QTextCursor) -> str:
        start = cursor.selectionStart()
        end = cursor.selectionEnd()
        if start == end:
            return ""
        parts: list[str] = []
        block = self.document().findBlock(start)
        first_block = True
        while block.isValid() and block.position() < end:
            if not first_block:
                parts.append("\n")
            first_block = False
            iterator = block.begin()
            base = block.position()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                fragment_start = base + fragment.position()
                fragment_end = fragment_start + fragment.length()
                if fragment_end <= start:
                    iterator += 1
                    continue
                if fragment_start >= end:
                    break
                path = fragment.charFormat().property(_REF_PATH_PROPERTY)
                if path:
                    parts.append("{{" + str(path) + "}}")
                else:
                    text = fragment.text()
                    left = max(0, start - fragment_start)
                    right = min(len(text), end - fragment_start)
                    parts.append(text[left:right])
                iterator += 1
            block = block.next()
        return "".join(parts)

    # -----------------------------------------------------------------
    # 变量按整块编辑
    # -----------------------------------------------------------------
    def _token_spans(self) -> list[tuple[int, int, str, Any]]:
        spans: list[tuple[int, int, str, Any]] = []
        block = self.document().begin()
        while block.isValid():
            iterator = block.begin()
            base = block.position()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                fmt = fragment.charFormat()
                path = fmt.property(_REF_PATH_PROPERTY)
                if path:
                    start = base + fragment.position()
                    spans.append((
                        start,
                        start + fragment.length(),
                        str(path),
                        fmt.property(_TOKEN_ID_PROPERTY),
                    ))
                iterator += 1
            block = block.next()
        return spans

    def _span_containing(self, position: int):
        for span in self._token_spans():
            if span[0] <= position < span[1]:
                return span
        return None

    def _span_strictly_containing(self, position: int):
        for span in self._token_spans():
            if span[0] < position < span[1]:
                return span
        return None

    def _insert_text_at_cursor(self, text: str) -> None:
        if not text:
            return
        old_text = self.toPlainText()
        cursor = self.textCursor()
        was_blocked = self.blockSignals(True)
        cursor.beginEditBlock()
        try:
            if cursor.hasSelection():
                cursor.removeSelectedText()
            spans = self._token_spans()
            position = cursor.position()
            for start, end, _path, _token_id in spans:
                if start < position < end:
                    position = end
                    cursor.setPosition(position)
                    break
            self._insert_parsed(cursor, text)
            cursor.endEditBlock()
            self.setTextCursor(cursor)
            self.setCurrentCharFormat(QTextCharFormat())
            self.ensureCursorVisible()
        finally:
            self.blockSignals(was_blocked)
        if not was_blocked and self.toPlainText() != old_text:
            self.textChanged.emit()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        key = event.key()
        if self._single_line and key in (
            Qt.Key.Key_Return, Qt.Key.Key_Enter,
        ):
            event.accept()
            return

        cursor = self.textCursor()
        modifiers = event.modifiers()
        shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        if shift and key in (
            Qt.Key.Key_Left, Qt.Key.Key_Right,
            Qt.Key.Key_Up, Qt.Key.Key_Down,
            Qt.Key.Key_Home, Qt.Key.Key_End,
        ):
            super().keyPressEvent(event)
            return

        if cursor.hasSelection():
            editing = key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
            if (
                not editing
                and not (modifiers & (
                    Qt.KeyboardModifier.ControlModifier
                    | Qt.KeyboardModifier.MetaModifier
                ))
            ):
                typed = event.text()
                editing = bool(
                    (typed and typed.isprintable())
                    or (
                        not self._single_line
                        and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                    )
                )
            if editing:
                spans = self._token_spans()
                start = cursor.selectionStart()
                end = cursor.selectionEnd()
                overlap = [
                    span for span in spans
                    if span[0] < end and span[1] > start
                ]
                if overlap:
                    expanded_start = min(
                        [start] + [span[0] for span in overlap])
                    expanded_end = max(
                        [end] + [span[1] for span in overlap])
                    cursor.setPosition(expanded_start)
                    cursor.setPosition(
                        expanded_end, QTextCursor.MoveMode.KeepAnchor)
                    self.setTextCursor(cursor)

        if not cursor.hasSelection():
            position = cursor.position()
            if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
                target = position - 1 if key == Qt.Key.Key_Backspace else position
                span = self._span_containing(target)
                if span is not None:
                    start, end, _path, _token_id = span
                    cursor.setPosition(start)
                    cursor.setPosition(
                        end, QTextCursor.MoveMode.KeepAnchor)
                    cursor.removeSelectedText()
                    self.setTextCursor(cursor)
                    self.setCurrentCharFormat(QTextCharFormat())
                    event.accept()
                    return
            elif key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                target = position - 1 if key == Qt.Key.Key_Left else position
                span = self._span_containing(target)
                if span is not None:
                    start, end, _path, _token_id = span
                    target_position = start if key == Qt.Key.Key_Left else end
                    if target_position != position:
                        cursor.setPosition(target_position)
                        self.setTextCursor(cursor)
                        event.accept()
                        return

        if not cursor.hasSelection():
            span = self._span_strictly_containing(cursor.position())
            if span is not None:
                cursor.setPosition(span[1])
                self.setTextCursor(cursor)

        if not (modifiers & Qt.KeyboardModifier.ControlModifier) and not (
            modifiers & Qt.KeyboardModifier.MetaModifier
        ):
            self.setCurrentCharFormat(QTextCharFormat())
        super().keyPressEvent(event)

    # -----------------------------------------------------------------
    # 复制 / 剪切 / 粘贴始终使用可保存的原始引用文本
    # -----------------------------------------------------------------
    def createMimeDataFromSelection(self):  # noqa: N802
        mime = QMimeData()
        cursor = self.textCursor()
        if cursor.hasSelection():
            mime.setText(self._canonical_for_cursor(cursor))
        return mime

    def canInsertFromMimeData(self, source) -> bool:  # noqa: N802
        return bool(source is not None and source.hasText())

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        text = source.text() if source is not None and source.hasText() else ""
        if not text:
            return
        self._insert_text_at_cursor(text)
