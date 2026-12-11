"""勾选卡片（CheckTile）—— 带图标与说明的可选能力块。

用于"新建探测任务"里的探测能力选择，以及后续的技能 / 工具启用列表。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..theme import icons, tokens
from .base import IconLabel


class CheckTile(QFrame):
    """整块可点击的勾选项：勾选框 + 图标 + 名称 + 说明。"""

    toggled = pyqtSignal(bool)

    def __init__(
        self,
        title: str,
        *,
        description: str | None = None,
        icon: str | None = None,
        checked: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("CheckTile")
        self._checked = checked
        self.setProperty("checked", "true" if checked else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        self._mark = IconLabel("check-circle" if checked else "circle-dot",
                               tokens.PALETTE["primary"] if checked
                               else tokens.PALETTE["text_disabled"], 16)
        lay.addWidget(self._mark, 0, Qt.AlignmentFlag.AlignTop)

        if icon:
            lay.addWidget(
                IconLabel(icon, tokens.PALETTE["primary"] if checked
                          else tokens.PALETTE["text_secondary"], 15),
                0,
                Qt.AlignmentFlag.AlignTop,
            )

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)

        self._title = QLabel(title)
        self._title.setObjectName("CheckTileTitle")
        text_box.addWidget(self._title)

        if description:
            desc = QLabel(description)
            desc.setObjectName("CheckTileDesc")
            desc.setWordWrap(True)
            text_box.addWidget(desc)
        lay.addLayout(text_box, 1)

    # -----------------------------------------------------------------
    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        if self._checked == checked:
            return
        self._checked = checked
        self.setProperty("checked", "true" if checked else "false")
        self._mark.set_icon(
            "check-circle" if checked else "circle-dot",
            tokens.PALETTE["primary"] if checked else tokens.PALETTE["text_disabled"],
        )
        self._title.setProperty("checked", "true" if checked else "false")
        for widget in (self, self._title):
            widget.style().unpolish(widget)
            widget.style().polish(widget)
        self.toggled.emit(checked)

    def toggle(self) -> None:
        self.setChecked(not self._checked)

    # -----------------------------------------------------------------
    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.toggle()
        super().mouseReleaseEvent(event)


def check_icon_mark(checked: bool) -> str:
    return "check-circle" if checked else "circle-dot"


__all__ = ["CheckTile", "check_icon_mark", "icons"]
