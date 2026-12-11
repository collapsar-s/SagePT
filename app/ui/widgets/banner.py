"""行内提示条 —— 说明、警告、风险提示。

用于页面内需要"说清楚一件事"的地方，例如：
    - 嵌入模型变更后必须全量重建索引
    - 该模块依赖的 Python AI 层尚未接入
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from ..theme import tokens
from .base import IconLabel, rich_text, stretch_spacer
from .button import LinkButton

#: 语义色 → 默认图标
_DEFAULT_ICON = {
    "info": "info",
    "primary": "sparkles",
    "warning": "alert-triangle",
    "danger": "alert-circle",
    "success": "check-circle",
    "neutral": "info",
}


class Banner(QFrame):
    """提示条：图标 + 文本（+ 可选操作链接）。"""

    def __init__(
        self,
        text: str,
        *,
        tone_name: str = "info",
        icon: str | None = None,
        action_text: str | None = None,
        on_action=None,
        slim: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Banner")
        self.setProperty("tone", tone_name)
        #: 2026-10-06（方案 A）：**紧凑版** —— 更小的内边距与字号、左侧一道语义色竖条。
        #: 给"在页面里长期挂着"的提示用（例如对话区的 L3 降权提示）：
        #: 整条满色横幅会一直抢注意力，把正文都压下去了。
        #: 默认 False —— 本组件全应用 30 处在用，默认改样式会到处变形。
        self.setProperty("slim", "true" if slim else "false")

        fg, _bg = tokens.tone(tone_name)

        lay = QHBoxLayout(self)
        if slim:
            lay.setContentsMargins(10, 6, 10, 6)
            lay.setSpacing(7)
        else:
            lay.setContentsMargins(12, 9, 12, 9)
            lay.setSpacing(9)

        lay.addWidget(
            IconLabel(icon or _DEFAULT_ICON.get(tone_name, "info"), fg,
                      13 if slim else 15),
            0,
            Qt.AlignmentFlag.AlignTop,
        )

        self._label = QLabel(rich_text(text))
        self._label.setObjectName("BannerText")
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self._label, 1)

        if action_text:
            lay.addWidget(stretch_spacer())
            link = LinkButton(action_text)
            if on_action:
                link.clicked.connect(lambda _=False: on_action())
            lay.addWidget(link, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_text(self, text: str) -> None:
        self._label.setText(rich_text(text))

    def set_tone(self, tone_name: str, text: str | None = None) -> None:
        self.setProperty("tone", tone_name)
        self.style().unpolish(self)
        self.style().polish(self)
        if text is not None:
            self._label.setText(rich_text(text))
