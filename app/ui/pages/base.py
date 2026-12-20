"""页面基类 —— 统一的内容区骨架（页面头 / Tab / 内容）。"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtGui import QResizeEvent
from PyQt6.QtWidgets import QHBoxLayout, QFrame, QVBoxLayout, QWidget

from ...infrastructure.providers.backend import CORE_OFFLINE_TITLE
from ...infrastructure import bootstrap as bootstrap_module
from ...infrastructure.rpc.client import CoreUnavailable
from ..theme import tokens
from ..widgets.base import stretch_spacer
from ..widgets.empty_state import EmptyState
from ..components.page import PageHeader, PageScroll, ScrollPane
from ..widgets.tabs import Tabs


class BasePage(QWidget):
    """所有业务页面的基类。

    提供：
        - 内容区左右 20px / 上下 18-20px 的统一留白
        - 页面头（标题 + 说明 + 操作区）
        - 页面内 Tab
        - 主窗口引用（用于跨页面导航与提示）
    """

    page_key: str = ""

    def __init_subclass__(cls, **kwargs):
        """Bind the owning window's workspace for direct/test page calls."""

        super().__init_subclass__(**kwargs)
        for name in ("on_enter", "refresh", "on_core_events"):
            method = cls.__dict__.get(name)
            if method is None or getattr(method, "_workspace_bound", False):
                continue

            def _bound(self, *args, _method=method, **kw):
                workspace = getattr(self, "workspace", None)
                if workspace is None:
                    return _method(self, *args, **kw)
                with workspace.bind():
                    return _method(self, *args, **kw)

            _bound._workspace_bound = True  # type: ignore[attr-defined]
            _bound.__name__ = getattr(method, "__name__", name)
            _bound.__doc__ = getattr(method, "__doc__", None)
            setattr(cls, name, _bound)

    def __init__(
        self,
        window: QWidget | None = None,
        parent: QWidget | None = None,
        *,
        scroll: bool = True,
        margins: tuple[int, int, int, int] = (20, 18, 20, 20),
        spacing: int = 16,
    ):
        super().__init__(parent)
        self.window_ref = window
        self.workspace = getattr(window, "workspace", None)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        if scroll:
            self._pane = ScrollPane(margins=margins, spacing=spacing)
            root.addWidget(self._pane)
            self.scroll = self._pane.scroll
            self._lay = self._pane.content()
        else:
            # 页面自带子视图切换（如列表 ↔ 详情）时，外层不再包滚动容器。
            # 注意：这里必须显式套用同样的留白与间距，否则页头 / Tab / 内容会零间距贴在一起。
            self._pane = None
            self.scroll = None
            self._lay = root
            self._lay.setContentsMargins(*margins)
            self._lay.setSpacing(spacing)

        self.tabs: Tabs | None = None
        #: 「核心未连接」覆盖层 —— 惰性创建（见 show_core_unavailable），默认不存在零开销
        self._core_overlay: QFrame | None = None

    # -----------------------------------------------------------------
    def content(self) -> QVBoxLayout:
        return self._lay

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._lay.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout, stretch: int = 0):
        self._lay.addLayout(layout, stretch)
        return layout

    def add_row(self, widgets: list[QWidget], stretches: list[int] | None = None,
                spacing: int = 16) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(spacing)
        for index, widget in enumerate(widgets):
            stretch = stretches[index] if stretches and index < len(stretches) else 0
            lay.addWidget(widget, stretch)
        return self.add(box)

    def add_header(
        self,
        title: str,
        *,
        description: str | None = None,
        actions: list[QWidget] | None = None,
    ) -> PageHeader:
        header = PageHeader(title, description=description, actions=actions)
        self.add(header)
        return header

    def add_tabs(
        self,
        items: list[str],
        *,
        on_change: Callable[[int], None] | None = None,
        current: int = 0,
    ) -> Tabs:
        self.tabs = Tabs(items, current=current)
        if on_change:
            self.tabs.changed.connect(on_change)
        self.add(self.tabs)
        return self.tabs

    def add_stretch(self, stretch: int = 1) -> None:
        self._lay.addStretch(stretch)

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        if self.tabs and 0 <= index < self.tabs.count():
            self.tabs.set_current(index)

    def on_enter(self) -> None:
        """页面被切入时调用，子类可覆写用于刷新数据。"""

    # -----------------------------------------------------------------
    # 「核心未连接」覆盖层（2026-09-29 P1 守卫）
    # 页面进入取数由路由器统一 try/except CoreUnavailable；取数失败时路由器调
    # show_core_unavailable 把诚实空态盖上页面。收口在路由器（所有页面唯一入口），
    # 各页面自己零改动；写操作另有 _require_backend 守卫，两条不互替。
    # -----------------------------------------------------------------
    def show_core_unavailable(self, exc: Exception) -> None:
        """页面进入取数失败（连不上核心）时，把「核心未连接」空态**盖在页面上**。

        是覆盖层而不是清空重画：断连前页面里可能还留着上一次成功取到的内容，
        如实的呈现是"内容保留原样 + 盖层说明现在读不到"，而不是把残影冒充成
        「暂无数据」。下次成功进入本页时由路由器收掉（hide_core_unavailable）。
        """
        overlay = self._ensure_core_overlay()
        # 每次显示都重取当前调色板 —— 显示期间切过主题，盖层底色也要跟上
        overlay.setStyleSheet(
            f"QFrame#CoreDownOverlay {{ background: {tokens.PALETTE['bg_app']}; }}"
        )
        state = overlay.findChild(EmptyState)
        if state is not None:
            state.set_text(
                CORE_OFFLINE_TITLE,
                f"读取数据时连接失败：{exc}\n"
                "下面可能还是上一次取到的内容 —— 核心恢复后点「重试」刷新。",
            )
        overlay.setGeometry(self.rect())
        overlay.raise_()
        overlay.show()

    def hide_core_unavailable(self) -> None:
        """收掉断连盖层（路由器在每次进入页面前调用 —— 这次能不能取到数，试了才算）。"""
        if self._core_overlay is not None:
            self._core_overlay.hide()

    def _ensure_core_overlay(self) -> QFrame:
        if self._core_overlay is None:
            overlay = QFrame(self)
            overlay.setObjectName("CoreDownOverlay")
            lay = QVBoxLayout(overlay)
            lay.setContentsMargins(0, 0, 0, 0)
            state = EmptyState(
                icon="plug",
                title=CORE_OFFLINE_TITLE,
                description="读取数据时连接失败。\n"
                "下面可能还是上一次取到的内容 —— 核心恢复后点「重试」刷新。",
            )
            state.set_action("重试", self._retry_after_core_down)
            lay.addStretch(1)
            lay.addWidget(state)
            lay.addStretch(1)
            overlay.hide()
            self._core_overlay = overlay
        return self._core_overlay

    def _retry_after_core_down(self) -> None:
        """盖层上的「重试」：**先把核心拉起来**（若死了），再走一次页面进入取数。

        此前只会重取数据 —— 核心进程没了的话永远连不上，唯一出路是重启整个
        应用（2026-10-07 真机踩到：杀掉旧核心后点重试，页面纹丝不动）。
        `connect_backend` 自带判断：有核心在跑就复用、没有就拉起新的；
        拉不起 / 连不上都**不抛异常**，如实带回首态 —— 之后取数照旧，
        还连不上就再把盖层盖上，不会比现在更糟。

        不借道 window.navigate —— 本页的 page_key 一定注册过，但直接调 on_enter
        让这个方法不依赖 window_ref 是否在手（测试 / 离屏环境里它可能是 None）。
        """
        self.hide_core_unavailable()
        # 经模块属性调：离屏验收要能替换它 —— 真连接会拉起真核心，测试环境不许。
        bootstrap_module.connect_backend(start_core=True)
        try:
            self.on_enter()
        except CoreUnavailable as exc:
            self.show_core_unavailable(exc)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if self._core_overlay is not None:
            self._core_overlay.setGeometry(self.rect())
        super().resizeEvent(event)

    # -----------------------------------------------------------------
    def toast(self, text: str, *, icon: str = "info") -> None:
        """向主窗口请求一条轻提示。"""
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text, icon=icon)

    def navigate(self, page_key: str, *, tab: int | None = None) -> bool:
        """跨页面导航。"""
        go = getattr(self.window_ref, "navigate", None)
        if callable(go):
            return bool(go(page_key, tab=tab))
        return False


__all__ = ["BasePage", "stretch_spacer"]
