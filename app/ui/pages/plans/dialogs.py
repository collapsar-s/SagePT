"""计划任务 · 计划表单（新建 / 编辑，共用同一份）。"""

from __future__ import annotations

import re

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...components.dialog import ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.inputs import Select, TextInput
from ...widgets.switch import Switch
from ....core.core_settings import parse_ports_spec
from ....infrastructure.providers.specs.plans import (
    DAILY_TIME_OPTIONS,
    INTERVAL_HOUR_OPTIONS,
    SCHEDULE_KIND_OPTIONS,
    interval_hours_label,
    interval_hours_value,
    schedule_kind_code,
    schedule_kind_label,
)
from ....services import services
from ...project_context import active_project, current_project_label

#: 「每天定点」时刻的输入校验（与核心 checkPlanRow 同一条形状：24 小时制 HH:MM）。
_DAILY_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class PlanFormDialog(ModalDialog):
    """计划表单：新建与编辑共用同一份（照 VulnFormDialog 的先例）。

    ## 周期是「简单档」两式（登记簿 §102① 拍板）

    「每天定点」与「每隔 N 小时」—— 完整档（周几 / 几号 / Cron）**刻意不做**，
    下拉里没有，别加回来。周期值控件随类型切换（QStackedWidget）。

    ## 端口范围可选

    空 = 跟随默认端口集（与新建任务同一语义）。语法与任务框同一份
    （`parse_ports_spec`，跨语言契约的界面侧），写错当场拒。
    """

    def __init__(self, parent: QWidget | None = None, plan: dict | None = None):
        self._editing = plan is not None
        self._plan_id: str = (plan or {}).get("id", "")
        cur: dict = plan or {}

        super().__init__(
            "编辑计划" if self._editing else "新建计划",
            subtitle=(
                "修改计划的任务定义与周期。上次运行的记账不会清零。"
                if self._editing else
                "到点核心自动发一次扫描任务（来源「定时任务」）；"
                "错过不补跑，跳过原因会写在列表里"
            ),
            width=600,
            max_height=660,
            submit_text="保存修改" if self._editing else "创建计划",
            parent=parent,
        )

        # ---------------- 基本信息 ----------------
        self.name_input = TextInput("例如：每天早上扫一遍靶场网段")
        self.name_input.setText(cur.get("name", ""))
        self._project = active_project(parent)
        self.project_label = current_project_label(parent)
        _tool_options, self._tool_codes = self._tool_options(cur.get("tool", ""))
        self.tool_select = Select(_tool_options)
        self.target_input = TextInput("例如：10.10.10.0/24 或 www.example.com")
        self.target_input.setText(cur.get("target", ""))
        self.ports_input = TextInput(f"留空 = 常用端口（{','.join(['22', '80', '443', '8080', '8443'])}）")
        self.ports_input.setText(
            ",".join(str(x) for x in cur.get("ports") or []) if cur else ""
        )

        basic = FormSection("扫什么")
        basic.add(FormField("计划名称", self.name_input, required=True))
        basic.add(FormRow([
            FormField(
                "当前项目", self.project_label, required=True,
                hint="计划自动归属当前窗口打开的项目",
            ),
            FormField("工具", self.tool_select, required=True),
        ]))
        basic.add(FormField("目标", self.target_input, required=True))
        basic.add(FormField("端口范围", self.ports_input))

        # ---------------- 周期（简单档两式）----------------
        kind_code = cur.get("schedule_kind", "daily")
        self.kind_select = Select(SCHEDULE_KIND_OPTIONS)
        self.kind_select.setCurrentText(schedule_kind_label(kind_code))

        self.daily_input = TextInput("HH:MM（24 小时制，按本机时区）")
        if kind_code == "daily":
            self.daily_input.setText(cur.get("schedule_value", "09:00"))
        else:
            self.daily_input.setText("09:00")
        self.interval_select = Select(
            [interval_hours_label(n) for n in INTERVAL_HOUR_OPTIONS]
        )
        if kind_code == "interval_hours":
            self.interval_select.setCurrentText(interval_hours_label(int(cur.get("schedule_value", 1) or 1)))

        # 值控件随类型切换：daily = 时刻输入框；interval_hours = 间隔下拉。
        self._value_stack = QStackedWidget()
        self._value_stack.addWidget(self.daily_input)
        self._value_stack.addWidget(self.interval_select)
        self._value_stack.setCurrentIndex(0 if kind_code == "daily" else 1)
        self.kind_select.currentTextChanged.connect(self._on_kind_changed)

        schedule = FormSection("什么时候跑")
        schedule.add(FormRow([
            FormField("周期类型", self.kind_select, required=True),
            FormField("周期值", self._value_stack, required=True),
        ]))

        # ---------------- 启用 ----------------
        self.enabled_switch = Switch(bool(cur.get("enabled", True)))
        enabled = FormSection("状态")
        enabled.add(FormField("启用中", self.enabled_switch, hint="停用后不再到点发任务，历史任务保留"))

        self.add(basic)
        self.add(schedule)
        self.add(enabled)

    # -----------------------------------------------------------------
    def _on_kind_changed(self, label: str) -> None:
        self._value_stack.setCurrentIndex(
            0 if schedule_kind_code(label) == "daily" else 1
        )

    def _tool_options(self, current: str = "") -> tuple[list[str], dict[str, str]]:
        """可选工具下拉：内置登记 + **已启用**的外部工具（禁用的到期也建不了任务）。

        返回 (显示名列表, 显示名 → 核心认的代号)。⚠️ 下拉摆的是**名字**
        （「端口扫描（内置）」/「外部 nmap」），提交时映射回代号 ——
        代号（port_scan / t-xxxx）直接摆出来使用者认不出是哪个工具，
        映射是**唯一**让"看到的名字"与"存进去的值"各是各的口径的办法
        （照 skills/manage_view._collect_tools 的先例，两处同方向）。
        工具值就是落库代号（tasks.tool 存的同一份）—— 任务类型由核心按工具派生，
        表单里**没有**「任务类型」栏位（双栏清单口径 7）。

        ⚠️ 方法名走真 `ToolService.builtin()/external()` —— 2026-10-27 真机
        实测：这里曾写成 `builtin_tools()/external_tools()`（方法不存在），
        新建弹窗一点就在构造期炸掉（界面只剩"没反应"）；验收桩里恰好也把
        假方法叫了这个名，把错误圆过去了 —— 桩的方法名必须照抄真服务。
        """
        options: list[str] = []
        codes: dict[str, str] = {}
        for row in services.tool.builtin():
            # 第一版只支持扫描类（口径 §102①）：HTTP / API 调用不是扫描，
            # 不摆进下拉（核心保存时同样拦 —— 2026-10-27 真机验收补的口径落点）。
            if row.get("kind_code") == "http_request":
                continue
            label = str(row.get("name") or row["id"])
            if label not in codes:
                codes[label] = str(row["id"])
                options.append(label)
        for row in services.tool.external():
            if not row.get("enabled", True):
                continue
            label = f"外部 {row['name']}"
            if label not in codes:
                codes[label] = str(row["id"])
                options.append(label)
        # 编辑回填：当前代号翻回显示名排最前（Select 默认选中首项）；
        # 认不出的代号（登记已删）原样摆出、提交原样带回 —— 核心会说清它不认。
        if current:
            for label, code in codes.items():
                if code == current:
                    options = [label, *(o for o in options if o != label)]
                    break
            else:
                codes[current] = current
                options = [current, *options]
        return options, codes

    # -----------------------------------------------------------------
    def values(self) -> dict:
        """表单当前值（周期值随类型取自对应控件；端口先不解析）。"""
        kind_code = schedule_kind_code(self.kind_select.currentText())
        return {
            "id": self._plan_id,
            "name": self.name_input.text().strip(),
            "project_name": (
                self._project.project_name or self._project.project_id
                if self._project is not None else ""
            ),
            "project_id": self._project.project_id if self._project is not None else "",
            # 下拉摆的是显示名，落库要代号（映射在构造期建好）；
            # 认不出就原样带回（编辑回填"登记已删"的代号走这条路，核心会说清）。
            "tool": self._tool_codes.get(
                self.tool_select.currentText(), self.tool_select.currentText()
            ),
            "target": self.target_input.text().strip(),
            "ports_text": self.ports_input.text().strip(),
            "schedule_kind": kind_code,
            "schedule_value": (
                self.daily_input.text().strip()
                if kind_code == "daily"
                else interval_hours_value(self.interval_select.currentText())
            ),
            "enabled": self.enabled_switch.isChecked(),
        }

    def _on_submit(self) -> None:
        self.clear_error()
        values = self.values()
        if not values["name"]:
            self.show_error("请填写计划名称", self.name_input)
            return
        if self._project is None or not values["project_id"]:
            self.show_error("请先从项目入口打开项目")
            return
        if not values["tool"]:
            self.show_error("请选择工具")
            return
        if not values["target"]:
            self.show_error("请填写目标", self.target_input)
            return
        if values["ports_text"]:
            ports, err = parse_ports_spec(values["ports_text"])
            if err:
                self.show_error(f"端口范围写法不对：{err}", self.ports_input)
                return
            values["ports"] = ports
        if values["schedule_kind"] == "daily" and not _DAILY_TIME_RE.match(values["schedule_value"]):
            self.show_error("每天定点的时刻必须是 HH:MM（24 小时制）", self.daily_input)
            return
        self.submitted.emit()
        self.accept()
