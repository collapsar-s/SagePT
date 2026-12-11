"""对话组件 —— 消息气泡、结构化内容块、输入区。

AI 助手与后续 Agent 执行轨迹共用。
消息内容用**类型化内容块**描述（而不是解析 Markdown），渲染可控且不会崩。
"""

from __future__ import annotations

import re
from typing import Any, Callable

from PyQt6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QPointF,
    Qt,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ...infrastructure.providers.specs.knowledge import COLLECTION_NAME
from ..theme import tokens
from ..widgets.base import IconBox, IconLabel, rich_text, stretch_spacer
from ..widgets.button import IconButton, PrimaryButton, SoftButton
from .code_block import CodeBlock

_CODE = re.compile(r"`([^`]+)`")


def _citation_title(item: dict[str, Any]) -> str:
    """引用卡片上的文档名；缺失时给"未命名文档"而不是空（空会让人以为坏了）。"""
    return str(item.get("doc_title") or item.get("title") or "").strip() or "未命名文档"


def _citation_meta(item: dict[str, Any]) -> str:
    """引用卡片第二行：第 N 段 · 集合显示名 ·（速查台来的另注一句）。

    ⚠️ **不显示"相似度"**：命中的 `rank` 是 bm25 的排序依据（越小越相关），
    不是百分比分数 —— proto 明文写着"界面不要拿它当百分比展示"，显示它
    等于造一个假指标（本项目零假数据）。想知道相关度就点进去看原文。
    集合代号认不得时**留空**，绝不把 `user_notes` 这类内部代号露到界面上。
    """
    parts: list[str] = []
    try:
        nth = int(item.get("chunk_index")) + 1  # 库里 0 基，给人看从第 1 段起
    except (TypeError, ValueError):
        nth = 0
    if nth > 0:
        parts.append(f"第 {nth} 段")
    label = COLLECTION_NAME.get(str(item.get("collection") or ""))
    if label:
        parts.append(label)
    if str(item.get("source_type") or "") == "sync":
        parts.append("来自 Payload 速查")
    return " · ".join(parts)


def _rich(text: str) -> str:
    """对话消息的富文本。

    在通用的 `**加粗**` 之外，额外支持 `行内代码` 与换行。
    转义与加粗走 widgets.base.rich_text，避免两处各写一份解析逻辑。
    """
    safe = rich_text(text)
    safe = _CODE.sub(
        r'<span style="background:' + tokens.PALETTE["code_inline_bg"]
        + r'; border-radius:3px;">\1</span>',
        safe,
    )
    return safe.replace("\n", "<br>")


class _Block(QWidget):
    """内容块基类。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(6)


class _ClickAware(QWidget):
    """整行可点的小部件（思考块的折叠开关用）。

    只有一件事：左键点击发信号。单独存在是因为折叠开关要**整行**响应点击
    （标题+箭头都算热区），而 QLabel 只有自己被点到才算。
    """

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        # 无障碍：可 Tab 聚焦、回车/空格激活 —— 鼠标能点的，键盘也要能点
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _Chevron(QWidget):
    """会**旋转**的小箭头 —— 折叠开关的状态指示。

    角度是 `pyqtProperty` 暴露的动画属性：0° 朝右（收起）、90° 朝下（展开），
    由 QPropertyAnimation 驱动过渡，而不是像 ThinkingBlock 那样直接换字符
    （"▸"⇄"▾"）—— 字符切换没有过程，用户看不出"发生了变化"。
    """

    def __init__(self, color: str, size: int = 14, parent: QWidget | None = None):
        super().__init__(parent)
        self._color = QColor(color)
        self._angle = 0.0
        self.setFixedSize(size, size)

    def _get_angle(self) -> float:
        return self._angle

    def _set_angle(self, value: float) -> None:
        self._angle = float(value)
        self.update()  # 角度变了就重绘

    angle = pyqtProperty(float, _get_angle, _set_angle)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.rotate(self._angle)
        pen = QPen(self._color, 1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        # 收起态画一个朝右的箭头（">"）；展开时部件整体旋转 90° 变成朝下（"∨"）
        painter.drawLine(QPointF(-2.5, -4.0), QPointF(2.5, 0.0))
        painter.drawLine(QPointF(2.5, 0.0), QPointF(-2.5, 4.0))


class _ToggleHead(QWidget):
    """折叠面板的头行 —— **整行**都是切换热区（图标、标题、条数、箭头都算）。

    与 `_ClickAware` 分开存在有两个原因：
    1. 它要**可聚焦**（Tab 能到、回车/空格切换）且 hover/focus 有底色反馈
       （见 qss 的 #CitationHead）—— 无障碍与状态可见性必需；
    2. 引用来源的可点行也是 `_ClickAware`，测试靠"数 _ClickAware 的个数"
       守门"每条引用都可点"，头行混进去会把口径搅乱。
    """

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 普通 QWidget 想让 QSS 的 background 生效，必须打开这个属性
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ThinkingBlock(_Block):
    """思考过程块（第十一批·思考折叠）。

    - 流式态：标题「思考中…」，正文随增量实时追加并保持展开；
    - 收尾：`finish()` 折成一行「思考过程」—— 默认收起、点一下展开；
    - 历史消息：从账本读回时直接给收起态（要能展开，前提是落了账）。

    ⚠️ 不吐思考的模型根本没有这个块（调用方只在第一段思考增量到达时才创建
    它）—— 界面不显示假的"思考中"，也不给没思考的回复造一块空的折叠。
    """

    def __init__(self, *, streaming: bool = False, text: str = "",
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._raw = text
        self._streaming = streaming
        self._collapsed = not streaming

        panel = QFrame()
        panel.setObjectName("ChatThinking")
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(10, 7, 10, 7)
        panel_lay.setSpacing(6)

        head = _ClickAware()
        head.setCursor(Qt.CursorShape.PointingHandCursor)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(0, 0, 0, 0)
        head_lay.setSpacing(6)
        self._chevron = QLabel("▾" if not self._collapsed else "▸")
        self._chevron.setObjectName("ChatThinkingChevron")
        head_lay.addWidget(self._chevron)
        self._title = QLabel("思考中…" if streaming else "思考过程")
        self._title.setObjectName("ChatThinkingTitle")
        head_lay.addWidget(self._title)
        head_lay.addWidget(stretch_spacer())
        head.clicked.connect(self.toggle)
        panel_lay.addWidget(head)

        self._body = QLabel()
        self._body.setObjectName("ChatThinkingBody")
        self._body.setWordWrap(True)
        self._body.setTextFormat(Qt.TextFormat.RichText)
        self._body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._body.setText(_rich(self._raw))
        self._body.setVisible(not self._collapsed)
        panel_lay.addWidget(self._body)

        self._lay.addWidget(panel)

    def append(self, delta: str) -> None:
        """流式追加思考增量（保持展开 —— 想的过程就该看得到）。"""
        self._raw += delta
        self._body.setText(_rich(self._raw))
        if self._collapsed:
            self._collapsed = False
            self._chevron.setText("▾")
            self._body.setVisible(True)

    def finish(self) -> None:
        """本轮收尾：默认收起（原话需求"结束后默认收缩、可展开"）。"""
        self._streaming = False
        self._title.setText("思考过程")
        self._collapsed = True
        self._chevron.setText("▸")
        self._body.setVisible(False)

    def toggle(self) -> None:
        """点标题行：展开 ⇄ 收起。流式中也允许收起 —— 用户说了算。"""
        self._collapsed = not self._collapsed
        self._chevron.setText("▸" if self._collapsed else "▾")
        self._body.setVisible(not self._collapsed)


class TextBlock(_Block):
    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._raw = text
        self._label = QLabel(_rich(text))
        self._label.setObjectName("ChatText")
        self._label.setWordWrap(True)
        self._label.setTextFormat(Qt.TextFormat.RichText)
        self._label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._lay.addWidget(self._label)

    def append(self, delta: str) -> None:
        """流式追加一段增量并重渲染。

        对话量级下整块重设文本的开销可忽略；换行在 `_rich` 里统一转 `<br>`，
        所以跨增量的换行也能正确显示。
        """
        self._raw += delta
        self._label.setText(_rich(self._raw))


class ListBlock(_Block):
    def __init__(self, items: list[str], *, ordered: bool = False,
                 parent: QWidget | None = None):
        super().__init__(parent)
        for index, item in enumerate(items):
            row = QWidget()
            lay = QHBoxLayout(row)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            marker = f"{index + 1}." if ordered else "•"
            dot = QLabel(marker)
            dot.setObjectName("ChatListMarker")
            dot.setFixedWidth(16)
            dot.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            label = QLabel(_rich(item))
            label.setObjectName("ChatText")
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.RichText)
            lay.addWidget(label, 1)
            self._lay.addWidget(row)


class CodeBlockItem(_Block):
    def __init__(self, text: str, *, title: str | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._lay.addWidget(CodeBlock(text, title=title, height=140))


class CitationBlock(_Block):
    """知识库引用来源 —— **默认收起**的可折叠面板，展开后逐条可点跳原文。

    2026-10-05「出处可点引用」批：本块此前是**预制好却从未接线**的组件
    （全仓只有定义与注册两处、没有任何生产者）。现在由对话页在回答落地后
    追加，数据取**真实检索命中**——不是去解析模型写的那句"（依据：…）"。
    为什么用真凭据：模型可能写错名字、漏写、甚至编一个不存在的文档名；
    用命中渲染，卡片上写什么就一定能跳到哪里。

    2026-10-09「引用折叠」批：改为**默认收起**的折叠面板——
    - 点头行（图标/标题/条数/箭头都算热区）或按回车/空格切换展开 ⇄ 收起；
    - 收起时只留一行摘要（第一条标题 + 等 N 份资料），展开才列出全部；
    - 展开高度与箭头角度用 QPropertyAnimation 同步过渡，状态变化不跳变；
    - 无障碍：头行可 Tab 聚焦，无障碍名随展开状态更新；引用行同样可键盘激活。
    """

    citationTriggered = pyqtSignal(dict)

    #: 展开/收起动画时长（毫秒）。短促 —— 这是状态反馈，不是表演。
    _ANIM_MS = 160

    def __init__(self, items: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self._collapsed = True  # 需求：默认收起

        panel = QFrame()
        panel.setObjectName("CitationPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        # ---- 头行：图标 + 标题 + 条数 + 旋转箭头（整行是切换热区）----
        self._head = _ToggleHead()
        self._head.setToolTip("点击展开或收起引用来源")
        head_lay = QHBoxLayout(self._head)
        head_lay.setContentsMargins(4, 2, 4, 2)
        head_lay.setSpacing(6)
        head_lay.addWidget(IconLabel("book", tokens.PALETTE["primary"], 14))
        title = QLabel("引用来源")
        title.setObjectName("CitationTitle")
        head_lay.addWidget(title)
        count = QLabel(f"{len(items)} 条")
        count.setObjectName("CitationCount")
        head_lay.addWidget(count)
        head_lay.addWidget(stretch_spacer())
        self._chevron = _Chevron(tokens.PALETTE["text_secondary"], 14)
        head_lay.addWidget(self._chevron)
        self._head.clicked.connect(self.toggle)
        self._update_head_accessibility()
        lay.addWidget(self._head)

        # ---- 收起时的摘要：一条就报书名，多条报"《第一条》 等 N 份资料" ----
        self._summary = QLabel(self._summary_text(items))
        self._summary.setObjectName("CitationSummary")
        self._summary.setWordWrap(True)
        lay.addWidget(self._summary)

        # ---- 展开后的完整列表（每行可点，照旧回传整条命中）----
        self._body = QWidget()
        body_lay = QVBoxLayout(self._body)
        body_lay.setContentsMargins(0, 2, 0, 0)
        body_lay.setSpacing(6)
        for item in items:
            # 整行可点（照 ThinkingBlock 折叠开关的先例：标题+内容都算热区）
            row = _ClickAware()
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.setToolTip("点击查看这份资料的原文")
            row.clicked.connect(lambda _=None, it=item: self.citationTriggered.emit(it))
            row.setAccessibleName(f"查看《{_citation_title(item)}》原文")
            # QSS 的 hover/focus 底色要作用在整行上，得自己声明 StyledBackground
            row.setObjectName("CitationRow")
            row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(4, 2, 4, 2)
            row_lay.setSpacing(8)
            row_lay.addWidget(
                IconLabel("file-text", tokens.PALETTE["text_tertiary"], 13),
                0, Qt.AlignmentFlag.AlignTop,
            )
            text_box = QVBoxLayout()
            text_box.setContentsMargins(0, 0, 0, 0)
            text_box.setSpacing(2)
            name = QLabel(f"《{_citation_title(item)}》")
            name.setObjectName("CitationItem")
            name.setWordWrap(True)
            text_box.addWidget(name)
            meta = QLabel(_citation_meta(item))
            meta.setObjectName("CitationMeta")
            meta.setWordWrap(True)
            text_box.addWidget(meta)
            row_lay.addLayout(text_box, 1)
            body_lay.addWidget(row)
        self._body.setVisible(False)
        self._body.setMaximumHeight(0)  # 收起态：高度钳到 0，展开时再动画放开
        lay.addWidget(self._body)

        self._lay.addWidget(panel)

        # ---- 动画：列表高度（展开/收起）与箭头角度（状态指示）同步过渡 ----
        self._height_anim = QPropertyAnimation(self._body, b"maximumHeight", self)
        self._height_anim.setDuration(self._ANIM_MS)
        self._height_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._height_anim.finished.connect(self._on_height_anim_done)
        self._spin_anim = QPropertyAnimation(self._chevron, b"angle", self)
        self._spin_anim.setDuration(self._ANIM_MS)
        self._spin_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    # ------------------------------------------------------------- 状态
    @staticmethod
    def _summary_text(items: list[dict[str, Any]]) -> str:
        """收起态的一行摘要。空列表不该走到这（上游不造空卡片），兜底空串。"""
        if not items:
            return ""
        first = _citation_title(items[0])
        if len(items) == 1:
            return f"《{first}》"
        return f"《{first}》 等 {len(items)} 份资料"

    def is_collapsed(self) -> bool:
        return self._collapsed

    def toggle(self) -> None:
        """点头行：展开 ⇄ 收起（默认收起 —— 需求原话"默认状态下为收起状态"）。"""
        self.set_expanded(self._collapsed)

    def set_expanded(self, expand: bool) -> None:
        """切到目标状态（重复设置同状态是空操作，动画不会被打断重启）。"""
        if expand == (not self._collapsed):
            return
        self._collapsed = not expand
        self._summary.setVisible(self._collapsed)
        self._update_head_accessibility()
        if expand:
            self._body.setVisible(True)
            self._height_anim.stop()
            self._height_anim.setStartValue(0)
            self._height_anim.setEndValue(self._content_height())
            self._height_anim.start()
            self._spin(90.0)
        else:
            # 先把高度冻结在当前值再动画收到 0 —— 直接从"无上限"起跳会闪一下
            self._body.setMaximumHeight(max(self._body.height(), 0))
            self._height_anim.stop()
            self._height_anim.setStartValue(self._body.height())
            self._height_anim.setEndValue(0)
            self._height_anim.start()
            self._spin(0.0)

    # ------------------------------------------------------------- 内部
    def _content_height(self) -> int:
        """列表完全展开要占多高。

        优先按当前宽度算 heightForWidth（行内标题可换行，高度跟宽度走）；
        头行与列表在同一列、同宽（头行自身多 8px 内边距，扣掉）—— 组件刚
        落进还没布局时用 sizeHint 兜底。就算估差了一行，动画结束也会放开
        高度上限让它自己摆正。
        """
        w = self._body.width() or (self._head.width() - 8) or 0
        if w > 0 and self._body.hasHeightForWidth():
            return max(self._body.heightForWidth(w), 0)
        return max(self._body.sizeHint().height(), 0)

    def _spin(self, to_angle: float) -> None:
        self._spin_anim.stop()
        self._spin_anim.setStartValue(self._chevron.angle)
        self._spin_anim.setEndValue(to_angle)
        self._spin_anim.start()

    def _on_height_anim_done(self) -> None:
        if self._collapsed:
            self._body.setVisible(False)
        else:
            # 放开高度上限：窗口变宽/变窄引起换行变化后，列表仍能自己撑开
            self._body.setMaximumHeight(16777215)

    def _update_head_accessibility(self) -> None:
        """无障碍名随状态更新 —— 读屏器念得出"现在是收着还是开着"。"""
        state = "已收起" if self._collapsed else "已展开"
        self._head.setAccessibleName(f"引用来源，{state}，回车或空格切换展开状态")


class ActionBlock(_Block):
    """AI 建议的下一步操作。"""

    def __init__(self, items: list[dict[str, Any]],
                 on_action: Callable[[str], None] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(8)
        for item in items:
            btn = SoftButton(item["label"], icon=item.get("icon"), size="sm")
            if on_action:
                btn.clicked.connect(lambda _=False, label=item["label"]: on_action(label))
            lay.addWidget(btn)
        lay.addWidget(stretch_spacer())
        self._lay.addWidget(row)


_BLOCK_BUILDERS: dict[str, Any] = {
    "text": lambda block, on_action: TextBlock(block["text"]),
    "list": lambda block, on_action: ListBlock(
        block["items"], ordered=block.get("ordered", False)
    ),
    "code": lambda block, on_action: CodeBlockItem(
        block["text"], title=block.get("title")
    ),
    "citations": lambda block, on_action: CitationBlock(block["items"]),
    "actions": lambda block, on_action: ActionBlock(block["items"], on_action),
}


class ChatMessage(QWidget):
    """一条消息。

    role: "user" | "assistant" | "system"
    blocks: 类型化内容块列表
    """

    actionTriggered = pyqtSignal(str)
    #: 点了引用来源里的一条（整条命中 dict）—— 跳转由页面层编排。
    citationTriggered = pyqtSignal(dict)

    def __init__(
        self,
        role: str,
        blocks: list[dict[str, Any]] | None = None,
        *,
        text: str = "",
        simulated: bool = False,
        time: str = "",
        streaming: bool = False,
        model: str = "",
        thinking: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._role = role
        self._stream_block: TextBlock | None = None
        self._thinking_block: ThinkingBlock | None = None
        self._bubble_lay: QVBoxLayout | None = None
        self._model_tag: QLabel | None = None
        self._head_lay: QHBoxLayout | None = None
        self._head_spacer: QWidget | None = None
        # 历史（非流式）消息的纯文本 —— 复制按钮的数据源（所见即所得：
        # 含工具时间线行，不含头部标签）；流式气泡在 _current_text() 里动态取
        self._plain_text = text if not blocks else "\n".join(
            b.get("text", "") for b in blocks if b.get("type") == "text")

        if role == "system":
            self._build_system(text)
            return

        is_user = role == "user"
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        avatar = IconBox(
            "user" if is_user else "sparkles",
            tokens.PALETTE["text_inverse"] if is_user else tokens.PALETTE["primary"],
            tokens.PALETTE["primary"] if is_user else tokens.PALETTE["primary_soft"],
            size=28, icon_size=15, radius=tokens.RADIUS["lg"],
        )

        bubble = QFrame()
        bubble.setObjectName("ChatBubbleUser" if is_user else "ChatBubbleAssistant")
        bubble_lay = QVBoxLayout(bubble)
        bubble_lay.setContentsMargins(14, 12, 14, 12)
        bubble_lay.setSpacing(10)
        self._bubble_lay = bubble_lay

        # 头部：角色 + 标签 + 时间
        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(0, 0, 0, 0)
        head_lay.setSpacing(8)
        self._head_lay = head_lay
        name = QLabel("我" if is_user else "SagePT AI")
        name.setObjectName("ChatRole")
        head_lay.addWidget(name)

        if simulated:
            tag = QLabel("本地模拟")
            tag.setObjectName("ChatSimulatedTag")
            head_lay.addWidget(tag)

        # 这条回复是谁答的（账本逐条记的模型名，迁移 0020）：
        # 会话中途换模型后每条各标各的，不猜不冒充
        if model and not is_user:
            tag = QLabel(f"模型 {model}")
            tag.setObjectName("ChatModelTag")
            head_lay.addWidget(tag)
            self._model_tag = tag

        self._head_spacer = stretch_spacer()
        head_lay.addWidget(self._head_spacer)
        if time:
            clock = QLabel(time)
            clock.setObjectName("ChatTime")
            head_lay.addWidget(clock)
        # 复制按钮（占位接真 2026-09-27）：复制的是**纯文本**（不含标签行）；
        # 系统提示行没有按钮 —— 那些是过程注记，不是话
        if role != "system":
            copy_btn = IconButton("copy", size=22, icon_size=12, tooltip="复制这条消息")
            copy_btn.clicked.connect(self._copy_text)
            head_lay.addWidget(copy_btn)
        bubble_lay.addWidget(head)

        # 内容
        if streaming:
            # 流式气泡：从空文本开始，增量经 append_text() 逐段补进来
            # （界面接入批，2026-09-27 —— 替代已删除的 420ms 假打字动画）。
            # 思考块不在这里预建 —— 第一段思考增量到达时才创建（不吐思考
            # 的模型永远不出现这块，不显示假的"思考中"）
            self._stream_block = TextBlock("")
            bubble_lay.addWidget(self._stream_block)
        else:
            if thinking and not is_user:
                # 历史回复的思考过程（账本 0021 列）：先于正文，默认收起可展开；
                # 没吐思考的回复是空串 —— 不造一块空的折叠
                bubble_lay.addWidget(ThinkingBlock(text=thinking))
            if blocks:
                for block in blocks:
                    builder = _BLOCK_BUILDERS.get(block.get("type"))
                    if builder is None:
                        continue
                    bubble_lay.addWidget(builder(block, self.actionTriggered.emit))
            elif text:
                bubble_lay.addWidget(TextBlock(text))

        if is_user:
            lay.addWidget(stretch_spacer(), 1)
            lay.addWidget(bubble, 0)
            lay.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
        else:
            lay.addWidget(avatar, 0, Qt.AlignmentFlag.AlignTop)
            lay.addWidget(bubble, 1)
            lay.addWidget(stretch_spacer(), 0)

        self.setMaximumWidth(16777215)
        # 气泡宽度上限（2026-10-06 由 760 放宽到 1200）：侧栏收起后对话内容要长过去，
        # 气泡若还卡在 760，右侧就会空出一条 —— 看着像"内容没铺满"。
        # 与 `pages/ai_assistant/chat_view.py::_CONTENT_MAX`（1280）配套：
        # 内容列比它宽约 80px（会话表面内边距 + 头像 + 间距），正好铺满。
        # 本类**只被 AI 助手页使用**（已 grep 确认），改动封闭。
        bubble.setMaximumWidth(1200)

    def append_text(self, delta: str) -> None:
        """往流式气泡里追加一段文本（仅构造时 `streaming=True` 的气泡有效）。"""
        if self._stream_block is not None:
            self._stream_block.append(delta)

    def append_thinking(self, delta: str) -> None:
        """往流式气泡里追加一段思考增量（第十一批）。

        思考块**懒创建**：第一段增量到达才出现在气泡里 —— 不吐思考的模型
        全程都没有这块，不显示假的"思考中"。思考先于正文，插在头部之下。
        """
        if self._role == "user":
            return
        if self._thinking_block is None:
            if self._bubble_lay is None:
                return
            self._thinking_block = ThinkingBlock(streaming=True)
            # 头部在第 0 位，思考块插在它之后（正文之前）
            self._bubble_lay.insertWidget(1, self._thinking_block)
        self._thinking_block.append(delta)

    def finish_thinking(self) -> None:
        """本轮收尾：思考默认收起（"结束后默认收缩、可展开"）。没思考就没块。"""
        if self._thinking_block is not None:
            self._thinking_block.finish()

    def append_citations(self, items: list[dict[str, Any]]) -> None:
        """追加一块「引用来源」—— 本轮回答用到的知识库资料（真实检索命中）。

        由对话页在回答落地后调用；**一条命中都没有就不加这一块**（不造空的
        "引用来源"）。系统提示行没有气泡布局，静默返回（那里本来也不该有引用）。
        """
        if self._bubble_lay is None or not items:
            return
        block = CitationBlock(items)
        block.citationTriggered.connect(self.citationTriggered.emit)
        self._bubble_lay.addWidget(block)

    def _current_text(self) -> str:
        """复制按钮的数据源：流式气泡取"此刻看到的内容"，历史气泡取纯文本。"""
        if self._stream_block is not None:
            return self._stream_block._raw  # noqa: SLF001 —— 同模块内读自己的部件
        return self._plain_text

    def _copy_text(self) -> None:
        """把这条消息的纯文本复制进剪贴板（占位接真 2026-09-27）。"""
        text = self._current_text()
        if text:
            QGuiApplication.clipboard().setText(text)

    def set_model(self, model: str) -> None:
        """补标/更新"这条是谁答的"。

        流式气泡构造时回复还没发生、模型未定；收尾时由账本事实回填
        （ChatDone.model 与落账行同值）。空模型不标 —— 没答话就没模型。
        """
        if not model or self._role == "user":
            return
        if self._model_tag is not None:
            self._model_tag.setText(f"模型 {model}")
            return
        if self._head_lay is None or self._head_spacer is None:
            return
        tag = QLabel(f"模型 {model}")
        tag.setObjectName("ChatModelTag")
        self._head_lay.insertWidget(self._head_lay.indexOf(self._head_spacer), tag)
        self._model_tag = tag

    def _build_system(self, text: str) -> None:
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        label = QLabel(text)
        label.setObjectName("ChatSystemNote")
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(label)


class TypingIndicator(QWidget):
    """"正在生成"占位。"""

    def __init__(self, text: str = "正在生成回复...", parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(
            IconBox("sparkles", tokens.PALETTE["primary"], tokens.PALETTE["primary_soft"],
                    size=28, icon_size=15, radius=tokens.RADIUS["lg"]),
            0, Qt.AlignmentFlag.AlignTop,
        )
        label = QLabel(text)
        label.setObjectName("ChatTyping")
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer(), 1)


class ChatInput(QFrame):
    """底部输入区：多行输入 + 发送。"""

    submitted = pyqtSignal(str)

    def __init__(self, placeholder: str = "输入你的问题...", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ChatInput")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)

        self._edit = QPlainTextEdit()
        self._edit.setObjectName("ChatInputEdit")
        self._edit.setPlaceholderText(placeholder)
        self._edit.setFrameShape(QFrame.Shape.NoFrame)
        self._edit.setFixedHeight(52)
        self._edit.installEventFilter(self)
        lay.addWidget(self._edit)

        bottom = QWidget()
        bottom_lay = QHBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(8)

        hint = QLabel("Enter 发送 · Shift+Enter 换行")
        hint.setObjectName("ChatInputHint")
        bottom_lay.addWidget(hint)
        bottom_lay.addWidget(stretch_spacer())

        self._send = PrimaryButton("发送", icon="arrow-up")
        self._send.clicked.connect(self._emit)
        bottom_lay.addWidget(self._send)
        lay.addWidget(bottom)

    # -----------------------------------------------------------------
    def eventFilter(self, obj, event):  # noqa: N802
        from PyQt6.QtCore import QEvent

        if obj is self._edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    return False
                self._emit()
                return True
        return super().eventFilter(obj, event)

    def _emit(self) -> None:
        text = self._edit.toPlainText().strip()
        if not text:
            return
        self._edit.clear()
        self.submitted.emit(text)

    def text(self) -> str:
        return self._edit.toPlainText()

    def set_text(self, value: str) -> None:
        self._edit.setPlainText(value)
        self._edit.moveCursor(self._edit.textCursor().MoveOperation.End)
        self._edit.setFocus()

    def focus(self) -> None:
        self._edit.setFocus()
