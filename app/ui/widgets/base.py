"""组件基类与通用小工具。"""

from __future__ import annotations

import html
import re

from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import icons, tokens

#: 仅支持一种标记：**加粗**。刻意不做完整 Markdown —— 解析越复杂，
#: 模型或数据里一个意外的字符就越容易把界面搞崩。
_BOLD = re.compile(r"\*\*(.+?)\*\*")


def rich_text(text: str) -> str:
    """把纯文本转成安全的富文本：先转义，再把 **x** 变成 <b>x</b>。

    供 QLabel 的 RichText 模式使用（提示条、对话消息）。用于**受控文本**：
    文案来自我们自己的代码或数据，但依然先转义，避免内容里的尖括号被当成标签。
    """
    return _BOLD.sub(r"<b>\1</b>", html.escape(text))



# ---------------------------------------------------------------------
# 图标控件
# ---------------------------------------------------------------------
class IconLabel(QLabel):
    """按 Design Token 着色的小图标。"""

    def __init__(
        self,
        name: str,
        color: str | None = None,
        size: int = 16,
        *,
        stroke_width: float = 1.7,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._name = name
        self._size = size
        self._stroke = stroke_width
        self.setFixedSize(QSize(size, size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.set_color(color or tokens.PALETTE["text_secondary"])

    def set_color(self, color: str) -> None:
        self._color = color
        self.setPixmap(icons.pixmap(self._name, color, self._size, self._stroke))

    def set_icon(self, name: str, color: str | None = None) -> None:
        self._name = name
        self.set_color(color or self._color)

    @property
    def color(self) -> str:
        return self._color


class IconBox(QFrame):
    """柔和底色 + 图标的方形容器（统计块 / 活动列表 / 快速操作复用）。"""

    def __init__(
        self,
        name: str,
        fg: str,
        bg: str,
        size: int = 32,
        icon_size: int = 16,
        *,
        radius: int = tokens.RADIUS["md"],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("TypeIconBox")
        self.setFixedSize(QSize(size, size))
        self.setStyleSheet(
            f"#TypeIconBox {{ background: {bg}; border-radius: {radius}px; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(IconLabel(name, fg, icon_size), 0, Qt.AlignmentFlag.AlignCenter)


# ---------------------------------------------------------------------
# 文本
# ---------------------------------------------------------------------
class ElidedLabel(QLabel):
    """按可用宽度自动省略的文本（完整内容挂在悬停提示上）。

    ## 为什么需要它

    `QLabel` **不认宽度**：文字比可用宽度长时，它不做省略也不换行，
    直接裁掉结尾 —— 看起来像文案写错了，而不是"这里放不下"。
    侧边栏底部那行「核心 0.1.0-phase0 · 审计链校验通过」就这么被切成了
    「…审计链校验通」，而没人会怀疑是布局问题。

    ## 两个必须处理的细节

    1. `sizeHint()` 要用**完整文本**的宽度算。若用已省略后的文本算，
       布局会据此再压缩宽度 → 文本更短 → 宽度更小，一路缩到看不见。
    2. `minimumSizeHint()` 允许压到 0，否则短不下来的控件会把整个侧边栏撑宽。
    """

    def __init__(
        self,
        text: str = "",
        *,
        mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self.setText(text)

    # --- 覆盖 ---
    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        super().setText(self._full)
        self._apply()

    def text(self) -> str:
        """返回**完整**文本（与 `full_text()` 同义）。

        刻意不返回已经省略的显示文本：调用方关心的是"这行说了什么"，
        不是"当前宽度能放下多少"。
        """
        return self._full

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance(self._full), metrics.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, self.fontMetrics().height())

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply()

    def changeEvent(self, event):  # noqa: N802
        # 字体变化（切换主题 / 语言）后要重新按新字宽省略
        super().changeEvent(event)
        self._apply()

    def _apply(self) -> None:
        width = self.width()
        if width <= 0 or not self._full:
            return
        elided = self.fontMetrics().elidedText(self._full, self._mode, width)
        if super().text() != elided:
            super().setText(elided)


def text_label(
    text: str,
    *,
    object_name: str | None = None,
    size: int | None = None,
    weight: int | None = None,
    color: str | None = None,
    parent: QWidget | None = None,
) -> QLabel:
    """创建一个遵循 Design System 的文本标签（必要时通过内联样式微调）。"""
    label = QLabel(text, parent)
    if object_name:
        label.setObjectName(object_name)

    css: list[str] = []
    if size is not None:
        css.append(f"font-size: {size}px;")
    if weight is not None:
        css.append(f"font-weight: {weight};")
    if color is not None:
        css.append(f"color: {color};")
    if css:
        label.setStyleSheet("".join(css))
    return label


# ---------------------------------------------------------------------
# 布局辅助
# ---------------------------------------------------------------------
def vbox(
    *widgets: QWidget,
    spacing: int = 0,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> QWidget:
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return box


def hbox(
    *widgets: QWidget,
    spacing: int = 0,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return box


def divider(horizontal: bool = True) -> QFrame:
    line = QFrame()
    line.setObjectName("SectionDivider")
    if horizontal:
        line.setFixedHeight(1)
        line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    else:
        line.setFixedWidth(1)
        line.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
    return line


def spacer(size: int = 0, horizontal: bool = True) -> QWidget:
    w = QWidget()
    if size:
        if horizontal:
            w.setFixedWidth(size)
        else:
            w.setFixedHeight(size)
    else:
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return w


def stretch_spacer(horizontal: bool = True) -> QWidget:
    w = QWidget()
    if horizontal:
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    else:
        w.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
    return w


def pixmap_or_none(name: str, color: str, size: int) -> QPixmap:
    return icons.pixmap(name, color, size)


# ---------------------------------------------------------------------
# 流式布局（标签 / 域名列表自动换行）
# ---------------------------------------------------------------------
class FlowLayout(QLayout):
    """按行排列、放不下自动换行的布局。

    Qt 没有内置的流式布局，但标签组（资产标签、域名列表）必须用它，
    否则只能固定列数，长内容会被裁切。
    """

    def __init__(self, parent: QWidget | None = None, *, margin: int = 0,
                 h_spacing: int = 8, v_spacing: int = 8):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    # --- QLayout 接口 ---
    def addItem(self, item):  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    # --- 内部 ---
    def _layout(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x, y, line_height = effective.x(), effective.y(), 0

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_spacing
            if next_x - self._h_spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_spacing
                next_x = x + hint.width() + self._h_spacing
                line_height = 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())

        return y + line_height - rect.y() + margins.bottom()
