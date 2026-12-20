"""详情面板 —— 内网辅助范式（旧工程 inner_page.py 的 WikiDetail）。

结构（自上而下）：
    标签行（标签 chips；V1.2 删「← 返回列表」钮 —— 回选择页 = 重新点
    「Payload 速查」页签，on_enter→refresh 会带回条目选择页）
    → 头部（标题行 = 渐变标题 + 行尾同步徽标；说明 / 使用前确认卡）
    → 分段页签（各自 show/hide，单滚动容器）：
        payload = Payload 列表 / 攻击链路 / 分析详解 / 学习过程
        tool    = 命令列表 / 安装说明
    Payload 列表页签内：
        头行（标准 Payload · N/M 条可复制 · WAF 徽标 · 筛选当前 Payload…
        · 复制当前列表）→ 目标地址行（L-3）→ 普通/WAF 两档（I-6）
        → 命令卡流 → 参考资料卡（R-3，常显）

V1.1 视觉保真（所有者对照旧工程截图复核后）：渐变蓝紫大标题（GradientTitle，
旧工程同款自绘）、使用前确认白卡+青勾、分段页签改描边按钮组（SectionTabs，
旧工程 QTabBar 同款）、标签 chips 与复制类按钮走青碧 accent（success 语义色）、
命令块青左边条 —— 全部颜色仍取自 tokens，无硬编码。

V1.5（所有者裁定撤元信息卡）：分类/子分类与左树选中路径重复，难度/更新
时间对速查动线无决策价值，右侧 230px 元信息卡整卡撤下；「同步」是 G-7 的
唯一界面落点，挪为标题行行尾徽标（已同步=青 / 同步失败=警示红 / 其余=灰）。

验收契约（端到端 ㉝）：`detail_scroll`（AGPL-3.0 出处 QLabel 必须在其内）、
`target_input`、`mode_switch.set_value(...)`。缺哪段数据显哪段的诚实空态。

L-1：只有复制类按钮。L-3：target_input 的值不进任何出站调用。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
    QTabBar, QVBoxLayout, QWidget,
)

from ....theme import tokens
from ....widgets.empty_state import EmptyState
from ....widgets.inputs import TextInput
from .step_item import _CmdBlock, accent, outline_button
from .view_model import PayloadVM

#: 复制全部的按钮回显时长。
_COPIED_FEEDBACK_MS = 1200


def _section_cap(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet("font-weight: 600;")
    return lbl


def _card_divider() -> QFrame:
    """卡间分隔线（V1.4，Payloader 原版同款）：相邻两张命令卡之间的 1px 横线。

    命令卡自带浅色描边、卡与卡之间原来只有 8px 空白带，连续翻命令时边界含糊；
    这条线让每张卡的结束位置一目了然。颜色取 border 令牌（与卡片描边同权重，
    双主题同构）；线自身无子控件，实例样式表不会外溢。
    """
    line = QFrame()
    line.setObjectName("quickref_card_divider")
    line.setFixedHeight(1)
    line.setStyleSheet(f"background: {tokens.PALETTE['border']}; border: none;")
    return line


def _body_label(text: str, color: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if color:
        lbl.setStyleSheet(f"color: {color};")
    return lbl


class GradientTitle(QLabel):
    """知识条目大标题：蓝→紫渐变字（旧工程 GradientTitle 同款自绘）。

    渐变端点绘制时读当前主题令牌（primary → purple），浅深两套各自成色；
    主题切换由 MainWindow.rebuild_for_theme 重建整页，无残留旧色。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setWordWrap(True)

    def paintEvent(self, ev) -> None:
        painter = QPainter(self)
        grad = QLinearGradient(0, 0, self.width(), 0)
        grad.setColorAt(0.0, QColor(tokens.PALETTE["primary"]))
        grad.setColorAt(1.0, QColor(tokens.PALETTE["purple"]))
        font = QFont(self.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QPen(QBrush(grad), 0))
        painter.drawText(
            self.rect(),
            int(Qt.TextFlag.TextWordWrap) | int(Qt.AlignmentFlag.AlignLeft)
            | int(Qt.AlignmentFlag.AlignVCenter),
            self.text())


class SectionTabs(QWidget):
    """分段页签：描边按钮组（旧工程 InnerWikiShell QTabBar 同款）。

    内容自适应宽、整体左对齐（不随窗口拉伸漂移）；选中档 = 青碧字 + 青描边。
    对外接口与 SegmentedControl 同形（changed(str) / set_value(value, emit)），
    e2e 的 `mode_switch.set_value("waf", emit=True)` 无感切换。
    """

    changed = pyqtSignal(str)

    def __init__(
        self,
        options: list[tuple[str, str]],
        *,
        current: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._values = [value for value, _label in options]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        fg, _bg = accent()
        bar = self._bar = QTabBar()
        bar.setExpanding(False)
        bar.setCursor(Qt.CursorShape.PointingHandCursor)
        # 覆写全局下划线式 QTabBar：描边按钮组（仅本实例生效）。
        bar.setStyleSheet(
            "QTabBar { background: transparent; }"
            f"QTabBar::tab {{ background: {tokens.PALETTE['bg_surface']};"
            f" color: {tokens.PALETTE['text_secondary']};"
            f" border: 1px solid {tokens.PALETTE['border']};"
            f" border-radius: {tokens.RADIUS['md']}px; padding: 5px 14px;"
            f" margin-right: {tokens.SPACE['sm']}px; }}"
            f"QTabBar::tab:selected {{ color: {fg};"
            f" border: 1px solid {fg}; }}"
            f"QTabBar::tab:hover {{ color: {fg}; }}")
        for _value, label in options:
            bar.addTab(label)
        bar.currentChanged.connect(self._on_changed)
        lay.addWidget(bar, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        self._current = current if current in self._values else (
            self._values[0] if self._values else "")
        if self._current:
            bar.blockSignals(True)
            bar.setCurrentIndex(self._values.index(self._current))
            bar.blockSignals(False)

    def _on_changed(self, index: int) -> None:
        if 0 <= index < len(self._values):
            self._current = self._values[index]
            self.changed.emit(self._current)

    def value(self) -> str:
        return self._current

    def set_value(self, value: str, *, emit: bool = False) -> None:
        if value not in self._values or value == self._current:
            return
        index = self._values.index(value)
        if emit:
            # currentChanged → _on_changed → changed.emit，单一发射路径。
            self._bar.setCurrentIndex(index)
        else:
            self._bar.blockSignals(True)
            self._bar.setCurrentIndex(index)
            self._bar.blockSignals(False)
            self._current = value


class _StepCard(QFrame):
    """攻击链路步骤卡（无命令体，内网辅助同款：编号 + 标题 + 说明）。"""

    def __init__(self, title: str, desc: str, parent=None):
        super().__init__(parent)
        self.setObjectName("quickref_cmd_card")
        self.setStyleSheet(
            f"#quickref_cmd_card {{ border: 1px solid {tokens.PALETTE['border']};"
            f" border-radius: {tokens.RADIUS['md']}px;"
            f" background: {tokens.PALETTE['bg_surface']}; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(tokens.SPACE["sm"], tokens.SPACE["xs"],
                               tokens.SPACE["sm"], tokens.SPACE["xs"])
        lay.setSpacing(4)
        t = QLabel(title)
        t.setWordWrap(True)
        t.setStyleSheet("font-weight: 600;")
        lay.addWidget(t)
        if desc:
            lay.addWidget(_body_label(desc, tokens.PALETTE["text_secondary"]))


class DetailPane(QWidget):
    """详情：空态 / 错误态 / 完整渲染三态。"""

    copied = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.detail_scroll = QScrollArea()
        self.detail_scroll.setObjectName("quickref_detail")
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(tokens.SPACE["md"], 0,
                                          tokens.SPACE["md"], tokens.SPACE["md"])
        self._body_lay.setSpacing(tokens.SPACE["sm"])
        self._body_lay.addStretch(1)
        self.detail_scroll.setWidget(self._body)
        lay.addWidget(self.detail_scroll, 1)

        self.detail_empty = EmptyState(
            icon="zap", title="选择一个条目", compact=True,
            description="从左侧目录选择条目，查看说明、命令、攻击链与防护建议。",
        )
        lay.addWidget(self.detail_empty)

        self._vm: PayloadVM | None = None
        self._mode = "normal"
        self.target_input: TextInput | None = None
        self.mode_switch: SectionTabs | None = None
        self.section_tabs: SectionTabs | None = None
        self.copy_all_btn = None
        self.filter_ed = None
        self.count_lbl = None
        #: 命令卡分两组：列表页签步骤卡 / 安装页签卡（目标替换要遍历全部）。
        self._install_blocks: list[_CmdBlock] = []
        self._step_blocks: list[_CmdBlock] = []
        #: 卡间分隔线与各卡的筛选命中态（V1.4）：线跟着两邻卡走，不剩悬空线。
        self._step_dividers: list[QFrame] = []
        self._block_matched: list[bool] = []
        self._sections: dict[str, QWidget] = {}

    # -----------------------------------------------------------------
    # 对外（视图层转发 e2e 契约）
    # -----------------------------------------------------------------
    def clear(self, title: str = "选择一个条目",
              desc: str = "从左侧目录选择条目，查看说明、命令、攻击链与防护建议。") -> None:
        self._vm = None
        self._teardown_body()
        self.detail_empty.setVisible(True)
        self.detail_empty._title_label.setText(title)
        if self.detail_empty._desc_label is not None:
            self.detail_empty._desc_label.setText(desc)
        self.detail_scroll.setVisible(False)

    def render_error(self, text: str) -> None:
        self.clear("打不开详情", text)

    def _all_blocks(self) -> list[_CmdBlock]:
        return [*self._install_blocks, *self._step_blocks]

    # -----------------------------------------------------------------
    # 渲染
    # -----------------------------------------------------------------
    def render(self, vm: PayloadVM, *, mode: str = "normal") -> None:
        self._vm = vm
        self._mode = mode
        self._teardown_body()
        self.detail_empty.setVisible(False)
        self.detail_scroll.setVisible(True)

        self._body_lay.addWidget(self._build_tags_row(vm))
        self._body_lay.addWidget(self._build_head(vm))
        self._body_lay.addWidget(self._build_sections(vm))
        self._body_lay.addStretch(1)
        self.set_section("list")

    def _teardown_body(self) -> None:
        while self._body_lay.count() > 1:
            item = self._body_lay.takeAt(0)
            if (w := item.widget()) is not None:
                w.deleteLater()
        self._install_blocks = []
        self._step_blocks = []
        self._step_dividers = []
        self._block_matched = []
        self._sections = {}
        self.target_input = None
        self.mode_switch = None
        self.section_tabs = None
        self.copy_all_btn = None
        self.filter_ed = None
        self.count_lbl = None

    # ---------------- 返回行 / 头部 ----------------
    def _build_tags_row(self, vm: PayloadVM) -> QWidget:
        """标签行（V1.2 起「← 返回列表」已删：回选择页 = 重新点页签）。"""
        row = QHBoxLayout()
        row.setSpacing(tokens.SPACE["sm"])
        for tg in vm.tags[:8]:
            row.addWidget(self._chip(tg.upper()))
        row.addStretch(1)
        wrap = QWidget()
        wrap.setLayout(row)
        return wrap

    def _build_head(self, vm: PayloadVM) -> QWidget:
        """头部：标题行（渐变标题 + 行尾同步徽标）/ 说明 / 使用前确认卡。

        V1.5 撤右侧 230px 元信息卡（所有者裁定）：分类/子分类与左树选中
        路径重复、难度/更新对速查动线无决策价值；同步徽标见 `_sync_badge`。
        """
        head = QVBoxLayout()
        head.setSpacing(tokens.SPACE["sm"])
        title_row = QHBoxLayout()
        title_row.setSpacing(tokens.SPACE["sm"])
        title = GradientTitle(vm.title or "（无标题）")
        title.setObjectName("quickref_detail_title")
        title.setFont(tokens.make_font("h1", "bold"))
        title_row.addWidget(title, 1)
        badge = self._sync_badge(vm)
        if badge is not None:
            title_row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addLayout(title_row)
        if vm.content.strip():
            head.addWidget(_body_label(vm.content,
                                       tokens.PALETTE["text_secondary"]))
        if vm.kind == "payload" and vm.prerequisites:
            head.addWidget(self._build_prereq(vm.prerequisites))
        wrap = QWidget()
        wrap.setLayout(head)
        return wrap

    @staticmethod
    def _sync_badge(vm: PayloadVM) -> QLabel | None:
        """同步徽标（G-7 唯一界面落点，V1.5 自元信息卡迁到标题行行尾）。

        已同步 = 青碧 accent / 同步失败（sync_failed）= 警示红 —— G-7 要求
        失败走警示分支不静默，绝不与普通灰徽标混同 / 其余（未同步等）= 中性灰。
        """
        if not vm.sync_display:
            return None
        if vm.sync_status == "failed":
            fg, bg = tokens.tone("danger")
        elif vm.sync_status == "synced":
            fg, bg = accent()
        else:
            fg, bg = tokens.tone("neutral")
        badge = QLabel(vm.sync_display)
        badge.setObjectName("quickref_sync_badge")
        badge.setStyleSheet(
            f"color: {fg}; background: {bg};"
            f"border-radius: {tokens.RADIUS['sm']}px; padding: 2px 8px;"
            f"font-size: {tokens.FONT_SIZE['small']}px; font-weight: 600;")
        return badge

    def _build_prereq(self, items: list[str]) -> QFrame:
        """使用前确认卡（白底 + 青勾，旧工程 PrereqCard 同款）—— 有数据才出现。"""
        fg, _bg = accent()
        card = QFrame()
        card.setObjectName("quickref_prereq_card")
        card.setStyleSheet(
            f"#quickref_prereq_card {{ border: 1px solid {tokens.PALETTE['border']};"
            f" border-radius: {tokens.RADIUS['md']}px;"
            f" background: {tokens.PALETTE['bg_surface']}; }}")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(tokens.SPACE["lg"], tokens.SPACE["md"],
                               tokens.SPACE["lg"], tokens.SPACE["md"])
        lay.setSpacing(6)
        cap = QHBoxLayout()
        mark = QLabel("✓")
        mark.setStyleSheet(f"color: {fg}; font-weight: 700;")
        cap.addWidget(mark)
        cap.addWidget(_section_cap("使用前确认"))
        cap.addStretch(1)
        lay.addLayout(cap)
        for text in items:
            row = QHBoxLayout()
            row.setSpacing(6)
            m = QLabel("✓")
            m.setStyleSheet(f"color: {fg};")
            m.setAlignment(Qt.AlignmentFlag.AlignTop)
            row.addWidget(m)
            row.addWidget(_body_label(text), 1)
            wrap = QWidget()
            wrap.setLayout(row)
            lay.addWidget(wrap)
        return card

    def _chip(self, text: str) -> QLabel:
        """标签 chip：薄荷底青字（旧工程 WikiChip 同款，V1.1 视觉保真）。"""
        fg, bg = accent()
        chip = QLabel(text)
        chip.setStyleSheet(
            f"color: {fg};"
            f"background: {bg};"
            f"border-radius: {tokens.RADIUS['sm']}px; padding: 2px 8px;"
            f"font-size: {tokens.FONT_SIZE['small']}px; font-weight: 600;")
        return chip

    # ---------------- 分段页签 ----------------
    def _build_sections(self, vm: PayloadVM) -> QWidget:
        if vm.kind == "payload":
            tabs = [("list", "Payload 列表"), ("chain", "攻击链路"),
                    ("analysis", "分析详解"), ("learn", "学习过程")]
        else:
            tabs = [("list", "命令列表"), ("install", "安装说明")]
        builders = {
            "list": self._build_list_section,
            "chain": self._build_chain_section,
            "analysis": self._build_analysis_section,
            "learn": self._build_learn_section,
            "install": self._build_install_section,
        }
        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(tokens.SPACE["sm"])
        self.section_tabs = SectionTabs(tabs, current="list")
        self.section_tabs.setObjectName("quickref_section_tabs")
        self.section_tabs.changed.connect(self.set_section)
        host_lay.addWidget(self.section_tabs)
        for key, _label in tabs:
            page = builders[key](vm)
            self._sections[key] = page
            page.setVisible(key == "list")
            host_lay.addWidget(page)
        return host

    def set_section(self, value: str) -> None:
        if value not in self._sections:
            value = "list"
        for name, page in self._sections.items():
            page.setVisible(name == value)
        # 换段回到页首，不沿用上一段的浏览位置（内网辅助同规）。
        self.detail_scroll.verticalScrollBar().setValue(0)

    # ---------------- Payload 列表 / 命令列表段 ----------------
    def _build_list_section(self, vm: PayloadVM) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(tokens.SPACE["sm"])

        # 头行（内网辅助范式：标题 · 计数 · WAF 徽标 · 筛选 · 复制当前列表）
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(_section_cap(
            "标准 Payload" if vm.kind == "payload" else "工具命令"))
        self.count_lbl = QLabel()
        self.count_lbl.setObjectName("quickref_list_count")
        self.count_lbl.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};")
        row.addWidget(self.count_lbl)
        if vm.kind == "payload":
            waf_chip = QLabel(
                f"{len(vm.waf_variants)} 条 WAF 绕过"
                if vm.waf_variants else "无 WAF 绕过内容")
            fg, bg = tokens.tone("success" if vm.waf_variants else "neutral")
            waf_chip.setStyleSheet(
                f"color: {fg}; background: {bg};"
                f"border-radius: {tokens.RADIUS['sm']}px; padding: 0px 6px;"
                f"font-size: {tokens.FONT_SIZE['small']}px;")
            row.addWidget(waf_chip)
        row.addStretch(1)
        self.filter_ed = QLineEdit()
        self.filter_ed.setObjectName("quickref_filter")
        self.filter_ed.setPlaceholderText("筛选当前 Payload…")
        self.filter_ed.setClearButtonEnabled(True)
        self.filter_ed.setFixedWidth(240)
        self.filter_ed.textChanged.connect(self._filter_blocks)
        row.addWidget(self.filter_ed)
        self.copy_all_btn = outline_button("复制当前列表", padding="5px 14px")
        self.copy_all_btn.setObjectName("quickref_copy_all")
        self.copy_all_btn.clicked.connect(self._on_copy_all)
        row.addWidget(self.copy_all_btn)
        lay.addLayout(row)

        # 目标地址（I-5 / L-3）：值只在本面板与命令卡内存里。
        target_row = QHBoxLayout()
        target_row.setSpacing(6)
        target_label = QLabel("目标地址")
        target_label.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};")
        target_row.addWidget(target_label)
        self.target_input = TextInput(
            "填目标地址（如 10.0.0.5）；只在本页生效，不会被保存")
        self.target_input.setObjectName("quickref_target_input")
        self.target_input.textChanged.connect(self._on_target_changed)
        target_row.addWidget(self.target_input, 1)
        lay.addLayout(target_row)

        if vm.kind == "payload" and vm.waf_variants:
            self.mode_switch = SectionTabs(
                [("normal", "普通模式"), ("waf", "WAF 绕过")], current=self._mode)
            self.mode_switch.setObjectName("quickref_mode_switch")
            self.mode_switch.changed.connect(self._on_mode_changed)
            lay.addWidget(self._wrap_layout(self.mode_switch))

        self._blocks_host = QVBoxLayout()
        self._blocks_host.setSpacing(tokens.SPACE["sm"])
        lay.addLayout(self._blocks_host)
        self._fill_blocks(vm)

        lay.addWidget(self._build_refs(vm))
        return page

    @staticmethod
    def _wrap_layout(widget: QWidget) -> QWidget:
        wrap = QWidget()
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(widget)
        return wrap

    def _fill_blocks(self, vm: PayloadVM) -> None:
        while self._blocks_host.count():
            item = self._blocks_host.takeAt(0)
            if (w := item.widget()) is not None:
                w.deleteLater()
        self._step_blocks = []
        self._step_dividers = []
        source: list = (
            list(vm.waf_variants) if (vm.kind == "payload"
                                      and self._mode == "waf")
            else [s for s in vm.steps if s.command])
        for index, step in enumerate(source):
            if vm.kind == "payload" and self._mode == "waf":
                title = f"WAF 绕过 {step.order}. {step.title or ''}"
            else:
                title = f"{step.order:02d} · {step.title or '命令'}"
            block = _CmdBlock(
                title, step.command,
                default_target=vm.default_target,
                platform_display=step.platform_display,
                description=step.description)
            block.copied.connect(self.copied.emit)
            block.set_target(self.target_input.text() if self.target_input else "")
            self._step_blocks.append(block)
            self._blocks_host.addWidget(block)
            # V1.4 卡间分隔线：插在两卡之间（末卡后不插，与参考资料卡自然相接）。
            if index < len(source) - 1:
                line = _card_divider()
                self._step_dividers.append(line)
                self._blocks_host.addWidget(line)
        if not self._step_blocks:
            self._blocks_host.addWidget(QLabel("（该条目没有命令正文）"))
        self._block_matched = [True] * len(self._step_blocks)
        self._update_count(len(self._step_blocks))

    def _build_refs(self, vm: PayloadVM) -> QWidget:
        card = QFrame()
        card.setObjectName("quickref_refs_card")
        card.setStyleSheet(
            f"#quickref_refs_card {{ border: 1px solid {tokens.PALETTE['border']};"
            f" border-radius: {tokens.RADIUS['md']}px;"
            f" background: {tokens.PALETTE['bg_subtle']}; }}")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(tokens.SPACE["sm"], tokens.SPACE["xs"],
                               tokens.SPACE["sm"], tokens.SPACE["xs"])
        lay.setSpacing(2)
        lay.addWidget(_section_cap("参考资料"))
        # R-3：来源与许可必须看得见（默认展开）。
        main_line = QLabel(f"来源：{vm.source or '—'} · 许可：{vm.license or '—'}")
        main_line.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(main_line)
        if vm.upstream_url:
            upstream = QLabel(f"上游仓库：{vm.upstream_url}")
            upstream.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(upstream)
        for ref_title, ref_url in vm.refs:
            ref = QLabel(f"{ref_title or '参考'}：{ref_url}")
            ref.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(ref)
        return card

    # ---------------- 攻击链路 / 分析详解 / 学习过程 / 安装 ----------------
    def _section_page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(tokens.SPACE["sm"])
        return page, lay

    def _build_chain_section(self, vm: PayloadVM) -> QWidget:
        page, lay = self._section_page()
        if not vm.chain:
            lay.addWidget(_body_label("（该条目暂无攻击链数据）",
                                      tokens.PALETTE["text_secondary"]))
            lay.addStretch(1)
            return page
        for index, step in enumerate(vm.chain):
            if index:
                lay.addWidget(_card_divider())
            lay.addWidget(_StepCard(f"{step.order:02d} · {step.title or '步骤'}",
                                    step.description))
        lay.addStretch(1)
        return page

    def _build_analysis_section(self, vm: PayloadVM) -> QWidget:
        page, lay = self._section_page()
        if not vm.analysis and not vm.opsec_tips:
            lay.addWidget(_body_label("（该条目暂无分析详解数据）",
                                      tokens.PALETTE["text_secondary"]))
            lay.addStretch(1)
            return page
        if vm.analysis:
            lay.addWidget(_section_cap("结果分析"))
            lay.addWidget(_body_label(vm.analysis))
        if vm.opsec_tips:
            lay.addWidget(_section_cap("OPSEC 注意事项"))
            fg, _bg = tokens.tone("warning")
            for i, tip in enumerate(vm.opsec_tips, 1):
                lay.addWidget(_body_label(f"{i}. {tip}", fg))
        lay.addStretch(1)
        return page

    def _build_learn_section(self, vm: PayloadVM) -> QWidget:
        page, lay = self._section_page()
        tut = vm.tutorial
        if not tut.has_content():
            lay.addWidget(_body_label(
                "（该条目暂无教程内容：概述 / 漏洞原理 / 利用要点 / 防御措施）",
                tokens.PALETTE["text_secondary"]))
            lay.addStretch(1)
            return page
        fg_ok, _bg_ok = tokens.tone("success")
        parts = [("概述", tut.overview, ""),
                 ("漏洞原理", tut.principle, ""),
                 ("利用要点", tut.usage, ""),
                 ("防御措施（防护建议）", tut.defense, fg_ok)]
        for cap, text, color in parts:
            if not text:
                continue
            lay.addWidget(_section_cap(cap))
            lay.addWidget(_body_label(text, color))
        lay.addStretch(1)
        return page

    def _build_install_section(self, vm: PayloadVM) -> QWidget:
        page, lay = self._section_page()
        if not vm.install:
            lay.addWidget(_body_label("（该工具暂无安装说明）",
                                      tokens.PALETTE["text_secondary"]))
            lay.addStretch(1)
            return page
        lay.addWidget(_section_cap("安装方法"))
        block = _CmdBlock("安装", vm.install, platform_display=vm.platform_display)
        block.copied.connect(self.copied.emit)
        self._install_blocks.append(block)
        lay.addWidget(block)
        lay.addStretch(1)
        return page

    # -----------------------------------------------------------------
    # 交互
    # -----------------------------------------------------------------
    def _on_target_changed(self, text: str) -> None:
        # L-3：值从这里只流向命令卡内存，没有任何出站路径。
        for block in self._all_blocks():
            block.set_target(text)

    def _on_mode_changed(self, value: str) -> None:
        self._mode = value
        if self._vm is not None:
            self._fill_blocks(self._vm)
            if self.filter_ed is not None:
                self._filter_blocks(self.filter_ed.text())

    def _update_count(self, visible: int) -> None:
        if self.count_lbl is not None:
            self.count_lbl.setText(f"{visible}/{len(self._step_blocks)} 条可复制")

    def _filter_blocks(self, text: str) -> None:
        text = text.strip().lower()
        visible = 0
        self._block_matched = []
        for block in self._step_blocks:
            matched = not text or text in block.haystack
            self._block_matched.append(matched)
            block.setVisible(matched)
            visible += matched
        self._update_dividers()
        self._update_count(visible)

    def _update_dividers(self) -> None:
        """分隔线跟着两邻卡的筛选结果走：任一邻卡被筛掉，线就藏（不剩悬空线）。"""
        for index, line in enumerate(self._step_dividers):
            left = self._block_matched[index] if index < len(self._block_matched) else True
            right = (self._block_matched[index + 1]
                     if index + 1 < len(self._block_matched) else True)
            line.setVisible(left and right)

    def _on_copy_all(self) -> None:
        texts = [b for b in self._step_blocks if b.isVisible() and b.current_text()]
        if not texts:
            return
        parts = [f"{n:02d}. {b._title_text}\n{b.current_text()}"
                 for n, b in enumerate(texts, 1)]
        QApplication.clipboard().setText("\n\n".join(parts))
        self.copied.emit(f"已复制 {len(parts)} 条命令")
        self.copy_all_btn.setText(f"已复制 {len(parts)} 条")
        QTimer.singleShot(_COPIED_FEEDBACK_MS,
                          lambda: self.copy_all_btn.setText("复制当前列表"))
