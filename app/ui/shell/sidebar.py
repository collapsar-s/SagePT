"""Sidebar —— 随当前窗口项目上下文切换的平台/项目分层导航。"""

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

from ...core import config, prefs
from ...infrastructure.providers.backend import CORE_OFFLINE_TITLE
from ...services import services
from ...services.workspace import WorkspaceSnapshot
from ..navigation import PLATFORM_NAV_GROUPS, PROJECT_NAV_GROUPS
from ..theme import tokens
from ..widgets.base import ElidedLabel, IconLabel, stretch_spacer


# ---------------------------------------------------------------------
# 导航行
# ---------------------------------------------------------------------
class NavRow(QFrame):
    """可点击的导航行。"""

    activated = pyqtSignal(str)

    def __init__(
        self,
        key: str,
        title: str,
        *,
        icon: str | None = None,
        level: int = 2,
        height: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.nav_key = key
        self._title = title
        self._icon_name = icon
        self._active = False

        self.setObjectName("NavItem" if level == 2 else "NavChild")
        self.setProperty("active", "false")
        self.setFixedHeight(height or tokens.CONTROL["nav_item"])
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(9)

        self._icon: IconLabel | None = None
        if icon:
            self._icon = IconLabel(icon, tokens.PALETTE["text_secondary"], 16)
            lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._label = QLabel(title)
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._label, 1, Qt.AlignmentFlag.AlignVCenter)

    def title(self) -> str:
        return self._title

    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self._sync_icon()

    def _sync_icon(self) -> None:
        if not self._icon or not self._icon_name:
            return
        if self._active:
            color = tokens.PALETTE["primary"]
        elif self.underMouse():
            color = tokens.PALETTE["text_primary"]
        else:
            color = tokens.PALETTE["text_secondary"]
        self._icon.set_color(color)

    def enterEvent(self, event):  # noqa: N802
        self._sync_icon()
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._sync_icon()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self.nav_key)
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------
# 上下文卡片
# ---------------------------------------------------------------------
class ScopeSummary(QFrame):
    """平台模式上下文提示。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ScopeSummary")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 11, 12, 11)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        top.addWidget(IconLabel("layers", tokens.PALETTE["primary"], 15))
        title = QLabel("平台模式 · 未进入项目")
        title.setObjectName("ScopeSummaryTitle")
        top.addWidget(title, 1)
        lay.addLayout(top)

        note = QLabel("管理项目目录与跨项目的平台配置")
        note.setObjectName("ScopeSummaryNote")
        note.setWordWrap(True)
        lay.addWidget(note)


class SidebarGuide(QFrame):
    """平台模式说明：项目能力在打开项目后出现。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SidebarGuide")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(IconLabel("lock", tokens.PALETTE["text_secondary"], 15))
        title = QLabel("项目功能在哪里？")
        title.setObjectName("SidebarGuideTitle")
        head.addWidget(title, 1)
        lay.addLayout(head)

        body = QLabel(
            "打开一个项目后，导航会进入该项目专属的工作空间；项目数据不会在平台入口展示。"
        )
        body.setObjectName("SidebarGuideText")
        body.setWordWrap(True)
        lay.addWidget(body)


class CurrentProjectCard(QFrame):
    """项目模式当前项目卡（名称与状态均来自 WorkspaceSnapshot）。"""

    clicked = pyqtSignal()

    def __init__(self, snapshot: WorkspaceSnapshot | None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("CurrentProjectCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._snapshot = snapshot

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(9)

        self._avatar = QLabel("项")
        self._avatar.setObjectName("ProjectAvatar")
        self._avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._avatar.setFixedSize(32, 32)
        lay.addWidget(self._avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(1)
        kicker = QLabel("当前项目")
        kicker.setObjectName("ProjectSwitchKicker")
        copy.addWidget(kicker)
        self._name = ElidedLabel("")
        self._name.setObjectName("ProjectSwitchName")
        copy.addWidget(self._name)
        state_row = QWidget()
        state_lay = QHBoxLayout(state_row)
        state_lay.setContentsMargins(0, 0, 0, 0)
        state_lay.setSpacing(4)
        dot = QLabel()
        dot.setObjectName("ProjectSwitchDot")
        dot.setFixedSize(5, 5)
        state_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._state = QLabel("")
        self._state.setObjectName("ProjectSwitchState")
        state_lay.addWidget(self._state, 1)
        copy.addWidget(state_row)
        lay.addLayout(copy, 1)

        chevron = IconLabel("chevron-down", tokens.PALETTE["text_tertiary"], 14)
        lay.addWidget(chevron, 0, Qt.AlignmentFlag.AlignVCenter)

        self.set_snapshot(snapshot)

    def set_snapshot(self, snapshot: WorkspaceSnapshot | None) -> None:
        self._snapshot = snapshot
        if snapshot is None or not snapshot.is_open:
            self._name.setText("未进入项目")
            self._state.setText("")
            self.setToolTip("")
            return
        name = snapshot.project_name or snapshot.project_id
        self._name.setText(name)
        self._name.setToolTip(f"{snapshot.project_name}（{snapshot.project_id}）")
        self._avatar.setText((name or "项")[:1])
        state = snapshot.state_label or "已打开"
        self._state.setText(f"{state} · 切换项目")
        self.setToolTip(f"当前项目：{name} · {state}")

    def project_name(self) -> str:
        snapshot = self._snapshot
        if snapshot is None or not snapshot.is_open:
            return ""
        return snapshot.project_name or snapshot.project_id

    def state_text(self) -> str:
        return self._state.text()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------
class Sidebar(QFrame):
    """SagePT 主导航：平台模式 / 项目模式两套互斥视图。"""

    navigated = pyqtSignal(str, str)
    subNavigated = pyqtSignal(str, str, int)
    switchProjectRequested = pyqtSignal()
    closeProjectRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(config.SIDEBAR_WIDTH)

        self._rows: dict[str, NavRow] = {}
        self._nav_pages: dict[str, str] = {}
        self._group_titles: list[str] = []
        self._active_nav_key: str | None = None
        self._active_sub_key: str | None = None
        self._mode = "platform"
        self._snapshot: WorkspaceSnapshot | None = None
        self.project_card: CurrentProjectCard | None = None
        self._nav_lay: QVBoxLayout | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        root.addWidget(self._build_header())
        root.addWidget(self._build_nav(), 1)
        root.addWidget(self._build_footer())

    # -----------------------------------------------------------------
    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("SidebarHeader")
        header.setFixedHeight(config.TOPBAR_HEIGHT)

        lay = QHBoxLayout(header)
        lay.setContentsMargins(16, 0, 16, 0)
        lay.setSpacing(9)

        logo = QFrame()
        logo.setFixedSize(28, 28)
        logo.setStyleSheet(
            f"background: {tokens.PALETTE['primary']};"
            f" border-radius: {tokens.RADIUS['lg']}px;"
        )
        logo_lay = QHBoxLayout(logo)
        logo_lay.setContentsMargins(0, 0, 0, 0)
        logo_lay.addWidget(
            IconLabel("shield-check", tokens.PALETTE["text_inverse"], 17),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        lay.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)

        title = QLabel(prefs.platform_name())
        title.setObjectName("SidebarLogoText")
        lay.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        return header

    def _build_nav(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("SidebarNav")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        self._nav_lay = QVBoxLayout(container)
        self._nav_lay.setContentsMargins(10, 8, 10, 12)
        self._nav_lay.setSpacing(2)

        scroll.setWidget(container)
        self._render_nav()
        return scroll

    @staticmethod
    def _build_group_label(title: str, icon: str) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(10, 12, 10, 5)
        lay.setSpacing(7)
        lay.addWidget(
            IconLabel(icon, tokens.PALETTE["text_tertiary"], 14),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        label = QLabel(title)
        label.setObjectName("NavGroupLabel")
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        return box

    def _clear_nav(self) -> None:
        self._rows.clear()
        self._nav_pages.clear()
        self._group_titles.clear()
        self.project_card = None
        if self._nav_lay is None:
            return
        while self._nav_lay.count():
            item = self._nav_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _render_nav(self) -> None:
        self._clear_nav()
        if self._nav_lay is None:
            return

        if self._mode == "platform":
            self._nav_lay.addWidget(ScopeSummary())
            for group in PLATFORM_NAV_GROUPS:
                self._group_titles.append(group["title"])
                self._nav_lay.addWidget(
                    self._build_group_label(group["title"], group["icon"])
                )
                for item in group["items"]:
                    self._add_row(item)
            self._nav_lay.addSpacing(14)
            self._nav_lay.addWidget(SidebarGuide())
            self._nav_lay.addStretch(1)
        else:
            self.project_card = CurrentProjectCard(self._snapshot)
            self.project_card.clicked.connect(self.switchProjectRequested.emit)
            self._nav_lay.addWidget(self.project_card)
            for group in PROJECT_NAV_GROUPS:
                if group["key"] == "system":
                    separator = QFrame()
                    separator.setObjectName("NavSeparator")
                    separator.setFixedHeight(1)
                    self._nav_lay.addSpacing(10)
                    self._nav_lay.addWidget(separator)
                self._group_titles.append(group["title"])
                self._nav_lay.addWidget(
                    self._build_group_label(group["title"], group["icon"])
                )
                for item in group["items"]:
                    self._add_row(item)
            self._nav_lay.addStretch(1)

        self._sync_active()

    def _add_row(self, item: dict) -> None:
        row = NavRow(
            item["key"],
            item["title"],
            icon=item["icon"],
            level=2,
        )
        row.activated.connect(self._on_row_activated)
        self._rows[item["key"]] = row
        self._nav_pages[item["key"]] = str(item.get("page") or "")
        if self._nav_lay is not None:
            self._nav_lay.addWidget(row)

    def _build_footer(self) -> QWidget:
        runtime = services.dashboard.runtime()

        footer = QWidget()
        footer.setObjectName("SidebarFooter")
        lay = QVBoxLayout(footer)
        lay.setContentsMargins(16, 12, 16, 14)
        lay.setSpacing(5)

        status_row = QWidget()
        status_lay = QHBoxLayout(status_row)
        status_lay.setContentsMargins(0, 0, 0, 0)
        status_lay.setSpacing(7)

        dot = QLabel()
        dot.setFixedSize(7, 7)
        color = (
            tokens.PALETTE["success"]
            if runtime.get("healthy", False)
            else tokens.PALETTE["danger"]
        )
        dot.setStyleSheet(f"background: {color}; border-radius: 3px;")
        status_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

        text = ElidedLabel(runtime.get("text", CORE_OFFLINE_TITLE))
        text.setObjectName("SidebarFooterStatus")
        status_lay.addWidget(text, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(status_row)

        hint = ElidedLabel(runtime.get("hint", ""))
        hint.setObjectName("SidebarFooterHint")
        lay.addWidget(hint)
        return footer

    # -----------------------------------------------------------------
    # 交互
    # -----------------------------------------------------------------
    def _on_row_activated(self, nav_key: str) -> None:
        if self._mode == "project" and nav_key == "project_management":
            self.closeProjectRequested.emit()
            return
        self.navigated.emit(nav_key, self._nav_pages.get(nav_key, ""))

    def _on_child_activated(self, child_key: str) -> None:
        del child_key

    # -----------------------------------------------------------------
    # 上下文切换
    # -----------------------------------------------------------------
    def set_workspace(self, snapshot: WorkspaceSnapshot) -> None:
        """跟随当前窗口的 WorkspaceSnapshot 切换导航与项目卡。"""

        mode = "project" if snapshot.is_open else "platform"
        changed = mode != self._mode
        self._snapshot = snapshot
        self._mode = mode
        if changed:
            self._render_nav()
        elif mode == "project" and self.project_card is not None:
            self.project_card.set_snapshot(snapshot)

    def set_workspace_open(self, is_open: bool) -> None:
        """兼容入口：仅切模式；正常路径由 set_workspace(snapshot) 提供身份。"""

        mode = "project" if is_open else "platform"
        if mode == self._mode:
            return
        self._mode = mode
        if not is_open:
            self._snapshot = None
        self._render_nav()

    def workspace_open(self) -> bool:
        return self._mode == "project"

    def mode(self) -> str:
        return self._mode

    def visible_nav_keys(self) -> list[str]:
        return list(self._rows.keys())

    def group_titles(self) -> list[str]:
        return list(self._group_titles)

    def active_nav_key(self) -> str | None:
        return self._active_nav_key

    def nav_row(self, nav_key: str) -> NavRow | None:
        return self._rows.get(nav_key)

    def project_name(self) -> str:
        if self.project_card is None:
            return ""
        return self.project_card.project_name()

    # 兼容旧调用
    def set_expanded(self, nav_key: str, expanded: bool = True) -> None:
        del nav_key, expanded

    def expanded_key(self) -> str | None:
        return None

    # -----------------------------------------------------------------
    # 高亮同步
    # -----------------------------------------------------------------
    def _sync_active(self) -> None:
        for key, row in self._rows.items():
            row.set_active(key == self._active_nav_key)

    def set_active(self, nav_key: str | None, sub_key: str | None = None) -> None:
        """由路由层调用，同步当前高亮项。"""

        self._active_nav_key = nav_key
        self._active_sub_key = sub_key
        self._sync_active()
