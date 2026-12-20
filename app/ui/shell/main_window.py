"""Main window: platform entry, per-window project workspace and navigation."""

from __future__ import annotations

from PyQt6.QtCore import QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...core import config, prefs
from ...infrastructure.rpc.scope import PROJECT_ARCHIVED
from ...services.workspace import (
    WorkspaceController,
    WorkspaceSnapshot,
    WorkspaceState,
)
from ..events import CoreEventBridge
from ..notifications import NotificationCenter
from ..widgets.toast import Toast
from ..navigation import (
    breadcrumb,
    find_nav_key_of_page,
    find_page_of,
    platform_breadcrumb,
)
from ..pages import build_factories
from ..theme import theme
from .router import Router
from .sidebar import Sidebar
from .topbar import TopBar
from .workspace_context import install_workspace_event_context

LEASE_RENEW_INTERVAL_MS = 15_000


class MainWindow(QMainWindow):
    """One independent project workspace per desktop window."""

    _workspaceChangedFromWorker = pyqtSignal()
    _transitionCleanupFromWorker = pyqtSignal(str, str, int)

    def __init__(self):
        install_workspace_event_context()
        super().__init__()
        self._apply_window_title()
        self.resize(*config.DEFAULT_WINDOW_SIZE)
        self.setMinimumSize(*config.MIN_WINDOW_SIZE)

        self.sidebar: Sidebar | None = None
        self.topbar: TopBar | None = None
        self.stack: QStackedWidget | None = None
        self.router: Router | None = None
        self.toast_widget: Toast | None = None
        self._pending_sub_key: str | None = None

        # Window-local state. No process-wide "current project" exists.
        self.workspace = WorkspaceController()
        self.workspace.stateChanged.connect(self._dispatch_workspace_state)
        self.workspace.set_before_transition(self._before_workspace_transition)

        self.notifications = NotificationCenter(self)
        self._event_bridge: CoreEventBridge | None = None
        self._retired_bridges: list[CoreEventBridge] = []
        self._lease_timer = QTimer(self)
        self._lease_timer.setInterval(LEASE_RENEW_INTERVAL_MS)
        self._lease_timer.timeout.connect(self._renew_lease)

        self._workspaceChangedFromWorker.connect(self._sync_workspace_ui)
        self._transitionCleanupFromWorker.connect(self._cleanup_before_transition)

        self._build_ui()
        theme().changed.connect(self._on_theme_changed)
        self._apply_workspace_chrome()

        # Startup must stop at project entry; do not restore a business page.
        self.router.start()

    # ------------------------------------------------------------------
    # UI construction / rebuild
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = Sidebar()
        root.addWidget(self.sidebar)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)

        self.topbar = TopBar(center=self.notifications)
        right_lay.addWidget(self.topbar)

        self.stack = QStackedWidget()
        self.stack.setObjectName("ContentArea")
        right_lay.addWidget(self.stack, 1)
        root.addWidget(right, 1)

        self.router = Router(self.stack, self)
        self.router.register_many(build_factories(self))
        self.router.pageChanged.connect(self._on_page_changed)
        self.router.navigationBlocked.connect(self._on_navigation_blocked)

        self.sidebar.navigated.connect(self._on_nav_clicked)
        self.sidebar.subNavigated.connect(self._on_sub_nav_clicked)
        self.sidebar.switchProjectRequested.connect(self.show_project_switcher)
        self.sidebar.closeProjectRequested.connect(self.close_project)
        self.topbar.searchSubmitted.connect(self._on_search)
        self.topbar.closeRequested.connect(self.close_project)
        self.topbar.switchRequested.connect(self._on_switch_requested)

        self._pending_sub_key = None
        self.toast_widget = Toast(self)

    def _teardown_ui(self) -> None:
        if self.toast_widget is not None:
            self.toast_widget.setParent(None)
            self.toast_widget.deleteLater()
            self.toast_widget = None

        if self.router is not None:
            self.router.setParent(None)
            self.router.deleteLater()
            self.router = None

        central = self.takeCentralWidget()
        if central is not None:
            central.setParent(None)
            central.deleteLater()

        self.sidebar = None
        self.topbar = None
        self.stack = None

    def _on_theme_changed(self, _mode: str) -> None:
        self.rebuild_ui()

    def rebuild_for_theme(self) -> None:
        self.rebuild_ui()

    def _apply_window_title(self) -> None:
        self.setWindowTitle(f"{prefs.platform_name()} · AI 驱动智能安全运营平台")

    def rebuild_ui(self) -> None:
        page_key = self.router.current_page_key() if self.router else None
        tab = self._current_tab_index()
        expanded = self.sidebar.expanded_key() if self.sidebar else None
        sub_key = self._pending_sub_key

        self._teardown_ui()
        self._build_ui()
        self._apply_window_title()
        self._apply_workspace_chrome()

        if expanded and self.sidebar is not None:
            self.sidebar.set_expanded(expanded, True)
        if page_key:
            self.router.navigate(page_key, tab=tab)
        elif self.workspace.is_open:
            self.router.on_workspace_opened()
        else:
            self.router.start()
        if sub_key:
            self._pending_sub_key = sub_key
            self._on_page_changed(page_key or "")

    def _current_tab_index(self) -> int | None:
        if self.router is None:
            return None
        page = self.router.current_page()
        tabs = getattr(page, "tabs", None)
        if tabs is None:
            return None
        index = getattr(tabs, "current_index", None)
        return index() if callable(index) else None

    # ------------------------------------------------------------------
    # Public workspace API
    # ------------------------------------------------------------------
    def open_project(self, project_id: str, project_name: str = "") -> bool:
        result = self.workspace.open_project(project_id, project_name=project_name)
        return result.ok

    def switch_project(self, project_id: str, project_name: str = "") -> bool:
        """Explicit close-old -> open-new; failures stay on the entry page."""

        return self.open_project(project_id, project_name)

    def close_project(self) -> None:
        self.workspace.close_project("已关闭项目")

    def navigate(self, page_key: str, *, tab: int | None = None) -> bool:
        self._pending_sub_key = None
        if self.router is None:
            return False
        if page_key == Router.ENTRY_PAGE and self.workspace.is_open:
            self.close_project()
            return self.router.current_page_key() == Router.ENTRY_PAGE
        return self.router.navigate(page_key, tab=tab)

    def navigate_by_nav_key(self, nav_key: str, *, tab: int | None = None) -> bool:
        self._pending_sub_key = None
        if self.router is None:
            return False
        return self.router.navigate_by_nav_key(nav_key, tab=tab)

    def show_toast(self, text: str, *, icon: str = "info") -> None:
        if self.toast_widget is not None:
            self.toast_widget.show_message(text, icon=icon)

    def toggle_theme(self) -> None:
        theme().toggle()

    def show_project_switcher(self) -> None:
        """Open the window-local project switcher anchored at the sidebar card."""

        if self.topbar is None:
            return
        anchor = getattr(self.sidebar, "project_card", None) if self.sidebar else None
        self.topbar.show_project_menu(anchor)

    # ------------------------------------------------------------------
    # Workspace lifecycle wires
    # ------------------------------------------------------------------
    def _dispatch_workspace_state(self) -> None:
        if QThread.currentThread() is self.thread():
            self._sync_workspace_ui()
        else:
            self._workspaceChangedFromWorker.emit()

    def _before_workspace_transition(
        self, code: str, reason: str, generation: int
    ) -> None:
        if QThread.currentThread() is self.thread():
            self._cleanup_before_transition(code, reason, generation)
        else:
            self._transitionCleanupFromWorker.emit(code, reason, generation)

    def _cleanup_before_transition(
        self, _code: str = "", _reason: str = "", _generation: int = 0
    ) -> None:
        """Cancel this window's UI work before the old core scope is revoked."""

        self._stop_project_event_bridge()
        self._lease_timer.stop()
        for dialog in list(self.findChildren(QDialog)):
            try:
                dialog.reject()
                dialog.deleteLater()
            except Exception:  # noqa: BLE001 - already-closing dialogs are fine
                pass
        if self.router is not None:
            self.router.clear_pages()
        self.notifications.clear()
        self._pending_sub_key = None

    def _sync_workspace_ui(self) -> None:
        snapshot = self.workspace.snapshot()
        self._apply_workspace_chrome(snapshot)
        if snapshot.is_open:
            self.notifications.set_project(snapshot.project_id)
            self._start_project_event_bridge()
            if not self._lease_timer.isActive():
                self._lease_timer.start()
            if (
                self.router is not None
                and self.router.current_page_key() in (None, Router.ENTRY_PAGE)
            ):
                self.router.on_workspace_opened()
            return

        self._stop_project_event_bridge()
        self._lease_timer.stop()
        self.notifications.clear()
        if snapshot.state in (WorkspaceState.UNOPENED, WorkspaceState.INVALID):
            self._ensure_entry_visible(snapshot.reason)

    def _apply_workspace_chrome(
        self, snapshot: WorkspaceSnapshot | None = None
    ) -> None:
        snap = snapshot or self.workspace.snapshot()
        if self.sidebar is not None:
            self.sidebar.set_workspace(snap)
        if self.topbar is not None:
            self.topbar.set_workspace(snap)
            if self.router is not None and self.router.current_page_key():
                self._update_breadcrumb(self.router.current_page_key() or "")

    def _ensure_entry_visible(self, reason: str = "") -> None:
        if self.router is None:
            return
        if self.router.current_page_key() != Router.ENTRY_PAGE:
            self.router.navigate(Router.ENTRY_PAGE)
        page = self.router.current_page()
        notice = getattr(page, "set_workspace_notice", None)
        if callable(notice):
            notice(reason)
        if reason:
            self.show_toast(reason, icon="alert-triangle")

    def _renew_lease(self) -> None:
        if not self.workspace.is_open:
            self._lease_timer.stop()
            return
        with self.workspace.bind():
            self.workspace.renew_now()

    def _start_project_event_bridge(self) -> None:
        if self._event_bridge is not None or not self.workspace.is_open:
            return
        generation = self.workspace.generation
        client = self.workspace.current_rpc_client()
        if client is None:
            return
        bridge = CoreEventBridge(
            lambda: (
                client if self.workspace.is_generation_current(generation) else None
            ),
            self,
        )
        bridge.changed.connect(self._on_core_events)
        bridge.event_received.connect(self._on_project_event)
        bridge.stream_lost.connect(self._on_project_stream_lost)
        self._event_bridge = bridge
        bridge.start()

    def _stop_project_event_bridge(self) -> None:
        bridge, self._event_bridge = self._event_bridge, None
        if bridge is None:
            return
        try:
            bridge.changed.disconnect(self._on_core_events)
            bridge.event_received.disconnect(self._on_project_event)
            bridge.stream_lost.disconnect(self._on_project_stream_lost)
        except Exception:  # noqa: BLE001
            pass
        bridge.stop()
        self._retired_bridges.append(bridge)

    def _on_project_event(self, event) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._event_bridge:
            return
        snapshot = self.workspace.snapshot()
        if not snapshot.is_open:
            return
        event_project = str(getattr(event, "project_id", "") or "")
        if event_project and event_project != snapshot.project_id:
            return
        if (
            str(getattr(event, "type", "") or "") == "project_archived"
            and event_project == snapshot.project_id
        ):
            self.workspace.invalidate(
                "项目已归档，先在项目管理中恢复再重新打开",
                code=PROJECT_ARCHIVED,
            )
            return
        self.notifications.feed(event)

    def _on_project_stream_lost(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._event_bridge:
            return
        self.workspace.handle_core_stream_loss()

    # ------------------------------------------------------------------
    # Navigation / topbar
    # ------------------------------------------------------------------
    def _on_nav_clicked(self, nav_key: str, _page: str = "") -> None:
        self._pending_sub_key = None
        page_key = find_page_of(nav_key)
        if page_key:
            self.navigate(page_key)

    def _on_sub_nav_clicked(self, child_key: str, page_key: str, tab: int) -> None:
        self._pending_sub_key = child_key
        self.navigate(page_key, tab=tab)

    def _on_switch_requested(self, project_id: str, project_name: str) -> None:
        self.switch_project(project_id, project_name)

    def _on_navigation_blocked(self, _page_key: str, reason: str) -> None:
        self.show_toast(reason, icon="alert-triangle")

    def _on_page_changed(self, page_key: str) -> None:
        prefs.remember_page(page_key)
        if self.sidebar is None or self.topbar is None:
            return
        nav_key = find_nav_key_of_page(page_key)
        self.sidebar.set_active(nav_key, self._pending_sub_key)
        self._update_breadcrumb(page_key)

    def _update_breadcrumb(self, page_key: str) -> None:
        if self.topbar is None:
            return
        if self.workspace.is_open:
            group_title, item_title = breadcrumb(page_key)
        else:
            group_title, item_title = platform_breadcrumb(page_key)
        self.topbar.set_breadcrumb(group_title, item_title)

    def _on_core_events(self) -> None:
        sender = self.sender()
        if sender is not None and sender is not self._event_bridge:
            return
        if not self.workspace.is_open:
            return
        with self.workspace.bind():
            page = self.router.current_page() if self.router else None
            handler = getattr(page, "on_core_events", None)
            if callable(handler):
                handler()

    def _on_search(self, text: str) -> None:
        if not text.strip():
            return
        if not self.workspace.is_open:
            self.show_toast(
                "平台模式不跨项目检索业务内容，请先打开一个项目",
                icon="search",
            )
            return
        name = self.workspace.project_name or self.workspace.project_id
        self.show_toast(
            f"已限定在项目「{name}」中：请在对应业务模块内搜索「{text.strip()}」",
            icon="search",
        )

    # ------------------------------------------------------------------
    # Window shutdown
    # ------------------------------------------------------------------
    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._lease_timer.stop()
        self._stop_project_event_bridge()
        self.workspace.shutdown()
        super().closeEvent(event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self.toast_widget is not None:
            self.toast_widget._reposition()  # noqa: SLF001
