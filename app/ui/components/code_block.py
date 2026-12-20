"""代码 / 报文展示块。

等宽字体 + 浅底面板，用于展示检测请求、响应报文、POC 命令等原始证据。

## 两处不能想当然的地方（都实测过）

1. **等宽字体不能由代码设定。** 全局 QSS 的 `QWidget { font-family }` 规则会
   覆盖 `widget.setFont()` —— 在代码里设 Menlo 12px，渲染出来是 PingFang SC 13px，
   且不报错。字体改由 QSS 的 `#CodeBlockBody` 指定（见 `theme/qss.py`）。

2. **内边距不能写成 QSS 的 padding。** 对滚动文本框（QAbstractScrollArea）
   来说 padding 落在视口之外，正文依旧贴着边框（实测只剩 4px 默认边距）。
   内边距走 `document().setDocumentMargin()`。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..widgets.base import stretch_spacer
from ..widgets.button import GhostButton


class CodeBlock(QFrame):
    """带标题栏与复制按钮的等宽文本块。

    `variant="chat"` 是 AI 回复里的深色代码围栏样式；默认值保持各详情页
    现有的浅色代码块不变。
    """

    def __init__(
        self,
        text: str,
        *,
        title: str | None = None,
        height: int | None = 180,
        wrap: bool = False,
        variant: str = "default",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("CodeBlock")
        self.setProperty("variant", variant)
        # 垂直方向 Maximum：父布局**不会把这一整块拉高**。
        # 否则父容器一旦多出空间，内层固定高度的正文会被布局垂直居中，
        # 上下各留一片纯空白（这就是"7 行日志悬在一片空白正中"的成因）。
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        if title:
            head = QWidget()
            head.setObjectName("CodeBlockHeader")
            head.setFixedHeight(34)
            head_lay = QHBoxLayout(head)
            head_lay.setContentsMargins(12, 0, 8, 0)
            head_lay.setSpacing(8)

            label = QLabel(title)
            label.setObjectName("CodeBlockTitle")
            head_lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            head_lay.addWidget(stretch_spacer())

            copy_btn = GhostButton("复制", icon="copy")
            copy_btn.setProperty("size", "sm")
            if variant == "chat":
                copy_btn.set_icon("copy", tokens.PALETTE["code_panel_muted"])
            copy_btn.clicked.connect(lambda: self._copy())
            head_lay.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(head)

        self._edit = QPlainTextEdit()
        self._edit.setObjectName("CodeBlockBody")
        self._edit.setPlainText(text)
        self._edit.setReadOnly(True)
        self._edit.setFrameShape(QFrame.Shape.NoFrame)
        self._edit.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if wrap
            else QPlainTextEdit.LineWrapMode.NoWrap
        )
        self._edit.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        if height:
            self._edit.setFixedHeight(height)
        # 内边距只能这么给（QSS 的 padding 对滚动文本框不作用于内容区）
        self._edit.document().setDocumentMargin(tokens.SPACE["md"])
        lay.addWidget(self._edit)

    # -----------------------------------------------------------------
    def text(self) -> str:
        return self._edit.toPlainText()

    def set_text(self, text: str) -> None:
        """更新内容（技能定义预览等需要随表单实时刷新）。"""
        self._edit.setPlainText(text)

    def _copy(self) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._edit.toPlainText())
