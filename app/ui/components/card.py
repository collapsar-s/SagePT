"""卡片 —— SagePT 内容区最基础的容器。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..theme import tokens
from ..theme.effects import apply_shadow
from ..widgets.base import IconLabel, rich_text
from ..widgets.button import LinkButton
from ...core import prefs


class CardHeader(QWidget):
    """卡片标题行：图标 + 标题(+副标题) ... 右侧操作区。"""

    def __init__(
        self,
        title: str,
        *,
        icon: str | None = None,
        icon_color: str | None = None,
        subtitle: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("CardHeader")
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(8)

        self._icon_label: IconLabel | None = None
        if icon:
            self._icon_label = IconLabel(
                icon, icon_color or tokens.PALETTE["text_secondary"], 16
            )
            self._lay.addWidget(self._icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(1)
        self._title = QLabel(title)
        self._title.setObjectName("CardTitle")
        text_box.addWidget(self._title)
        self._subtitle: QLabel | None = None
        if subtitle:
            # ★ 2026-10-24：与 `SettingRow.description` 同一处理 ——
            # 副标题也可能带 `**强调**`，纯文本 QLabel 会把星号原样显示出来。
            # 走 `rich_text`（先转义再加粗），两种写法都正常。
            self._subtitle = QLabel(rich_text(str(subtitle)))
            self._subtitle.setTextFormat(Qt.TextFormat.RichText)
            self._subtitle.setObjectName("CardSubtitle")
            # ★ 2026-10-25：副标题必须换行 —— 数据管理页「备份与恢复」的副标题
            # （specs.BACKUP_CONTENT_NOTE 全文）单行 1310px，把整页最小宽度顶到
            # 1708px，窗口装不下就逼出横向滚动。换行后超宽时在可用宽度内折行。
            self._subtitle.setWordWrap(True)
            text_box.addWidget(self._subtitle)
        # 文本区拿满剩余宽度（stretch=1）：换行的副标题才有确定的折行宽度，
        # 右侧操作区照旧靠它顶到最右（原先靠占位 spacer，效果相同）。
        self._lay.addLayout(text_box, 1)
        self._extra = QWidget()
        self._extra_lay = QHBoxLayout(self._extra)
        self._extra_lay.setContentsMargins(0, 0, 0, 0)
        self._extra_lay.setSpacing(10)
        self._lay.addWidget(self._extra, 0, Qt.AlignmentFlag.AlignVCenter)

    def title_label(self) -> QLabel:
        return self._title

    def set_title(self, text: str) -> None:
        self._title.setText(text)

    def set_subtitle(self, text: str) -> None:
        if self._subtitle is not None:
            self._subtitle.setText(rich_text(str(text)))

    def add_extra(self, widget: QWidget) -> None:
        self._extra_lay.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

    def add_link(self, text: str = "更多", *, icon: str = "chevron-right", on_click=None) -> LinkButton:
        btn = LinkButton(text, icon=icon)
        if on_click:
            btn.clicked.connect(lambda _=False: on_click())
        self.add_extra(btn)
        return btn


class Card(QFrame):
    """标准内容卡片。

    - 白底 + 1px 浅边框 + 8px 圆角 + 轻阴影
    - 可选标题行
    - 通过 body() 往内容区追加内容
    """

    def __init__(
        self,
        *,
        title: str | None = None,
        icon: str | None = None,
        icon_color: str | None = None,
        subtitle: str | None = None,
        padding: int = tokens.SPACE["lg"],
        spacing: int = tokens.SPACE["md"],
        shadow: bool = True,
        flat: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setProperty("flat", "true" if flat else "false")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        if shadow and not flat:
            apply_shadow(self, "card")

        # 「系统设置 → 基础设置 → 界面密度」在这里生效：卡片内边距与元素间距
        # 按密度缩放（标准档 = 1.0，与改版前逐点一致）。`Card(padding=0)` 保持 0。
        pad = prefs.scale(padding)
        gap = prefs.scale(spacing)
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(pad, pad, pad, pad)
        self._outer.setSpacing(gap)

        self.header: CardHeader | None = None
        if title:
            self.header = CardHeader(
                title, icon=icon, icon_color=icon_color, subtitle=subtitle
            )
            self._outer.addWidget(self.header)

        self._body = QVBoxLayout()
        self._body.setContentsMargins(0, 0, 0, 0)
        self._body.setSpacing(gap)
        self._outer.addLayout(self._body, 1)

    # ---------------------------------------------------------------
    def body(self) -> QVBoxLayout:
        return self._body

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._body.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout, stretch: int = 0):
        self._body.addLayout(layout, stretch)
        return layout

    def add_stretch(self, stretch: int = 1) -> None:
        self._body.addStretch(stretch)

    def set_body_margins(self, *margins: int) -> None:
        self._outer.setContentsMargins(*margins)

    def set_body_spacing(self, spacing: int) -> None:
        self._outer.setSpacing(spacing)
        self._body.setSpacing(spacing)


class MiniCard(Card):
    """次级卡片（浅底、无阴影），用于卡片内部的嵌套信息块。"""

    def __init__(self, *, title: str | None = None, parent: QWidget | None = None):
        super().__init__(title=title, flat=True, shadow=False, parent=parent)
