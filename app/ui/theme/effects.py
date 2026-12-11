"""阴影 / 特效工具。

Qt QSS 不支持 box-shadow，因此卡片、弹层统一通过 QGraphicsDropShadowEffect 实现。
"""

from __future__ import annotations

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QGraphicsDropShadowEffect, QWidget

from .tokens import SHADOW


def apply_shadow(widget: QWidget, level: str = "card") -> QGraphicsDropShadowEffect | None:
    """给控件加一层柔和阴影。level 见 tokens.SHADOW。"""
    blur, dx, dy, alpha = SHADOW.get(level, SHADOW["none"])
    if blur <= 0 or alpha <= 0:
        widget.setGraphicsEffect(None)
        return None

    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(dx, dy)
    effect.setColor(QColor(15, 23, 42, alpha))
    widget.setGraphicsEffect(effect)
    return effect


def remove_shadow(widget: QWidget) -> None:
    widget.setGraphicsEffect(None)
