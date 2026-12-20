"""分段控件（SegmentedControl）—— 2~4 个互斥选项的轻量切换器。

与 `Tabs` 的分工：
    - `Tabs`  下划线式，用于**页面级 / 卡片级的内容分区**
    - `SegmentedControl`  胶囊式，用于**一个设置项的取值切换**（浅色 / 深色）

与 `Select` 的分工：
    - 选项少（≤4）且需要一眼看全 → 分段控件
    - 选项多或需要搜索 → 下拉框
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from ..theme import tokens
from .base import IconLabel

__all__ = ["SegmentedControl"]


class _Segment(QFrame):
    """单个分段。整块可点击，选中态用动态属性 active 驱动 QSS。"""

    activated = pyqtSignal(str)

    def __init__(
        self,
        value: str,
        label: str,
        *,
        icon: str | None = None,
        active: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Segment")
        self.setProperty("active", "true" if active else "false")
        self.setProperty("disabled", "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._value = value
        self._icon_name = icon
        self._enabled = True

        lay = QHBoxLayout(self)
        lay.setContentsMargins(11, 5, 11, 5)
        lay.setSpacing(6)

        self._icon: IconLabel | None = None
        if icon:
            self._icon = IconLabel(icon, self._icon_color(active), 14)
            lay.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._text = QLabel(label)
        self._text.setObjectName("SegmentText")
        lay.addWidget(self._text, 0, Qt.AlignmentFlag.AlignVCenter)

    # -----------------------------------------------------------------
    @staticmethod
    def _icon_color(active: bool) -> str:
        return tokens.PALETTE["primary"] if active else tokens.PALETTE["text_secondary"]

    def value(self) -> str:
        return self._value

    def set_active(self, active: bool) -> None:
        self.setProperty("active", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        # 图标是渲染好的像素图，改属性不会自动换色，必须重新渲染
        if self._icon is not None and self._icon_name:
            self._icon.set_icon(self._icon_name, self._icon_color(active))

    def set_segment_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        self.setProperty("disabled", "true" if not enabled else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor
        )

    def mouseReleaseEvent(self, event):  # noqa: N802
        if (
            self._enabled
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.activated.emit(self._value)
        super().mouseReleaseEvent(event)


class SegmentedControl(QFrame):
    """互斥分段控件。

    options 支持三种写法：
        ["浅色", "深色"]                                   —— 值即显示文本
        [("light", "浅色"), ("dark", "深色")]              —— (值, 文本)
        [{"value": "light", "label": "浅色", "icon": "sun"}]
    """

    changed = pyqtSignal(str)

    def __init__(
        self,
        options: list[Any],
        *,
        current: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("Segmented")
        self._segments: list[_Segment] = []

        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(3)

        items = [self._normalise(option) for option in options]
        values = [item["value"] for item in items]
        active_value = current if current in values else (values[0] if values else None)

        for item in items:
            segment = _Segment(
                item["value"],
                item["label"],
                icon=item.get("icon"),
                active=item["value"] == active_value,
            )
            segment.activated.connect(self._on_segment_activated)
            self._segments.append(segment)
            lay.addWidget(segment)

        self._value = active_value

    # -----------------------------------------------------------------
    @staticmethod
    def _normalise(option: Any) -> dict[str, Any]:
        if isinstance(option, dict):
            return {
                "value": str(option.get("value", "")),
                "label": str(option.get("label", option.get("value", ""))),
                "icon": option.get("icon"),
            }
        if isinstance(option, (tuple, list)) and len(option) >= 2:
            return {"value": str(option[0]), "label": str(option[1]), "icon": None}
        return {"value": str(option), "label": str(option), "icon": None}

    def _on_segment_activated(self, value: str) -> None:
        if value == self._value:
            return
        self.set_value(value, emit=False)
        self.changed.emit(value)

    # -----------------------------------------------------------------
    def value(self) -> str | None:
        return self._value

    def set_value(self, value: str, *, emit: bool = False) -> None:
        if value == self._value:
            return
        self._value = value
        for segment in self._segments:
            segment.set_active(segment.value() == value)
        if emit:
            self.changed.emit(value)

    def set_control_enabled(self, enabled: bool) -> None:
        for segment in self._segments:
            segment.set_segment_enabled(enabled)

    def segments(self) -> list[_Segment]:
        """暴露分段列表（验收脚本用它核对选中态）。"""
        return list(self._segments)
