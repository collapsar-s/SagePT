"""项目管理 · 新建 / 编辑项目对话框。"""

from __future__ import annotations

from PyQt6.QtWidgets import QPlainTextEdit, QWidget

from ...components.dialog import ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.inputs import Select, TextInput


class ProjectCreateDialog(ModalDialog):
    """新建项目表单。

    ## 哪些栏位能填、哪些不能 —— 只看后台有没有这个字段

    后台的新建项目接口只接受 **名称 / 说明 / RoE 档位** 三样。
    界面上另外三样（项目状态、项目周期、资产标签）后台**没有对应字段**，
    因此这里**禁用并写明原因**，而不是让你填一个最后被丢掉的值 ——
    "填了白填"比"这里还不能填"更浪费时间。
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            "新建项目",
            subtitle="定义一次安全作业的业务边界，后续的探测、资产、漏洞都归属到该项目",
            width=620,
            max_height=620,
            submit_text="创建项目",
            parent=parent,
        )

        # ---------------- 基本信息 ----------------
        self.name_input = TextInput("例如：外网安全评估")
        self.status_select = Select(["准备中", "进行中"])
        self.period_input = TextInput("2025-09-17 ~ 2025-10-17")

        # 这三样后台还没有对应字段：禁用 + 说明，不假装能填
        self.status_select.setEnabled(False)
        self.period_input.setEnabled(False)

        basic = FormSection("基本信息")
        basic.add(FormField("项目名称", self.name_input, required=True))
        basic.add(FormRow([
            FormField(
                "项目状态", self.status_select,
                hint="还不能填：新建时后台一律记为「进行中」；建完之后可在项目编辑里改状态",
            ),
            FormField(
                "项目周期", self.period_input,
                hint="还不能填：后台尚未定义「项目周期」这个字段",
            ),
        ]))

        # ---------------- 标签 ----------------
        self.tags_input = TextInput("用逗号分隔，例如：外网, Web")
        self.tags_input.setEnabled(False)

        tags = FormSection("标签")
        tags.add(FormField(
            "资产标签", self.tags_input,
            hint="还不能填：后台尚未定义「资产标签」这个字段",
        ))

        # ---------------- 描述 ----------------
        self.desc_input = QPlainTextEdit()
        self.desc_input.setPlaceholderText("简要描述本次安全作业的目标与背景")
        self.desc_input.setFixedHeight(80)

        self.add(basic)
        self.add(tags)
        self.add(FormField("项目描述", self.desc_input))

    # -----------------------------------------------------------------
    def values(self) -> dict[str, str]:
        """只返回**后台真能接受**的字段。

        界面上的「项目状态 / 项目周期 / 资产标签」是禁用状态，这里刻意不返回 ——
        免得调用方以为它们生效了。
        """
        return {
            "name": self.name_input.text().strip(),
            "description": self.desc_input.toPlainText().strip(),
        }

    def _on_submit(self) -> None:
        # 每次提交先清掉上一次的提示，免得旧原因留在上面误导人
        self.clear_error()
        if not self.name_input.text().strip():
            self.show_error("请填写项目名称", self.name_input)
            return

        self.submitted.emit()
        self.accept()


class ProjectEditDialog(ModalDialog):
    """编辑项目表单（名称 / 描述 / 状态）。

    ## 字段范围只看后台

    后台的改项目接口接受 **名称 / 描述 / 状态 / RoE 档位**。RoE 档位按所有者
    决定（2026-09-18）暂不开放 —— 它目前在界面任何地方都显示不出来，
    一个"能改但看不见"的开关违背本项目的诚实原则。项目周期 / 资产标签
    后台没有字段，与新建表单一致地禁用并说明。

    ## 「已归档」不在状态下拉里

    归档 / 恢复走列表与详情的**专用操作**（带二次确认），不藏在状态下拉里
    让人顺手误改。已归档项目的状态下拉禁用并提示恢复入口。

    ## 已知边界

    **清空描述保存后仍是旧值** —— 后台把空描述理解为"不更新这一项"。
    这里不假装能清空，保存后回显的是后台返回的真实值。
    """

    #: 可选状态（产品定义）。「已归档」刻意不在此列，理由见类 docstring。
    STATUS_OPTIONS = ["进行中", "准备中", "暂停", "已完成"]

    def __init__(self, project: dict, parent: QWidget | None = None):
        super().__init__(
            "编辑项目",
            subtitle="修改后立即生效",
            width=620,
            max_height=620,
            submit_text="保存修改",
            parent=parent,
        )
        self.project_id = project["id"]
        self._archived = project.get("status") == "已归档"

        # ---------------- 基本信息 ----------------
        self.name_input = TextInput("例如：外网安全评估")
        self.name_input.setText(project.get("name", ""))

        self.status_select = Select(self.STATUS_OPTIONS)
        # 预填当前状态；已归档项目没有对应选项（见类 docstring），整个下拉禁用
        if not self._archived:
            self.status_select.setCurrentText(project.get("status", ""))
            status_hint = "改状态立即生效；「已归档」请用列表或详情里的归档 / 恢复操作"
        else:
            self.status_select.setEnabled(False)
            status_hint = "已归档项目不能在这里改状态；用列表或详情里的「恢复项目」恢复"

        self.period_input = TextInput("2025-09-17 ~ 2025-10-17")
        self.period_input.setEnabled(False)

        basic = FormSection("基本信息")
        basic.add(FormField("项目名称", self.name_input, required=True))
        basic.add(FormRow([
            FormField("项目状态", self.status_select, hint=status_hint),
            FormField(
                "项目周期", self.period_input,
                hint="还不能填：后台尚未定义「项目周期」这个字段",
            ),
        ]))

        # ---------------- 标签 ----------------
        self.tags_input = TextInput("用逗号分隔，例如：外网, Web")
        self.tags_input.setEnabled(False)
        tags = FormSection("标签")
        tags.add(FormField(
            "资产标签", self.tags_input,
            hint="还不能填：后台尚未定义「资产标签」这个字段",
        ))

        # ---------------- 描述 ----------------
        self.desc_input = QPlainTextEdit()
        self.desc_input.setPlaceholderText("简要描述本次安全作业的目标与背景")
        self.desc_input.setPlainText(project.get("description", ""))
        self.desc_input.setFixedHeight(80)

        self.add(basic)
        self.add(tags)
        self.add(FormField("项目描述", self.desc_input))

    # -----------------------------------------------------------------
    def values(self) -> dict[str, str]:
        """只返回**后台真能接受**的字段；状态是界面显示值，换算在命令层做。"""
        return {
            "project_id": self.project_id,
            "name": self.name_input.text().strip(),
            # 已归档项目的状态下拉被禁用：这里不传状态，避免把"没得选"当成一次修改
            "status": "" if self._archived else self.status_select.currentText(),
            "description": self.desc_input.toPlainText().strip(),
        }

    def _on_submit(self) -> None:
        # 每次提交先清掉上一次的提示，免得旧原因留在上面误导人
        self.clear_error()
        if not self.name_input.text().strip():
            self.show_error("请填写项目名称", self.name_input)
            return
        self.submitted.emit()
        self.accept()
