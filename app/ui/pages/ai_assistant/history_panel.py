"""AI 助手 · 历史提问面板（非模态下拉）。

列出本会话里**"我"问过的每一句**，点一条跳到那一条。

⚠️ 用 `show()` **不用 `exec()`** —— 模态弹层在离屏环境里点不掉、定时器也叫不醒
（本项目实测过，见 `asset_center/ledger_view.py::_on_batch_action` 的同款注释）。
`Qt.WindowType.Popup` 自带"点外面自动关"，不需要自己写关闭逻辑。

数据来源：`ChatView.user_questions()` —— 从**已渲染的消息**里挑 `role == "user"`
的那些，纯界面派生，**不动后端**。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.base import ElidedLabel


class _QuestionRow(QFrame):
    """一行提问：放不下在结尾显示「…」，完整内容挂在悬停提示上。"""

    clicked = pyqtSignal(int)

    def __init__(self, index: int, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("HistoryRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._index = index
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(0)
        label = ElidedLabel(text)
        label.setObjectName("HistoryRowText")
        lay.addWidget(label, 1)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit(self._index)
        super().mouseReleaseEvent(event)


class HistoryPanel(QFrame):
    """「历史提问」下拉面板。"""

    questionSelected = pyqtSignal(int)

    def __init__(self, questions: list[dict], parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("HistoryPanel")
        self.setWindowFlags(Qt.WindowType.Popup)
        self.setFixedWidth(320)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(4)

        head = QLabel(f"历史提问（{len(questions)}）")
        head.setObjectName("ChatTime")
        lay.addWidget(head)

        if not questions:
            # 如实说"还没有"，不显示一个空壳让人以为坏了
            empty = QLabel("本会话还没有提问")
            empty.setObjectName("ChatTime")
            lay.addWidget(empty)

        for item in questions:
            row = _QuestionRow(int(item["index"]), str(item["text"]))
            row.clicked.connect(self._on_pick)
            lay.addWidget(row)

    def _on_pick(self, index: int) -> None:
        self.questionSelected.emit(index)
        self.close()
