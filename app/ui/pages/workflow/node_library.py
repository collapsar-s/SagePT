"""工作流 · 左栏节点库。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import IconButton
from ....infrastructure.providers.specs.workflows import (
    NODE_CATEGORIES,
    NODE_TYPES,
    implemented_node_names,
    is_node_implemented,
    node_type_name,
)
from ...theme import tokens


class _NodeLibItem(QFrame):
    activated = pyqtSignal(str)

    def __init__(self, node_type: str, parent: QWidget | None = None):
        super().__init__(parent)
        meta = NODE_TYPES[node_type]
        self.node_type = node_type
        #: 这一类节点引擎会不会真的跑 —— 决定这一项**能不能加进画布**。
        self.implemented = is_node_implemented(node_type)

        if self.implemented:
            fg, _bg = tokens.tone(meta["tone"])
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"{meta['name']}：{meta['desc']}")
        else:
            # ⚠️ 未实现的类型**不装成能用的样子**：灰掉、去掉「+」、光标改成禁止。
            #    此前它们和能用的长得一模一样、点一下还真进了画布，直到保存才被核心拒 ——
            #    那是个"假入口"（登记在 `待办与未接入.md` §二.70）。
            fg = tokens.PALETTE["text_disabled"]
            self.setCursor(Qt.CursorShape.ForbiddenCursor)
            self.setToolTip(
                f"{meta['name']}：尚未实现。当前可用的节点：{implemented_node_names()}")

        self.setObjectName("NodeLibItem")
        # 属性值用字符串（与本仓既有写法一致，如 `active="true"`）；QSS 的灰显规则读它。
        self.setProperty("implemented", "true" if self.implemented else "false")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(9)
        lay.addWidget(IconLabel(meta["icon"], fg, 15), 0, Qt.AlignmentFlag.AlignVCenter)
        name = QLabel(meta["name"])
        name.setObjectName("NodeLibName")
        name.setProperty("implemented", "true" if self.implemented else "false")
        lay.addWidget(name, 1)
        # 「+」只挂在**真能加**的项上 —— 未实现的挂个「+」等于承诺一个加不进去的东西。
        if self.implemented:
            lay.addWidget(IconLabel("plus", tokens.PALETTE["text_disabled"], 13), 0,
                          Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self.node_type)
        super().mouseReleaseEvent(event)


class NodeLibrary(QFrame):
    """节点库：按分组列出设计里的 10 种节点，**能用的才点得动**。

    ⚠️ 未实现的 4 类（循环 / Agent / HTTP·API / 通知）**仍然列出、但灰掉**：
    保留设计全貌（看得出"将来还会有哪些"），同时去掉"点得进、存不进去"的假入口。
    （Skill 2026-10-11 起落地 —— 灰不灰**只看** `is_node_implemented`，
    这里不另维护一份"哪些是灰的"清单。）
    """

    nodePicked = pyqtSignal(str)
    collapseRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("NodeLibPanel")
        self.window_ref = window

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        # 58 = 与 AI 助手三栏顶栏同高（2026-10-11 UI 同步批；此前 52）。
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("节点库")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        collapse_btn = IconButton("chevron-left", size=30, icon_size=15, tooltip="收起节点库")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(10, 6, 10, 14)
        body_lay.setSpacing(2)

        for group, types in NODE_CATEGORIES:
            label = QLabel(group)
            label.setObjectName("NodeLibGroup")
            body_lay.addWidget(label)
            body_lay.addSpacing(2)
            for node_type in types:
                item = _NodeLibItem(node_type)
                item.activated.connect(self._on_item_activated)
                body_lay.addWidget(item)
            body_lay.addSpacing(10)

        body_lay.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

    def _on_item_activated(self, node_type: str) -> None:
        """点节点库的一项。

        ⚠️ **未实现的类型不进画布** —— 否则就是"点得进、存不进去"的假入口
        （此前要等到点「保存」才被核心拒）。这里如实说清是哪一类、现在能用哪些。
        """
        if not is_node_implemented(node_type):
            self._notify(
                f"「{node_type_name(node_type)}」尚未实现，暂时不能加进画布"
                f"（当前可用：{implemented_node_names()}）")
            return
        self.nodePicked.emit(node_type)

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
