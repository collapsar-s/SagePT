"""表单原子 —— 标签 / 输入 / 提示 的统一排布。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..widgets.base import rich_text


class FormField(QWidget):
    """单个表单域。

    layout="stacked"（默认）：标签在上，控件在下，提示在最后 —— 用于弹窗表单。
    layout="inline"：标签在左（固定宽度），控件在右 —— 用于设置类页面。
    """

    def __init__(
        self,
        label: str,
        widget: QWidget,
        *,
        hint: str | None = None,
        required: bool = False,
        layout: str = "stacked",
        label_width: int = 132,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._widget = widget
        self._label = label
        self._hint = hint
        self._required = required

        if layout == "inline":
            self._build_inline(label_width)
        else:
            self._build_stacked()

    # -----------------------------------------------------------------
    def _label_widget(self) -> QLabel:
        text = self._label + ("  *" if self._required else "")
        widget = QLabel(text)
        widget.setObjectName("FormLabel")
        if self._required:
            widget.setStyleSheet(
                f"#FormLabel {{ color: {self._label_color()}; }}"
            )
        return widget

    @staticmethod
    def _label_color() -> str:
        from ..theme import tokens

        return tokens.PALETTE["text_primary"]

    def _build_stacked(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(self._label_widget())
        lay.addWidget(self._widget)
        if self._hint:
            hint = QLabel(self._hint)
            hint.setObjectName("FormHint")
            hint.setWordWrap(True)
            lay.addWidget(hint)
        # ⚠️ 末尾必须留一条弹性：容器被外部拉高时（弹窗内容不足时会被拉伸），
        # 没有它多余高度会塞进「标签 ↔ 控件」之间，输入框沉到字段底部、
        # 与标签拉开几十像素（2026-09-21 实测：「项目名称」标签与输入框间距异常）。
        # 有了它，字段内容恒顶部对齐，多余高度留在字段下方。
        lay.addStretch(1)

    def _build_inline(self, label_width: int) -> None:
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        label = self._label_widget()
        label.setFixedWidth(label_width)
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(6)
        right.addWidget(self._widget)
        if self._hint:
            hint = QLabel(self._hint)
            hint.setObjectName("FormHint")
            hint.setWordWrap(True)
            right.addWidget(hint)
        # 同 `_build_stacked`：右侧同样要留弹性，否则被拉高时控件沉底
        right.addStretch(1)
        lay.addLayout(right, 1)

    # -----------------------------------------------------------------
    def field(self) -> QWidget:
        return self._widget


class FormRow(QWidget):
    """把多个表单域横向并排。

    子域一律顶部对齐 —— 否则带提示文字的域会把同排其他域挤到垂直居中，
    出现标签基线错位。
    """

    def __init__(self, fields: list[QWidget], *, stretches: list[int] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        for index, field in enumerate(fields):
            lay.addWidget(field, stretches[index] if stretches else 1,
                          Qt.AlignmentFlag.AlignTop)


class FormSection(QWidget):
    """表单分组标题 + 内容。"""

    def __init__(self, title: str, *, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        label = QLabel(title)
        label.setObjectName("FormSectionTitle")
        lay.addWidget(label)
        self._lay = lay

    def add(self, widget: QWidget) -> QWidget:
        self._lay.addWidget(widget)
        return widget


class SettingRow(QWidget):
    """设置项：左侧「名称 + 说明」，右侧控件。

    用于配置类页面（探测配置 / 系统设置）。
    """

    def __init__(
        self,
        label: str,
        control: QWidget,
        *,
        description: str | None = None,
        control_width: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(20)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)
        name = QLabel(label)
        name.setObjectName("SettingLabel")
        text_box.addWidget(name)
        if description:
            # ★ 2026-10-24：说明文字走 `rich_text`（与提示条 `Banner` 同一套），
            # 否则 `**加粗**` 会**原样显示成星号** —— 真机截图里一眼就能看到
            # `改完需**重启核心**才生效`。设置项的说明里 `**` 用得很多
            # （扫描默认参数、通知、日志级别…），所以修在这里一次全覆盖，
            # 而不是去 20 多处文案里逐个删星号（删了也会被下一个人写回来）。
            desc = QLabel(rich_text(description))
            desc.setTextFormat(Qt.TextFormat.RichText)
            desc.setObjectName("SettingDesc")
            desc.setWordWrap(True)
            text_box.addWidget(desc)
        lay.addLayout(text_box, 1)

        if control_width:
            control.setFixedWidth(control_width)
        lay.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
