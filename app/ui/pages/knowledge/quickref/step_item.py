"""步骤命令卡 —— 速查台详情里的"每步一个独立命令卡"（内网辅助范式）。

对应旧工程 inner_page.py 的 `_PayloadCard`：序号标题 + 平台标注 + 说明 +
等宽命令正文（可选中）+ 右下「复制」。视觉走 SagePT tokens；V1.1 视觉保真
把内网辅助的青碧 accent 以 success 语义色落地（描边复制钮 / 命令块青左边条 /
青色平台标注），不再全灰。

⚠️ 验收契约（端到端 ㉝ 依赖，改动先看 scripts/dev/check_backend_ui.py）：
    · 类名保持 `_CmdBlock`（e2e `from ...quickref_view import _CmdBlock`）；
    · `_template` 属性 = 未替换模板原文（e2e 用它判断是否含 {{目标}}）；
    · `current_text()` = 替换后的成品（e2e 断言目标值出现在其中）；
    · **第一个创建的 QLabel 必须是标题**（e2e 取 findChildren(QLabel)[0]
      断言 WAF 档标题含「WAF 绕过」）—— 编号合并进标题文本，不单独建号牌；
    · `copied` 信号 / `set_target()` 对外形状与 B2 一致。

替换口径（B2 归一化后的唯一占位符是 {{目标}}）：填了目标地址用目标值，
没填则回落条目样例值（default_target）；两者皆无时占位符原样保留。

L-1：本控件只有「复制」一个按钮，没有任何执行控件。
L-3：`_value` 只存在于控件内存，控件销毁即消失，没有任何出站路径。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ....theme import tokens

#: 复制成功的回显时长（按钮文字短暂变化，toast 由视图层统一发）。
_COPIED_FEEDBACK_MS = 1200

#: 目标占位符（B2 归一化后的唯一写法）。
TARGET_PLACEHOLDER = "{{目标}}"


def accent() -> tuple[str, str]:
    """模块青碧 accent（内网辅助同款角色）：(主色, 薄荷底)。

    旧工程 InnerWikiShell 用专用青碧令牌；本工程不新增调色板 key，
    由 success 语义色承担同一角色（青绿系，双主题同构）。
    """
    return tokens.tone("success")


def outline_button(text: str, *, padding: str = "3px 12px") -> QPushButton:
    """青碧描边按钮（旧工程 WikiCopyAllBtn / 卡片「复制」同款形状）：
    白底 + 青描边 + 青字，悬停染薄荷底。"""
    fg, bg = accent()
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setStyleSheet(
        f"QPushButton {{ background: {tokens.PALETTE['bg_surface']};"
        f" color: {fg}; border: 1px solid {fg};"
        f" border-radius: {tokens.RADIUS['md']}px; padding: {padding};"
        f" font-weight: 600; }}"
        f"QPushButton:hover {{ background: {bg}; }}")
    return btn


def substitute_target(template: str, value: str) -> str:
    """{{目标}} → 目标值；无值原样返回（占位符诚实可见）。"""
    if not value:
        return template
    return template.replace(TARGET_PLACEHOLDER, value)


class _CmdBlock(QFrame):
    """一条命令卡：编号标题 + 平台标注 + 说明 + 等宽正文 + 复制。"""

    copied = pyqtSignal(str)

    def __init__(
        self,
        title: str,
        template: str,
        *,
        default_target: str = "",
        platform_display: str = "",
        description: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("quickref_cmd_card")
        self._template = template
        self._value = ""
        self._default_target = default_target
        self._title_text = title
        self._desc_text = description

        lay = QVBoxLayout(self)
        lay.setContentsMargins(tokens.SPACE["sm"], tokens.SPACE["xs"],
                               tokens.SPACE["sm"], tokens.SPACE["xs"])
        lay.setSpacing(6)

        # ⚠️ 标题必须是本控件创建的第一个 QLabel（e2e 契约，见文头）。
        fg, _bg = accent()
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        title_label = QLabel(title)
        title_label.setObjectName("CmdBlockTitle")
        title_label.setWordWrap(True)
        title_label.setStyleSheet("font-weight: 600;")
        head.addWidget(title_label, 1)
        if platform_display:
            plat = QLabel(platform_display)
            plat.setObjectName("CmdBlockPlatform")
            plat.setStyleSheet(
                f"color: {fg}; font-size: {tokens.FONT_SIZE['small']}px;")
            head.addWidget(plat, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(head)

        if description:
            desc = QLabel(description)
            desc.setObjectName("CmdBlockDesc")
            desc.setWordWrap(True)
            desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            desc.setStyleSheet(
                f"color: {tokens.PALETTE['text_secondary']};"
                f"font-size: {tokens.FONT_SIZE['small']}px;")
            lay.addWidget(desc)

        # 命令正文：等宽 + 自动换行 + 可选中（只读展示，无执行语义）。
        self._view = QLabel()
        self._view.setObjectName("CmdBlockBody")
        self._view.setWordWrap(True)
        self._view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        mono = QFont(self._view.font())
        mono.setFamily(tokens.mono_family())
        self._view.setFont(mono)
        # 内网辅助 WikiCmd 同款：浅底细边 + 青色左竖条（V1.1 视觉保真）。
        self._view.setStyleSheet(
            f"background: {tokens.PALETTE['bg_surface']};"
            f"border: 1px solid {tokens.PALETTE['border']};"
            f"border-left: 3px solid {fg};"
            f"border-radius: {tokens.RADIUS['md']}px;"
            f"padding: {tokens.SPACE['sm']}px;")
        lay.addWidget(self._view)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.addStretch(1)
        self.copy_btn = outline_button("复制")
        self.copy_btn.setObjectName("CmdBlockCopy")
        self.copy_btn.clicked.connect(self._on_copy)
        foot.addWidget(self.copy_btn)
        lay.addLayout(foot)

        self._rerender()

    # -----------------------------------------------------------------
    # 对外契约（与 B2 一致）
    # -----------------------------------------------------------------
    def set_target(self, value: str) -> None:
        """目标地址变了（I-5）：重算显示文本。值不外传、不落盘（L-3）。"""
        self._value = value.strip()
        self._rerender()

    def current_text(self) -> str:
        """复制用的成品：目标替换后的文本（没值时占位符原样保留）。"""
        return substitute_target(self._template, self._value
                                 or self._default_target)

    @property
    def haystack(self) -> str:
        """详情内筛选的匹配串：标题 + 说明 + 命令（小写），内网辅助同口径。"""
        return f"{self._title_text} {self._desc_text} {self._template}".lower()

    # -----------------------------------------------------------------
    def _on_copy(self) -> None:
        QApplication.clipboard().setText(self.current_text())
        self.copied.emit(self.current_text())
        # 按钮回显：短暂换字，不抢 toast 的戏（内网辅助同款交互）。
        self.copy_btn.setText("已复制 ✓")
        QTimer.singleShot(_COPIED_FEEDBACK_MS,
                          lambda: self.copy_btn.setText("复制"))

    def _rerender(self) -> None:
        self._view.setText(self.current_text())
