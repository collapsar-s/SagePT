"""工作流 · 运行相关的弹窗。

## 为什么"运行"要先问一句，而不是点了就跑

一次运行必须落到**两个具体的东西**上，而它们都不能替使用者决定：

| 要问的 | 为什么不能默认 |
|---|---|
| **哪个项目** | 工具节点会在任务中心留下任务，任务必须挂在项目下；而工作流本身**不绑项目**（是全局模板，见 `CreateWorkflow` 的拒绝） |
| **目标** | 节点里没写目标时用它。同一个流程经常要对**不同目标**反复跑 —— 把目标写死在节点里，换目标就得改图（而改图会动版本号） |
| 端口 | 可选。留空 = 用工具的默认端口策略；节点里写了端口就优先用节点的 |

**不在这里做"安全检查"**：图能不能跑、工具还登记着吗、项目归档了没有 ——
全由核心判定并原样回传原因（单点强制）。界面这一侧只挡"空值"，
多写一份判断就会多一份会漂移的判据。

## 两个"能被替换的模块级函数"

`ask_run_options` 与 `show_run_detail` 都是模块级函数，不是内联的 `QDialog.exec()`。
理由同 `ask_workflow_name` / `exporter.ask_save_path`：**离屏环境里模态框点不掉**，
真弹出来会把端到端验收整条卡死。验收脚本替换这两个函数，就能驱动整条链路。
"""

from __future__ import annotations

import re
import threading
import json
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from ....infrastructure.rpc.scope import current_scope
from ....infrastructure.runtime_context import (
    bind_runtime,
    current_runtime,
)
from ...components.dialog import ConfirmDialog, ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...components.page import v_divider
from ...theme import tokens
from ...widgets.badge import StatusBadge
from ...widgets.base import stretch_spacer
from ...widgets.button import PrimaryButton
from ...widgets.inputs import Select, TextInput
from ....infrastructure.providers.specs.workflows import NODE_STATUS_TONE, node_type_name
from ....services import services
from ...project_context import active_project, current_project_label


# ---------------------------------------------------------------------------
# AI 说明的排版（2026-10-11 真机反馈：说明是一整段文字墙，没法读）
# ---------------------------------------------------------------------------

#: 说明里的条目序号：「1)」「2.」「3、」「①」。前面不能是字母/数字/点
#: （防 "n2.output"、"3.5" 误切），后面不能紧跟数字（防小数）。
_NOTE_MARK = re.compile(
    r"(?<![\w.{{}}])([0-9]{1,2}[）).、])(?!\d)\s*|[①②③④⑤⑥⑦⑧⑨⑩]\s*")
#: 序号前一个字符必须是这些（行首 / 空白 / 句读 / 冒号）才算"真条目"。
_NOTE_BOUNDARY = " \n　（(。；;，,：:"


def _note_rows(notes: str) -> list[str]:
    """把 AI 的说明按序号切成一行一条；切不动就原样一段。

    模型爱把四条假设挤成一整段 —— 拆开才读得下去。防误切的两道闸：
    序号前必须是行首/空白/句读（"n2.output" 里的 "2." 前是字母，不切）；
    切出来不足 2 条或超过 12 条都当"没有条目结构"，整段原样返回。
    """
    text = (notes or "").strip()
    if not text:
        return []
    cuts = {0}
    for m in _NOTE_MARK.finditer(text):
        prev = text[m.start() - 1] if m.start() else ""
        if m.start() == 0 or prev in _NOTE_BOUNDARY:
            cuts.add(m.start())
    for i, ch in enumerate(text):
        if ch == "\n":
            cuts.add(i + 1)  # 模型自己带了换行就是天然的条目边界
    ordered = sorted(cuts)
    ordered.append(len(text))
    rows = [text[a:b].strip() for a, b in zip(ordered, ordered[1:])
            if text[a:b].strip()]
    if len(rows) < 2 or len(rows) > 12:
        return [text] if text else []
    # 开头孤零零的引导词（"假设："）不算一条 —— 并进第一条，条目数才对得上
    if rows[0].endswith(("：", ":")) and len(rows[0]) <= 8:
        rows[1] = rows[0] + rows[1]
        rows = rows[1:]
    return rows


class WorkflowInputsDialog(ModalDialog):
    """编辑工作流的输入声明；未勾选显式声明时保留旧流程兼容模式。"""

    def __init__(
        self, parent: QWidget | None = None, *, declared: bool,
        inputs: list[dict[str, Any]],
    ):
        super().__init__(
            "流程输入", width=620, submit_text="应用（稍后保存画布）", parent=parent,
            subtitle="每项包含 name、type（string / number / boolean / string_list）、required、default、description",
        )
        self.declared_box = QCheckBox("显式声明输入（允许声明为空数组；不勾选则兼容旧的项目/目标/端口）")
        self.declared_box.setChecked(bool(declared))
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(json.dumps(inputs, ensure_ascii=False, indent=2))
        section = FormSection("输入声明 JSON")
        section.add(self.declared_box)
        section.add(self.editor)
        self.add(section)

    def _on_submit(self) -> None:
        try:
            parsed = json.loads(self.editor.toPlainText() or "[]")
        except ValueError as exc:
            self.show_error(f"不是合法 JSON：{exc}")
            return
        if not isinstance(parsed, list) or any(not isinstance(i, dict) for i in parsed):
            self.show_error("输入声明必须是对象数组")
            return
        super()._on_submit()

    def values(self) -> dict[str, Any]:
        return {
            "declared": self.declared_box.isChecked(),
            "inputs": json.loads(self.editor.toPlainText() or "[]"),
        }


def ask_input_declarations(
    parent: QWidget | None, *, declared: bool, inputs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    dialog = WorkflowInputsDialog(parent, declared=declared, inputs=inputs)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.values()


class RunWorkflowDialog(ModalDialog):
    """跑一次工作流：选项目、填目标与端口。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        workflow_name: str = "",
        projects: list[str] | None = None,
        default_project: str = "",
        default_target: str = "",
        default_ports: str = "",
        input_schema: list[dict[str, Any]] | None = None,
        inputs_declared: bool = False,
        requires_project: bool = True,
    ):
        super().__init__(
            "运行工作流",
            subtitle=(f"「{workflow_name}」将按画好的图逐步执行，"
                      "工具节点会在任务中心留下任务记录"
                      if workflow_name else
                      "工作流将按画好的图逐步执行"),
            width=560,
            submit_text="开始运行",
            parent=parent,
        )
        del projects, default_project
        self._project = active_project(parent)
        self.project_label = current_project_label(parent)
        self._input_schema = list(input_schema or [])
        self._inputs_declared = bool(inputs_declared)
        self._requires_project = bool(requires_project)
        self._input_widgets: dict[str, TextInput] = {}
        self.target_input = TextInput("example.com / 10.0.0.1（节点自己写了目标可留空）")
        self.target_input.setText(default_target)
        self.ports_input = TextInput("留空 = 用工具的默认端口；节点里写了端口则优先用节点的")
        self.ports_input.setText(default_ports)

        if self._requires_project:
            basic = FormSection("运行到哪个项目")
            basic.add(FormField(
                "当前项目", self.project_label, required=True,
                hint="工具节点产生的任务自动归属当前窗口打开的项目",
            ))
            self.add(basic)

        if self._inputs_declared:
            declared = FormSection("流程输入")
            for item in self._input_schema:
                widget = TextInput(str(item.get("description", "") or item.get("type", "")))
                default = item.get("default")
                if default is not None:
                    if isinstance(default, bool):
                        widget.setText("true" if default else "false")
                    elif isinstance(default, list):
                        widget.setText(",".join(str(v) for v in default))
                    else:
                        widget.setText(str(default))
                self._input_widgets[str(item.get("name", ""))] = widget
                declared.add(FormField(
                    str(item.get("name", "")), widget,
                    required=bool(item.get("required")),
                    hint=str(item.get("description", "") or item.get("type", "")),
                ))
            if self._input_widgets:
                self.add(declared)
        else:
            target = FormSection("这次运行的目标")
            target.add(FormRow([
                FormField("目标", self.target_input,
                          hint=("已从节点配置带入（可改）；运行只对没写目标的工具节点用它"
                                if default_target else
                                "节点配置里没写目标的工具节点用它")),
                FormField("端口", self.ports_input,
                          hint="已从节点配置带入（可改）" if default_ports else "可选"),
            ]))
            self.add(target)

    # -----------------------------------------------------------------
    def _on_submit(self) -> None:
        if self._requires_project and self._project is None:
            self.show_error("请先从项目入口打开一个项目")
            return
        super()._on_submit()

    def values(self) -> dict[str, str]:
        result: dict[str, Any] = {
            "project": (
                self._project.project_name or self._project.project_id
                if self._project is not None else ""
            ),
            "project_id": self._project.project_id if self._project is not None else "",
            "target": self.target_input.text().strip(),
            "ports": self.ports_input.text().strip(),
        }
        if self._inputs_declared:
            parsed: dict[str, Any] = {}
            for item in self._input_schema:
                name = str(item.get("name", ""))
                text = self._input_widgets[name].text().strip()
                if text == "":
                    continue
                typ = str(item.get("type", "string"))
                if typ == "number":
                    try:
                        parsed[name] = float(text)
                    except ValueError:
                        parsed[name] = text
                elif typ == "boolean":
                    parsed[name] = text.lower() in ("true", "1", "是", "yes")
                elif typ == "string_list":
                    parsed[name] = [v.strip() for v in text.split(",") if v.strip()]
                else:
                    parsed[name] = text
            result["inputs"] = parsed
        return result


class ValidationReportDialog(ModalDialog):
    """校验清单：保存被拒 / 保存带提醒时的**完整**问题列表。

    早先保存被拒只在提示条里显示第一条错误（"另有 N 处问题"的那 N 处
    谁也看不见），成功带提醒时提示"见校验清单"而清单根本不存在 ——
    本弹窗就是那个清单（工作流清尾 P0-3，2026-09-27）。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        issues: list[dict[str, Any]],
        node_titles: dict[str, str] | None = None,
        saved: bool = False,
    ):
        errors = [i for i in issues if str(i.get("level", "")) == "error"]
        warnings = [i for i in issues if str(i.get("level", "")) != "error"]
        title = "校验清单"
        if saved:
            subtitle = f"已保存，但有 {len(warnings)} 条提醒 —— 不影响保存，建议顺手改掉"
        else:
            subtitle = f"保存被拒：{len(errors)} 处错误"
            if warnings:
                subtitle += f"、另有 {len(warnings)} 条提醒"
        super().__init__(
            title, subtitle=subtitle, width=620, parent=parent, show_footer=False,
        )

        titles = node_titles or {}
        section = FormSection(f"问题清单（{len(issues)} 条）")
        for index, issue in enumerate(issues, start=1):
            section.add(_issue_row(index, issue, titles))
        self.add(section)

        footer = QWidget()
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(0, 4, 0, 0)
        footer_lay.setSpacing(8)
        footer_lay.addWidget(stretch_spacer())
        from ...widgets.button import SecondaryButton
        close_btn = SecondaryButton("关闭")
        close_btn.clicked.connect(self.accept)
        footer_lay.addWidget(close_btn)
        self.add(footer)


def _issue_row(index: int, issue: dict[str, Any], titles: dict[str, str]) -> QWidget:
    """一条问题一行：级别徽标 + 节点（画布 id · 名称）+ 人话。"""
    level = str(issue.get("level", ""))
    is_error = level == "error"
    row = QWidget()
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)

    head = QWidget()
    head_lay = QHBoxLayout(head)
    head_lay.setContentsMargins(0, 0, 0, 0)
    head_lay.setSpacing(8)
    head_lay.addWidget(StatusBadge(
        "错误" if is_error else "提醒",
        tone_name="danger" if is_error else "warning"))
    node_id = str(issue.get("node_id", "") or "")
    if node_id:
        title = titles.get(node_id, "")
        node_label = QLabel(
            f"节点 {node_id}" + (f" · {title}" if title and title != node_id else ""))
        node_label.setObjectName("NodeLibHint")
        head_lay.addWidget(node_label)
    head_lay.addWidget(stretch_spacer())
    lay.addWidget(head)
    lay.addWidget(_muted(str(issue.get("message", ""))))
    return row


def show_validation_report(
    parent: QWidget | None,
    *,
    issues: list[dict[str, Any]],
    node_titles: dict[str, str] | None = None,
    saved: bool = False,
) -> None:
    """打开校验清单。

    ⚠️ **能被替换**（模块级函数，理由同 `ask_run_options`）：
    离屏环境里模态框点不掉，端到端脚本换成记录调用参数的替身。
    没有问题条目就不弹（发空气弹窗等于撒谎）。
    """
    if not issues:
        return
    ValidationReportDialog(
        parent, issues=issues, node_titles=node_titles, saved=saved).exec()


class TemplatePickDialog(ModalDialog):
    """从模板新建：挑一条模板当底稿（清尾 P0-4）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        templates: list[dict[str, Any]],
    ):
        super().__init__(
            "从模板新建",
            subtitle="挑一条模板当底稿 —— 建出来是草稿，改完自己保存",
            width=560,
            submit_text="用这条模板",
            parent=parent,
        )
        self._templates = list(templates or [])
        self._desc = QLabel(self._templates[0]["description"] if self._templates else "")
        self._desc.setObjectName("SettingDesc")
        self._desc.setWordWrap(True)

        section = FormSection("选一条模板")
        self.select = Select([t["name"] for t in self._templates])
        self.select.currentIndexChanged.connect(self._on_picked)
        section.add(FormField("模板", self.select))
        section.add(self._desc)
        self.add(section)

    def _on_picked(self, index: int) -> None:
        if 0 <= index < len(self._templates):
            self._desc.setText(str(self._templates[index].get("description", "")))

    def picked(self) -> dict[str, Any] | None:
        """选中的模板行；列表为空时返回 None。"""
        index = self.select.currentIndex()
        if 0 <= index < len(self._templates):
            return self._templates[index]
        return None


def ask_choose_template(
    parent: QWidget | None,
    *,
    templates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """弹「从模板新建」选择框；取消 / 没有模板返回 `None`。

    ⚠️ **能被替换**（模块级函数，理由同 `ask_run_options`）：
    离屏环境里模态框点不掉，端到端脚本换成记录调用参数的替身。
    """
    if not templates:
        return None
    dialog = TemplatePickDialog(parent, templates=templates)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.picked()


def ask_run_options(
    parent: QWidget | None = None,
    *,
    workflow_name: str = "",
    default_target: str = "",
    default_ports: str = "",
    input_schema: list[dict[str, Any]] | None = None,
    inputs_declared: bool = False,
    requires_project: bool = True,
) -> dict[str, str] | None:
    """弹「运行工作流」对话框；取消返回 `None`。

    项目继承当前窗口的项目作用域；这里只显示，不允许跨项目选择。

    ⚠️ **能被替换**（见模块说明）：端到端脚本会把它换成一个返回值固定的替身。
    """
    dialog = RunWorkflowDialog(
        parent,
        workflow_name=workflow_name,
        default_target=default_target,
        default_ports=default_ports,
        input_schema=input_schema,
        inputs_declared=inputs_declared,
        requires_project=requires_project,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.values()


class DryRunWorkflowDialog(ModalDialog):
    """试运行一张图：只问目标（可选），**不问项目**。

    ## 为什么不问项目

    试运行不建任务 —— 没有"任务挂哪个项目下"的问题。多问一个项目等于
    暗示"试运行也产生记录"，那是假话；弹窗副标题把差别说在明处。
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        workflow_name: str = "",
        default_target: str = "",
        default_ports: str = "",
        input_schema: list[dict[str, Any]] | None = None,
        inputs_declared: bool = False,
    ):
        super().__init__(
            "试运行工作流",
            subtitle=(f"「{workflow_name}」会按画好的图模拟走一遍：开始 / 条件 / 转换真算，"
                      "工具节点不真跑 —— 不建任务、不碰目标、不留执行记录"
                      if workflow_name else
                      "按画好的图模拟走一遍：工具节点不真跑，不建任务、不留执行记录"),
            width=560,
            submit_text="开始试运行",
            parent=parent,
        )
        self.target_input = TextInput("example.com / 10.0.0.1（节点自己写了目标可留空）")
        self.target_input.setText(default_target)
        self.ports_input = TextInput("留空 = 用工具的默认端口；节点里写了端口则优先用节点的")
        self.ports_input.setText(default_ports)
        self._input_schema = list(input_schema or [])
        self._inputs_declared = bool(inputs_declared)
        self._input_widgets: dict[str, TextInput] = {}

        if self._inputs_declared:
            declared = FormSection("流程输入")
            for item in self._input_schema:
                widget = TextInput(str(item.get("description", "") or item.get("type", "")))
                self._input_widgets[str(item.get("name", ""))] = widget
                declared.add(FormField(str(item.get("name", "")), widget,
                                       required=bool(item.get("required")),
                                       hint=str(item.get("description", ""))))
            self.add(declared)
        else:
            target = FormSection("这次试运行的目标（可选）")
            target.add(FormRow([
            # 带入了节点值时，提示要说清**来源与生效范围**：值来自节点配置，
            # 且试运行只对"没写目标的节点"用它 —— 不说清，会被当成弹窗在
            # 替节点重新做主。
            FormField("目标", self.target_input,
                      hint=("已从节点配置带入（可改）；试运行只对没写目标的工具节点用它"
                            if default_target else
                            "节点配置里没写目标的工具节点用它；填了才能验出「目标传得到不对」")),
            FormField("端口", self.ports_input,
                      hint="已从节点配置带入（可改）" if default_ports else "可选"),
            ]))
            self.add(target)

    def values(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "target": self.target_input.text().strip(),
            "ports": self.ports_input.text().strip(),
        }
        if self._inputs_declared:
            parsed: dict[str, Any] = {}
            for item in self._input_schema:
                name = str(item.get("name", ""))
                text = self._input_widgets[name].text().strip()
                if not text:
                    continue
                typ = str(item.get("type", "string"))
                if typ == "number":
                    try:
                        parsed[name] = float(text)
                    except ValueError:
                        parsed[name] = text
                elif typ == "boolean":
                    parsed[name] = text.lower() in ("true", "1", "是", "yes")
                elif typ == "string_list":
                    parsed[name] = [v.strip() for v in text.split(",") if v.strip()]
                else:
                    parsed[name] = text
            out["inputs"] = parsed
        return out


def ask_dry_run_options(
    parent: QWidget | None = None,
    *,
    workflow_name: str = "",
    default_target: str = "",
    default_ports: str = "",
    input_schema: list[dict[str, Any]] | None = None,
    inputs_declared: bool = False,
) -> dict[str, str] | None:
    """弹「试运行工作流」对话框；取消返回 `None`。

    ⚠️ **能被替换**（同 `ask_run_options`）：端到端脚本换成返回值固定的替身。
    """
    dialog = DryRunWorkflowDialog(
        parent,
        workflow_name=workflow_name,
        default_target=default_target,
        default_ports=default_ports,
        input_schema=input_schema,
        inputs_declared=inputs_declared,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.values()


def _format_output(output: Any) -> str:
    """把节点产出折成一行可读文本（试运行结果窗用）。

    占位信封的字段都在这一行里 —— "数据传得对不对"靠的就是它。
    读不出的形状原样 `str()`，**不编**；空产出显示「—」（全站同一口径）。
    """
    if output is None:
        return "—"
    if isinstance(output, dict):
        parts = []
        for key, value in output.items():
            if isinstance(value, str) and len(value) > 60:
                value = value[:60] + "…"
            parts.append(f"{key}={value}")
        text = "；".join(parts)
        return text if text else "—"
    text = str(output)
    return text[:120] + "…" if len(text) > 120 else text


def _dry_run_node_row(index: int, node: dict[str, Any]) -> QWidget:
    """试运行结果的一个节点行：序号 + 名称 + 类型 + 徽标 + 产出。

    与 `_node_row`（执行记录详情）分开写是有意的：这里的**主判据是产出**
    （"数据传得对不对"），而那边的主判据是状态与原因（"跑成了没有"）。
    共用的只有徽标色调表（`NODE_STATUS_TONE`，唯一出处）。
    """
    row = QWidget()
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)

    head = QWidget()
    head_lay = QHBoxLayout(head)
    head_lay.setContentsMargins(0, 0, 0, 0)
    head_lay.setSpacing(8)
    title = QLabel(f"{index}. {node.get('title') or node.get('node_id', '')}")
    title.setObjectName("InspectorNodeName")
    head_lay.addWidget(title)
    kind = QLabel(node_type_name(str(node.get("type", ""))))
    kind.setObjectName("NodeLibHint")
    head_lay.addWidget(kind)
    head_lay.addWidget(stretch_spacer())

    # 徽标：占位节点显示「占位」（warning 色调），**不冒充「已完成」** ——
    # 这是"零假数据"纪律在展示层的那一半。
    if node.get("simulated"):
        head_lay.addWidget(StatusBadge("占位", tone_name="warning"))
    else:
        status = str(node.get("status", ""))
        head_lay.addWidget(StatusBadge(
            status, tone_name=str(NODE_STATUS_TONE.get(status, "neutral"))))
    lay.addWidget(head)

    parts: list[str] = []
    if node.get("reason"):
        parts.append(f"跳过原因：{node['reason']}")
    if node.get("error"):
        parts.append(f"错误（{node.get('error_code', '')}）：{node['error']}")
    if parts:
        lay.addWidget(_muted(" · ".join(parts)))

    # 产出单独一行：这是试运行的**主判据**（"数据传得对不对"看的就是它）
    lay.addWidget(_muted("产出：" + _format_output(node.get("output"))))
    return row


class DryRunResultDialog(ModalDialog):
    """一次试运行的结果（只读）。

    ## "基于占位产出"必须写在看得到的地方

    条件节点的"会走 / 不会走"是用**占位产出**算出来的 —— 工具真跑之后
    数据会不一样，走向也可能不一样。不说这句，使用者会把"试运行说不会走"
    当成定论 —— 那是占位值冒充了真实，违反"零假数据"。
    """

    def __init__(self, parent: QWidget | None = None, *, result: dict[str, Any]):
        nodes = result.get("nodes") or []
        # 分流按**原始代号**判（succeeded/failed），不按显示名 —— 显示名是给
        # 人看的，拿它判分流等于把判据拴在文案上（改文案就静默翻车）。
        failed = str(result.get("run_status_code", "")) == "failed"
        super().__init__(
            "试运行结果",
            subtitle=("试运行不建任务、不碰目标、不留执行记录；"
                      "工具节点的产出是占位值，条件的走向基于占位产出"),
            width=720,
            max_height=620,
            submit_text="关闭",
            show_footer=False,
            parent=parent,
        )
        self._result = result

        summary = FormSection("这次试运行")
        summary.add(FormRow([
            FormField("结论", _holder(StatusBadge(
                "会失败" if failed else "能跑通",
                tone_name="danger" if failed else "success",
            ))),
            FormField("节点", _muted(f"{len(nodes)} 个")),
        ]))
        self.add(summary)

        node_section = FormSection(f"逐节点（{len(nodes)} 个）")
        if not nodes:
            node_section.add(_muted("没有节点痕迹 —— 图可能是空的。"))
        for index, node in enumerate(nodes, start=1):
            node_section.add(_dry_run_node_row(index, node))
        self.add(node_section)

        err = str(result.get("error", "") or "")
        if err:
            self.add(v_divider())
            fail = FormSection("失败原因（真跑也会这样失败）")
            fail.add(_muted(err))
            self.add(fail)


def show_dry_run_result(parent: QWidget | None, result: dict[str, Any] | None) -> None:
    """打开「试运行结果」。

    ⚠️ **能被替换**（同 `show_run_detail`）：端到端脚本换成记录调用参数的替身。
    """
    if not result:
        return
    DryRunResultDialog(parent, result=result).exec()


# ---------------------------------------------------------------------------

class ImportConflictDialog(ModalDialog):
    """导入时撞上本地同名工作流：**每次问，不替使用者决定**（2026-10-06 拍板）。

    三个选项各自的后果都写在前头 —— 「覆盖」是**有破坏性的**（本地那张图的
    定义会被换掉），不把后果说清就让人选，等于让人闭眼签字。
    """

    COVER = "覆盖本地"
    RENAME = "自动改名导入"

    def __init__(self, parent: QWidget | None = None, *, name: str):
        super().__init__(
            "本地已有同名工作流",
            subtitle=f"这台机器上已经有一条叫「{name}」的工作流。文件里的这张图怎么导入？",
            width=560,
            submit_text="执行导入",
            parent=parent,
        )
        from PyQt6.QtWidgets import QRadioButton

        self._cover = QRadioButton(
            f"覆盖本地 —— 「{name}」的定义被替换成文件里的（版本号 +1）；"
            "它的执行记录保留、仍指向它")
        self._rename = QRadioButton(
            "自动改名导入 —— 导入成一条新工作流，名字自动避让成「xx · 导入」")
        self._rename.setChecked(True)  # 默认给**不破坏**的那档
        section = FormSection("选择导入方式")
        section.add(self._cover)
        section.add(self._rename)
        self.add(section)

    def choice(self) -> str | None:
        """返回 `ImportConflictDialog.COVER / RENAME`；两个都没选返回 `None`。"""
        if self._cover.isChecked():
            return self.COVER
        if self._rename.isChecked():
            return self.RENAME
        return None


def ask_import_conflict(
    parent: QWidget | None = None,
    *,
    name: str,
) -> str | None:
    """弹「同名冲突」对话框；取消（关窗）返回 `None`。

    ⚠️ **能被替换**（同 `ask_run_options`）：端到端脚本换成返回值固定的替身。
    """
    dialog = ImportConflictDialog(parent, name=name)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.choice()


def ask_open_path(
    parent: QWidget | None = None,
) -> str | None:
    """弹「选择流程文件」。返回路径；取消返回 `None`。

    ⚠️ **能被替换**（同 `ask_run_options`）：端到端脚本换成返回值固定的替身。
    """
    from ....infrastructure.providers.specs.workflows import EXPORT_FORMATS

    ext, file_filter = next(iter(EXPORT_FORMATS.values()))
    path, _chosen = QFileDialog.getOpenFileName(
        parent, "导入工作流定义", "", file_filter)
    if not path:
        return None
    return path


class RunDetailDialog(ModalDialog):
    """一次运行的逐节点明细（只读）——执行记录页的「步骤回放」（P1-④ replay）。

    ## 为什么要逐行显示"跳过原因"而不只显示状态

    「已跳过」如果只写状态，使用者看到的是"好几个节点没跑"，但**不知道为什么** ——
    而三种跳过原因（上游失败 / 条件不成立 / 运行被取消）该做的事完全不同：
    一个要修工具，一个要看目标，一个什么都不用做。所以原因必须逐行显示。

    ## 为什么每步还要显示"产出"

    复盘要回答的第二个问题是"这一步输出了什么"——没有它，复盘只能看到
    "谁成了谁败了"，看不到数据本身（哪步扫到了几个端口、条件凭什么判否）。
    产出信封由 provider 层解析好送进来，这里只负责念人话（`_format_output`，
    与试运行结果窗同款口径）；**有产出才显示产出行**，跳过/没跑完的节点
    本来就没有产出，不造「产出：—」的空行。
    """

    def __init__(self, parent: QWidget | None = None, *, run: dict[str, Any],
                 on_continue=None, on_stop=None, on_resume=None,
                 on_rerun=None, on_open_task=None):
        super().__init__(
            "执行记录详情",
            subtitle=f"执行编号 {run.get('id', '')} · {run.get('workflow', '')}",
            width=720,
            max_height=620,
            submit_text="关闭",
            show_footer=False,
            parent=parent,
        )
        self._run = run
        # 分批续跑回调（§5.6.4②）：页面层注入（调 services.workflow.run + toast）。
        # 视图只发事件不自己编排 —— 与本页其它动作同一条纪律。None = 没人接
        #（比如定义已删的运行），按钮照常不显示，不假装能点。
        self._on_continue = on_continue
        self._on_stop = on_stop
        self._on_resume = on_resume
        self._on_rerun = on_rerun
        self._on_open_task = on_open_task

        summary = FormSection("这次运行")
        summary_fields = [
            FormField("状态", _holder(StatusBadge(
                str(run.get("status", "")),
                tone_name=str(run.get("status_tone", "neutral")),
            ))),
            FormField("进度", _muted(str(run.get("progress", "—")))),
            FormField("耗时", _muted(str(run.get("cost", "—")))),
        ]
        active_count = int(run.get("active_task_count", 0) or 0)
        if active_count:
            summary_fields.append(FormField("仍在运行的任务", _muted(str(active_count))))
        summary.add(FormRow(summary_fields))
        self.add(summary)

        actions = run.get("allowed_actions") or []
        if actions and (on_stop is not None or on_rerun is not None):
            action_section = FormSection("运行控制")
            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(0, 0, 0, 0)
            row_lay.setSpacing(8)
            from ...widgets.button import SecondaryButton

            if on_stop is not None and "stop_flow" in actions:
                stop_btn = SecondaryButton("停止流程")
                stop_btn.clicked.connect(lambda: (on_stop(False), self.accept()))
                row_lay.addWidget(stop_btn)
            if on_stop is not None and "stop_cancel" in actions:
                cancel_btn = SecondaryButton("停止并取消任务")
                cancel_btn.clicked.connect(lambda: (on_stop(True), self.accept()))
                row_lay.addWidget(cancel_btn)
            if on_rerun is not None and "rerun" in actions:
                rerun_btn = SecondaryButton("重新运行")
                rerun_btn.clicked.connect(lambda: (on_rerun(), self.accept()))
                row_lay.addWidget(rerun_btn)
            row_lay.addStretch(1)
            action_section.add(row)
            self.add(action_section)

        steps = run.get("steps") or []
        if steps:
            step_section = FormSection(f"步骤清单（{len(steps)} 个）")
            for index, step in enumerate(steps, start=1):
                step_section.add(_step_row(
                    index, step, self._on_resume, on_open_task))
            self.add(step_section)
            nodes = []

        nodes = [] if steps else (run.get("nodes") or [])
        node_section = FormSection(f"逐节点（{len(nodes)} 个）")
        if not nodes and not steps:
            node_section.add(_muted(
                "这份运行记录里没有节点明细 —— 多半是它开始跑之前核心就重启过。"))
        for index, node in enumerate(nodes, start=1):
            node_section.add(_node_row(index, node))
            # 循环节点的截断覆盖块（§5.6.4②）：截断必须看得见，且给「分批续跑」
            # 入口 —— 覆盖盲区是评审明确的修复要求（剩余数据永不处理且报告不体现）。
            cov = _loop_coverage(node)
            if cov is not None:
                node_section.add(_coverage_block(cov, self._on_continue))
        if nodes:
            self.add(node_section)

        err = run.get("detail_error") or run.get("error") or ""
        if err:
            self.add(v_divider())
            fail = FormSection("失败原因")
            fail.add(_muted(err))
            self.add(fail)


def _holder(widget: QWidget) -> QWidget:
    """把一个只读小控件塞进表单字段要求的容器里。"""
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    lay.addWidget(widget)
    lay.addStretch(1)
    return box


def _muted(text: str) -> QWidget:
    label = QLabel(text)
    label.setObjectName("SettingDesc")
    label.setWordWrap(True)
    return label


def _has_output(output: Any) -> bool:
    """产出信封是否真的有内容（None / 空串 / 空 dict 都算没有）。

    「有产出才显示产出行」的判据：没跑完、已跳过的节点本来就没有产出，
    给它们写一行「产出：—」是噪音不是信息 —— 缺席就是如实的"这一步没有产出"。
    """
    if output is None:
        return False
    if isinstance(output, dict):
        return bool(output)
    if isinstance(output, (list, tuple)):
        return bool(output)
    return bool(str(output).strip())


#: 截断策略的人话（与 specs/workflows.py 的 LOOP_TRUNCATE_POLICIES 同一对照，
#: 这里只给覆盖行用，不另立词表 —— 代号照登，防两处漂移）。
_POLICY_NOTE = {"first": "取前 N 个", "sample": "等距抽样（首尾必含、可复现）"}


def _loop_coverage(node: dict[str, Any]) -> dict[str, Any] | None:
    """循环节点的覆盖摘要（§5.6.4②）—— 逻辑在 service 层**唯一出处**
    （`services.workflow.loop_coverage`，项目报告同一份），这里只做转发：
    覆盖说明两边漂移比没有更糟。"""
    from ....services import workflow as _wf_service

    return _wf_service.WorkflowService.loop_coverage(node)


def _coverage_block(cov: dict[str, Any], on_continue) -> QWidget:
    """覆盖行 +（有原料且有回调时）「分批续跑剩余项」按钮。"""
    from ...widgets.button import SecondaryButton

    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    policy = cov["policy"]
    policy_text = f"{policy}（{_POLICY_NOTE.get(policy, '—')}）" if policy else "—"
    head = "本运行是一次分批续跑 · " if cov["continued"] else ""
    text = (f"⤷ {head}覆盖 {cov['covered']} / 共 {cov['total']} · 截断策略 {policy_text}"
            f" · 剩余 {len(cov['skipped'])} 项未覆盖")
    label = QLabel(text)
    label.setObjectName("SettingDesc")
    label.setWordWrap(True)
    lay.addWidget(label, 1)
    if not cov["skipped_truncated"] and cov["skipped"] and on_continue is not None:
        btn = SecondaryButton(f"分批续跑剩余 {len(cov['skipped'])} 项", icon="play")
        btn.clicked.connect(
            lambda _=False, nid=cov["node_id"], sk=list(cov["skipped"]):
            on_continue(nid, sk))
        lay.addWidget(btn, 0)
    elif cov["skipped_truncated"]:
        capped = QLabel("剩余项过多（信封只记前 200 项），无法一键续跑 —— 可改小循环节点的清单再跑")
        capped.setObjectName("SettingDesc")
        capped.setWordWrap(True)
        lay.addWidget(capped)
    return box


def _node_row(index: int, node: dict[str, Any]) -> QWidget:
    """一个节点一行：序号 + 名称 + 类型 + 状态徽标 + 时间/耗时 + 产出 + 原因。

    「产出」行是复盘（P1-④ replay）的主判据：执行记录点「详情」就能一步步看到
    "第几步、什么时候跑的、输出了什么"，不用再去别处翻原始数据。呈现口径与
    试运行结果窗同款（`_format_output`），数据形状由 provider 层解析好送进来。
    """
    row = QWidget()
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)

    head = QWidget()
    head_lay = QHBoxLayout(head)
    head_lay.setContentsMargins(0, 0, 0, 0)
    head_lay.setSpacing(8)
    title = QLabel(f"{index}. {node.get('name', '')}")
    title.setObjectName("InspectorNodeName")
    head_lay.addWidget(title)
    kind = QLabel(str(node.get("type_name", "")))
    kind.setObjectName("NodeLibHint")
    head_lay.addWidget(kind)
    head_lay.addWidget(stretch_spacer())
    status = str(node.get("status", ""))
    head_lay.addWidget(StatusBadge(
        status, tone_name=str(NODE_STATUS_TONE.get(status, "neutral"))))
    lay.addWidget(head)

    parts: list[str] = []
    started = str(node.get("started", "") or "")
    if started and started != "—":
        parts.append(f"开始 {started}")
    cost = str(node.get("cost", ""))
    if cost and cost != "—":
        parts.append(f"耗时 {cost}")
    if node.get("task_id"):
        # 工具节点在任务中心留下的那条任务 —— 让人能顺藤摸瓜去查细节
        parts.append(f"任务 {node['task_id']}")
    if node.get("error"):
        parts.append(f"错误（{node.get('error_code', '')}）：{node['error']}")
    if node.get("reason"):
        parts.append(f"跳过原因：{node['reason']}")
    if parts:
        lay.addWidget(_muted(" · ".join(parts)))

    if _has_output(node.get("output")):
        lay.addWidget(_muted("产出：" + _format_output(node.get("output"))))
    return row


def _step_row(index: int, step: dict[str, Any], on_resume, on_open_task) -> QWidget:
    row = QWidget()
    lay = QVBoxLayout(row)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    head = QWidget()
    head_lay = QHBoxLayout(head)
    head_lay.setContentsMargins(0, 0, 0, 0)
    head_lay.setSpacing(8)
    prefix = "  ↳ " if step.get("parent_step_id") else ""
    title = QLabel(f"{index}. {prefix}{step.get('title', '')}")
    title.setObjectName("InspectorNodeName")
    head_lay.addWidget(title)
    head_lay.addWidget(_muted(str(step.get("type_name", ""))))
    if step.get("result_origin") == "reused":
        head_lay.addWidget(StatusBadge("沿用结果", tone_name="neutral"))
    head_lay.addWidget(stretch_spacer())
    status = str(step.get("status", ""))
    head_lay.addWidget(StatusBadge(
        status, tone_name=str(NODE_STATUS_TONE.get(status, "neutral"))))
    lay.addWidget(head)

    parts = [f"开始 {step.get('started', '—')}"]
    if step.get("duration_ms"):
        parts.append(f"耗时 {int(step['duration_ms'])} 毫秒")
    if step.get("origin_run_id"):
        parts.append(f"来自运行 {step['origin_run_id']} · {step.get('origin_time', '—')}")
    if step.get("error"):
        parts.append(f"错误：{step['error']}")
    if step.get("reason"):
        parts.append(f"原因：{step['reason']}")
    lay.addWidget(_muted(" · ".join(parts)))
    if step.get("result_summary"):
        lay.addWidget(_muted("结果：" + str(step["result_summary"])))
    if _has_output(step.get("output")):
        lay.addWidget(_muted("产出：" + _format_output(step.get("output"))))
    if step.get("input_sources"):
        lay.addWidget(_muted("输入来源：" + str(step["input_sources"])))

    for link in step.get("tasks") or []:
        task_row = QWidget()
        task_lay = QHBoxLayout(task_row)
        task_lay.setContentsMargins(0, 0, 0, 0)
        relation = "沿用任务" if link.get("relation") == "reused" else "任务"
        task_lay.addWidget(_muted(f"{relation}：{link.get('task_id', '')}"))
        if on_open_task is not None and link.get("task_id"):
            from ...widgets.button import SecondaryButton

            btn = SecondaryButton("查看任务")
            btn.clicked.connect(
                lambda _=False, tid=str(link.get("task_id", "")): on_open_task(tid))
            task_lay.addWidget(btn)
        task_lay.addStretch(1)
        lay.addWidget(task_row)

    if (on_resume is not None and step.get("status_code") == "failed"
            and not step.get("parent_step_id")
            and int(step.get("iteration_index", -1)) < 0):
        from ...widgets.button import SecondaryButton

        resume_btn = SecondaryButton("从这一步继续")
        resume_btn.clicked.connect(
            lambda _=False, sid=str(step.get("id", "")): on_resume(sid))
        lay.addWidget(resume_btn)
    return row


def show_run_detail(parent: QWidget | None, run: dict[str, Any] | None,
                    on_continue=None, on_stop=None, on_resume=None,
                    on_rerun=None, on_open_task=None) -> None:
    """打开「执行记录详情」。

    ⚠️ **能被替换**（见模块说明）：端到端脚本会把它换成记录调用参数的替身。
    `on_continue(node_id, skipped)` 是「分批续跑剩余项」按钮的编排回调（页面层注入）。
    """
    if not run:
        return
    RunDetailDialog(
        parent, run=run, on_continue=on_continue, on_stop=on_stop,
        on_resume=on_resume, on_rerun=on_rerun, on_open_task=on_open_task).exec()


# ---------------------------------------------------------------------------
# AI 生成草稿（P2-⑥，2026-10-11）
# ---------------------------------------------------------------------------

class DraftWorkflowDialog(ModalDialog):
    """一句话生成流程草稿（P2-⑥）：只生成，不自动保存、不自动运行。

    ## 结果的三态都要诚实

    - **链路失败**（AI 没连上 / 没配模型服务）→ 人话说清缺什么，
      没有可点的「放进画布」；
    - **生成了但没过核心校验** → 完整问题清单照样显示，同样没有
      「放进画布」—— 把没过校验的图放进画布，保存时还是被拒，
      让人先看到问题比先看到图有用；
    - **过了校验** → 预览（AI 起的名 / 它的假设 / 几轮生成）+「放进画布」。
      放进画布是**内存动作**，停在未保存态，存不存由人点「保存」。
    """

    #: 后台线程把生成结果带回 UI 线程（生成要等模型，几十秒级 ——
    #: 同步等会把整个界面冻住，agents 运行弹窗同款手法）。
    _finished = pyqtSignal(dict)

    def __init__(self, parent: QWidget | None = None, *, canvas: QWidget):
        super().__init__(
            "AI 生成草稿",
            subtitle="用一句话描述这个流程要做什么 —— 生成的是可编辑草稿，"
                     "不会自动保存，也不会自动运行",
            width=560,
            # 640 > 常规内容所需高：结果回来后 refit() 撑开时尽量一屏放下，
            # 少用滚轮（2026-10-11 真机反馈）。真超高的问题清单仍会被它兜住。
            max_height=640,
            submit_text="关闭",
            show_footer=False,
            parent=parent,
        )
        self._canvas = canvas
        self._result: dict[str, Any] | None = None
        self._scope_current = None

        input_row = QWidget()
        row = QHBoxLayout(input_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._input = TextInput()
        self._input.setPlaceholderText(
            "例：对目标做端口扫描，发现有开放端口就再做一次目录扫描")
        row.addWidget(self._input, 1)
        self._go_btn = PrimaryButton("生成草稿", icon="sparkles")
        self._go_btn.clicked.connect(self._on_generate)
        row.addWidget(self._go_btn)
        self.add(input_row)

        self._status = _muted("生成要走一次模型服务，可能要等几十秒。")
        self.add(self._status)

        self._result_box = QWidget()
        result_lay = QVBoxLayout(self._result_box)
        result_lay.setContentsMargins(0, 0, 0, 0)
        result_lay.setSpacing(6)
        self._head_label = QLabel("")
        self._head_label.setObjectName("InspectorNodeName")
        self._head_label.setWordWrap(True)
        result_lay.addWidget(self._head_label)
        # 「AI 的说明」用分节卡片装（与右栏用法提示同款）：标题 + 一行一条。
        # 此前是一整段文字墙（模型爱把四条假设挤成一段），2026-10-11 真机反馈
        # 要求做好排版。行在结果回来时按序号切（`_note_rows`）。
        fg, _chip_bg = tokens.tone("neutral")
        self._notes_card = QFrame()
        self._notes_card.setObjectName("InspectorFieldsCard")
        notes_lay = QVBoxLayout(self._notes_card)
        notes_lay.setContentsMargins(10, 8, 10, 8)
        notes_lay.setSpacing(6)
        cap = QLabel("AI 的说明")
        cap.setFont(tokens.make_font("caption", "semibold"))
        cap.setStyleSheet(f"color: {fg};")
        notes_lay.addWidget(cap)
        self._notes_rows_lay = notes_lay
        result_lay.addWidget(self._notes_card)
        self._issues_label = _muted("")
        result_lay.addWidget(self._issues_label)
        self._apply_btn = PrimaryButton("放进画布", icon="layout-dashboard")
        self._apply_btn.clicked.connect(self._on_apply)
        apply_row = QWidget()
        apply_lay = QHBoxLayout(apply_row)
        apply_lay.setContentsMargins(0, 0, 0, 0)
        apply_lay.addStretch(1)
        apply_lay.addWidget(self._apply_btn)
        result_lay.addWidget(apply_row)
        self._result_box.setVisible(False)
        self.add(self._result_box)
        self._finished.connect(self._on_finished)

    # ------------------------------------------------------------------
    def _on_generate(self) -> None:
        description = self._input.text().strip()
        if not description:
            self._status.setText("先写一句话描述 —— 空着生成不了。")
            return
        self._go_btn.setEnabled(False)
        self._result_box.setVisible(False)
        self._status.setText("正在生成…（要走一次模型服务，可能要等几十秒）")
        binding = current_runtime()
        scope = current_scope()
        self._scope_current = binding.is_current if binding is not None else None

        def work() -> None:
            try:
                if binding is not None:
                    with bind_runtime(binding, scope):
                        outcome = services.workflow.draft(description)
                else:
                    outcome = services.workflow.draft(description)
            except Exception as exc:  # noqa: BLE001 —— 后台线程里的一切如实带回
                outcome = {"ok": False, "message": str(exc)}
            self._finished.emit(outcome)

        threading.Thread(target=work, daemon=True, name="workflow-draft").start()

    def _on_finished(self, result: dict[str, Any]) -> None:
        guard = self._scope_current
        if guard is not None and not guard():
            return
        self._go_btn.setEnabled(True)
        self._result = result
        if not result.get("ok"):
            # 上一次的结果区（如果有）一并收起 —— 失败后残留上一张"成功预览"
            # 会让人以为失败的是别的事。
            self._result_box.setVisible(False)
            self._status.setText(str(result.get("message", "")) or "生成失败 —— 原因未知")
            self.refit()  # 结果区收起了，弹窗跟着缩回去，不留大块空白
            return
        report = result.get("report") or {}
        attempts = int(result.get("attempts", 1) or 1)
        head = f"AI 起的名：{result.get('name') or '（没起名）'}"
        if attempts > 1:
            head += f"（第一版没过校验，已把问题喂回去重新生成，共 {attempts} 轮）"
        self._head_label.setText(head)
        self._fill_notes(str(result.get("notes") or ""))
        if not report.get("ok"):
            issues = [str(i.get("message", "")) for i in (report.get("issues") or [])]
            self._issues_label.setText(
                "没过核心校验，不能直接放进画布。问题清单：\n"
                + "\n".join(f"· {m}" for m in issues) if issues
                else "没过核心校验，不能直接放进画布。")
            self._result_box.setVisible(True)
            self._apply_btn.setVisible(False)
            self._status.setText("生成完了 —— 图还没过校验，改改描述再要一版。")
            self.refit()  # 结果区此刻才长出来 —— exec 时的定高不包含它
            return
        self._issues_label.setText("已过核心校验。")
        self._apply_btn.setVisible(True)
        self._result_box.setVisible(True)
        self._status.setText("生成完了 —— 放进画布后停在未保存态。")
        # 结果区是显示之后才长出来的（生成要等几十秒），exec() 定高时它还藏着
        # —— 不重算弹窗就被裁住只能滚轮（2026-10-11 真机反馈）。按 exec 同一
        # 套判据重撑一次；失败/未过校验两条路同样要重算（收起/展开都要跟随）。
        self.refit()

    def _fill_notes(self, notes: str) -> None:
        """把 AI 的说明按序号切成行装进卡片（空说明如实写"没写"）。"""
        while self._notes_rows_lay.count() > 1:
            item = self._notes_rows_lay.takeAt(1)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        rows = _note_rows(notes) or ["（AI 没写说明）"]
        for text in rows:
            lbl = QLabel(text)
            lbl.setFont(tokens.make_font("small", "regular"))
            lbl.setWordWrap(True)
            # 与用法卡的示例芯片同一惯例：字段名/引用可选中复制
            lbl.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            self._notes_rows_lay.addWidget(lbl)

    def _on_apply(self) -> None:
        if not self._result or not self._result.get("definition"):
            return
        if self._canvas.load_definition(str(self._result["definition"]),
                                        name=str(self._result.get("name") or "")):
            self.accept()


def ask_ai_draft(parent: QWidget | None = None, *, canvas: QWidget | None = None) -> None:
    """打开「AI 生成草稿」。

    ⚠️ **能被替换**（见模块说明）：端到端脚本会把它换成记录调用参数的替身。
    """
    if canvas is None:
        return
    DraftWorkflowDialog(parent, canvas=canvas).exec()


# ---------------------------------------------------------------------------
# 破坏性动作的确认（第三批）
#
# 为什么放在**这里**而不是 `components/`：消息里的每一句都是这个功能的产品事实
# （记录会保留、清的是已结束的、范围是全部还是这一条）—— 挪到通用组件里，
# 这些话就得靠调用方一句句拼，拼着拼着各处就不一样了。
# 通用部件（`ConfirmDialog`）在 components 里，这里只做"把话说对"。
#
# ⚠️ 两个都是**模块级、能被替换**的函数（同 `ask_run_options` 的理由）。
# ---------------------------------------------------------------------------

def confirm_workflow_delete(parent: QWidget | None = None, *, name: str) -> bool:
    """删工作流前的确认。返回 True = 使用者确认删。

    ⚠️ 消息里必须说"执行记录会保留"：这是裁定 ②B 的事实，而且**是个好消息**
    （删错了流程，跑过的历史还在）。不说，使用者会以为删流程连历史一起没了，
    于是不敢删 —— 那这个功能就没起到"让列表能收拾干净"的作用。
    """
    message = (
        f"确定删除「{name}」吗？\n\n"
        "· 它跑过的执行记录会保留，可在「执行记录」里查看或清理；\n"
        "· 删除后无法恢复（本平台没有回收站）。"
    )
    dialog = ConfirmDialog(
        "删除工作流", message, confirm_text="删除", danger=True, parent=parent)
    return dialog.exec() == QDialog.DialogCode.Accepted


def confirm_purge_runs(parent: QWidget | None = None, *, workflow_name: str = "") -> bool:
    """清理执行记录前的确认。`workflow_name` 空 = 范围是**全部工作流**。

    ⚠️ 范围必须在这句话里说清：清"这一条的"与清"全平台的"是两个量级的动作，
    让人靠事后数记录来发现清错了范围，代价就太大了。
    """
    scope = (f"工作流「{workflow_name}」" if workflow_name else "全部工作流")
    message = (
        f"确定清理{scope}已结束的执行记录吗？\n\n"
        "· 只清已结束的记录；还在跑的一条都不会动；\n"
        "· 清掉的记录无法恢复。"
    )
    dialog = ConfirmDialog(
        "清理执行记录", message, confirm_text="清理", danger=True, parent=parent)
    return dialog.exec() == QDialog.DialogCode.Accepted


class BranchLabelDialog(ModalDialog):
    """给条件节点的出边选分支标注（真分支批②，2026-10-09）。

    只有两个合法值：**是**（条件成立走这条）与**否**（不成立走这条）——
    与核心 `NormalizeBranchLabel` 的规范值一致。两个选项的语义都写在
    选项本身下面，选错方向的人不用去翻文档。
    """

    YES = "是"
    NO = "否"

    def __init__(self, parent: QWidget | None = None, *,
                 node_title: str, target_title: str):
        super().__init__(
            "这条连线走哪个分支",
            subtitle=f"「{node_title}」连到「{target_title}」——条件成立与不成立各走各的路。",
            width=480,
            submit_text="确定",
            parent=parent,
        )
        from PyQt6.QtWidgets import QRadioButton

        # ⚠️ 文案里不许写 **强调** 这类 Markdown 记号：QLabel 按纯文本渲染，
        # 星号会原样露出来（2026-10-11 真机截图实证）。强调用「」。
        self._yes = QRadioButton("是 —— 条件「成立」时走这条")
        self._no = QRadioButton("否 —— 条件「不成立」时走这条")
        self._yes.setChecked(True)  # 默认「是」：与"顺着往下走"的直觉一致
        section = FormSection("分支标注")
        section.add(self._yes)
        section.add(self._no)
        self.add(section)

    def choice(self) -> str:
        return self.NO if self._no.isChecked() else self.YES


def ask_branch_label(parent: QWidget | None = None, *,
                     node_title: str, target_title: str) -> str | None:
    """弹「选分支标注」。返回「是」/「否」；取消（关窗）返回 `None`。

    ⚠️ **能被替换**（同 `ask_run_options`）：端到端脚本换成返回值固定的替身。
    """
    dialog = BranchLabelDialog(parent, node_title=node_title,
                               target_title=target_title)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.choice()


__all__ = [
    "RunWorkflowDialog",
    "RunDetailDialog",
    "ask_run_options",
    "show_run_detail",
    "confirm_workflow_delete",
    "confirm_purge_runs",
]
