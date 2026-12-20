"""执行日志视图 —— 按行渲染：序号 / 时间 / 内容，并按结果着色。

## 为什么不再"把日志拼成一个字符串塞进等宽文本框"

原来就是那么做的（`"\\n".join(logs)` → `CodeBlock`），后果是：

- 7 行日志长得一模一样，**哪几行是结果**（开放 / 无响应）要逐字读；
- 没有时间，"这一步什么时候跑的"无从对证；
- 没有序号，跟别人描述"第 5 行"时只能数。

## 两个必须绕开的坑（都实测过）

1. **滚动文本框的 QSS `padding` 不作用于内容区。**
   `QPlainTextEdit` / `QTextEdit` 的 padding 落在边框以内、视口以外，
   正文依旧贴着边框（实测只剩 4px 的默认 documentMargin）。
   内边距只能走 `document().setDocumentMargin()`。

2. **全局 QSS 的 `QWidget` 字体规则会覆盖 `widget.setFont()`。**
   等宽字体写在代码里是**无效**的（实测被渲染成 13px PingFang SC）。
   字体一律由 QSS 的 `#LogViewBody` 指定；文档字体跟着 widget 走
   （`document().setDefaultFont(self._edit.font())`），保证只留一处真相。

## 高度

`LogView` 的高度**按行数算**，不写死一个"看起来气派"的定值。
写死定值的后果已经出现过：外层被拉高、内层固定高，布局把正文垂直居中，
上下各留 94px 纯空白，而正文只有 7 行。
"""

from __future__ import annotations

import html
from typing import Any, Callable, Iterable, Mapping

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..widgets.base import stretch_spacer
from ..widgets.button import GhostButton

#: 标题栏高度，与 CodeBlock 保持一致（两者视觉上是同一种块）
_HEADER_HEIGHT = 34

#: 行数据的标准形状：``{"seq": int, "line": str, "time": str}``
LogRow = Mapping[str, Any]

#: 单行日志的着色决策：给一行文本，返回色调名（``tokens.STATUS_TONES`` 的键）。
#: 返回空串 = 不着色，按普通正文渲染。
ToneOf = Callable[..., str]


def _rows(lines: Iterable[Any]) -> list[dict[str, Any]]:
    """把各种形状的日志统一成行字典。

    兼容两种输入：核心给的 ``{seq, line, time}`` 字典，
    以及历史/别处传的纯字符串（此时序号按顺序补，不显示时间）。
    **兼容不是为了省事** —— 调用方传字符串时不该整块渲染不出来。
    """
    out: list[dict[str, Any]] = []
    for index, item in enumerate(lines):
        if isinstance(item, Mapping):
            out.append({
                "seq": item.get("seq") or index + 1,
                "line": str(item.get("line", "")),
                "time": str(item.get("time", "")),
            })
        else:
            out.append({"seq": index + 1, "line": str(item), "time": ""})
    return out


class LogView(QFrame):
    """只读日志块：每行「序号 + 时间 + 内容」，可按下发的色调着色。"""

    def __init__(
        self,
        lines: Iterable[Any] = (),
        *,
        title: str | None = None,
        tone_of: ToneOf | None = None,
        max_height: int = 520,
        time_width: int = 70,
        keep_rows: int = 0,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("LogView")
        # 垂直方向 Maximum：**父布局不会把这整块拉高**。
        # 否则一旦父容器多出空间，内层固定高的正文会被居中，上下各留一片空白。
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        self._tone_of = tone_of
        self._max_height = max_height
        # 时间列宽：默认 70 是给「时:分:秒」用的（任务详情）。
        # ⚠️ 系统日志要显示**日期**（跨天连着看很常见），14 个字符塞不进 70px —— 
        #    所以做成可配，而不是在那边硬挤（挤出来是截断，比不显示更糟）。
        self._time_width = time_width
        #: 最多保留多少行（0 = 不限制）。跟随场景必须设上限：见 detail_view 的说明。
        self._keep_rows = max(0, keep_rows)
        self._omitted = 0
        self._lines = _rows(lines)
        self._last_width = -1

        # ★ 2026-10-24 性能：窗口缩放时的**高度重算是这一步的大头**。
        # 实测日志页 200 行时，一次 `_sync_height()` 要 57 ms（富文本文档对
        # 200 行表格重新排版并报高度），而拖窗口会连发几十次 resize
        # → 拖起来就是"一顿一顿"（实测日志页 97 ms/帧、首页 123 ms/帧）。
        #
        # 所以拖动中**不算**，停手 120 ms 后算一次。代价是拖动过程中高度可能
        # 差一点（内容没填满 / 超出一截），松手即修正 —— 拖动时人看的是整体布局，
        # 这一点延迟没人会注意，但每帧省 40~60 ms 是实打实的手感差别。
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(120)
        self._sync_timer.timeout.connect(self._sync_height)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self._header: QWidget | None = None
        if title:
            lay.addWidget(self._build_header(title))

        self._edit = QTextEdit()
        self._edit.setObjectName("LogViewBody")
        self._edit.setReadOnly(True)
        self._edit.setFrameShape(QFrame.Shape.NoFrame)
        self._edit.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self._edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._edit.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        lay.addWidget(self._edit)

        self.set_lines(self._lines)

    # -----------------------------------------------------------------
    def _build_header(self, title: str) -> QWidget:
        head = QWidget()
        head.setObjectName("LogViewHeader")
        head.setFixedHeight(_HEADER_HEIGHT)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(12, 0, 8, 0)
        head_lay.setSpacing(8)

        label = QLabel(title)
        label.setObjectName("LogViewTitle")
        head_lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        head_lay.addWidget(stretch_spacer())

        copy_btn = GhostButton("复制", icon="copy")
        copy_btn.setProperty("size", "sm")
        copy_btn.clicked.connect(self._copy)
        head_lay.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self._header = head
        return head

    # -----------------------------------------------------------------
    def set_lines(self, lines: Iterable[Any]) -> None:
        """整体替换日志内容（详情页重载时调用）。"""
        self._lines = _rows(lines)
        self._omitted = 0
        self._render()

    def append_rows(self, rows: Iterable[Any]) -> None:
        """**追加**几行（★ 2026-10-26「实时输出」批：日志跟随用）。

        为什么不是每来一批就 `set_lines(全量)`：跟随每 1.5 秒来一次，
        全量重排 2000 行的富文本表格要几百毫秒 —— 任务在跑的时候界面会一顿一顿。
        这里仍然整体重渲染（表格结构决定无法安全地"插一行"），但
        **只在真有新行时才渲染**，且靠 `keep_rows` 把渲染量钉在上限内。

        超出 `keep_rows` 时丢**最早**的行，并记下丢了多少钱（`omitted_rows()`），
        由页面如实告诉使用者"界面省略了前 N 行，完整日志在库里"——
        静默丢行是绝对不行的（会让人以为日志就这么多）。
        """
        new_rows = _rows(rows)
        if not new_rows:
            return
        self._lines = list(self._lines) + new_rows
        if self._keep_rows and len(self._lines) > self._keep_rows:
            drop = len(self._lines) - self._keep_rows
            self._lines = self._lines[drop:]
            self._omitted += drop
        self._render()

    def omitted_rows(self) -> int:
        """界面上省略掉的最早行数（0 = 一行都没省）。"""
        return self._omitted

    def _render(self) -> None:
        self._edit.setHtml(self._html())
        # 文档字体跟着 widget 走 —— 字体由 QSS 的 #LogViewBody 指定，
        # 这里只是把已生效的字体交给文档层，不另立一套。
        self._edit.ensurePolished()
        self._edit.document().setDefaultFont(self._edit.font())
        self._edit.document().setDocumentMargin(tokens.SPACE["md"])
        self._sync_height()

    def text(self) -> str:
        """纯文本（复制用）：只有正文，不含序号与时间，粘到别处才干净。"""
        return "\n".join(row["line"] for row in self._lines)

    def line_count(self) -> int:
        return len(self._lines)

    def scroll_to_bottom(self) -> None:
        """滚到最后一行（实时跟随用）。

        ⚠️ 必须延到**下一轮事件循环**再设值：`set_lines()` 里刚换完 HTML，
        布局还没算完，此刻 `maximum()` 读到的还是旧高度 —— 直接设会停在半路
        （现象是"跟随开着，但每次都差几行看不到最新"）。
        """
        def _jump() -> None:
            bar = self._edit.verticalScrollBar()
            bar.setValue(bar.maximum())

        QTimer.singleShot(0, _jump)

    # -----------------------------------------------------------------
    def _sync_height(self) -> None:
        """按**文档实际高度**定框高：短日志紧凑，长日志到上限后内部滚动。

        为什么不按"行数 × 行高"估：正文是富文本表格，**行数 ≠ 文档块数**
        （实测 7 行日志 = 23 个文档块），乘出来永远差一截 —— 差出来的
        就是框里那片谁也没料到的空白。文档高度由渲染引擎自己报，
        一分不差；宽度变化（窗口拉伸）会触发重排，所以宽度一变就重算。
        """
        doc = self._edit.document()
        width = self._edit.viewport().width()
        if width > 0:
            doc.setTextWidth(width)
        margins = self._edit.contentsMargins()
        # 文档高度已含 documentMargin；再把边框 / QSS 内边距的开销补上，
        # +2 是字体取整的余量（少了它最后一行会被切掉半截）。
        target = int(doc.size().height()) + margins.top() + margins.bottom() + 2
        self._edit.setFixedHeight(min(target, self._max_height))

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._sync_height()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        # 只有宽度变了才需要重算（换行行数变了）；高度变化不重排文本，
        # 不设守卫会在这里无限触发 resize。
        #
        # ⚠️ 但**不在这里直接算** —— 走防抖定时器（见 `__init__` 的说明）：
        #    拖窗口时这里会被调用几十次，每次都算就是几十次 57 ms。
        if event.size().width() != self._last_width:
            self._last_width = event.size().width()
            self._sync_timer.start()

    def _html(self) -> str:
        muted = tokens.PALETTE["text_tertiary"]
        normal = tokens.PALETTE["text_primary"]
        last = len(self._lines) - 1
        parts = ['<table cellspacing="0" cellpadding="0" border="0" width="100%">']
        for index, row in enumerate(self._lines):
            tone = ""
            if self._tone_of is not None:
                tone = self._tone_of(row["line"], is_edge=index in (0, last))
            color = tokens.tone(tone)[0] if tone else normal
            seq = f"{int(row['seq']):02d}"
            parts.append(
                "<tr>"
                f'<td width="28" style="color:{muted}">{seq}</td>'
                f'<td width="{self._time_width}" style="color:{muted}">{html.escape(row["time"])}</td>'
                # ⚠️ 换行必须显式转成 `<br/>`（★ 2026-10-24 实测踩到）：
                #    HTML 表格单元格**不保留 `\n`**。一条带堆栈的异常（多行消息）
                #    在界面上会被压成一整行 —— 而堆栈恰恰是那条日志唯一有用的部分。
                #    顺序不能反：先 `escape`（防注入）再换 `<br/>`，
                #    反过来的话 `<br/>` 自己会被转义掉。
                f'<td style="color:{color}">{html.escape(row["line"]).replace(chr(10), "<br/>")}</td>'
                "</tr>"
            )
        parts.append("</table>")
        return "".join(parts)

    def _copy(self) -> None:
        from PyQt6.QtWidgets import QApplication

        QApplication.clipboard().setText(self.text())
