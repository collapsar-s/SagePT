"""开关（Switch）—— 用于启用/禁用类设置项。

Qt 没有内置 Switch，QCheckBox 的视觉语义又偏向"多选"，
因此这里自绘一个 iOS 风格的开关。
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QWidget

from ..theme import tokens


class Switch(QWidget):
    """自绘开关。"""

    toggled = pyqtSignal(bool)

    def __init__(
        self,
        checked: bool = False,
        *,
        width: int = 38,
        height: int = 22,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._checked = checked
        self._enabled = True
        self.setFixedSize(width, height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    # -----------------------------------------------------------------
    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        if self._checked == checked:
            return
        self._checked = checked
        self.update()
        self.toggled.emit(checked)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        self._enabled = enabled
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )
        self.update()

    # -----------------------------------------------------------------
    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        if not self._enabled:
            track = QColor(tokens.PALETTE["bg_muted"])
            knob = QColor(tokens.PALETTE["border"])
        elif self._checked:
            track = QColor(tokens.PALETTE["primary"])
            knob = QColor(tokens.PALETTE["switch_knob"])
        else:
            track = QColor(tokens.PALETTE["border_strong"])
            knob = QColor(tokens.PALETTE["switch_knob"])

        radius = self.height() / 2
        painter.setBrush(track)
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), radius, radius)

        margin = 3.0
        diameter = self.height() - margin * 2
        x = self.width() - diameter - margin if self._checked else margin
        painter.setBrush(knob)
        painter.drawEllipse(QRectF(x, margin, diameter, diameter))
        painter.end()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if not self._enabled:
            return
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.setChecked(not self._checked)
        super().mouseReleaseEvent(event)
