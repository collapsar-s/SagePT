"""输入框 `@` 候选菜单。

数据由调用方提供（AI 助手接的是 Core 下发的真实可见能力），这里只负责：
分组展示、输入过滤、上下键选择、回车插入。**不持有任何权限判断**。
"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..widgets.base import IconLabel


@dataclass(frozen=True)
class MentionItem:
    """一条可 @ 的能力。

    `keywords` 只参与本地过滤，不上屏；`insert_name` 是插入输入框的人话名。
    """

    label: str
    group: str = ""
    meta: str = ""
    icon: str = "sparkles"
    keywords: str = ""
    insert_name: str = ""

    @property
    def inserted(self) -> str:
        return (self.insert_name or self.label).strip()

    def matches(self, query: str) -> bool:
        q = (query or "").strip().lower()
        if not q:
            return True
        haystack = " ".join((
            self.label, self.group, self.meta, self.keywords, self.inserted,
        )).lower()
        return q in haystack


class _MentionRow(QFrame):
    """菜单里的一条能力；鼠标和键盘选中的都是同一条。"""

    activated = pyqtSignal(object)

    def __init__(self, item: MentionItem, parent: QWidget | None = None):
        super().__init__(parent)
        self._item = item
        self.setObjectName("MentionRow")
        self.setProperty("active", False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(9)
        lay.addWidget(
            IconLabel(item.icon, tokens.PALETTE["text_secondary"], 16),
            0, Qt.AlignmentFlag.AlignTop,
        )

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(1)
        title = QLabel(item.label)
        title.setObjectName("MentionTitle")
        text.addWidget(title)
        if item.meta:
            meta = QLabel(item.meta)
            meta.setObjectName("MentionMeta")
            meta.setWordWrap(True)
            text.addWidget(meta)
        lay.addLayout(text, 1)

        self.setToolTip(item.label)

    def set_active(self, active: bool) -> None:
        if bool(self.property("active")) == active:
            return
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self._item)
        super().mouseReleaseEvent(event)


class MentionMenu(QFrame):
    """`@` 候选浮层。非模态，点浮层外自动关闭。"""

    itemSelected = pyqtSignal(object)

    def __init__(
        self, parent: QWidget | None = None, *, searchable: bool = False,
        title: str = "可以 @ 的能力",
    ):
        super().__init__(parent)
        self.setObjectName("MentionMenu")
        # 作为主窗口内的浮层子控件，而不是 Popup/Tool 顶级窗口：
        # 输入框始终保住键盘焦点，用户可以边输入边过滤；Popup/Tool 在真实平台上
        # 会抢焦点，导致 `@` 后继续输入的文字进不了编辑器。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedWidth(480)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 9, 10, 9)
        outer.setSpacing(7)

        head = QHBoxLayout()
        head.setContentsMargins(2, 0, 2, 0)
        head.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("MentionHead")
        head.addWidget(title_label)
        self._count = QLabel("")
        self._count.setObjectName("MentionCount")
        head.addWidget(self._count)
        head.addStretch(1)
        hint = QLabel(
            "输入搜索 · ↑↓ 浏览 · Esc 关闭" if searchable
            else "↑↓ 选择 · Enter 插入 · Esc 关闭"
        )
        hint.setObjectName("MentionHint")
        head.addWidget(hint)
        outer.addLayout(head)

        self._search: QLineEdit | None = None
        if searchable:
            self._search = QLineEdit()
            self._search.setObjectName("MentionSearch")
            self._search.setPlaceholderText("搜索能力名称或说明...")
            self._search.setClearButtonEnabled(True)
            self._search.textChanged.connect(self._render)
            self._search.installEventFilter(self)
            outer.addWidget(self._search)

        self._scroll = QScrollArea()
        self._scroll.setObjectName("MentionScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMaximumHeight(330)
        self._body = QWidget()
        self._body.setObjectName("MentionBody")
        self._body.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(2)
        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll)

        self._rows: list[_MentionRow] = []
        self._active = -1
        self._items: list[MentionItem] = []
        self._empty_text = ""
        self._focus_hook = False

    def set_items(
        self, items: list[MentionItem], query: str = "", *, empty_text: str = "",
    ) -> None:
        """保存候选并按当前过滤词重建列表。"""
        self._items = list(items)
        self._empty_text = empty_text
        if self._search is not None and query:
            self._search.setText(query)
        self._render(query)

    def _render(self, query: str = "") -> None:
        self._clear_rows()
        matched = [item for item in self._items if item.matches(query)]
        self._count.setText(f"{len(matched)} 项")

        if not matched:
            empty = QLabel(self._empty_text or "没有匹配的能力")
            empty.setObjectName("MentionEmpty")
            empty.setWordWrap(True)
            self._body_lay.addWidget(empty)
            self._body_lay.addStretch(1)
            self._active = -1
            self.adjustSize()
            return

        last_group = ""
        for item in matched:
            if item.group and item.group != last_group:
                group = QLabel(item.group)
                group.setObjectName("MentionGroup")
                self._body_lay.addWidget(group)
                last_group = item.group
            row = _MentionRow(item)
            row.activated.connect(self._activate)
            self._body_lay.addWidget(row)
            self._rows.append(row)
        self._body_lay.addStretch(1)
        self._set_active(0)
        self.adjustSize()

    def focus_search(self) -> None:
        if self._search is not None:
            self._search.setFocus(Qt.FocusReason.PopupFocusReason)
            self._search.selectAll()

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self._search and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self.move_selection(1)
                event.accept()
                return True
            if key == Qt.Key.Key_Up:
                self.move_selection(-1)
                event.accept()
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.activate_active()
                event.accept()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                event.accept()
                return True
        return super().eventFilter(obj, event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self._search is not None:
            self.focus_search()
            if not self._focus_hook:
                from PyQt6.QtWidgets import QApplication

                qapp = QApplication.instance()
                if qapp is not None:
                    qapp.focusChanged.connect(self._on_focus_changed)
                    self._focus_hook = True

    def hideEvent(self, event):  # noqa: N802
        if self._focus_hook:
            from PyQt6.QtWidgets import QApplication

            qapp = QApplication.instance()
            if qapp is not None:
                try:
                    qapp.focusChanged.disconnect(self._on_focus_changed)
                except (TypeError, RuntimeError):
                    pass
            self._focus_hook = False
        super().hideEvent(event)

    def _on_focus_changed(self, _old, new) -> None:
        if new is None or not self.isAncestorOf(new):
            self.close()

    def visible_items(self) -> list[MentionItem]:
        return [row._item for row in self._rows]  # noqa: SLF001 - 同文件测试/读取用

    def move_selection(self, delta: int) -> None:
        if not self._rows:
            return
        self._set_active((self._active + delta) % len(self._rows))
        self._scroll.ensureWidgetVisible(self._rows[self._active], 0, 8)

    def activate_active(self) -> bool:
        if not (0 <= self._active < len(self._rows)):
            return False
        self._activate(self._rows[self._active]._item)  # noqa: SLF001
        return True

    def _set_active(self, index: int) -> None:
        for i, row in enumerate(self._rows):
            row.set_active(i == index)
        self._active = index

    def _activate(self, item: MentionItem) -> None:
        self.itemSelected.emit(item)
        self.close()

    def _clear_rows(self) -> None:
        self._rows.clear()
        self._active = -1
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
