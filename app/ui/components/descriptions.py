"""描述列表 —— 详情页的键值对展示。"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget


class Descriptions(QWidget):
    """把 (标签, 值) 列表排成 n 列网格。

    值可以是字符串，也可以是任意 QWidget（徽标、标签组、链接等）。

    ⚠️ 长动作期间要"数字跟着动"的槽位用 `set_values()` **就地改文本**，
    不要整块重建 —— 重建会闪、还会把滚动位置顶跑（首页数字卡当年踩过同一个坑，
    改法是就地改标签，`StatGrid.set_values()` 是同款先例）。
    """

    def __init__(
        self,
        items: list[tuple[str, Any]],
        *,
        columns: int = 3,
        row_spacing: int = 16,
        column_spacing: int = 28,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(column_spacing)
        self._grid.setVerticalSpacing(row_spacing)

        #: 每个槽位的**文本**标签（值是徽标等控件时为 None —— 那种槽位不可就地改）。
        #: 顺序与传入的 items 一一对应，`set_values()` 靠它定位。
        self._value_labels: list[QLabel | None] = []

        for index, (label, value) in enumerate(items):
            row, col = divmod(index, columns)
            box, value_widget = self._build_item(label, value)
            self._value_labels.append(value_widget)
            self._grid.addWidget(box, row, col)

        for col in range(columns):
            self._grid.setColumnStretch(col, 1)

    def set_values(self, values: list[Any]) -> None:
        """就地改值（**不重建控件**）。长动作期间的定时刷新走这里。

        ⚠️ 只改**文本**槽位；塞了徽标等控件的槽位跳过（那些槽位的"值"由控件自己
        表达，不是一句文本）。`None` / 空串按本组件的既有口径显示成「—」。
        ⚠️ 长度不匹配按最短的来，**不抛** —— 刷新路径不该因为布局对不上把整页炸掉。
        """
        for label, value in zip(self._value_labels, values):
            if label is None:
                continue
            label.setText("—" if value in (None, "") else str(value))

    @staticmethod
    def _build_item(label: str, value: Any) -> tuple[QWidget, QLabel | None]:
        """返回 (整格控件, 可就地改的文本标签或 None)。"""
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        label_widget = QLabel(label)
        label_widget.setObjectName("DescLabel")
        lay.addWidget(label_widget)

        if isinstance(value, QWidget):
            # 徽标等固定尺寸控件左对齐，不要被拉伸到整列宽度；
            # 声明为 Expanding 的容器（如标签流式布局）则占满整列。
            if value.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding:
                lay.addWidget(value, 1)
            else:
                lay.addWidget(value, 0, Qt.AlignmentFlag.AlignLeft)
            return box, None
        text = "—" if value in (None, "") else str(value)
        value_widget = QLabel(text)
        value_widget.setObjectName("DescValue")
        value_widget.setWordWrap(True)
        value_widget.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        lay.addWidget(value_widget)
        return box, value_widget
