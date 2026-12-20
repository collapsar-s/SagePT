"""AI 助手 · 左栏会话列表。"""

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

from ...widgets.base import ElidedLabel, IconLabel, stretch_spacer
from ...widgets.button import IconButton, PrimaryButton
from ...widgets.inputs import SearchBox
from ....services import services
from ...theme import tokens


class _SessionItem(QFrame):
    activated = pyqtSignal(str)
    #: 点行内「⋯」→ 请求弹出会话操作菜单（会话 id, 标题, 锚点控件）。
    #: 菜单与编排都在页面层（`page._show_session_menu` / `page._on_session_action`），
    #: 与顶部入口走**同一条**编排 —— 两处各写一份就会分叉。
    menuRequested = pyqtSignal(str, str, object)

    def __init__(self, session: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.session_id = session["id"]
        self.session_title = session["title"]
        self._active = bool(session.get("active"))
        self._hovered = False
        self.setObjectName("SessionItem")
        self.setProperty("active", "true" if self._active else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(8)

        lay.addWidget(
            IconLabel("message",
                      tokens.PALETTE["primary"] if session.get("active")
                      else tokens.PALETTE["text_tertiary"], 14),
            0, Qt.AlignmentFlag.AlignTop,
        )

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)
        # 标题：`ElidedLabel` —— **单行**显示，放不下在结尾显示「…」，
        # 完整名字挂在悬停提示上（不再换行把行高撑开）。
        title = ElidedLabel(session["title"])
        title.setObjectName("SessionTitle")
        text_box.addWidget(title)
        # 元信息：时间 + 会话累计 token（没花就只显时间，不显 0 ——
        # "0 tok"会让人误以为统计坏了；刚建的会话还没消耗是常态）
        meta_bits = [session["time"]]
        if session.get("tokens"):
            meta_bits.append(f"{session['tokens']} tok")
        meta = QLabel("   ·   ".join(meta_bits))
        meta.setObjectName("SessionMeta")
        text_box.addWidget(meta)
        lay.addLayout(text_box, 1)

        # 行内「⋯」：独立控件自己吃掉点击事件，不会顺带触发"打开会话"。
        # 2026-10-05 改版：原来的行内垃圾桶**已移除**，删除并进这个菜单
        # （所有者原话："把删除功能也收纳进三个点里面"）。
        # 2026-10-06 改版：⋯ **默认不显示**，鼠标移到该行才出现（当前会话那行常显）
        # —— 原来每一行都挂一个，整列看着全是按钮、很杂。
        # ⚠️ 外面套一层**固定尺寸的占位壳**：直接把按钮 hide 掉，layout 会当它不存在，
        # 标题宽度会在悬停那一瞬跳动（省略号位置跟着抖）。壳常驻 → 位置稳定。
        self._more_btn = IconButton("more", size=22, icon_size=12, tooltip="更多")
        self._more_btn.clicked.connect(
            lambda: self.menuRequested.emit(
                self.session_id, self.session_title, self._more_btn))
        more_slot = QWidget()
        more_slot.setFixedSize(22, 22)
        slot_lay = QVBoxLayout(more_slot)
        slot_lay.setContentsMargins(0, 0, 0, 0)
        slot_lay.setSpacing(0)
        slot_lay.addWidget(self._more_btn)
        lay.addWidget(more_slot, 0, Qt.AlignmentFlag.AlignTop)
        self._sync_more_btn()

    def _sync_more_btn(self) -> None:
        """⋯ 只在"鼠标悬停该行"或"该行是当前会话"时显示（2026-10-06 改版）。

        ⚠️ 用显式的 `_hovered` 标志，**不要用 `underMouse()`** —— 后者取决于
        全局光标位置，离屏环境里光标恰好在 (0,0) 时会对(0,0)处的控件误报 True，
        状态不可测也不可靠。
        """
        self._more_btn.setVisible(self._active or self._hovered)

    def enterEvent(self, event):  # noqa: N802
        self._hovered = True
        self._sync_more_btn()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hovered = False
        self._sync_more_btn()
        super().leaveEvent(event)

    def set_active(self, active: bool) -> None:
        if self.property("active") == ("true" if active else "false"):
            return
        self._active = active
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self._sync_more_btn()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self.session_id)
        super().mouseReleaseEvent(event)


class SessionList(QFrame):
    """会话列表：新建会话 + 搜索 + 分组会话。"""

    sessionSelected = pyqtSignal(str)
    createRequested = pyqtSignal()
    collapseRequested = pyqtSignal()
    #: 行内「⋯」请求弹菜单（会话 id, 标题, 锚点控件）。弹菜单与编排都在页面层，
    #: 与顶部入口共用同一条（`page._show_session_menu` → `page._on_session_action`）。
    actionRequested = pyqtSignal(str, str, object)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ChatPanel")
        self.window_ref = window
        self._items: dict[str, _SessionItem] = {}
        self._active_id: str | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # ---------------- 头部 ----------------
        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("AI 助手")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        new_btn = IconButton("plus", size=30, icon_size=16, tooltip="新建会话")
        new_btn.clicked.connect(self.createRequested.emit)
        head_lay.addWidget(new_btn)

        collapse_btn = IconButton("chevron-left", size=30, icon_size=15,
                                  tooltip="收起会话列表")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        # ---------------- 搜索 ----------------
        search_wrap = QWidget()
        search_lay = QHBoxLayout(search_wrap)
        search_lay.setContentsMargins(12, 12, 12, 6)
        search_lay.setSpacing(0)
        self.search = SearchBox("搜索历史会话...", height=30, fill=True)
        self.search.textChanged.connect(self._on_search)
        search_lay.addWidget(self.search)
        lay.addWidget(search_wrap)

        # ---------------- 会话列表 ----------------
        self._scroll = QScrollArea()
        self._scroll.setObjectName("PageScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(10, 6, 10, 12)
        self._body_lay.setSpacing(2)
        self._scroll.setWidget(body)
        lay.addWidget(self._scroll, 1)

        # ---------------- 底部：新建会话 ----------------
        foot = QWidget()
        foot.setObjectName("ChatPanelHeader")
        foot_lay = QHBoxLayout(foot)
        foot_lay.setContentsMargins(12, 10, 12, 10)
        foot_lay.setSpacing(0)
        # 2026-10-06（方案 B）：改成主色实心按钮 —— 浮起面板下它是左栏唯一的主动作，
        # 浅色描边按钮在整片白面板里几乎"消失"。
        new_wide = PrimaryButton("新建会话", icon="plus")
        new_wide.clicked.connect(self.createRequested.emit)
        foot_lay.addWidget(new_wide)
        lay.addWidget(foot)

        self.reload()

    # -----------------------------------------------------------------
    def reload(self) -> None:
        self._items.clear()
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        keyword = self.search.text().strip().lower()
        for group in services.chat.session_groups():
            sessions = [
                s for s in services.chat.sessions(group)
                if not keyword or keyword in s["title"].lower()
            ]
            if not sessions:
                continue
            label = QLabel(group)
            label.setObjectName("SessionGroupLabel")
            self._body_lay.addWidget(label)
            self._body_lay.addSpacing(2)
            for session in sessions:
                item = _SessionItem(session)
                item.activated.connect(self._on_item_activated)
                item.menuRequested.connect(self.actionRequested.emit)
                self._items[session["id"]] = item
                self._body_lay.addWidget(item)
            self._body_lay.addSpacing(10)

        self._body_lay.addStretch(1)
        if self._active_id is None:
            active = next((s["id"] for s in services.chat.sessions() if s.get("active")), None)
            if active:
                self.set_active(active)

    def _on_search(self, _text: str) -> None:
        self.reload()

    def _on_item_activated(self, session_id: str) -> None:
        self.set_active(session_id)
        self.sessionSelected.emit(session_id)

    def set_active(self, session_id: str) -> None:
        self._active_id = session_id
        for key, item in self._items.items():
            item.set_active(key == session_id)
