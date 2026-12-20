"""Tab 导航 —— 页面内部的多视图切换。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from ..theme import tokens


class Tabs(QWidget):
    """下划线式 Tab（对应参考设计图页面内的"探测任务 / 发现结果 / 探测配置"）。"""

    changed = pyqtSignal(int)

    def __init__(self, items: list[str], *, current: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("TabBar")
        self.setFixedHeight(tokens.CONTROL["tab"] + 4)

        self._buttons: list[QPushButton] = []
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(26)

        for index, title in enumerate(items):
            btn = QPushButton(title)
            btn.setProperty("role", "tab")
            btn.setProperty("active", "true" if index == current else "false")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFlat(True)
            btn.clicked.connect(lambda _=False, i=index: self.set_current(i))
            self._buttons.append(btn)
            lay.addWidget(btn)
        lay.addStretch(1)

        self._current = current

    def set_current(self, index: int, *, emit: bool = True) -> None:
        if not 0 <= index < len(self._buttons):
            return
        if index == self._current and emit:
            return
        self._current = index
        for i, btn in enumerate(self._buttons):
            btn.setProperty("active", "true" if i == index else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if emit:
            self.changed.emit(index)

    def set_enabled(self, index: int, enabled: bool) -> None:
        """单个 Tab 的可用性（禁用 = 置灰 + 点不动）。

        按钮 disabled 后 clicked 不再发射，所以使用者的鼠标点不动；
        程序化 set_current 不受影响 —— 编排代码仍能把页面带到任意 Tab。
        """
        if not 0 <= index < len(self._buttons):
            return
        self._buttons[index].setEnabled(enabled)

    def current_index(self) -> int:
        return self._current

    def count(self) -> int:
        return len(self._buttons)
