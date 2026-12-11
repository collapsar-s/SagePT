"""AI 助手 · 对话内搜索条（**本会话内检索，不查后端**）。

为什么不动后端：一场会话的消息在 `ChatView.load()` 里已经**一次性取回**
（后端 `ListAIMessages`），在界面本地过滤就够 —— 与项目"取数只走 provider、
界面不自己找数据源"的口径一致。

⚠️ 命中数**如实报**：0 处就说「没有匹配」，不显示「0 处命中」让人以为功能坏了
（项目"零假数据"纪律）。
"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit

from ...widgets.button import IconButton
from ...widgets.inputs import SearchBox


class ChatSearchBar(QFrame):
    """对话内搜索条：输入关键词 → 本地过滤 → 命中计数 + ↑↓ 跳转。"""

    queryChanged = pyqtSignal(str)
    nextRequested = pyqtSignal()
    prevRequested = pyqtSignal()
    closed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ChatSearchBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 8, 14, 8)
        lay.setSpacing(8)

        self._input = SearchBox("在对话中搜索...", height=30, fill=True)
        self._input.textChanged.connect(self.queryChanged.emit)
        lay.addWidget(self._input, 1)

        self._count = QLabel("")
        self._count.setObjectName("ChatTime")
        lay.addWidget(self._count)

        prev_btn = IconButton("chevron-up", size=26, icon_size=14, tooltip="上一处")
        prev_btn.clicked.connect(self.prevRequested.emit)
        lay.addWidget(prev_btn)

        next_btn = IconButton("chevron-down", size=26, icon_size=14, tooltip="下一处")
        next_btn.clicked.connect(self.nextRequested.emit)
        lay.addWidget(next_btn)

        hint = QLabel("⌘F / Ctrl+F")
        hint.setObjectName("ChatTime")
        lay.addWidget(hint)

        close_btn = IconButton("close", size=26, icon_size=13, tooltip="关闭搜索")
        close_btn.clicked.connect(self.closed.emit)
        lay.addWidget(close_btn)

    # -----------------------------------------------------------------
    def query(self) -> str:
        return self._input.text()

    def set_query(self, text: str) -> None:
        """外部设置搜索词（快捷键 / 验收脚本走同一条路）。"""
        self._input.set_text(text)

    def focus_input(self) -> None:
        """把焦点落到搜索框里（`SearchBox` 内部才是真输入控件）。"""
        edit = self._input.findChild(QLineEdit)
        if edit is not None:
            edit.setFocus()

    def hit_text(self) -> str:
        """命中行当前显示的文案（验收脚本按它判"如实报数"）。"""
        return self._count.text()

    def set_hits(self, total: int, current: int) -> None:
        """如实报命中数：没输关键词就不显示；0 处说「没有匹配」。"""
        if not self._input.text().strip():
            self._count.setText("")
        elif total == 0:
            self._count.setText("没有匹配")
        else:
            self._count.setText(f"第 {current} / {total} 处")
