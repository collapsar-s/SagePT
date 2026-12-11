"""Sidebar —— 固定宽度的一级分组 + 二级导航 + 底部系统状态。"""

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
from ..navigation import NAV_GROUPS
from ..theme import tokens
from ..widgets.base import ElidedLabel, IconLabel, stretch_spacer


# ---------------------------------------------------------------------
# 导航行
# ---------------------------------------------------------------------
class NavRow(QFrame):
    """可点击的导航行（二级 / 三级共用）。"""

    activated = pyqtSignal(str)

    def __init__(
        self,
        key: str,
        title: str,
        *,
        icon: str | None = None,
        level: int = 2,
        height: int | None = None,
        has_children: bool = False,
        expanded: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.nav_key = key
        self._level = level
        self._icon_name = icon
        self._active = False
        self._has_children = has_children
        self._expanded = expanded

        self.setObjectName("NavItem" if level == 2 else "NavChild")
        self.setProperty("active", "false")
        self.setFixedHeight(height or (tokens.CONTROL["nav_item"] if level == 2 else 28))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        left = 10 if level == 2 else 30
        lay = QHBoxLayout(self)
        lay.setContentsMargins(left, 0, 8 if has_children else 10, 0)
        lay.setSpacing(9 if level == 2 else 0)

        self._icon: IconLabel | None = None
        if icon:
            self._icon = IconLabel(icon, tokens.PALETTE["text_secondary"], 16)
            lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._label = QLabel(title)
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self._label, 1, Qt.AlignmentFlag.AlignVCenter)

        self._chevron: IconLabel | None = None
        if has_children:
            self._chevron = IconLabel("chevron-down" if expanded else "chevron-right",
                                      tokens.PALETTE["text_tertiary"], 14)
            lay.addWidget(self._chevron, 0, Qt.AlignmentFlag.AlignVCenter)

    # -----------------------------------------------------------------
    def set_active(self, active: bool) -> None:
        if self._active == active:
            return
        self._active = active
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self._sync_icon()

    def set_expanded(self, expanded: bool) -> None:
        if self._expanded == expanded:
            return
        self._expanded = expanded
        if self._chevron:
            self._chevron.set_icon(
                "chevron-down" if expanded else "chevron-right",
                tokens.PALETTE["text_tertiary"],
            )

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

    # -----------------------------------------------------------------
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
# Sidebar
# ---------------------------------------------------------------------
class Sidebar(QFrame):
    """SagePT 主导航。"""

    #: 二级导航被点击 —— (nav_key, page_key)
    navigated = pyqtSignal(str, str)
    #: 三级导航被点击 —— (child_key, page_key, tab_index)
    subNavigated = pyqtSignal(str, str, int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(config.SIDEBAR_WIDTH)

        self._rows: dict[str, NavRow] = {}
        self._children: dict[str, list[NavRow]] = {}
        self._child_containers: dict[str, QWidget] = {}
        self._active_nav_key: str | None = None
        self._active_sub_key: str | None = None
        self._expanded_key: str | None = None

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

        # 平台名称（★ 2026-10-13 接真）：读客户端偏好，**不写死** ——
        # 系统设置 → 基础设置改完会重建整棵界面，这里随之刷新。
        # 出厂名兜底在 `prefs.platform_name()` 里（默认逐字等于 config.APP_NAME）。
        title = QLabel(prefs.platform_name())
        title.setObjectName("SidebarLogoText")
        lay.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        return header

    # -----------------------------------------------------------------
    def _build_nav(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setObjectName("SidebarNav")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(10, 8, 10, 12)
        lay.setSpacing(2)

        for group in NAV_GROUPS:
            lay.addWidget(self._build_group_label(group["title"], group["icon"]))
            for item in group["items"]:
                children = item.get("children") or []
                row = NavRow(
                    item["key"],
                    item["title"],
                    icon=item["icon"],
                    level=2,
                    has_children=bool(children),
                    expanded=False,
                )
                row.activated.connect(self._on_row_activated)
                self._rows[item["key"]] = row
                lay.addWidget(row)

                if children:
                    child_box = QWidget()
                    child_lay = QVBoxLayout(child_box)
                    child_lay.setContentsMargins(0, 2, 0, 2)
                    child_lay.setSpacing(1)
                    rows: list[NavRow] = []
                    for child in children:
                        child_row = NavRow(
                            child["key"], child["title"], level=3, height=28
                        )
                        child_row.activated.connect(self._on_child_activated)
                        child_lay.addWidget(child_row)
                        rows.append(child_row)
                    child_box.setVisible(False)
                    self._children[item["key"]] = rows
                    self._child_containers[item["key"]] = child_box
                    lay.addWidget(child_box)

            lay.addSpacing(10)

        lay.addStretch(1)
        scroll.setWidget(container)
        return scroll

    @staticmethod
    def _build_group_label(title: str, icon: str) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(10, 12, 10, 5)
        lay.setSpacing(7)
        lay.addWidget(IconLabel(icon, tokens.PALETTE["text_tertiary"], 14), 0,
                      Qt.AlignmentFlag.AlignVCenter)
        label = QLabel(title)
        label.setObjectName("NavGroupLabel")
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        return box

    # -----------------------------------------------------------------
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
        # ⚠️ 两个默认值都必须是"不健康 / 如实说明"，不能是"健康 / 一切正常" ——
        #    核心没连时 `runtime` 是**空字典**（`NotConnectedProvider` 不提供业务数据），
        #    原先 `get("healthy", True)` + `get("text", "系统运行正常")` 会把"取不到"
        #    说成"一切正常"：主区盖着「核心未连接」，左下角却亮绿灯说「系统运行正常」，
        #    同一屏自相矛盾（2026-10-02 真机暴露，已修）。
        #    "不知道" ≠ "正常" —— 与空态文案两分（`backend.empty_state_notice`）同一口径。
        color = tokens.PALETTE["success"] if runtime.get("healthy", False) else tokens.PALETTE["danger"]
        dot.setStyleSheet(f"background: {color}; border-radius: 3px;")
        status_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)

        text = ElidedLabel(runtime.get("text", CORE_OFFLINE_TITLE))
        text.setObjectName("SidebarFooterStatus")
        status_lay.addWidget(text, 1, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(status_row)

        # 版本号会变长、核心地址会变长，这一行迟早会放不下 ——
        # 用"能省略会省略"的标签，而不是等它被硬裁掉半句才发现。
        # 完整内容挂在悬停提示上。
        hint = ElidedLabel(runtime.get("hint", ""))
        hint.setObjectName("SidebarFooterHint")
        lay.addWidget(hint)
        return footer

    # -----------------------------------------------------------------
    # 交互
    # -----------------------------------------------------------------
    def _on_row_activated(self, nav_key: str) -> None:
        children = self._children.get(nav_key)
        if children:
            if self._expanded_key == nav_key:
                self._set_expanded(nav_key, False)
            else:
                self._set_expanded(nav_key, True)
        self.navigated.emit(nav_key, "")

    def _on_child_activated(self, child_key: str) -> None:
        for parent_key, rows in self._children.items():
            for row in rows:
                if row.nav_key == child_key:
                    page = self._child_page(parent_key, child_key)
                    if page:
                        self.subNavigated.emit(
                            child_key, page, self._child_tab(parent_key, child_key)
                        )
                    return

    def _child_page(self, parent_key: str, child_key: str) -> str | None:
        for group in NAV_GROUPS:
            for item in group["items"]:
                if item["key"] != parent_key:
                    continue
                for child in item.get("children", []) or []:
                    if child["key"] == child_key:
                        return child["page"]
        return None

    def _child_tab(self, parent_key: str, child_key: str) -> int:
        for group in NAV_GROUPS:
            for item in group["items"]:
                if item["key"] != parent_key:
                    continue
                for child in item.get("children", []) or []:
                    if child["key"] == child_key:
                        return int(child.get("tab", 0))
        return 0

    def _set_expanded(self, nav_key: str, expanded: bool) -> None:
        if expanded:
            if self._expanded_key and self._expanded_key != nav_key:
                self._collapse(self._expanded_key)
            box = self._child_containers.get(nav_key)
            row = self._rows.get(nav_key)
            if box:
                box.setVisible(True)
            if row:
                row.set_expanded(True)
            self._expanded_key = nav_key
        else:
            self._collapse(nav_key)

    def _collapse(self, nav_key: str) -> None:
        box = self._child_containers.get(nav_key)
        row = self._rows.get(nav_key)
        if box:
            box.setVisible(False)
        if row:
            row.set_expanded(False)
        if self._expanded_key == nav_key:
            self._expanded_key = None

    # -----------------------------------------------------------------
    # 折叠 / 展开（对外接口）
    # -----------------------------------------------------------------
    def expanded_key(self) -> str | None:
        """当前展开的二级项 key（未展开时为 None）。

        主题切换要重建整棵界面，靠它在重建后还原展开状态 ——
        否则用户每次换主题都会发现侧边栏自己收起来了。
        """
        return self._expanded_key

    def set_expanded(self, nav_key: str, expanded: bool = True) -> None:
        """展开 / 收起指定的二级项。"""
        self._set_expanded(nav_key, expanded)

    # -----------------------------------------------------------------
    # 高亮同步
    # -----------------------------------------------------------------
    def set_active(self, nav_key: str | None, sub_key: str | None = None) -> None:
        """由路由层调用，同步当前高亮项。"""
        if nav_key == self._active_nav_key and sub_key == self._active_sub_key:
            return
        self._active_nav_key = nav_key
        self._active_sub_key = sub_key

        for key, row in self._rows.items():
            row.set_active(key == nav_key and sub_key is None)

        for _parent, rows in self._children.items():
            for row in rows:
                row.set_active(row.nav_key == sub_key)

        # 若命中的是三级项，自动展开其父级
        if sub_key:
            for parent_key, rows in self._children.items():
                if any(r.nav_key == sub_key for r in rows):
                    self._set_expanded(parent_key, True)
                    break
