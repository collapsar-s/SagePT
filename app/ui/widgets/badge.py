"""状态徽标 / 标签 / 圆点。"""

from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QWidget

from ..theme import tokens


@dataclass(frozen=True)
class BadgeSpec:
    """可在 QTableView 单元格里传递的徽标数据。"""

    text: str
    fg: str
    bg: str
    tooltip: str = ""


def make_badge_spec(text: str, tone_name: str, *, tooltip: str = "") -> BadgeSpec:
    fg, bg = tokens.tone(tone_name)
    return BadgeSpec(text=text, fg=fg, bg=bg, tooltip=tooltip)


def severity_spec(text: str, severity: str) -> BadgeSpec:
    fg, bg = tokens.SEVERITY.get(severity, tokens.SEVERITY["info"])
    return BadgeSpec(text=text, fg=fg, bg=bg)


class StatusBadge(QLabel):
    """圆角状态徽标（已完成 / 进行中 / 高危 ...）。"""

    def __init__(
        self,
        text: str,
        *,
        tone_name: str = "neutral",
        severity: str | None = None,
        dot: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(text, parent)
        self.setObjectName("StatusBadge")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._dot = dot
        if severity:
            self._fg, self._bg = tokens.SEVERITY.get(severity, tokens.SEVERITY["info"])
        else:
            self._fg, self._bg = tokens.tone(tone_name)
        self._apply()

    def _apply(self) -> None:
        self.setStyleSheet(
            f"#StatusBadge {{ color: {self._fg}; background: {self._bg};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 2px 8px;"
            f" font-size: {tokens.FONT_SIZE['small']}px; font-weight: 500; }}"
        )

    def set_tone(self, tone_name: str, text: str | None = None) -> None:
        self._fg, self._bg = tokens.tone(tone_name)
        if text is not None:
            self.setText(text)
        self._apply()


class Tag(QLabel):
    """浅灰描边标签（资产标签、分类标签）。"""

    def __init__(self, text: str, *, tone_name: str = "neutral", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("Tag")
        fg, bg = tokens.tone(tone_name)
        self.setStyleSheet(
            f"#Tag {{ color: {fg}; background: {bg};"
            f" border-radius: {tokens.RADIUS['sm']}px; padding: 1px 7px;"
            f" font-size: {tokens.FONT_SIZE['small']}px; font-weight: 500; }}"
        )
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)


class Chip(QLabel):
    """中性信息胶囊。"""

    def __init__(self, text: str, *, icon: str | None = None, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("Chip")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if icon:
            from ..theme import icons  # 局部导入避免循环

            self.setPixmap(icons.pixmap(icon, tokens.PALETTE["text_secondary"], 12))


class CodeChip(QLabel):
    """域名 / IP / CIDR 等目标值的等宽展示块。

    state: "neutral" | "allowed" | "forbidden"
    """

    def __init__(self, text: str, *, state: str = "neutral", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName("CodeChip")
        self.setProperty("allowed", "true" if state == "allowed" else "false")
        self.setProperty("forbidden", "true" if state == "forbidden" else "false")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)


class Dot(QWidget):

    def __init__(self, color: str | None = None, size: int = 7, parent: QWidget | None = None):
        super().__init__(parent)
        self._color = color or tokens.PALETTE["success"]
        self.setFixedSize(size, size)

    def paintEvent(self, event):  # noqa: N802
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QColor, QPainter

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._color))
        p.drawEllipse(QRectF(0, 0, self.width(), self.height()))
        p.end()
