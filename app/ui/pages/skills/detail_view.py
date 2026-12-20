"""技能中心 · 技能详情视图。

技能详情通过内部 Tab 承载：概览 / 输入参数 / 产出结构 / 执行与安全。

## 这一页的三条纪律（2026-09-28 接真时定）

1. **只显示核心给得出的东西。** 风险级别、绑定工具的显示名与可用性、产出结构
   都是核心算好的**派生值**（设计 §7.3.8 派生表）—— 界面只翻译、不自己算。
2. **这一页没有"命令"。** 技能的执行只能是「用哪个已登记工具 + 传什么参数」
   （红线：命令参数化、禁 shell 拼接）。接真前这里挂着一块**命令模板**
   代码块，那是设计走样，已删 —— **别再加回来**。
3. **空的地方如实说空**：绑定工具不可用时，产出结构**不显示**（核心给不出来），
   而不是显示一张空表让人以为"这个技能没有产出"。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import StatusBadge, Tag, make_badge_spec
from ...widgets.banner import Banner
from ...widgets.base import FlowLayout, IconBox, stretch_spacer
from ...widgets.button import GhostButton, SecondaryButton
from ...components.card import Card, CardHeader
from ...components.descriptions import Descriptions
from ...components.page import ScrollPane
from ...components.table import Column, DataTable
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers.specs.skills import (
    CATEGORY_TONE,
    SAFETY_POLICY,
    SKILL_STATUS_TONE,
)
from ....infrastructure.providers.specs.tools import RISK_TONE
from ...theme import tokens

TAB_TITLES = ["概览", "输入参数", "产出结构", "执行与安全"]

_SAFETY_LABELS = [
    ("egress", "出站通道"),
    ("redirect", "HTTP 重定向"),
    ("fail_closed", "失败处理"),
    ("audit", "审计留痕"),
]


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class SkillDetailView(ScrollPane):
    """单个技能的详情。"""

    backRequested = pyqtSignal()
    editRequested = pyqtSignal(str)

    #: 请求启用 / 停用 —— 带**编号 / 名字 / 目标状态**（与列表页同一个出口）。
    toggleRequested = pyqtSignal(str, str, bool)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._skill: dict[str, Any] | None = None
        self._tab_index = 0
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_overview,
            self._tab_input,
            self._tab_output,
            self._tab_execution,
        ]
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._build_header())
        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._render_tab)
        self.add(self.tabs)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(16)
        self.add(self._body, 1)

    def _build_header(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        back = GhostButton("返回技能列表", icon="chevron-left")
        back.clicked.connect(self.backRequested.emit)
        lay.addWidget(back, 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 2, 0, 0)
        text_box.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self._icon_box = IconBox("zap", tokens.PALETTE["primary"],
                                 tokens.PALETTE["primary_soft"], size=30, icon_size=16,
                                 radius=tokens.RADIUS["lg"])
        title_row.addWidget(self._icon_box, 0, Qt.AlignmentFlag.AlignVCenter)
        self._title = QLabel("—")
        self._title.setObjectName("DetailTitle")
        title_row.addWidget(self._title, 0, Qt.AlignmentFlag.AlignVCenter)
        self._badges = QWidget()
        self._badges_lay = QHBoxLayout(self._badges)
        self._badges_lay.setContentsMargins(0, 0, 0, 0)
        self._badges_lay.setSpacing(6)
        title_row.addWidget(self._badges, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(stretch_spacer())
        text_box.addLayout(title_row)

        self._meta = QLabel("")
        self._meta.setObjectName("DetailMeta")
        # 允许换行，否则这行长文本会把头部撑宽，把右侧操作按钮挤出可视区
        self._meta.setWordWrap(True)
        text_box.addWidget(self._meta)
        lay.addLayout(text_box, 1)

        actions = QWidget()
        act_lay = QHBoxLayout(actions)
        act_lay.setContentsMargins(0, 2, 0, 0)
        act_lay.setSpacing(8)
        edit_btn = SecondaryButton("编辑技能", icon="edit")
        edit_btn.clicked.connect(
            lambda: self.editRequested.emit(self._skill["id"] if self._skill else "")
        )
        act_lay.addWidget(edit_btn)
        # ⚠️ 这里**没有**「测试运行」：那要真建任务真执行，核心契约里刻意没有声明
        #    （声明了就是一个"调了必然失败"的假入口）。留一个点了没反应的按钮更糟。
        self._toggle_btn = SecondaryButton("停用", icon="ban")
        self._toggle_btn.clicked.connect(self._on_toggle)
        act_lay.addWidget(self._toggle_btn)
        lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignTop)
        return box

    def _on_toggle(self) -> None:
        skill = self._skill or {}
        if not skill:
            return
        self.toggleRequested.emit(skill["id"], skill["name"], skill["status_key"] != "enabled")

    # -----------------------------------------------------------------
    def load(self, skill_id: str) -> bool:
        """载入一条技能。返回 False = 没找到（调用方据此**不要**切到详情页）。

        ⚠️ 判"没找到"不能只比 `None`：核心没连上时取数层给的是**空形状**（`{}`），
        不是 `None` —— 只比 None 会一路走进来然后 KeyError，整页打不开。
        """
        skill = services.skill.detail(skill_id)
        if not skill or not skill.get("id"):
            self._notify(f"未找到技能 {skill_id}")
            return False
        self._skill = skill

        self._title.setText(skill["name"])
        self._meta.setText(
            f"{skill['id']}   ·   {skill['category']}   ·   {skill['version']}   ·   "
            f"绑定工具 {skill['tool_display']}   ·   超时 {skill['timeout_text']}"
        )
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._badges_lay.addWidget(StatusBadge(
            skill["status"], tone_name=SKILL_STATUS_TONE.get(skill["status"], "neutral")
        ))
        self._badges_lay.addWidget(Tag(
            skill["category"], tone_name=CATEGORY_TONE.get(skill["category"], "neutral")
        ))
        self._badges_lay.addWidget(StatusBadge(
            f"风险 {skill['risk_level']}",
            tone_name=RISK_TONE.get(skill["risk_level_key"], "neutral"),
        ))
        self._toggle_btn.setText("停用" if skill["status_key"] == "enabled" else "启用")
        # ⚠️ 走 `Button.set_icon`（名字 → 图标），**不是 Qt 的 `setIcon`**
        #    —— 后者要一个 `QIcon`，传字符串会当场 TypeError 把整页打不开
        #    （2026-09-28 修：这条路径只有真点进详情才走到，静态检查与
        #      "没连核心"的界面体检都覆盖不到它）。
        self._toggle_btn.set_icon("ban" if skill["status_key"] == "enabled" else "check")

        self.tabs.set_current(self._tab_index)
        self._render_tab(self._tab_index)
        self.scroll_to_top()
        return True

    def _render_tab(self, index: int) -> None:
        self._tab_index = index
        clear_layout(self._body_lay)
        if self._skill is None:
            return
        for widget in self._builders[index]():
            self._body_lay.addWidget(widget)
        if index in (0, 1, 2):
            self._body_lay.addStretch(1)

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    # -----------------------------------------------------------------
    def _table_card(
        self,
        title: str,
        icon: str,
        columns: list[Column],
        rows: list[dict[str, Any]],
        *,
        subtitle: str | None = None,
        footer_text: str | None = None,
        empty_text: str | None = None,
    ) -> Card:
        card = Card(padding=0, spacing=0)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head_wrap = QWidget()
        head_wrap.setObjectName("CardToolbar")
        head_lay = QHBoxLayout(head_wrap)
        head_lay.setContentsMargins(16, 14, 16, 12)
        head_lay.setSpacing(0)
        head_lay.addWidget(CardHeader(
            title, icon=icon, icon_color=tokens.PALETTE["primary"], subtitle=subtitle
        ))
        lay.addWidget(head_wrap)

        if rows:
            table = DataTable(columns, rows, row_height=46, header_height=38,
                              table_id=title)
            table.setObjectName("TableScroll")
            table.setMinimumHeight(min(84 + 46 * len(rows), 420))
            lay.addWidget(table)
        elif empty_text:
            # 空的地方**如实说空**，不画一张空表（空表看起来像"真的没有"）。
            wrap = QWidget()
            wrap_lay = QHBoxLayout(wrap)
            wrap_lay.setContentsMargins(16, 4, 16, 14)
            note = QLabel(empty_text)
            note.setObjectName("CapabilityEmpty")
            note.setWordWrap(True)
            wrap_lay.addWidget(note)
            lay.addWidget(wrap)

        if footer_text:
            foot = QWidget()
            foot.setObjectName("CardFooter")
            foot_lay = QHBoxLayout(foot)
            foot_lay.setContentsMargins(16, 10, 16, 12)
            foot_lay.setSpacing(0)
            note = QLabel(footer_text)
            note.setObjectName("CardSubtitle")
            foot_lay.addWidget(note)
            foot_lay.addWidget(stretch_spacer())
            lay.addWidget(foot)

        card.add(inner, 1)
        return card

    # -----------------------------------------------------------------
    # 各 Tab
    # -----------------------------------------------------------------
    def _tab_overview(self) -> list[QWidget]:
        skill = self._skill or {}

        info = Card(title="技能信息", icon="info",
                    icon_color=tokens.PALETTE["primary"], spacing=14)
        info.add(Descriptions([
            ("技能编号", skill["id"]),
            ("技能分类", Tag(skill["category"],
                         tone_name=CATEGORY_TONE.get(skill["category"], "neutral"))),
            ("版本", skill["version"]),
            ("状态", StatusBadge(skill["status"],
                              tone_name=SKILL_STATUS_TONE.get(skill["status"], "neutral"))),
            ("绑定工具", skill["tool_display"]),
            # 风险级别：**派生值**（= 绑定工具的风险级别），核心每次读取时现算。
            ("风险级别", StatusBadge(
                skill["risk_level"],
                tone_name=RISK_TONE.get(skill["risk_level_key"], "neutral"),
            )),
            ("执行超时", skill["timeout_text"]),
            ("并发度", str(skill["max_concurrency"])),
        ], columns=4))

        desc = Card(title="技能说明", icon="zap",
                    icon_color=tokens.PALETTE["primary"], spacing=12)
        body = QLabel(skill["description"] or "（这条技能没有写说明）")
        body.setObjectName("DescValue")
        body.setWordWrap(True)
        desc.add(body)
        desc.add(Banner(
            "技能是「工具能力」与「AI」之间的抽象层：工具是 Nmap / Nuclei 这类可执行程序，"
            "技能则是被平台封装、带参数约定与出站约束的可调用单元。"
            "AI 与工作流调用的是技能，不直接拼命令。",
            tone_name="info",
        ))
        if not skill["tool_resolved"]:
            # 工具不可用时**必须说出来** —— 否则使用者以为这条技能能跑，而它一跑就被拒。
            desc.add(Banner(
                f"绑定的工具「{skill['tool']}」当前不可用（未登记，或外部工具已被停用）——"
                "这条技能暂时跑不起来，请先到「工具与集成」里把它登记或启用。",
                tone_name="warning",
            ))

        who = Card(title="谁能调用它", icon="share",
                   icon_color=tokens.PALETTE["primary"], spacing=12)
        who.add(Banner(
            "技能是**共用**的能力单元：AI 助手 / 智能体 / 工作流 / 人工任务走的是同一份技能清单。"
            "目前已经落地的是「人工任务」与「AI 助手」两条路 ——"
            "智能体与工作流的技能节点尚未落地，所以现在没有别的角色会引用这条技能。",
            tone_name="neutral",
        ))

        return [info, desc, who]

    def _tab_input(self) -> list[QWidget]:
        skill = self._skill or {}
        columns = [
            Column("name", "参数名", kind="icon_text", stretch=True),
            Column("type", "类型", kind="muted", width=140),
            Column("required", "必填", kind="badge", width=88),
            Column("default", "默认值", kind="muted", width=180),
            Column("desc", "说明", kind="muted", width=360),
        ]
        rows = [{
            "name": {"text": item["name"], "icon": "key",
                     "color": tokens.PALETTE["text_secondary"]},
            "type": item["type"],
            "required": make_badge_spec("必填" if item["required"] else "可选",
                                        "danger" if item["required"] else "neutral"),
            "default": item["default"],
            "desc": item["desc"],
        } for item in skill["input_schema"]]

        return [self._table_card(
            "输入参数", "key", columns, rows,
            subtitle="技能被调用时必须满足的参数约定（写进核心的 input_schema）",
            footer_text="约定里带 additionalProperties: false —— 未知参数一律拒绝"
                        "（核心在写入时校验，界面不自己判）。",
            empty_text="这条技能没有声明任何参数（它的参数约定是空对象）。",
        )]

    def _tab_output(self) -> list[QWidget]:
        skill = self._skill or {}
        columns = [
            Column("field", "字段", kind="icon_text", stretch=True),
            Column("type", "类型", kind="muted", width=180),
            Column("optional", "可能缺席", kind="badge", width=110),
            Column("desc", "说明", kind="muted", width=420),
        ]
        rows = [{
            "field": {"text": item["field"], "icon": "layers",
                      "color": tokens.PALETTE["text_secondary"]},
            "type": item["type"],
            "optional": make_badge_spec("可能缺席" if item["optional"] else "必有",
                                        "neutral" if item["optional"] else "success"),
            "desc": item["desc"],
        } for item in skill["output_schema"]]

        empty = ("绑定的工具当前不可用，产出结构暂不可知 ——"
                 "先到「工具与集成」把它登记或启用，这里就会显示出来。")
        card = self._table_card(
            "产出结构", "layers", columns, rows,
            subtitle="技能返回给调用方的结构化结果",
            footer_text="⚠️ 这张表**不是技能自己的**：它直接来自绑定工具的产出字段表"
                        "（设计 §7.3.8 派生表）—— 技能这边不另存一份，"
                        "否则会出现「技能说有这么个字段、真跑起来却没有」。",
            empty_text=empty,
        )
        return [card]

    def _tab_execution(self) -> list[QWidget]:
        skill = self._skill or {}

        exec_card = Card(title="执行配置", icon="terminal",
                         icon_color=tokens.PALETTE["primary"],
                         subtitle="技能自己不执行任何东西 —— 执行只有一条路：建任务 → 执行器",
                         spacing=14)
        exec_card.add(Descriptions([
            ("绑定工具", skill["tool_display"]),
            ("执行超时", skill["timeout_text"]),
            ("并发度", str(skill["max_concurrency"])),
            ("参数个数", str(len(skill["input_schema"]))),
        ], columns=4))
        # ⚠️ 这里**曾经挂着一块「命令模板」代码块** —— 那是设计走样：
        #    技能的执行只能是「绑定哪个已登记工具 + 传什么参数」，
        #    平台按参数数组拼装命令，**禁止 shell 字符串拼接**（红线）。
        #    所以这一页与这一格都不该出现任何"可执行文本"。别再加回来。
        exec_card.add(Banner(
            "技能里**没有命令**：它能跑什么完全由「绑定工具 + 参数」决定。"
            "命令由平台按参数数组拼装（命令参数化、禁止 shell 字符串拼接），"
            "所以这里不会、也不该出现任何命令模板。",
            tone_name="info",
        ))

        perm_card = Card(title="平台统一的安全护栏", icon="shield-lock",
                         icon_color=tokens.PALETTE["primary"],
                         subtitle="由 Go Core 单点强制，界面层与 Python 层不得单独实现；"
                                  "这几条**不随技能变化**",
                         spacing=14)

        for key, label in _SAFETY_LABELS:
            value = SAFETY_POLICY.get(key)
            text = "是" if value is True else str(value)
            perm_card.add(self._safety_row(label, text))
        return [exec_card, perm_card]

    @staticmethod
    def _safety_row(label: str, value: str) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        name = QLabel(label)
        name.setObjectName("SettingLabel")
        name.setFixedWidth(150)
        lay.addWidget(name)
        text = QLabel(value)
        text.setObjectName("SettingDesc")
        text.setWordWrap(True)
        lay.addWidget(text, 1)
        return row

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
