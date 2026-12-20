"""任务中心 · 执行计划版本与步骤审批弹窗。

说明：执行计划是 V8 §6.7 的高层治理对象，与“定时计划任务”不是同一概念。
批准计划版本只让该版本生效，不创建任务、不启动执行；执行步骤仍必须经
CreateTask → AuthorizationGuard → 必要时单步审批。
"""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...components.dialog import ConfirmDialog, ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.badge import StatusBadge
from ...widgets.button import SecondaryButton
from ...widgets.inputs import Select, TextArea, TextInput
from ....services import services
from ...project_context import active_project, current_project_label


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


_STEP_EXAMPLE = """[
  {
    "step_key": "step-1",
    "step_no": 1,
    "title": "目标端口探测",
    "action": "port_scan",
    "tool_id": "内置 portscan",
    "target": "127.0.0.1",
    "ports": [80, 443],
    "params_json": "{}",
    "risk_level": "low",
    "expected_outputs": "[]",
    "depends_on": "[]",
    "stop_condition": "发现开放端口后停止或达到时间上限"
  }
]"""


class ExecutionPlanDialog(ModalDialog):
    """查看/审批执行计划版本，创建草稿，并按已批准步骤创建任务。"""

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None, *, project_id: str = ""):
        super().__init__(
            "执行计划",
            subtitle=(
                "执行计划按版本审批：draft → pending_approval → approved/revoked/expired。"
                "批准计划版本不等于任务获准执行，也不会自动创建或启动任务；"
                "只有已批准、未过期且绑定当前基线一致的步骤才能创建任务，"
                "并继续由 AuthorizationGuard 与单步审批裁决。"
            ),
            width=820,
            max_height=740,
            submit_text="创建计划草稿",
            cancel_text="关闭",
            parent=parent,
        )
        del project_id
        self._project = active_project(parent)
        self.project_label = current_project_label(parent)

        self._supported = True
        self._plans: list[dict[str, Any]] = []
        self._selected_plan_id = ""
        self._selected_plan: dict[str, Any] | None = None
        self._selected_steps: list[dict[str, Any]] = []
        self._selected_reviews: list[dict[str, Any]] = []

        self._versions_note = QLabel("正在读取执行计划版本…")
        self._versions_note.setObjectName("SettingDesc")
        self._versions_note.setWordWrap(True)
        self._versions_list = QWidget()
        self._versions_lay = QVBoxLayout(self._versions_list)
        self._versions_lay.setContentsMargins(0, 0, 0, 0)
        self._versions_lay.setSpacing(8)
        self._action_note = QLabel("")
        self._action_note.setObjectName("SettingDesc")
        self._action_note.setWordWrap(True)
        self._detail_box = QWidget()
        self._detail_lay = QVBoxLayout(self._detail_box)
        self._detail_lay.setContentsMargins(0, 0, 0, 0)
        self._detail_lay.setSpacing(8)

        versions_section = FormSection("计划版本与审批")
        versions_section.add(FormField(
            "当前项目", self.project_label, required=True,
            hint="执行计划自动归属当前窗口打开的项目",
        ))
        versions_section.add(self._versions_note)
        versions_section.add(self._versions_list)
        versions_section.add(self._detail_box)
        versions_section.add(self._action_note)

        self.title_input = TextInput("例如：内网入口探测计划")
        self.goal_input = TextInput("这一步计划希望达到什么结果")
        self.plan_key_input = TextInput("留空 = 新建逻辑计划；填写已有 plan_key = 追加新版本")
        self.expires_input = TextInput("留空 = 不过期；例如 2026-12-31 23:59（本机时间）")
        self.budget_input = TextInput('可选 JSON，例如 {"max_tasks": 10}')
        self.steps_input = TextArea(
            "JSON 数组；每项需含 step_key / action / tool_id / target / ports 等字段",
            height=170,
        )
        self.steps_input.setPlainText(_STEP_EXAMPLE)
        create_section = FormSection("新建计划草稿（不创建任务）")
        create_section.add(FormField("计划标题", self.title_input, required=True))
        create_section.add(FormRow([
            FormField("计划目标", self.goal_input),
            FormField("计划分组编号", self.plan_key_input),
        ]))
        create_section.add(FormRow([
            FormField("有效期至", self.expires_input),
            FormField("预算 JSON", self.budget_input),
        ]))
        create_section.add(FormField(
            "步骤声明（JSON 数组）", self.steps_input,
            hint=(
                "params_json 会被规范化并计算 spec_hash；不得包含密码、Token、Cookie、"
                "Authorization 等敏感字段。action 需与工具能力一致（如 port_scan / recon / vuln_scan）。"
            ),
        ))
        self.add(create_section)
        self.add(versions_section)
        self._load_versions()

    def _project_id(self) -> str:
        return self._project.project_id if self._project is not None else ""

    def _load_versions(self) -> None:
        pid = self._project_id()
        self._action_note.setText("")
        if not pid:
            self._supported = False
            self._versions_note.setText("没有可用项目；请先在项目管理创建项目。")
            _clear_layout(self._versions_lay)
            _clear_layout(self._detail_lay)
            return
        data = services.task.execution_plans() or {}
        self._supported = bool(data.get("supported", True))
        if not self._supported:
            self._versions_note.setText(
                str(data.get("message") or "当前核心版本不支持执行计划能力")
            )
            _clear_layout(self._versions_lay)
            _clear_layout(self._detail_lay)
            return
        self._plans = list(data.get("plans") or [])
        if not self._plans:
            self._versions_note.setText(
                "当前项目暂无执行计划版本；可在下方创建草稿并提交审批。"
            )
        else:
            self._versions_note.setText(
                f"共 {len(self._plans)} 个计划版本；只有 approved 且基线一致的版本可用于创建任务。"
            )
        _clear_layout(self._versions_lay)
        for plan in self._plans:
            self._versions_lay.addWidget(self._plan_row(plan))
        if self._selected_plan_id:
            self._load_detail(self._selected_plan_id)
        else:
            _clear_layout(self._detail_lay)

    def _plan_row(self, plan: dict[str, Any]) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        head.addWidget(StatusBadge(
            f"v{int(plan.get('version') or 0)} · "
            f"{plan.get('status_label') or plan.get('status') or '—'}",
            tone_name=str(plan.get("status_tone") or "neutral"),
        ))
        title = QLabel(
            str(plan.get("title") or plan.get("plan_key") or "未命名计划")
        )
        title.setObjectName("DescValue")
        head.addWidget(title)
        head.addStretch(1)
        text_box.addLayout(head)
        detail = (
            f"plan_key {plan.get('plan_key') or '—'} · 步骤 {int(plan.get('step_count') or 0)} · "
            f"基线 v{int(plan.get('baseline_version') or 0)} · "
            f"摘要 {str(plan.get('content_hash_short') or '—')[:12]}"
        )
        if plan.get("invalid_reason"):
            detail += f" · ⚠️ {plan.get('invalid_reason')}"
        sub = QLabel(detail)
        sub.setObjectName("DetailMeta")
        sub.setWordWrap(True)
        text_box.addWidget(sub)
        lay.addLayout(text_box, 1)

        plan_id = str(plan.get("id") or "")
        view_btn = SecondaryButton("查看步骤", icon="chevron-right")
        view_btn.clicked.connect(lambda _=False, pid=plan_id: self._load_detail(pid))
        lay.addWidget(view_btn, 0)
        status = str(plan.get("status") or "")
        if status == "draft":
            submit_btn = SecondaryButton("提交审批", icon="chevron-right")
            submit_btn.clicked.connect(
                lambda _=False, pid=plan_id: self._on_plan_action("submit", pid))
            lay.addWidget(submit_btn, 0)
        elif status == "pending_approval":
            approve_btn = SecondaryButton("通过", icon="check-circle")
            approve_btn.clicked.connect(
                lambda _=False, pid=plan_id: self._on_plan_action("approve", pid))
            reject_btn = SecondaryButton("拒绝", icon="x-circle")
            reject_btn.clicked.connect(
                lambda _=False, pid=plan_id: self._on_plan_action("reject", pid))
            lay.addWidget(approve_btn, 0)
            lay.addWidget(reject_btn, 0)
        elif status == "approved":
            revoke_btn = SecondaryButton("撤销", icon="x-circle")
            revoke_btn.clicked.connect(
                lambda _=False, pid=plan_id: self._on_plan_action("revoke", pid))
            lay.addWidget(revoke_btn, 0)
        return row

    def _load_detail(self, plan_id: str) -> None:
        self._selected_plan_id = plan_id
        data = services.task.execution_plan(plan_id) or {}
        _clear_layout(self._detail_lay)
        if not data.get("supported", True) or not data.get("plan"):
            note = QLabel(
                str(data.get("message") or "当前核心版本不支持执行计划能力")
            )
            note.setObjectName("SettingDesc")
            note.setWordWrap(True)
            self._detail_lay.addWidget(note)
            return
        plan = dict(data.get("plan") or {})
        steps = list(data.get("steps") or [])
        reviews = list(data.get("reviews") or [])
        self._selected_plan = plan
        self._selected_steps = steps
        self._selected_reviews = reviews

        title = QLabel(
            f"版本详情：v{int(plan.get('version') or 0)} · "
            f"{plan.get('title') or plan.get('plan_key') or '—'} · "
            f"{plan.get('status_label') or plan.get('status') or '—'}"
        )
        title.setObjectName("FormSectionTitle")
        title.setWordWrap(True)
        self._detail_lay.addWidget(title)
        meta = (
            f"plan_key {plan.get('plan_key') or '—'} · "
            f"绑定基线 v{int(plan.get('baseline_version') or 0)}"
            f"（{'当前有效' if plan.get('baseline_current') else '已变化'}）· "
            f"内容摘要 {plan.get('content_hash') or '—'}"
        )
        if plan.get("effective_valid"):
            meta += " · 可用于按步骤创建任务"
        else:
            meta += " · 不可用于授权：" + str(
                plan.get("invalid_reason") or "计划版本未生效或已失效"
            )
        meta_label = QLabel(meta)
        meta_label.setObjectName("SettingDesc")
        meta_label.setWordWrap(True)
        self._detail_lay.addWidget(meta_label)

        if reviews:
            review_lines = []
            for row in reviews:
                review_lines.append(
                    f"{row.get('created_at') or '—'} · {row.get('action_label') or row.get('action') or '—'}"
                    f" · {row.get('actor') or '—'}"
                    + (f" · {row.get('reason')}" if row.get("reason") else "")
                )
            review_label = QLabel("审批记录：\n" + "\n".join(review_lines))
            review_label.setObjectName("SettingDesc")
            review_label.setWordWrap(True)
            self._detail_lay.addWidget(review_label)

        for step in steps:
            self._detail_lay.addWidget(self._step_row(plan, step))

    def _step_row(self, plan: dict[str, Any], step: dict[str, Any]) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        ports = "、".join(str(p) for p in step.get("ports") or []) or "默认端口 / 不限"
        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        head = QLabel(
            f"第 {int(step.get('step_no') or 0)} 步 · {step.get('step_key') or '—'} · "
            f"{step.get('title') or '—'}"
        )
        head.setObjectName("DescValue")
        head.setWordWrap(True)
        text_box.addWidget(head)
        detail = (
            f"{step.get('action_label') or step.get('action') or '—'} · "
            f"{step.get('tool_label') or step.get('tool_id') or '—'} · "
            f"{step.get('target') or '—'} · {ports} · "
            f"风险 {step.get('risk_label') or step.get('risk_level') or '—'} · "
            f"参数摘要 {str(step.get('spec_hash') or '—')[:16]}"
        )
        if step.get("stop_condition"):
            detail += f" · 停止条件：{step.get('stop_condition')}"
        sub = QLabel(detail)
        sub.setObjectName("DetailMeta")
        sub.setWordWrap(True)
        text_box.addWidget(sub)
        lay.addLayout(text_box, 1)
        if plan.get("effective_valid"):
            create_btn = SecondaryButton("按此步骤创建任务", icon="plus")
            create_btn.clicked.connect(
                lambda _=False, p=plan, s=step: self._create_task_from_step(p, s))
            lay.addWidget(create_btn, 0)
        return row

    def _create_task_from_step(
        self, plan: dict[str, Any], step: dict[str, Any],
    ) -> None:
        result = services.task.create_task_from_plan_step(
            plan_version_id=str(plan.get("id") or ""),
            step=step,
            project_id=str(plan.get("project_id") or ""),
        )
        if not result.ok:
            self._action_note.setText("按步骤创建任务失败：" + result.message)
            return
        self._action_note.setText(result.message)
        self.changed.emit()

    def _on_plan_action(self, action: str, plan_id: str) -> None:
        if action == "approve":
            dialog = ConfirmDialog(
                "确定批准该执行计划版本吗？",
                "批准只让该计划版本生效，不会创建或启动任何任务；"
                "若同 plan_key 已有旧批准版本，旧版本将被标记为 superseded，"
                "其未消费执行审批失效、运行中任务只请求停止并等待执行器确认。",
                parent=self,
            )
            if not dialog.exec():
                return
        if action == "revoke":
            dialog = ConfirmDialog(
                "确定撤销该执行计划版本吗？",
                "撤销后该版本不能再授权新任务或启动等待任务；"
                "绑定它的未消费审批失效，运行中任务记录 stop_requested 并请求真实停止。",
                parent=self,
            )
            if not dialog.exec():
                return
        if action == "submit":
            result = services.task.submit_execution_plan(plan_id=plan_id)
        elif action == "approve":
            result = services.task.approve_execution_plan(
                plan_id=plan_id, reason="界面批准执行计划版本")
        elif action == "reject":
            result = services.task.reject_execution_plan(
                plan_id=plan_id, reason="界面拒绝执行计划版本")
        elif action == "revoke":
            result = services.task.revoke_execution_plan(
                plan_id=plan_id, reason="界面撤销执行计划版本")
        else:
            return
        if not result.ok:
            self._action_note.setText("操作失败：" + result.message)
            return
        self._action_note.setText(result.message)
        self.changed.emit()
        self._selected_plan_id = plan_id
        self._load_versions()

    def _on_submit(self) -> None:
        self.clear_error()
        pid = self._project_id()
        if not pid:
            self.show_error("请先从项目入口打开项目")
            return
        if not self._supported:
            self.show_error("当前核心版本不支持执行计划能力")
            return
        title = self.title_input.text().strip()
        if not title:
            self.show_error("请填写执行计划标题", self.title_input)
            return
        raw_steps = self.steps_input.toPlainText().strip() or "[]"
        try:
            steps = json.loads(raw_steps)
        except (TypeError, ValueError) as exc:
            self.show_error(f"步骤声明不是合法 JSON：{exc}", self.steps_input)
            return
        if not isinstance(steps, list) or not steps:
            self.show_error("步骤声明必须是非空 JSON 数组", self.steps_input)
            return
        result = services.task.create_execution_plan(
            project_name=self.project_label.text(),
            title=title,
            goal=self.goal_input.text(),
            description="",
            plan_key=self.plan_key_input.text(),
            budget_json=self.budget_input.text() or "{}",
            expires_at=self.expires_input.text(),
            steps=steps,
        )
        if not result.ok:
            self.show_error(result.message)
            return
        self._action_note.setText(result.message)
        self.changed.emit()
        self.title_input.setText("")
        self.goal_input.setText("")
        self._selected_plan_id = str(result.data.get("plan_id") or self._selected_plan_id)
        self._load_versions()
