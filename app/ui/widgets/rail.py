"""可折叠侧栏的"折叠轨道"。

面板收起后必须留下一条**常驻窄条**，否则唯一的展开按钮会跟着面板一起消失，
用户再也无法把它打开。
"""

from __future__ import annotations

from PyQt6.QtCore import QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter
from PyQt6.QtWidgets import QFrame, QVBoxLayout, QWidget

from ..theme import tokens
from .button import IconButton


class VerticalLabel(QWidget):
    """竖排文字标签（折叠态侧栏用来标识这是哪一栏）。

    2026-10-06 改版：改成**逐字竖排**（每个字正立、自上而下依次排列）。
    改前是把整串文字整体旋转 -90°，得歪着头读；而且一串长文字横着占的长度
    远大于窄条宽度，剩下的空白显得很多。
    """

    def __init__(
        self,
        text: str,
        *,
        color: str | None = None,
        size: int = 11,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._text = text
        self._color = color or tokens.PALETTE["text_tertiary"]
        self._size = size
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(tokens.make_font(self._size, 500))
        return QSize(fm.height(), fm.height() * max(1, len(self._text)))

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setFont(tokens.make_font(self._size, 500))
        painter.setPen(QColor(self._color))
        line_h = painter.fontMetrics().height()
        top = (self.height() - line_h * len(self._text)) / 2
        for index, ch in enumerate(self._text):
            painter.drawText(
                QRectF(0, top + index * line_h, self.width(), line_h),
                int(Qt.AlignmentFlag.AlignCenter),
                ch,
            )
        painter.end()


class CollapsedRail(QFrame):
    """面板收起后残留的窄条：展开按钮 + 竖排标识。

    **2026-10-12 改版**：此前只有顶部那颗小箭头能点，使用者反馈"得精准对准
    那个小方块才打得开"。现在**整条都可点** —— 条上除了那颗按钮就只有竖排标题，
    没有别的可交互东西，整条响应点击不会跟谁抢。
    （竖排标题本来就设了 `WA_TransparentForMouseEvents`，事件直接落到本条上。）

    ⚠️ **刻意只改收起态这一侧**：展开态的面板**保持原样** —— 收起动作仍然只认
    面板头右上角那颗箭头键（所有者 2026-10-12 明确："展开状态下只有点那个箭头
    才收起"）。别顺手把展开态也做成"点整块收起"。
    """

    expandRequested = pyqtSignal()

    def __init__(
        self,
        title: str,
        *,
        side: str = "left",
        width: int = 36,
        icon: str = "chevron-right",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("CollapsedRailLeft" if side == "left" else "CollapsedRailRight")
        self.setFixedWidth(width)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 整条可点 → 手型提示（像素不变，只改光标形状）
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 10)
        lay.setSpacing(12)

        toggle = IconButton(icon, size=width, icon_size=16, tooltip=f"展开「{title}」")
        toggle.clicked.connect(self.expandRequested.emit)
        lay.addWidget(toggle, 0, Qt.AlignmentFlag.AlignHCenter)

        label = VerticalLabel(title)
        lay.addWidget(label, 1, Qt.AlignmentFlag.AlignHCenter)

    def mouseReleaseEvent(self, event):  # noqa: N802
        """点窄条任意位置 → 展开（与顶部按钮同一个出口 `expandRequested`）。

        点那颗按钮时按钮自己吃掉事件，不会走到这里 —— 两条路不会重复触发。
        """
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.expandRequested.emit()
        super().mouseReleaseEvent(event)
