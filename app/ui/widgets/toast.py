"""轻量提示条（右下/底部浮动消息）。

用于在没有真实后端时，对用户的交互给出诚实的反馈，而不是静默无响应。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QTimer, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from ..theme import tokens
from .base import IconLabel


class Toast(QFrame):
    """浮动提示条。挂在主窗口上，自动定位到底部居中。"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 9, 16, 9)
        lay.setSpacing(8)
        # 提示条常驻在主窗口上、不随主题重建，因此颜色在每次 show_message()
        # 时重新读取令牌（自愈），而不是只在构造时取一次。
        self._icon_name = "info"
        self._icon = IconLabel(self._icon_name, tokens.PALETTE["text_inverse"], 15)
        lay.addWidget(self._icon)
        self._label = QLabel("")
        lay.addWidget(self._label)
        self._apply_colors()

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        self.hide()

    def _apply_colors(self) -> None:
        """每次显示前重读令牌，保证主题切换后提示条颜色跟着变。

        ⚠️ 框的底色**必须在这里自己给**（tooltip_bg 深色底 + tooltip_fg 白字，
        与悬停提示同一对语义令牌）：QSS 里**没有** `#Toast` 规则 ——
        没有底色的 QFrame 是透明的，白字打在浅色主题的窗口上
        = 提示条整个隐身（2026-10-06 真机验收抓到：点「保存 / 试运行 / 运行」
        的守卫提示其实都在弹，只是看不见 —— 使用者看到的就是"按了没反应"）。
        """
        fg = tokens.PALETTE["tooltip_fg"]
        self.setStyleSheet(
            f"#Toast {{ background-color: {tokens.PALETTE['tooltip_bg']};"
            " border-radius: 10px; }"
        )
        self._icon.set_icon(self._icon_name, fg)
        self._label.setStyleSheet(
            f"color: {fg}; font-size: {tokens.FONT_SIZE['caption']}px;"
        )

    def show_message(self, text: str, *, icon: str = "info", duration: int = 2600) -> None:
        self._label.setText(text)
        self._icon_name = icon
        self._apply_colors()
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self._timer.start(duration)

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if not parent:
            return
        x = (parent.width() - self.width()) // 2
        y = parent.height() - self.height() - 28
        self.move(QPoint(x, y))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._reposition()
