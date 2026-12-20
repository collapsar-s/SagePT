"""技能中心 · 技能管理视图（新建 / 编辑一个技能）。

## 这一页现在能做什么（2026-09-28 接真）

- ✅ **新建 · 编辑 · 删除 · 启用停用** —— 全部是真写（核心侧走审计三段式）。
- ✅ **绑定工具从「已登记工具」里选**（内置 + 外部），不是手打一个名字 ——
  核心在保存时会当场校验它能不能解析，绑一个不存在的工具会被拒。

## 表单里为什么没有这些字段（都是接真时删掉的）

| 删掉的字段 | 为什么 |
|---|---|
| **命令模板** | ⚠️ 红线：技能的执行只能是「绑定哪个已登记工具 + 传什么参数」，**不允许自由命令**（命令参数化、禁 shell 拼接）。这一格原来挂着一块 `nmap -sS …` 的命令模板 —— 那是设计走样，**别再加回来** |
| 资源限制 | 契约里没有这个字段（`Skill` 只有超时与并发度） |
| 权限等级 / 允许目标 / 默认禁用 | 四档"只读 / 标准 / 高风险 / 禁止"是界面外壳自造的；真正的风险级别是从**绑定工具派生**的，**不由使用者填**（填了也不生效，核心算） |
| 复制技能 | 核心契约里没有这个能力 —— 留一个点了没反应的按钮比没有更糟 |

## 派生信息为什么单独一张卡

风险级别、绑定工具是否可用、产出结构条数**都不是使用者填的**，是核心按绑定工具算的。
把它们和可编辑字段混在一张卡里，会让人以为"这里也能改"。所以单开一张只读卡。
"""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import StatusBadge
from ...widgets.banner import Banner
from ...widgets.base import stretch_spacer
from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.card import Card
from ...components.forms import FormField, FormRow
from ...widgets.inputs import Select, TextArea, TextInput
from ...components.page import ScrollPane
from ...widgets.switch import Switch
from ....services import services
from ....infrastructure.providers.specs.skills import (
    SKILL_STATUS_TONE,
    TIMEOUT_DEFAULT_LABEL,
    TIMEOUT_OPTIONS,
    timeout_seconds,
)
from ....infrastructure.providers.specs.tools import RISK_TONE
from ...theme import tokens

#: 新建技能时参数约定的**起手模板** —— 它已经带 `additionalProperties: false`，
#: 那是核心的硬要求（设计 §6.3.3 参数严格校验：未知参数一律拒绝）。
#: 给个能直接用的骨架，省得使用者从空白开始、第一次保存就被拒。
_NEW_SCHEMA_TEMPLATE = json.dumps(
    {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "执行目标（须属于当前项目）"},
        },
        "required": ["target"],
        "additionalProperties": False,
    },
    ensure_ascii=False,
    indent=2,
)


class SkillManageView(ScrollPane):
    """技能管理：新建或编辑一个技能。"""

    #: 请求保存 —— 载荷是一份**已经整理好的字段字典**（页面层只管发请求）。
    saveRequested = pyqtSignal(object)

    #: 请求删除 —— 带**编号与名字**（确认弹窗的文案要用名字）。
    deleteRequested = pyqtSignal(str, str)

    #: 请求启用 / 停用 —— 带**编号 / 名字 / 目标状态**。
    toggleRequested = pyqtSignal(str, str, bool)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._skills: list[dict[str, Any]] = []
        self._current: dict[str, Any] | None = None
        self._tool_choices: dict[str, str] = {}
        self._loading = False
        self._build()
        # 构造期**不取数**（见 list_view.py 文件头）；先按"新建"的空表单摆好。
        self._apply_new()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._select_card())
        self.add(self._metadata_card())
        self.add(self._binding_card())
        self.add(self._derived_card())
        self.add(self._actions_row())

    def _select_card(self) -> Card:
        card = Card(
            title="选择技能",
            icon="zap",
            icon_color=tokens.PALETTE["primary"],
            subtitle="技能是工具能力的封装单元：AI 与工作流调用技能，不直接调工具",
            spacing=14,
        )
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        self.skill_select = Select([], width=320, variant="filled")
        self.skill_select.currentTextChanged.connect(self._on_skill_changed)
        lay.addWidget(self.skill_select, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_badge = StatusBadge("—", tone_name="neutral")
        lay.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        enabled_caption = QLabel("启用")
        enabled_caption.setObjectName("SettingLabel")
        lay.addWidget(enabled_caption, 0, Qt.AlignmentFlag.AlignVCenter)

        self.enabled_switch = Switch(False)
        self.enabled_switch.toggled.connect(self._on_enabled_toggled)
        lay.addWidget(self.enabled_switch, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(stretch_spacer())

        self.new_btn = SecondaryButton("新建技能", icon="plus")
        self.new_btn.clicked.connect(self._apply_new)
        lay.addWidget(self.new_btn)
        self.delete_btn = SecondaryButton("删除技能", icon="trash")
        self.delete_btn.clicked.connect(self._on_delete)
        lay.addWidget(self.delete_btn)

        card.add(row)
        card.add(Banner(
            "编辑的是**能力清单里的一条**：改完点下面的「保存技能」才会写进核心"
            "（核心侧留审计记录）。启用 / 停用是**另一条路** —— 保存不会顺带改开关。",
            tone_name="info",
        ))
        return card

    def _metadata_card(self) -> Card:
        card = Card(title="技能信息", icon="info",
                    icon_color=tokens.PALETTE["primary"],
                    subtitle="技能的身份与描述", spacing=14)

        self.name_input = TextInput("例如 端口探测")
        self.version_input = TextInput("例如 1.0.0")
        self.category_select = Select(services.skill.categories(), variant="filled")

        card.add(FormRow([
            FormField("技能名称", self.name_input, required=True),
            FormField("版本", self.version_input),
            FormField("分类", self.category_select),
        ]))

        self.desc_input = TextArea("一句话说明这个技能做什么、不做什么", height=62)
        card.add(FormField("技能描述", self.desc_input))
        return card

    def _binding_card(self) -> Card:
        card = Card(title="绑定工具与参数", icon="terminal",
                    icon_color=tokens.PALETTE["primary"],
                    subtitle="技能不执行任何东西：它只规定「用哪个已登记工具 + 传什么参数」",
                    spacing=14)

        self.tool_select = Select([], width=280, variant="filled")
        self.timeout_select = Select(TIMEOUT_OPTIONS, variant="filled")
        self.concurrency_input = TextInput("1")

        card.add(FormRow([
            FormField("绑定工具", self.tool_select, required=True),
            FormField("执行超时", self.timeout_select),
            FormField("并发度", self.concurrency_input),
        ]))

        self.schema_input = TextArea("", height=190)
        card.add(FormField(
            "参数约定（JSON Schema）", self.schema_input,
            hint="必须带 additionalProperties: false —— 未知参数一律拒绝（核心在保存时校验）",
        ))
        # ⚠️ 这一格**曾经是「命令模板」**（`nmap -sS -sV -p {ports} {targets}`）——
        #    那是设计走样：技能不允许写自由命令。**别再加回来。**
        card.add(Banner(
            "技能里**没有命令**：它能跑什么完全由「绑定工具 + 参数」决定，"
            "命令由平台按参数数组拼装（命令参数化、禁止 shell 字符串拼接）。",
            tone_name="info",
        ))
        return card

    def _derived_card(self) -> Card:
        card = Card(title="由核心算出来的（不可编辑）", icon="shield-check",
                    icon_color=tokens.PALETTE["primary"],
                    subtitle="这些值取自**绑定的那个工具**，改了工具它们立刻跟着变",
                    spacing=12)
        self.derived_note = QLabel("—")
        self.derived_note.setObjectName("SettingDesc")
        self.derived_note.setWordWrap(True)
        card.add(self.derived_note)
        return card

    def _actions_row(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.save_btn = PrimaryButton("保存技能", icon="save")
        self.save_btn.clicked.connect(self._on_save)
        lay.addWidget(self.save_btn)
        lay.addWidget(stretch_spacer())
        return box

    # -----------------------------------------------------------------
    # 取数与装载
    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.reload()
        self.scroll_to_top()

    def load(self, skill_id: str) -> None:
        """供外部（技能详情 → 编辑技能、保存后停在原地）切换当前编辑对象。"""
        self._load(skill_id)

    def reload(self) -> None:
        """重新取技能清单与工具清单，并保持当前编辑对象。"""
        keep = self._current["id"] if self._current else ""
        self._skills = services.skill.list()
        self._tool_choices = self._collect_tools()

        names = [s["name"] for s in self._skills]
        self.skill_select.blockSignals(True)
        self.skill_select.set_options(names)
        self.skill_select.blockSignals(False)

        if keep and any(s["id"] == keep for s in self._skills):
            self._load(keep)
        elif self._skills:
            self._load(self._skills[0]["id"])
        else:
            self._apply_new()
        self._refresh_tool_options()

    def _collect_tools(self) -> dict[str, str]:
        """已登记工具 → {下拉显示名: 绑定时要用的标识}。

        ⚠️ 标识是**核心认的那个值**：内置工具用落库代号，外部工具用登记 id。
        界面只负责把名字显示出来，**不自己拼一个名字当标识**（拼出来的东西
        核心解析不了，保存时会被拒 —— 而那会看起来像"界面坏了"）。
        """
        choices: dict[str, str] = {}
        for row in services.tool.builtin():
            label = f"{row['name']}（内置）"
            choices[label] = row["id"]
        for row in services.tool.external():
            label = f"外部 {row['name']}"
            if not row.get("enabled", True):
                label += "（已停用）"
            choices[label] = row["id"]
        return choices

    def _refresh_tool_options(self) -> None:
        current = self.tool_select.currentText()
        self.tool_select.blockSignals(True)
        self.tool_select.set_options(list(self._tool_choices))
        if current in self._tool_choices:
            self.tool_select.setCurrentText(current)
        self.tool_select.blockSignals(False)

    def _load(self, skill_id: str) -> None:
        skill = services.skill.get(skill_id)
        # ⚠️ 判"没找到"不能只比 None：核心没连上时取数层给的是**空形状**（`{}`）。
        if not skill or not skill.get("id"):
            return
        self._current = skill
        self._loading = True
        try:
            self._set_text(self.name_input, skill["name"])
            self._set_text(self.version_input, skill["version"])
            self.category_select.setCurrentText(skill["category"])
            self._set_text(self.desc_input, skill["description"])
            self._set_text(self.schema_input, skill["input_schema_raw"])
            self._set_text(self.concurrency_input, str(skill["max_concurrency"]))

            label = self._label_for_tool(skill["tool"])
            if label:
                self.tool_select.setCurrentText(label)
            # ⚠️ 超时值**可能不在预设档里**（比如核心侧是 45s）。照先例（漏洞编辑里
            #    "当前值不在选项里 → setCurrentText 静默停在第一项"）：**把当前值补进选项**，
            #    否则界面上显示的是另一档，一保存就把使用者的值改掉了。
            timeout_label = (
                TIMEOUT_DEFAULT_LABEL if not skill["timeout"] else f"{skill['timeout']}s"
            )
            options = [TIMEOUT_DEFAULT_LABEL, *TIMEOUT_OPTIONS]
            if timeout_label not in options:
                options.insert(1, timeout_label)
            self.timeout_select.set_options(options)
            self.timeout_select.setCurrentText(timeout_label)
            self.skill_select.setCurrentText(skill["name"])
        finally:
            self._loading = False

        self.enabled_switch.blockSignals(True)
        self.enabled_switch.setChecked(skill["status_key"] == "enabled")
        self.enabled_switch.blockSignals(False)
        self.status_badge.set_tone(
            SKILL_STATUS_TONE.get(skill["status"], "neutral"), text=skill["status"]
        )
        self.delete_btn.setEnabled(True)
        self._render_derived(skill)

    def _apply_new(self) -> None:
        """清空成"新建"状态（不写任何东西，保存时才落库）。"""
        self._current = None
        self._loading = True
        try:
            for widget in (self.name_input, self.version_input, self.desc_input,
                           self.concurrency_input):
                self._set_text(widget, "")
            self._set_text(self.schema_input, _NEW_SCHEMA_TEMPLATE)
            self._set_text(self.concurrency_input, "1")
            self.category_select.setCurrentText(services.skill.categories()[0])
            self.timeout_select.set_options([TIMEOUT_DEFAULT_LABEL, *TIMEOUT_OPTIONS])
            self.timeout_select.setCurrentText(TIMEOUT_OPTIONS[3])
            # 非可编辑下拉给空串是无效的（会静默停在原选项）→ 用 -1 清空显示。
            self.skill_select.setCurrentIndex(-1)
        finally:
            self._loading = False
        self.enabled_switch.blockSignals(True)
        self.enabled_switch.setChecked(False)
        self.enabled_switch.blockSignals(False)
        self.status_badge.set_tone("neutral", text="未保存")
        self.delete_btn.setEnabled(False)
        self.derived_note.setText(
            "保存后由核心按绑定的工具算出：风险级别、工具是否可用、产出结构。"
            "新技能默认是**启用**的 —— 只有绑了「破坏性」风险工具的技能才会默认停用。"
        )

    @staticmethod
    def _set_text(widget: Any, value: str) -> None:
        if isinstance(widget, TextArea):
            widget.setPlainText(str(value))
        elif isinstance(widget, Select):
            widget.setCurrentText(str(value))
        else:
            widget.setText(str(value))

    def _label_for_tool(self, ident: str) -> str:
        for label, value in self._tool_choices.items():
            if value == ident:
                return label
        return ""

    def _render_derived(self, skill: dict[str, Any]) -> None:
        risk = skill["risk_level"]
        tone = RISK_TONE.get(skill["risk_level_key"], "neutral")
        usable = "可用" if skill["tool_resolved"] else "**当前不可用**（未登记或已停用）"
        self.derived_note.setText(
            f"风险级别：{risk}（色调 {tone}）　·　"
            f"绑定工具：{skill['tool_display']} —— {usable}　·　"
            f"产出结构：{len(skill['output_schema'])} 个字段"
            "（直接来自绑定工具的产出字段表，技能这边不另存一份）"
        )

    # -----------------------------------------------------------------
    # 交互
    # -----------------------------------------------------------------
    def _on_skill_changed(self, name: str) -> None:
        for skill in self._skills:
            if skill["name"] == name:
                self._load(skill["id"])
                return

    def _on_enabled_toggled(self, checked: bool) -> None:
        if self._loading or self._current is None:
            return
        self.toggleRequested.emit(
            self._current["id"], self._current["name"], bool(checked)
        )

    def _on_delete(self) -> None:
        if self._current is None:
            return
        self.deleteRequested.emit(self._current["id"], self._current["name"])

    def _on_save(self) -> None:
        """整理字段 → 发信号。**校验留在这里只说"哪里不对"**，真正的判定在核心。"""
        name = self.name_input.text().strip()
        if not name:
            self._notify("技能名不能为空 —— 技能名是它在 AI 助手 / 工作流里被选中时的那句话")
            return
        tool = self._tool_choices.get(self.tool_select.currentText(), "")
        if not tool:
            self._notify("请选择一个绑定工具 —— 技能不绑定工具就跑不起来")
            return
        schema = self.schema_input.toPlainText().strip()
        try:
            json.loads(schema or "{}")
        except ValueError as exc:
            self._notify(f"参数约定不是合法 JSON：{exc}")
            return

        self.saveRequested.emit({
            "skill_id": self._current["id"] if self._current else "",
            "name": name,
            "category": self.category_select.currentText(),
            "description": self.desc_input.toPlainText().strip(),
            "tool": tool,
            "input_schema": schema,
            "timeout_seconds": timeout_seconds(self.timeout_select.currentText()),
            "max_concurrency": self._concurrency(),
        })

    def _concurrency(self) -> int:
        try:
            return max(1, int(self.concurrency_input.text().strip() or "1"))
        except ValueError:
            return 1

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
