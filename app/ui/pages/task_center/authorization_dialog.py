"""任务中心 · 项目授权基线配置弹窗（版本化创建 / 撤销）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget

from ...components.dialog import ConfirmDialog, ModalDialog
from ...components.forms import FormField, FormRow, FormSection
from ...widgets.button import SecondaryButton
from ...widgets.inputs import Select, TextInput
from ...widgets.switch import Switch
from ....services import services
from ...project_context import active_project, current_project_label

_ACTIONS = [
    ("initial", "首次提交"),
    ("manual_retry", "人工重试"),
    ("auto_retry", "自动重试"),
    ("re_execute", "重新执行"),
    ("start", "开始执行"),
]

_RISKS = [
    ("low", "低风险"),
    ("high", "高风险"),
    ("destructive", "破坏性"),
]

_RISK_HINT = "高风险：漏洞扫描 / HTTP 调用 / 外部工具；破坏性：全端口扫描"
_APPROVAL_HINT = (
    "命中审批的单次尝试会停在「待审批」，绑定当前 Attempt，一次性使用且不可复用"
)


def _switch_cell(label: str, switch: Switch) -> QWidget:
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    text = QLabel(label)
    text.setObjectName("FormLabel")
    lay.addWidget(text)
    lay.addWidget(switch)
    lay.addStretch(1)
    return box


def _parse_expiry(text: str) -> tuple[str, str]:
    """界面本地时间文本 → RFC3339 UTC；返回 (值, 错误说明)。"""
    raw = (text or "").strip()
    if not raw:
        return "", ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return "", "有效期格式应为 YYYY-MM-DD HH:MM 或 RFC3339（含时区）"
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), ""


class AuthorizationBaselineDialog(ModalDialog):
    """创建新的授权基线版本（或撤销当前有效版本）。"""

    changed = pyqtSignal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        project_id: str = "",
    ):
        super().__init__(
            "项目授权基线",
            subtitle=(
                "项目级版本化执行边界：目标、动作、端口、有效期与预算。"
                "新版本生效后旧版本自动替代，旧审批失效，"
                "运行中任务请求停止并等待执行器确认。"
            ),
            width=720,
            max_height=700,
            submit_text="创建新版本",
            parent=parent,
        )
        del project_id
        self._project = active_project(parent)
        self.project_label = current_project_label(parent)

        self.targets_input = TextInput("例如：10.10.10.0/24, example.com；填写 * 表示该项目全部目标")
        self.ports_input = TextInput("留空或 * = 不限端口；也可写 80,443,8000-9000")
        self.expires_input = TextInput("留空 = 不过期")
        self.expires_input.setToolTip("例如 2026-12-31 23:59（本机时间），也可填 RFC3339")
        self.max_tasks_input = TextInput("留空 = 不限")
        self.max_tasks_input.setToolTip("例如 20；留空表示不限")
        self.max_attempts_input = TextInput("留空 = 不限")
        self.max_attempts_input.setToolTip(
            "同一任务组最多尝试次数，例如 3；留空表示不限"
        )

        self.action_switches: dict[str, Switch] = {
            code: Switch(True) for code, _ in _ACTIONS
        }
        self.action_holder = QWidget()
        action_lay = QHBoxLayout(self.action_holder)
        action_lay.setContentsMargins(0, 0, 0, 0)
        action_lay.setSpacing(12)
        for code, label in _ACTIONS:
            action_lay.addWidget(_switch_cell(label, self.action_switches[code]))
        action_lay.addStretch(1)

        self.risk_switches: dict[str, Switch] = {
            "low": Switch(False),
            "high": Switch(True),
            "destructive": Switch(True),
        }
        self.risk_holder = QWidget()
        risk_lay = QHBoxLayout(self.risk_holder)
        risk_lay.setContentsMargins(0, 0, 0, 0)
        risk_lay.setSpacing(12)
        for code, label in _RISKS:
            risk_lay.addWidget(_switch_cell(label, self.risk_switches[code]))
        risk_lay.addStretch(1)

        self._baseline_note = QLabel("正在读取当前授权基线…")
        self._baseline_note.setObjectName("SettingDesc")
        self._baseline_note.setWordWrap(True)
        self._active_baseline: dict[str, Any] | None = None
        self._baseline_supported = True
        self.revoke_btn = SecondaryButton("撤销当前有效基线", icon="x-circle")
        self.revoke_btn.clicked.connect(self._on_revoke)
        self.revoke_btn.setEnabled(False)
        current_box = QWidget()
        current_lay = QHBoxLayout(current_box)
        current_lay.setContentsMargins(0, 0, 0, 0)
        current_lay.setSpacing(10)
        current_lay.addWidget(self._baseline_note, 1)
        current_lay.addWidget(self.revoke_btn, 0)

        basic = FormSection("授权范围")
        basic.add(FormField(
            "当前项目", self.project_label, required=True,
            hint="授权基线绑定当前窗口打开的项目，不能切换到其他项目",
        ))
        basic.add(FormField("当前有效版本", current_box))
        basic.add(FormField("允许目标", self.targets_input, required=True,
                            hint="支持精确主机/IP、CIDR、*.example.com；不会自动解析 DNS 扩大范围"))
        basic.add(FormField("允许端口", self.ports_input))
        basic.add(FormRow([
            FormField("有效期至", self.expires_input,
                      hint="格式 YYYY-MM-DD HH:MM（本机时间）"),
            FormField("最大任务数", self.max_tasks_input),
            FormField("最大同组尝试数", self.max_attempts_input,
                      hint="同一任务组最多尝试次数，如 3"),
        ], stretches=[7, 4, 6]))
        scope = FormSection("动作与审批")
        scope.add(FormField("允许动作", self.action_holder, required=True))
        scope.add(FormField(
            "这些风险等级需要逐次人工审批", self.risk_holder,
            hint=_RISK_HINT,
        ))
        self._approval_note = QLabel(_APPROVAL_HINT)
        self._approval_note.setObjectName("FormHint")
        self._approval_note.setWordWrap(True)
        self.add(basic)
        self.add(scope)
        self.add(self._approval_note)
        self._load_baseline()

    def _project_id(self) -> str:
        return self._project.project_id if self._project is not None else ""

    def _load_baseline(self, _name: str = "") -> None:
        pid = self._project_id()
        if not pid:
            self._baseline_note.setText("没有可用项目；请先在项目管理创建项目。")
            self._baseline_note.setToolTip("")
            self._active_baseline = None
            self.revoke_btn.setEnabled(False)
            return
        data = services.task.authorization_baseline()
        if not data or not data.get("supported", True):
            self._baseline_supported = False
            self._active_baseline = None
            self.revoke_btn.setEnabled(False)
            self._baseline_note.setText(
                str((data or {}).get("message")
                    or "当前核心版本不支持授权基线能力")
            )
            self._baseline_note.setToolTip("")
            return
        self._baseline_supported = True
        active = data.get("active") or None
        self._active_baseline = active
        self.revoke_btn.setEnabled(active is not None)
        if active:
            summary, tooltip = self._baseline_summary(active)
            self._baseline_note.setText(summary)
            self._baseline_note.setToolTip(tooltip)
            self._prefill(active)
        else:
            self._baseline_note.setText(
                "当前没有有效授权基线：在创建基线前，核心会拒绝新建/启动任务。"
            )
            self._baseline_note.setToolTip("")

    @staticmethod
    def _baseline_summary(active: dict[str, Any]) -> tuple[str, str]:
        """当前有效版本的两行摘要；完整目标与端口放进悬停提示。"""
        targets = [
            str(item) for item in (active.get("allowed_targets") or [])
            if str(item).strip()
        ]
        ports_raw = str(active.get("allowed_ports") or "").strip()
        if not ports_raw or ports_raw == "*":
            ports_display = "不限"
            ports_count = "端口 不限"
        else:
            port_items = [
                item for item in ports_raw.replace("，", ",").split(",")
                if item.strip()
            ]
            ports_display = ports_raw
            ports_count = f"端口 {len(port_items)} 项"
        codes = [
            str(code) for code in (active.get("allowed_actions_codes") or [])
            if str(code).strip()
        ]
        labels_by_code = dict(_ACTIONS)
        if codes:
            action_labels = [labels_by_code.get(code, code) for code in codes]
        else:
            action_labels = [
                str(label) for label in (active.get("allowed_actions") or [])
                if str(label).strip()
            ]
        risk_codes = [
            str(code) for code in (active.get("approval_required_risks") or [])
            if str(code).strip()
        ]
        risk_by_code = dict(_RISKS)
        risk_labels = [risk_by_code.get(code, code) for code in risk_codes]
        try:
            budget = json.loads(str(active.get("budget_json") or "{}"))
        except (TypeError, ValueError):
            budget = {}
        if not isinstance(budget, dict):
            budget = {}
        max_tasks = budget.get("max_tasks")
        max_attempts = budget.get("max_attempts")
        budget_text = f"任务 {max_tasks or '不限'} / 尝试 {max_attempts or '不限'}"
        version = active.get("version") or "—"
        expires = active.get("expires_at") or "不过期"
        summary = (
            f"v{version} · 到期 {expires} · 预算 {budget_text}\n"
            f"目标 {len(targets)} 个 · {ports_count} · "
            f"动作 {len(codes) if codes else len(action_labels)}/{len(_ACTIONS)} · "
            f"审批风险 {len(risk_codes)} 项"
        )
        tooltip = "\n".join([
            f"当前有效版本：v{version}",
            f"目标：{', '.join(targets) or '不限'}",
            f"端口：{ports_display}",
            f"动作：{'、'.join(action_labels) or '无'}",
            f"审批风险：{'、'.join(risk_labels) or '无'}",
            f"到期：{expires}",
            f"预算：{budget_text}",
        ])
        return summary, tooltip

    def _prefill(self, active: dict[str, Any]) -> None:
        self.targets_input.setText(", ".join(active.get("allowed_targets") or []))
        self.ports_input.setText(str(active.get("allowed_ports") or ""))
        raw_expiry = str(active.get("expires_at_raw") or "")
        self.expires_input.setText(raw_expiry)
        actions = set(active.get("allowed_actions_codes") or [])
        for code, switch in self.action_switches.items():
            switch.setChecked(code in actions)
        risks = set(active.get("approval_required_risks") or [])
        for code, switch in self.risk_switches.items():
            switch.setChecked(code in risks)
        try:
            budget = json.loads(str(active.get("budget_json") or "{}"))
        except (TypeError, ValueError):
            budget = {}
        self.max_tasks_input.setText(
            str(budget.get("max_tasks") or "") if isinstance(budget, dict) else "")
        self.max_attempts_input.setText(
            str(budget.get("max_attempts") or "") if isinstance(budget, dict) else "")

    def _budget_json(self) -> tuple[str, str, QWidget | None]:
        budget: dict[str, int] = {}
        for key, widget in (
            ("max_tasks", self.max_tasks_input),
            ("max_attempts", self.max_attempts_input),
        ):
            raw = widget.text().strip()
            if not raw:
                continue
            try:
                value = int(raw)
            except ValueError:
                label = "最大任务数" if key == "max_tasks" else "最大同组尝试数"
                return "", f"{label}必须是整数", widget
            if value <= 0:
                return "", "预算值必须大于 0（留空表示不限）", widget
            budget[key] = value
        return json.dumps(budget, ensure_ascii=False), "", None

    def _on_submit(self) -> None:
        self.clear_error()
        pid = self._project_id()
        if not pid:
            self.show_error("请先从项目入口打开项目")
            return
        if not self.targets_input.text().strip():
            self.show_error("请填写允许目标（可用 *）", self.targets_input)
            return
        actions = [
            code for code, switch in self.action_switches.items()
            if switch.isChecked()
        ]
        if not actions:
            self.show_error("请至少勾选一个允许动作")
            return
        expires_at, expiry_err = _parse_expiry(self.expires_input.text())
        if expiry_err:
            self.show_error(expiry_err, self.expires_input)
            return
        budget_json, budget_err, budget_widget = self._budget_json()
        if budget_err:
            self.show_error(budget_err, budget_widget)
            return
        result = services.task.create_authorization_baseline(
            project_name=self.project_label.text(),
            allowed_targets=self.targets_input.text(),
            allowed_actions=actions,
            allowed_ports=self.ports_input.text(),
            approval_required_risks=[
                code for code, switch in self.risk_switches.items()
                if switch.isChecked()
            ],
            expires_at=expires_at,
            budget_json=budget_json,
        )
        if not result.ok:
            self.show_error(result.message)
            return
        self.changed.emit()
        self.accept()

    def _on_revoke(self) -> None:
        active = self._active_baseline
        if not active:
            return
        self.clear_error()
        dialog = ConfirmDialog(
            "确定撤销当前授权基线吗？",
            f"撤销授权基线 v{active['version']} 后：新执行会被拒绝，"
            "相关待执行审批立即失效，运行中任务会记录 stop_requested 并请求执行器真实取消。"
            "恢复执行需要创建新版本基线并派生新 Attempt。",
            parent=self,
        )
        if not dialog.exec():
            return
        result = services.task.revoke_authorization_baseline(
            baseline_id=str(active.get("id") or ""),
            reason="界面撤销项目授权基线",
        )
        if not result.ok:
            self.show_error(result.message)
            return
        self.changed.emit()
        self._load_baseline()
        self._baseline_note.setText(result.message)
        self._baseline_note.setToolTip("")
