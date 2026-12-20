"""工作流 · 左栏节点库（分组 + 搜索 + 先选后建）。"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...theme import tokens
from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import IconButton
from ...widgets.inputs import SearchBox
from ....infrastructure.providers.specs import workflows as workflow_spec
from ....infrastructure.providers.specs.workflows import (
    NODE_CATEGORIES,
    NODE_SEARCH_ALIASES,
    NODE_TYPES,
    implemented_node_names,
    is_node_implemented,
    node_type_name,
)
from ....services import services
from .pickers import ask_choose_skill, ask_choose_tool, top_level_parent


def _skill_choices() -> list[dict[str, Any]]:
    try:
        return list(services.skill.enabled_choices())
    except Exception:  # noqa: BLE001 — 取不到时按"没有可用技能"如实处理
        return []


class _NodeLibItem(QFrame):
    activated = pyqtSignal(str)

    def __init__(self, node_type: str, parent: QWidget | None = None):
        super().__init__(parent)
        meta = NODE_TYPES[node_type]
        self.node_type = node_type
        self.implemented = is_node_implemented(node_type)
        self.search_text = " ".join([
            str(meta.get("name", "")),
            str(meta.get("desc", "")),
            *[str(alias) for alias in NODE_SEARCH_ALIASES.get(node_type, [])],
        ]).lower()

        if self.implemented:
            fg, _bg = tokens.tone(meta["tone"])
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setToolTip(f"{meta['name']}：{meta['desc']}")
        else:
            fg = tokens.PALETTE["text_disabled"]
            self.setCursor(Qt.CursorShape.ForbiddenCursor)
            self.setToolTip(
                f"{meta['name']}：尚未实现。当前可用的节点：{implemented_node_names()}")

        self.setObjectName("NodeLibItem")
        self.setProperty("implemented", "true" if self.implemented else "false")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 6, 6)
        lay.setSpacing(9)
        lay.addWidget(IconLabel(meta["icon"], fg, 15), 0, Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(1)
        name = QLabel(meta["name"])
        name.setObjectName("NodeLibName")
        name.setProperty("implemented", "true" if self.implemented else "false")
        text_box.addWidget(name)
        desc = QLabel(meta["desc"])
        desc.setObjectName("NodeLibHint")
        desc.setWordWrap(True)
        desc.setToolTip(f"{meta['name']}：{meta['desc']}")
        text_box.addWidget(desc)
        lay.addLayout(text_box, 1)

        if self.implemented:
            self._add_btn = IconButton(
                "plus", size=24, icon_size=13,
                tooltip=f"添加「{meta['name']}」节点")
            self._add_btn.clicked.connect(
                lambda _=False, t=node_type: self.activated.emit(t))
            lay.addWidget(self._add_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self._add_btn = None

    def matches(self, query: str) -> bool:
        return not query or query in self.search_text

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            child = self.childAt(event.position().toPoint())
            on_button = (
                self._add_btn is not None
                and child is not None
                and (child is self._add_btn or self._add_btn.isAncestorOf(child))
            )
            if not on_button:
                self.activated.emit(self.node_type)
        super().mouseReleaseEvent(event)


class NodeLibrary(QFrame):
    """节点库：流程控制 / 执行与集成 / 数据处理。"""

    nodePicked = pyqtSignal(str, object)  # node_type, initial config dict
    collapseRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("NodeLibPanel")
        self.window_ref = window
        self._items: dict[str, _NodeLibItem] = {}
        self._group_widgets: list[tuple[QWidget, list[str]]] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("节点库")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        collapse_btn = IconButton(
            "chevron-left", size=30, icon_size=15, tooltip="收起节点库")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        search_wrap = QWidget()
        search_lay = QVBoxLayout(search_wrap)
        search_lay.setContentsMargins(10, 6, 10, 6)
        search_lay.setSpacing(0)
        self.search_box = SearchBox("搜索节点名称或用途", fill=True)
        self.search_box.textChanged.connect(self._apply_filter)
        search_lay.addWidget(self.search_box)
        lay.addWidget(search_wrap)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(10, 4, 10, 14)
        body_lay.setSpacing(2)

        for group, types in NODE_CATEGORIES:
            container = QWidget()
            group_lay = QVBoxLayout(container)
            group_lay.setContentsMargins(0, 0, 0, 0)
            group_lay.setSpacing(2)
            label = QLabel(group)
            label.setObjectName("NodeLibGroup")
            group_lay.addWidget(label)
            group_lay.addSpacing(2)
            group_types: list[str] = []
            for node_type in types:
                if node_type not in NODE_TYPES:
                    continue
                item = _NodeLibItem(node_type, container)
                item.activated.connect(self._on_item_activated)
                group_lay.addWidget(item)
                self._items[node_type] = item
                group_types.append(node_type)
            group_lay.addSpacing(10)
            self._group_widgets.append((container, group_types))
            body_lay.addWidget(container)

        self._empty = QWidget()
        empty_lay = QVBoxLayout(self._empty)
        empty_lay.setContentsMargins(6, 18, 6, 18)
        empty_lay.setSpacing(4)
        empty_title = QLabel("没有匹配的节点")
        empty_title.setObjectName("EmptyTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_lay.addWidget(empty_title)
        empty_desc = QLabel("换个名称或用途关键词试试；也可以搜索 if、for、HTTP、API 等别名。")
        empty_desc.setObjectName("EmptyDesc")
        empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_desc.setWordWrap(True)
        empty_lay.addWidget(empty_desc)
        self._empty.setVisible(False)
        body_lay.addWidget(self._empty)

        parallel_hint = QLabel(
            "并行：从一个节点连向多个后续节点即可；多上游继续沿用汇聚策略。")
        parallel_hint.setObjectName("NodeLibHint")
        parallel_hint.setWordWrap(True)
        body_lay.addWidget(parallel_hint)
        body_lay.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

    # -----------------------------------------------------------------
    def _dialog_parent(self) -> QWidget | None:
        return top_level_parent(self.window_ref) or top_level_parent(self)

    def visible_node_types(self) -> list[str]:
        return [node_type for node_type, item in self._items.items() if not item.isHidden()]

    def _apply_filter(self, text: str) -> None:
        query = str(text or "").strip().lower()
        visible_count = 0
        for container, group_types in self._group_widgets:
            group_visible = False
            for node_type in group_types:
                item = self._items[node_type]
                matched = item.matches(query)
                item.setVisible(matched)
                if matched:
                    visible_count += 1
                    group_visible = True
            container.setVisible(group_visible)
        self._empty.setVisible(visible_count == 0)

    def _on_item_activated(self, node_type: str) -> None:
        if not is_node_implemented(node_type):
            self._notify(
                f"「{node_type_name(node_type)}」尚未实现，暂时不能加进画布"
                f"（当前可用：{implemented_node_names()}）")
            return
        if node_type == "tool":
            choices = [
                item for item in workflow_spec.tool_choices()
                if not item.get("unavailable") and item.get("available", True)
            ]
            if not choices:
                self._notify("没有可用的工具，暂时不能添加工具节点。")
                return
            picked = ask_choose_tool(
                self._dialog_parent(), choices=choices)
            if not picked:
                return
            self.nodePicked.emit("tool", {"tool": picked})
            return
        if node_type == "skill":
            choices = [
                item for item in _skill_choices()
                if not item.get("unavailable") and item.get("available", True)
            ]
            if not choices:
                self._notify(
                    "还没有可用的已启用技能 —— 请先在「技能中心」启用技能，"
                    "并确认它绑定的工具可用。")
                return
            picked = ask_choose_skill(
                self._dialog_parent(), choices=choices)
            if not picked:
                return
            self.nodePicked.emit("skill", {"skill": picked})
            return
        self.nodePicked.emit(node_type, {})

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


__all__ = ["NodeLibrary"]
