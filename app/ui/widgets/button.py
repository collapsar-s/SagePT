"""按钮体系 —— 全部通过 role 动态属性命中全局 QSS。"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QPushButton, QSizePolicy, QWidget

from ..theme import icons, tokens
from .base import IconLabel


class Button(QPushButton):
    """Design System 按钮。

    role: primary | default | ghost | soft | danger
    """

    def __init__(
        self,
        text: str = "",
        *,
        role: str = "default",
        icon: str | None = None,
        size: str = "md",
        parent: QWidget | None = None,
    ):
        super().__init__(text, parent)
        self.setProperty("role", role)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if size != "md":
            self.setProperty("size", size)
        self._icon_name = icon
        self._icon_color = self._default_icon_color(role)
        if icon:
            self.setIcon(icons.icon(icon, self._icon_color, 16))
            self.setIconSize(QSize(16, 16))

    @staticmethod
    def _default_icon_color(role: str) -> str:
        if role == "primary":
            return tokens.PALETTE["text_inverse"]
        if role == "danger":
            return tokens.PALETTE["text_inverse"]
        if role == "soft":
            return tokens.PALETTE["primary"]
        return tokens.PALETTE["text_secondary"]

    def set_icon(self, name: str, color: str | None = None) -> None:
        self._icon_name = name
        self._icon_color = color or self._default_icon_color(self.property("role") or "default")
        self.setIcon(icons.icon(name, self._icon_color, 16))
        self.setIconSize(QSize(16, 16))


def PrimaryButton(text: str = "", *, icon: str | None = None, size: str = "md", **kw) -> Button:
    return Button(text, role="primary", icon=icon, size=size, **kw)


def SecondaryButton(text: str = "", *, icon: str | None = None, size: str = "md", **kw) -> Button:
    return Button(text, role="default", icon=icon, size=size, **kw)


def GhostButton(text: str = "", *, icon: str | None = None, size: str = "md", **kw) -> Button:
    return Button(text, role="ghost", icon=icon, size=size, **kw)


def SoftButton(text: str = "", *, icon: str | None = None, size: str = "md", **kw) -> Button:
    return Button(text, role="soft", icon=icon, size=size, **kw)


def DangerButton(text: str = "", *, icon: str | None = None, size: str = "md", **kw) -> Button:
    return Button(text, role="danger", icon=icon, size=size, **kw)


class IconButton(QPushButton):
    """纯图标按钮（TopBar 通知 / 帮助 / 表格操作等）。"""

    def __init__(
        self,
        name: str,
        *,
        size: int = 32,
        icon_size: int = 18,
        color: str | None = None,
        hover_color: str | None = None,
        tooltip: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("IconButton")
        self._name = name
        self._size = size
        self._color = color or tokens.PALETTE["text_secondary"]
        self._hover_color = hover_color or tokens.PALETTE["text_primary"]
        self.setFixedSize(QSize(size, size))
        self.setIconSize(QSize(icon_size, icon_size))
        self.setIcon(icons.icon(name, self._color, icon_size))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)

    # ⚠️ 必须覆写：`#IconButton { min-height: 0 }`（QSS）是按掉基类
    #    `QPushButton` 的 32 点最小高用的，但它同时会让 `setFixedSize()` 的
    #    最小高失效 —— 布局于是退回样式算出的 sizeHint 高度，图标按钮被压成
    #    扁条（实测关闭叉 28×28 → 28×17）。把 sizeHint 也钉成请求的正方尺寸，
    #    布局才拿得到正确高度（2026-10-04 红框截图诊断实测）。
    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._size, self._size)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._size, self._size)

    def enterEvent(self, event):  # noqa: N802
        self.setIcon(icons.icon(self._name, self._hover_color, self.iconSize().width()))
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self.setIcon(icons.icon(self._name, self._color, self.iconSize().width()))
        super().leaveEvent(event)


class LinkButton(QPushButton):
    """文字链接式按钮（卡片右上角"更多 >"）。"""

    def __init__(
        self,
        text: str,
        *,
        icon: str | None = None,
        color: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(text, parent)
        self.setObjectName("CardLink")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFlat(True)
        self.setStyleSheet("border: none; background: transparent; padding: 0; min-height: 0;")
        if icon:
            self.setIcon(icons.icon(icon, color or tokens.PALETTE["text_tertiary"], 14))
            self.setIconSize(QSize(14, 14))


def connect_click(widget: QPushButton, handler: Callable[[], None]) -> None:
    widget.clicked.connect(lambda _=False: handler())


__all__ = [
    "Button",
    "PrimaryButton",
    "SecondaryButton",
    "GhostButton",
    "SoftButton",
    "DangerButton",
    "IconButton",
    "LinkButton",
    "connect_click",
]
