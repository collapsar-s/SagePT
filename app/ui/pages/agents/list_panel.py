"""智能体 · 左栏 Agent 列表。

数据来源（2026-09-28 接真）：核心 `agents` 表（迁移 0024），本面板只搬运 ——
**列表为空是真的没有**（或核心未连接），不再是"界面自带的一批示例 Agent"。
"""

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

from ...widgets.base import IconBox, stretch_spacer
from ...widgets.inputs import SearchBox
from ...theme import tokens


class _AgentItem(QFrame):
    """单个 Agent 条目。"""

    activated = pyqtSignal(str)

    def __init__(self, agent: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("AgentListItem")
        self.setProperty("active", "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._agent_id = agent["id"]

        fg, bg = tokens.tone("primary")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)
        top.addWidget(
            IconBox("bot", fg, bg, size=28, icon_size=15,
                    radius=tokens.RADIUS["lg"]),
            0, Qt.AlignmentFlag.AlignVCenter,
        )
        name = QLabel(agent["name"])
        name.setObjectName("AgentItemName")
        top.addWidget(name, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(stretch_spacer())
        lay.addLayout(top)

        desc = QLabel(agent["description"] or "未填写描述")
        desc.setObjectName("AgentItemDesc")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        meta = QLabel(
            f"绑定 {agent.get('skill_count', 0)} 个技能   ·   最多 {agent.get('max_iterations', 0)} 步"
        )
        meta.setObjectName("AgentItemMeta")
        lay.addWidget(meta)

    def set_active(self, active: bool) -> None:
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self._agent_id)
        super().mouseReleaseEvent(event)


class AgentListPanel(QFrame):
    """左栏：Agent 列表 + 搜索。"""

    agentSelected = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("AgentListPanel")
        self.window_ref = window
        self._items: dict[str, _AgentItem] = {}
        self._active_id: str | None = None
        self._agents: list[dict[str, Any]] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(52)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 16, 0)
        head_lay.setSpacing(8)
        title = QLabel("Agent 列表")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        self._count_label = QLabel("")
        self._count_label.setObjectName("AgentItemMeta")
        head_lay.addWidget(self._count_label)
        lay.addWidget(head)

        search_wrap = QWidget()
        search_lay = QHBoxLayout(search_wrap)
        search_lay.setContentsMargins(12, 10, 12, 6)
        search_lay.setSpacing(0)
        self.search = SearchBox("搜索 Agent", height=30, fill=True)
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        search_lay.addWidget(self.search)
        lay.addWidget(search_wrap)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(8, 4, 8, 12)
        self._body_lay.setSpacing(4)
        self._empty_label = QLabel("还没有智能体\n点右上角「新建 Agent」创建一个")
        self._empty_label.setObjectName("AgentItemDesc")
        self._empty_label.setWordWrap(True)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._body_lay.addWidget(self._empty_label)
        self._body_lay.addStretch(1)

        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

    # -----------------------------------------------------------------
    def agents(self) -> list[dict[str, Any]]:
        return list(self._agents)

    def visible_ids(self) -> list[str]:
        """当前筛选下**真正显示出来**的智能体编号（顺序同列表）。

        判据用 `isHidden()` 而不是 `isVisible()`：后者还受"父窗口有没有显示"影响，
        离屏验收里会一律为 False —— 那不叫"被筛掉了"，会把调用方带偏。
        """
        return [a["id"] for a in self._agents
                if (item := self._items.get(a["id"])) is not None and not item.isHidden()]

    def reload(self) -> None:
        """从核心重取列表（页面在保存 / 进入页面时调）。"""
        from ....services import services

        self._agents = services.agent.list()
        for item in self._items.values():
            item.setParent(None)
            item.deleteLater()
        self._items.clear()
        self._active_id = None
        for agent in self._agents:
            item = _AgentItem(agent)
            item.activated.connect(self._on_item_activated)
            self._items[agent["id"]] = item
            self._body_lay.addWidget(item)
        self._count_label.setText(f"{len(self._agents)} 个" if self._agents else "")
        self._empty_label.setVisible(not self._agents)

    def _on_item_activated(self, agent_id: str) -> None:
        self.select(agent_id)
        self.agentSelected.emit(agent_id)

    def select(self, agent_id: str) -> None:
        self._active_id = agent_id
        for key, item in self._items.items():
            item.set_active(key == agent_id)

    def current_id(self) -> str | None:
        return self._active_id

    def _apply_filter(self) -> None:
        keyword = self.search.text().strip().lower()
        for agent in self._agents:
            item = self._items.get(agent["id"])
            if item is None:
                continue
            visible = (
                not keyword
                or keyword in agent["name"].lower()
                or keyword in (agent.get("description") or "").lower()
            )
            item.setVisible(visible)
