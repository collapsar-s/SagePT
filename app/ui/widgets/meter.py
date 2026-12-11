"""比例条 —— 相似度 / 占用率 / 置信度。

比进度条更轻：只表达"占比多少"，不带百分比语义。用于检索结果的相似度、
索引占用率这类场景。
"""

from __future__ import annotations

from PyQt6.QtCore import QRect, Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QSizePolicy, QWidget

from ..theme import tokens


class Meter(QWidget):
    """细长比例条（圆角轨道 + 圆角填充）。"""

    def __init__(
        self,
        value: float,
        *,
        max_value: float = 100.0,
        tone_name: str = "primary",
        height: int = 6,
        width: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Meter")
        self._track_color = QColor(tokens.PALETTE["bg_muted"])
        fg, _bg = tokens.tone(tone_name)
        self._fill_color = QColor(fg)

        self._max_value = max_value if max_value else 1.0
        self.set_value(value)

        self.setFixedHeight(height)
        if width:
            self.setFixedWidth(width)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # -----------------------------------------------------------------
    def set_value(self, value: float) -> None:
        ratio = float(value) / self._max_value
        self._ratio = min(1.0, max(0.0, ratio))
        self.update()

    def set_tone(self, tone_name: str) -> None:
        fg, _bg = tokens.tone(tone_name)
        self._fill_color = QColor(fg)
        self.update()

    def ratio(self) -> float:
        return self._ratio

    # -----------------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        radius = rect.height() / 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._track_color)
        painter.drawRoundedRect(rect, radius, radius)

        filled = int(rect.width() * self._ratio)
        if filled > 0:
            painter.setBrush(self._fill_color)
            painter.drawRoundedRect(
                QRect(0, 0, max(filled, rect.height()), rect.height()), radius, radius
            )
        painter.end()
