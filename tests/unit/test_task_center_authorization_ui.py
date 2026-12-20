"""任务中心授权与审批界面（离屏真构造）。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from app.infrastructure.commands import CommandResult  # noqa: E402
from app.ui.pages.task_center.authorization_dialog import (  # noqa: E402
    AuthorizationBaselineDialog,
    _parse_expiry,
)
from app.ui.pages.task_center.detail_view import TaskDetailView  # noqa: E402
from tests.unit._scope_fixture import scoped_project  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _detail(
    *,
    status: str = "等待中",
    auth: dict | None = None,
) -> dict:
    task = {
        "id": "t1",
        "project_id": "p1",
        "name": "漏洞扫描 · example.com",
        "type": "漏洞扫描",
        "project": "内网评估",
        "source": "人工",
        "executor": "内置 vulnscan",
        "status": status,
        "progress": 0,
        "cost": "—",
        "attempt_group_id": "g1",
        "attempt_no": 1,
        "previous_task_id": "",
        "trigger_kind": "initial",
        "trigger_label": "首次提交",
        "spec_hash": "c" * 64,
        "target": "example.com",
        "ports": [443],
        "authorization": {
            "state": "approval_required",
            "state_label": "待审批",
            "tone": "warning",
            "reason": "等待人工审批",
            "stop_state": "",
            "stop_label": "",
        },
    }
    return {
        "task": task,
        "params": [{"label": "任务编号", "value": "t1"}],
        "logs": [],
        "output": [],
        "output_loaded": False,
        "result_summary": "",
        "result_json": "",
        "transitions": [],
        "timeline_unavailable": False,
        "error": None,
        "origin": None,
        "attempts": [],
        "attempts_unavailable": False,
        "spec_summary": [],
        "spec_summary_text": "",
        "authorization": auth or _pending_auth(),
    }


def _pending_auth() -> dict:
    return {
        "supported": True,
        "state": "approval_required",
        "state_label": "待审批",
        "reason": "等待人工审批",
        "decision": {
            "id": "d1", "attempt_no": 1, "spec_hash": "c" * 64,
            "action_label": "首次提交", "decision_label": "需要审批",
            "reason_code": "risk_approval_required",
            "reason_message": "工具风险等级 high 需要人工审批",
            "target": "example.com", "ports": [443],
            "expires_at": "2026-12-18 08:00",
        },
        "approval": {
            "id": "a1", "status": "pending", "status_label": "待审批",
            "requested_by": "人工操作", "requested_at": "2026-12-17 10:00",
            "decided_by": "", "decided_at": "", "decision_reason": "",
            "expires_at": "2026-12-18 08:00",
        },
        "baseline": {"version": 2, "status_label": "生效中"},
        "current_baseline": {"version": 2, "status_label": "生效中"},
        "stop_state": "", "stop_label": "", "stop_reason": "",
        "stop_requested_at": "", "stop_confirmed_at": "", "stop_unconfirmed_at": "",
    }


def _all_text(widget) -> str:
    return "\n".join(label.text() for label in widget.findChildren(QLabel))


class TestTaskAuthorizationUI(unittest.TestCase):
    def test_pending_task_shows_auth_card_and_approval_buttons(self) -> None:
        view = TaskDetailView()
        with patch("app.services.services.task.detail", return_value=_detail()):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("授权与审批", text)
        self.assertIn("待审批", text)
        self.assertIn("需要审批", text)
        self.assertIn("首次提交", text)
        self.assertIn("第 1 次", text)
        self.assertIn("example.com", text)
        emitted: list[tuple[str, bool]] = []
        view.approvalDecisionRequested.connect(
            lambda aid, approve: emitted.append((aid, approve)))
        buttons = {
            btn.text(): btn for btn in view.findChildren(QPushButton)
        }
        self.assertIn("通过", buttons)
        self.assertIn("拒绝", buttons)
        buttons["通过"].click()
        buttons["拒绝"].click()
        self.assertEqual(emitted, [("a1", True), ("a1", False)])

    def test_old_core_auth_unsupported_never_claims_allowed(self) -> None:
        auth = {
            "supported": False,
            "state": "unrecorded",
            "state_label": "未记录授权依据",
            "reason": "当前核心版本不支持授权与审批能力，无法确认该任务是否已授权",
            "decision": None, "approval": None, "baseline": None,
            "current_baseline": None, "stop_state": "", "stop_label": "",
            "stop_reason": "", "stop_requested_at": "",
            "stop_confirmed_at": "", "stop_unconfirmed_at": "",
        }
        view = TaskDetailView()
        with patch("app.services.services.task.detail", return_value=_detail(auth=auth)):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("当前核心版本不支持授权与审批能力", text)
        self.assertIn("无法确认该任务是否已授权", text)
        self.assertIn("未记录授权依据", text)
        self.assertFalse(any(
            label.text() == "已授权" for label in view.findChildren(QLabel)
        ))

    def test_historical_unrecorded_and_stop_confirmation_states(self) -> None:
        auth = {
            "supported": True,
            "state": "unrecorded",
            "state_label": "未记录授权依据",
            "reason": "历史任务未记录授权依据",
            "decision": None, "approval": None, "baseline": None,
            "current_baseline": {"version": 3, "status_label": "生效中"},
            "stop_state": "", "stop_label": "", "stop_reason": "",
            "stop_requested_at": "", "stop_confirmed_at": "", "stop_unconfirmed_at": "",
        }
        view = TaskDetailView()
        with patch("app.services.services.task.detail", return_value=_detail(auth=auth)):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("未记录授权依据", text)
        self.assertIn("历史任务", text)
        self.assertIn("v3", text)

        auth["state"] = "revoked"
        auth["state_label"] = "授权已撤销"
        auth["stop_state"] = "stop_unconfirmed"
        auth["stop_label"] = "无法确认停止"
        auth["stop_requested_at"] = "2026-12-17 10:01"
        auth["stop_unconfirmed_at"] = "2026-12-17 10:02"
        auth["stop_reason"] = "执行器无法确认停止：授权基线已撤销"
        with patch("app.services.services.task.detail", return_value=_detail(auth=auth)):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("授权已撤销", text)
        self.assertIn("无法确认停止", text)
        self.assertIn("执行器无法确认停止", text)

    def test_parse_expiry_converts_local_text_and_rejects_garbage(self) -> None:
        value, err = _parse_expiry("2026-12-31 23:59")
        self.assertEqual(err, "")
        self.assertTrue(value.endswith("Z"))
        _, err2 = _parse_expiry("明天")
        self.assertIn("格式", err2)
        self.assertEqual(_parse_expiry(""), ("", ""))

    def test_dialog_creates_baseline_version_and_prefills_active(self) -> None:
        active = {
            "supported": True,
            "active": {
                "id": "b1", "project_id": "p1", "version": 1, "status": "active",
                "status_label": "生效中",
                "allowed_targets": ["10.0.0.0/24"],
                "allowed_ports": "80,443",
                "allowed_actions_codes": ["initial", "start"],
                "allowed_actions": ["首次提交", "开始执行"],
                "approval_required_risks": ["high"],
                "expires_at": "2026-12-31 23:59",
                "expires_at_raw": "2026-12-31T15:59:00Z",
                "budget_json": '{"max_tasks":5,"max_attempts":2}',
            },
            "history": [],
        }
        calls: list[dict] = []
        with patch(
            "app.services.services.task.authorization_baseline",
            return_value=active,
        ), patch(
            "app.services.services.task.create_authorization_baseline",
            side_effect=lambda **kw: calls.append(kw) or CommandResult.success(
                "已创建项目授权基线 v2（生效中）", baseline_id="b2", version=2),
        ):
            with scoped_project("p1", "项目A"):
                dialog = AuthorizationBaselineDialog()
            self.assertEqual(dialog.targets_input.text(), "10.0.0.0/24")
            self.assertEqual(dialog.max_tasks_input.text(), "5")
            self.assertTrue(dialog.action_switches["initial"].isChecked())
            self.assertFalse(dialog.action_switches["manual_retry"].isChecked())
            changed: list[bool] = []
            dialog.changed.connect(lambda: changed.append(True))
            dialog.targets_input.setText("10.0.0.0/24, example.com")
            dialog.action_switches["manual_retry"].setChecked(True)
            dialog._on_submit()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["project_name"], "项目A")
        self.assertIn("example.com", calls[0]["allowed_targets"])
        self.assertIn("manual_retry", calls[0]["allowed_actions"])
        self.assertEqual(calls[0]["approval_required_risks"], ["high"])
        self.assertEqual(changed, [True])


if __name__ == "__main__":
    unittest.main()
