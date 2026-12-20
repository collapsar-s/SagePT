"""页面路由 —— 负责页面的惰性创建与切换。"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QStackedWidget, QWidget

from ..navigation import breadcrumb, default_page, find_nav_key_of_page, find_page_of
from ..pages.registry import PLATFORM_PAGES
from ...infrastructure.rpc.client import CoreUnavailable


class Router(QObject):
    """把"导航 key"翻译成"页面实例"，并驱动 QStackedWidget。"""

    pageChanged = pyqtSignal(str)  # page_key
    navigationBlocked = pyqtSignal(str, str)

    #: The only page available before a project scope has been opened.
    ENTRY_PAGE = "project_management"

    def __init__(self, stack: QStackedWidget, parent: QObject | None = None):
        super().__init__(parent)
        self._stack = stack
        self._factories: dict[str, Callable[[], QWidget]] = {}
        self._pages: dict[str, QWidget] = {}
        self._current: str | None = None
        self._window = parent

    def _workspace(self):
        return getattr(self._window, "workspace", None)

    def _allowed(self, page_key: str) -> bool:
        workspace = self._workspace()
        if workspace is None:
            return True
        if page_key in PLATFORM_PAGES:
            return True
        return bool(workspace.is_open)

    # -----------------------------------------------------------------
    def register(self, page_key: str, factory: Callable[[], QWidget]) -> None:
        self._factories[page_key] = factory

    def register_many(self, mapping: dict[str, Callable[[], QWidget]]) -> None:
        self._factories.update(mapping)

    def page(self, page_key: str) -> QWidget | None:
        """惰性创建并缓存页面实例。"""
        if not self._allowed(page_key):
            return None
        if page_key in self._pages:
            return self._pages[page_key]
        factory = self._factories.get(page_key)
        if factory is None:
            return None
        page = factory()
        self._pages[page_key] = page
        self._stack.addWidget(page)
        return page

    # -----------------------------------------------------------------
    def navigate(self, page_key: str, *, tab: int | None = None) -> bool:
        if not self._allowed(page_key):
            workspace = self._workspace()
            if workspace is not None:
                with workspace.bind():
                    self.navigationBlocked.emit(
                        page_key, "请先从项目入口打开一个项目"
                    )
            else:
                self.navigationBlocked.emit(
                    page_key, "请先从项目入口打开一个项目"
                )
            return False
        workspace = self._workspace()
        if workspace is not None:
            with workspace.bind():
                return self._navigate(page_key, tab=tab)
        return self._navigate(page_key, tab=tab)

    def _navigate(self, page_key: str, *, tab: int | None = None) -> bool:
        # 页面惰性创建也收进守卫（10-27 bug 审查 #6）：构造此前在 try 之外
        # —— 将来谁写了"构造期取数"的页面，断线窗口点导航就是构造期裸抛
        # = 闪退。构造失败时页面实例都没有，盖层无处可挂：导航如实失败
        # （停在原页；断开本身有铃铛提醒），下次进入自然重试。
        try:
            page = self.page(page_key)
        except CoreUnavailable:
            return False
        if page is None:
            return False

        self._stack.setCurrentWidget(page)
        self._current = page_key

        # 进入前先收掉上一次的断连盖层 —— 这次能不能取到数，试了才知道。
        hide_overlay = getattr(page, "hide_core_unavailable", None)
        if callable(hide_overlay):
            hide_overlay()

        # 页面进入取数（set_tab → 页内切换 / on_enter → reload）此前是裸调 RPC：
        # 核心挂了 / 版本不齐时点导航项，CoreUnavailable 一路炸出 Qt 槽外 =
        # 整个应用闪退。这里是所有页面进入的**唯一入口**，守卫收在这一处：
        # 失败就盖上「核心未连接」诚实空态（BasePage.show_core_unavailable），
        # 不把异常吞成"看起来正常"，也不让页面各自补 try（漏一处就是闪退）。
        try:
            if tab is not None and hasattr(page, "set_tab"):
                page.set_tab(tab)  # type: ignore[attr-defined]
            if hasattr(page, "on_enter"):
                page.on_enter()  # type: ignore[attr-defined]
        except CoreUnavailable as exc:
            show_overlay = getattr(page, "show_core_unavailable", None)
            if callable(show_overlay):
                show_overlay(exc)

        self.pageChanged.emit(page_key)
        return True

    def navigate_by_nav_key(self, nav_key: str, *, tab: int | None = None) -> bool:
        page_key = find_page_of(nav_key)
        if not page_key:
            return False
        return self.navigate(page_key, tab=tab)

    # -----------------------------------------------------------------
    def current_page_key(self) -> str | None:
        return self._current

    def current_page(self) -> QWidget | None:
        return self._pages.get(self._current) if self._current else None

    def breadcrumb_for(self, page_key: str) -> tuple[str, str]:
        return breadcrumb(page_key)

    def nav_key_for(self, page_key: str) -> str | None:
        return find_nav_key_of_page(page_key)

    def start(self) -> None:
        """Startup always lands on the platform project entry."""

        self.navigate(self.ENTRY_PAGE)

    def on_workspace_opened(self) -> None:
        """After a scope is successfully established, enter its workspace."""

        page = default_page()
        if page in PLATFORM_PAGES:
            page = "dashboard"
        self.navigate(page)

    def clear_pages(self) -> None:
        """Destroy every cached page/model/filter/selection for a scope change."""

        for page in list(self._pages.values()):
            for timer in page.findChildren(QTimer):
                timer.stop()
            try:
                self._stack.removeWidget(page)
            except Exception:  # noqa: BLE001
                pass
            page.setParent(None)
            page.deleteLater()
        self._pages.clear()
        self._current = None
