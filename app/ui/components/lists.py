"""列表类组件：最近活动、系统状态、快速操作。"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..widgets.base import ElidedLabel, IconBox, IconLabel


class ActivityList(QWidget):
    """最近活动：类型图标 + 描述 + 时间。"""

    def __init__(self, items: list[dict[str, Any]], *, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        for item in items:
            lay.addWidget(self._row(item))
        lay.addStretch(1)

    def _row(self, item: dict[str, Any]) -> QWidget:
        row = QFrame()
        row.setObjectName("ListRow")
        row.setFixedHeight(35)

        fg, bg = tokens.tone(item.get("tone", "primary"))

        lay = QHBoxLayout(row)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(9)

        lay.addWidget(IconBox(item.get("icon", "dot"), fg, bg, size=24, icon_size=13), 0,
                      Qt.AlignmentFlag.AlignVCenter)

        text = QLabel()
        text.setObjectName("ListRowTitle")
        text.setTextFormat(Qt.TextFormat.RichText)
        label = item.get("label", "")
        body = item.get("text", "")
        tail = item.get("tail", "")
        html = ""
        if label:
            html += (
                f"<span style='font-weight:600;color:{tokens.PALETTE['text_primary']}'>"
                f"{label}</span> "
            )
        html += f"<span style='color:{tokens.PALETTE['text_secondary']}'>{body}</span>"
        if tail:
            html += f" <span style='color:{tokens.PALETTE['text_tertiary']}'>{tail}</span>"
        text.setText(html)
        text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lay.addWidget(text, 1)

        time_label = QLabel(item.get("time", ""))
        time_label.setObjectName("ListRowTime")
        lay.addWidget(time_label, 0, Qt.AlignmentFlag.AlignVCenter)
        return row


class StatusList(QWidget):
    """系统状态：图标 + 名称 + 右侧补充信息 + 状态。

    ## 行距铺开（2026-10-02 所有者红框裁定，方案 2）

    卡片高度由同排最高的那张卡决定（仪表盘右列是「最近项目」里的表格），
    本列表自身只要 178 点，比卡片内容区矮约 52 点。原先末尾一个
    `addStretch(1)` 把这 52 点**全堆在最后一行下面** —— 实测末行文字到卡片下边
    79.5 点，而卡片上边距只有 20 点，看着像"下面漏了一块"。
    改成**行间平分**：余量摊进各行之间（含首行之上、末行之下），行高 34 点不动。
    行数变化（核心多报一个组件）时行距自动重算，不需要改任何常量。

    ⚠️ 不用"整块居中"：居中会在卡头与首行之间留出一条大缝，把标题和内容拆开。

    ## 三列的顺序（为什么状态列排在最后）

    `名称 …… 补充信息 ● 状态`：状态列**排在最后**，所以它永远贴着行右端，
    与卡片右上角的「更多」对齐；补充信息列在它左边、右对齐。
    这样**某一行没有补充信息时整格不建**，各列也不会因此错位
    —— 若把状态列排在补充信息列前面，空行与有内容的行会整整差出一个列宽。

    ⚠️ 行悬停仍挂核心给的完整说明（`note`）：短版进列、**原文不丢**。
    """

    #: 行高（点）—— 与卡片版式对齐，不随余量变化
    #: （34 → 30，2026-10-09 所有者红框：首页整页要一屏放下）
    _ROW_HEIGHT = 30
    #: 行与行之间的**最小**间距；余量另由 stretch 在各行之间平分
    _ROW_SPACING = 2
    #: 状态列固定宽（点）。固定才不会因为「正常 / 未就绪 / 异常」字数不同
    #: 让圆点左右跳。⚠️ 状态词最长为 3 字（provider 那条分支只有这三个词，
    #: `audit_ui.py` ㉓ 补三 盯着它），因此 58 点够放，不会裁字。
    _STATUS_WIDTH = 58
    #: 补充信息列最大宽（点）—— 超长交给 ElidedLabel 省略，原文在悬停里
    _META_MAX_WIDTH = 132

    def __init__(self, items: list[dict[str, Any]], *, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(self._ROW_SPACING)
        # 行**前**先插一个可伸缩间隙：多出来的高度被摊到各行之间，
        # 而不是像原先那样全落在末行下方（首行之上、末行之下同样各留一份）。
        for item in items:
            lay.addStretch(1)
            lay.addWidget(self._row(item))
        lay.addStretch(1)

    def _row(self, item: dict[str, Any]) -> QWidget:
        row = QFrame()
        row.setObjectName("ListRow")
        row.setFixedHeight(self._ROW_HEIGHT)
        # 核心健康检查的长说明走**行悬停**（不占状态列版式，也不静默丢）。
        note = str(item.get("note", "") or "").strip()
        if note:
            row.setToolTip(note)

        fg, _bg = tokens.tone(item.get("tone", "primary"))

        lay = QHBoxLayout(row)
        lay.setContentsMargins(6, 0, 6, 0)
        lay.setSpacing(8)

        lay.addWidget(IconLabel(item.get("icon", "dot"), fg, 15), 0, Qt.AlignmentFlag.AlignVCenter)

        name = QLabel(item.get("name", ""))
        name.setObjectName("ListRowTitle")
        name.setStyleSheet(
            f"color: {tokens.PALETTE['text_primary']}; font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        lay.addWidget(name, 1, Qt.AlignmentFlag.AlignVCenter)

        # 补充信息：核心给得出才有 —— 没有就**整格不建**（不占位、不留空框）。
        # 原先这一格无条件建、还钉了 84 点最小宽，而 provider 的行里根本没有
        # meta 字段 → 每行右侧 84 点恒空（实测每行右侧死区 115 点、占行宽 31%）。
        # 现在它是"真有数据才出现"的一列；没有数据的行不预留空位。
        meta_text = str(item.get("meta", "") or "").strip()
        if meta_text:
            meta = ElidedLabel(meta_text)
            meta.setObjectName("ListRowTime")
            meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            meta.setMaximumWidth(self._META_MAX_WIDTH)
            lay.addWidget(meta, 0, Qt.AlignmentFlag.AlignVCenter)

        # 状态：圆点 + 文本。**排在最后**、贴行右端（与卡片右上角的「更多」对齐），
        # 固定宽度 → 圆点在「正常 / 未就绪 / 异常」之间不会左右跳。
        status_box = QWidget()
        status_lay = QHBoxLayout(status_box)
        status_lay.setContentsMargins(0, 0, 0, 0)
        status_lay.setSpacing(5)
        dot = QLabel()
        dot.setFixedSize(6, 6)
        dot.setStyleSheet(f"background: {fg}; border-radius: 3px;")
        status_lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        status = QLabel(item.get("status", ""))
        status.setStyleSheet(
            f"color: {fg}; font-size: {tokens.FONT_SIZE['tiny']}px; font-weight: 500;"
        )
        status_lay.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
        status_box.setFixedWidth(self._STATUS_WIDTH)
        lay.addWidget(status_box, 0, Qt.AlignmentFlag.AlignVCenter)
        return row


class QuickAction(QFrame):
    """快速操作按钮（图标 + 文案的浅色卡片）。"""

    def __init__(
        self,
        text: str,
        *,
        icon: str,
        tone_name: str = "primary",
        on_click: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("QuickAction")
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        fg, bg = tokens.tone(tone_name)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 0, 8, 0)
        lay.setSpacing(8)
        lay.addWidget(IconBox(icon, fg, bg, size=24, icon_size=13), 0, Qt.AlignmentFlag.AlignVCenter)

        label = QLabel(text)
        label.setObjectName("QuickActionLabel")
        lay.addWidget(label, 1, Qt.AlignmentFlag.AlignVCenter)

        self._on_click = on_click

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            if self._on_click:
                self._on_click()
        super().mouseReleaseEvent(event)


class QuickActionGrid(QWidget):
    """快速操作网格（2 列）。"""

    def __init__(
        self,
        actions: list[dict[str, Any]],
        *,
        columns: int = 2,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        for index, action in enumerate(actions):
            grid.addWidget(
                QuickAction(
                    action["label"],
                    icon=action.get("icon", "dot"),
                    tone_name=action.get("tone", "primary"),
                    on_click=action.get("on_click"),
                ),
                index // columns,
                index % columns,
            )
        for col in range(columns):
            grid.setColumnStretch(col, 1)
