"""TopBar: 分层面包屑、项目内搜索与平台/项目视图状态。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QWidget

from ...core import config
from ...services import services
from ...services.workspace import WorkspaceSnapshot, WorkspaceState
from ..theme import tokens
from ..widgets.base import IconLabel, stretch_spacer
from ..widgets.button import IconButton, SecondaryButton
from ..widgets.inputs import SearchBox
from ..theme import theme

if TYPE_CHECKING:
    from ..notifications import NotificationCenter


class NotificationButton(QWidget):
    """通知铃铛 + 未读角标。"""

    def __init__(self, count: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(34, 34)

        self._button = IconButton("bell", size=32, icon_size=18, tooltip="通知")
        self._button.setParent(self)
        self._button.move(1, 1)

        self._badge = QLabel(str(count))
        self._badge.setObjectName("NotificationDot")
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.setFixedHeight(15)
        self._badge.setMinimumWidth(15)
        self._badge.setParent(self)
        self._badge.setVisible(count > 0)
        self._badge.adjustSize()
        self._badge.move(34 - self._badge.width() - 1, 0)

    def button(self) -> IconButton:
        return self._button

    def set_count(self, count: int) -> None:
        self._badge.setText(str(count))
        self._badge.adjustSize()
        self._badge.move(34 - self._badge.width() - 1, 0)
        self._badge.setVisible(count > 0)


class TopBar(QFrame):
    """顶部栏。"""

    searchSubmitted = pyqtSignal(str)
    switchRequested = pyqtSignal(str, str)  # project_id, display name
    closeRequested = pyqtSignal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        center: "NotificationCenter | None" = None,
    ):
        super().__init__(parent)
        self.setObjectName("TopBar")
        self.setFixedHeight(config.TOPBAR_HEIGHT)
        self._center = center
        self._project_id = ""
        self._project_name = ""
        self._mode = "platform"

        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 0, 20, 0)
        lay.setSpacing(0)

        crumb = QWidget()
        crumb_lay = QHBoxLayout(crumb)
        crumb_lay.setContentsMargins(0, 0, 0, 0)
        crumb_lay.setSpacing(6)
        self._crumb_root = QLabel("平台")
        self._crumb_root.setObjectName("BreadcrumbRoot")
        sep = QLabel("/")
        sep.setObjectName("BreadcrumbSep")
        self._crumb_current = QLabel("项目中心")
        self._crumb_current.setObjectName("BreadcrumbCurrent")
        crumb_lay.addWidget(self._crumb_root)
        crumb_lay.addWidget(sep)
        crumb_lay.addWidget(self._crumb_current)
        crumb_lay.addStretch(1)
        lay.addWidget(crumb, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(stretch_spacer())

        self.search = SearchBox("在当前项目中搜索...", width=320, height=34)
        self.search.submitted.connect(self.searchSubmitted.emit)
        lay.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(stretch_spacer())

        self.context_badge = QFrame()
        self.context_badge.setObjectName("PlatformBadge")
        badge_lay = QHBoxLayout(self.context_badge)
        badge_lay.setContentsMargins(10, 0, 10, 0)
        badge_lay.setSpacing(6)
        badge_lay.addWidget(IconLabel("layers", tokens.PALETTE["text_secondary"], 14))
        badge_text = QLabel("平台级视图")
        badge_text.setObjectName("PlatformBadgeText")
        badge_lay.addWidget(badge_text)
        self.context_badge.setFixedHeight(29)
        lay.addWidget(self.context_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(8)

        self.theme_button = IconButton(
            self._theme_icon(),
            size=32,
            icon_size=18,
            tooltip=self._theme_tooltip(),
        )
        self.theme_button.clicked.connect(self._on_toggle_theme)
        lay.addWidget(self.theme_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.notifications = NotificationButton(
            center.unread() if center is not None else 0
        )
        self.notifications.button().clicked.connect(self._show_notifications)
        lay.addWidget(self.notifications, 0, Qt.AlignmentFlag.AlignVCenter)
        if center is not None:
            center.changed.connect(self._refresh_notifications)

        help_btn = IconButton("help", size=32, icon_size=18, tooltip="帮助")
        help_btn.clicked.connect(lambda: self._show_help_menu(help_btn))
        lay.addWidget(help_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        # 兼容属性：不再加入可见布局，避免旧代码访问时抛异常。
        self.project_box = QWidget(self)
        self.project_box.hide()
        self.project_label = QLabel("", self.project_box)
        self.project_state = QLabel("", self.project_box)
        self.switch_button = SecondaryButton("切换项目", icon="repeat", size="sm")
        self.switch_button.hide()
        self.close_button = SecondaryButton("关闭", size="sm")
        self.close_button.hide()

        self._apply_mode()

    # ------------------------------------------------------------------
    @staticmethod
    def _theme_icon() -> str:
        return "sun" if theme().is_dark() else "moon"

    @staticmethod
    def _theme_tooltip() -> str:
        return "切换到浅色主题" if theme().is_dark() else "切换到深色主题"

    def _on_toggle_theme(self) -> None:
        theme().toggle()

    # ------------------------------------------------------------------
    def set_breadcrumb(self, group_title: str, item_title: str) -> None:
        self._crumb_root.setText(group_title)
        self._crumb_current.setText(item_title)

    def breadcrumb_text(self) -> tuple[str, str]:
        return self._crumb_root.text(), self._crumb_current.text()

    def set_workspace(self, snapshot: WorkspaceSnapshot) -> None:
        self._mode = "project" if snapshot.is_open else "platform"
        if snapshot.is_open:
            self._project_id = snapshot.project_id
            self._project_name = snapshot.project_name
            self.project_label.setText(snapshot.project_name or snapshot.project_id)
            self.project_label.setToolTip(
                f"{snapshot.project_name}（{snapshot.project_id}）"
            )
            self.project_state.setText(snapshot.state_label)
        else:
            self._project_id = ""
            self._project_name = ""
            self.project_label.setText("")
            self.project_state.setText(
                snapshot.state_label
                if snapshot.state in (WorkspaceState.OPENING, WorkspaceState.CLOSING)
                else ""
            )
        self._apply_mode()

    def _apply_mode(self) -> None:
        is_project = self._mode == "project"
        self.search.setVisible(is_project)
        self.context_badge.setVisible(not is_project)
        self.project_box.setVisible(False)
        self.switch_button.setVisible(False)
        self.close_button.setVisible(False)
        self.search.set_placeholder("在当前项目中搜索...")

    def is_project_mode(self) -> bool:
        return self._mode == "project"

    def set_project(self, name: str, project_id: str = "") -> None:
        """Compatibility view update; project identity remains window-local."""

        if name:
            self._project_id = project_id or self._project_id
            self._project_name = name
            self.project_label.setText(name)
        else:
            self._project_id = ""
            self._project_name = ""
            self.project_label.setText("")

    def reload_projects(self) -> None:
        """Project switcher loads live metadata on demand; nothing to cache."""

    # ------------------------------------------------------------------
    def show_project_menu(self, anchor: QWidget | None = None) -> None:
        workspace = getattr(self.window(), "workspace", None)
        if workspace is None or not workspace.is_open:
            return
        current_id = workspace.project_id
        with workspace.bind():
            rows = services.project.list(status="")
        candidates = [
            row
            for row in rows
            if row.get("id")
            and row.get("id") != current_id
            and row.get("status") != "已归档"
        ]
        menu = QMenu(self)
        if not candidates:
            action = menu.addAction("暂无可切换的其他项目")
            action.setEnabled(False)
        else:
            actions: list[tuple[object, str, str]] = []
            for row in candidates:
                action = menu.addAction(str(row.get("name") or row["id"]))
                actions.append((action, str(row["id"]), str(row.get("name") or "")))

            def _choose(chosen):
                for action, project_id, name in actions:
                    if chosen is action:
                        self.switchRequested.emit(project_id, name)
                        return

            menu.triggered.connect(_choose)
        target = anchor or self
        menu.exec(target.mapToGlobal(QPoint(0, target.height() + 6)))

    # 兼容旧入口
    def _show_project_menu(self) -> None:
        self.show_project_menu(self)

    # ------------------------------------------------------------------
    def _refresh_notifications(self) -> None:
        if self._center is not None:
            self.notifications.set_count(self._center.unread())

    def _show_notifications(self) -> None:
        menu = QMenu(self)
        items = self._center.items() if self._center is not None else []
        if not items:
            head = menu.addAction("暂无通知")
            head.setEnabled(False)
            why = menu.addAction(
                "    当前项目的任务完成 / 失败、审计降级等事件会出现在这里"
            )
            why.setEnabled(False)
        for item in items:
            action = menu.addAction(f"{item['title']}    {item['time']}")
            action.triggered.connect(
                lambda _checked=False, page=item["page_key"]: self._goto(page)
            )
            detail = menu.addAction(f"    {item['text']}")
            detail.setEnabled(False)
            menu.addSeparator()
        menu.exec(self.notifications.button().mapToGlobal(QPoint(0, 34)))
        if self._center is not None:
            self._center.mark_all_read()

    def _goto(self, page_key: str) -> None:
        go = getattr(self.window(), "navigate", None)
        if callable(go):
            go(page_key)

    def _show_help_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("使用文档")
        menu.addAction("快捷键")
        menu.addAction("问题反馈")
        menu.addSeparator()
        menu.addAction("关于 SagePT")
        menu.exec(anchor.mapToGlobal(QPoint(0, 34)))
