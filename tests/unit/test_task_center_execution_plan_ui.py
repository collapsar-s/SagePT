"""任务中心 · 执行计划版本/步骤授权界面与命令映射（离屏）。"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

from app.infrastructure import commands  # noqa: E402
from app.infrastructure.commands import CommandResult  # noqa: E402
from app.infrastructure.providers import api_provider  # noqa: E402
from app.infrastructure.rpc.gen.core.v1 import (  # noqa: E402
    common_pb2,
    execution_plan_pb2,
    project_pb2,
    task_pb2,
)
from app.ui.pages.task_center.detail_view import TaskDetailView  # noqa: E402
from app.ui.pages.task_center.execution_plan_dialog import (  # noqa: E402
    ExecutionPlanDialog,
)
from tests.unit._scope_fixture import scoped_project  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _plan_step_view() -> dict:
    return {
        "id": "step-1", "plan_id": "plan-1", "step_key": "s1", "step_no": 1,
        "title": "入口端口探测", "action": "port_scan", "action_label": "端口扫描",
        "tool_id": "内置 portscan", "tool_label": "端口扫描（内置）",
        "target": "127.0.0.1", "ports": [80],
        "params_json": "{}", "params_json_exact": "{}",
        "spec_hash": "d" * 64, "risk_level": "low", "risk_label": "低风险",
        "expected_outputs": "[]", "depends_on": "[]",
        "stop_condition": "完成端口探测后结束", "content_hash": "e" * 64,
        "created_at": "2026-12-17 10:00",
    }


def _plan_view(*, effective_valid: bool = True, status: str = "approved") -> dict:
    label = {
        "approved": "已批准", "superseded": "已被替代", "pending_approval": "待审批",
        "draft": "草稿", "rejected": "已拒绝", "revoked": "已撤销", "expired": "已过期",
    }.get(status, status)
    return {
        "id": "plan-1", "plan_key": "plan-key-1", "project_id": "p1",
        "version": 2, "status": status, "status_label": label,
        "status_tone": "success" if effective_valid else "danger",
        "title": "入口探测计划", "goal": "确认入口", "description": "",
        "baseline_id": "b1", "baseline_version": 1, "content_hash": "a" * 64,
        "content_hash_short": "a" * 16, "budget_json": "{}",
        "created_by": "人工操作", "created_at": "2026-12-17 10:00",
        "submitted_by": "人工操作", "submitted_at": "2026-12-17 10:01",
        "decided_by": "人工操作", "decided_at": "2026-12-17 10:02",
        "decision_reason": "批准入口探测", "expires_at": "2026-12-31 23:59",
        "expires_at_raw": "2026-12-31T15:59:00Z", "superseded_by": "",
        "revoked_by": "", "revoked_at": "", "revoke_reason": "",
        "step_count": 1, "baseline_current": effective_valid,
        "effective_valid": effective_valid,
        "invalid_reason": "" if effective_valid else "执行计划版本已被新版本替代",
        "steps": [_plan_step_view()], "reviews": [],
    }


def _detail(
    *,
    auth_state: str = "allowed",
    auth_plan: dict | None = None,
    task_plan: dict | None = None,
) -> dict:
    task = {
        "id": "t1", "project_id": "p1", "name": "端口扫描 · 127.0.0.1",
        "type": "端口扫描", "project": "项目A", "source": "人工",
        "executor": "端口扫描（内置）", "status": "等待中", "progress": 0,
        "cost": "—", "attempt_group_id": "g1", "attempt_no": 1,
        "previous_task_id": "", "trigger_kind": "initial",
        "trigger_label": "首次提交", "spec_hash": "c" * 64,
        "target": "127.0.0.1", "ports": [80], "plan": task_plan or {},
        "authorization": {
            "state": auth_state, "state_label": "已授权", "tone": "success",
            "reason": "", "stop_state": "", "stop_label": "",
        },
    }
    auth = {
        "supported": True, "state": auth_state,
        "state_label": {"allowed": "已授权", "unrecorded": "未记录授权依据",
                        "superseded": "授权已替代"}.get(auth_state, auth_state),
        "reason": "历史任务未记录授权依据" if auth_state == "unrecorded" else "",
        "decision": (
            {
                "id": "d1", "attempt_no": 1, "spec_hash": "c" * 64,
                "action_label": "首次提交", "decision_label": "允许",
                "reason_code": "allowed", "reason_message": "在授权范围内",
                "target": "127.0.0.1", "ports": [80],
                "expires_at": "2026-12-18 08:00",
            }
            if auth_state != "unrecorded" else None
        ),
        "approval": None,
        "baseline": {"version": 1, "status_label": "生效中"},
        "current_baseline": {"version": 1, "status_label": "生效中"},
        "plan": auth_plan, "plan_step": _plan_step_view() if auth_plan else None,
        "plan_status": (auth_plan or {}).get("status", ""),
        "plan_supported": True,
        "stop_state": "", "stop_label": "", "stop_reason": "",
        "stop_requested_at": "", "stop_confirmed_at": "",
        "stop_unconfirmed_at": "",
    }
    return {
        "task": task,
        "params": [{"label": "任务编号", "value": "t1"}],
        "logs": [], "output": [], "output_loaded": False,
        "result_summary": "", "result_json": "", "transitions": [],
        "timeline_unavailable": False, "error": None, "origin": None,
        "attempts": [], "attempts_unavailable": False,
        "spec_summary": [], "spec_summary_text": "",
        "authorization": auth,
    }


def _all_text(widget) -> str:
    return "\n".join(label.text() for label in widget.findChildren(QLabel))


class TestExecutionPlanDetailUI(unittest.TestCase):
    def test_detail_shows_plan_step_binding_and_invalid_hint(self) -> None:
        plan = _plan_view(effective_valid=False, status="superseded")
        view = TaskDetailView()
        with patch(
            "app.services.services.task.detail",
            return_value=_detail(auth_state="superseded", auth_plan=plan),
        ):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("执行计划", text)
        self.assertIn("入口探测计划", text)
        self.assertIn("已被替代", text)
        self.assertIn("执行步骤", text)
        self.assertIn("第 1 步", text)
        self.assertIn("s1", text)
        self.assertIn("入口端口探测", text)
        self.assertIn("127.0.0.1", text)
        self.assertIn("计划版本批准是高层版本审批", text)
        self.assertIn("执行计划当前不可用于授权", text)
        self.assertIn("执行计划版本已被新版本替代", text)
        buttons = {btn.text() for btn in view.findChildren(QPushButton)}
        self.assertNotIn("开始执行", buttons)

    def test_historical_task_shows_no_plan_basis(self) -> None:
        view = TaskDetailView()
        with patch(
            "app.services.services.task.detail",
            return_value=_detail(auth_state="unrecorded"),
        ):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("未记录计划依据", text)
        self.assertIn("未记录授权依据", text)
        self.assertNotIn("已授权", text)

    def test_task_without_plan_shows_independent_task(self) -> None:
        view = TaskDetailView()
        with patch(
            "app.services.services.task.detail",
            return_value=_detail(auth_state="allowed"),
        ):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("未绑定执行计划（独立任务）", text)

    def test_old_core_without_plan_capability_is_explicit(self) -> None:
        detail = _detail(auth_state="allowed")
        detail["authorization"]["plan_supported"] = False
        view = TaskDetailView()
        with patch("app.services.services.task.detail", return_value=detail):
            view.load("t1")
        text = _all_text(view)
        self.assertIn("当前核心不支持执行计划能力", text)
        self.assertNotIn("未绑定执行计划（独立任务）", text)
        self.assertNotIn("已批准执行计划", text)


class TestExecutionPlanDialogUI(unittest.TestCase):
    def _open_dialog(
        self,
        *,
        plans: list[dict],
        detail: dict | None = None,
        supported: bool = True,
    ) -> ExecutionPlanDialog:
        self._project_patch = patch(
            "app.services.services.project.list",
            return_value=[{"id": "p1", "name": "项目A", "status": "active"}],
        )
        self._plans_patch = patch(
            "app.services.services.task.execution_plans",
            return_value={
                "supported": supported,
                "plans": plans,
                "message": "" if supported else "当前核心版本不支持执行计划能力",
            },
        )
        self._detail_patch = patch(
            "app.services.services.task.execution_plan",
            return_value=detail or {
                "supported": True, "plan": None, "steps": [], "reviews": [],
                "message": "",
            },
        )
        self._project_patch.start()
        self._plans_patch.start()
        self._detail_patch.start()
        self.addCleanup(self._project_patch.stop)
        self.addCleanup(self._plans_patch.stop)
        self.addCleanup(self._detail_patch.stop)
        with scoped_project("p1", "项目A"):
            return ExecutionPlanDialog()

    def test_pending_plan_approve_and_reject_buttons_call_commands(self) -> None:
        pending = _plan_view(effective_valid=False, status="pending_approval")
        dialog = self._open_dialog(plans=[pending])
        buttons = {btn.text(): btn for btn in dialog.findChildren(QPushButton)}
        self.assertIn("通过", buttons)
        self.assertIn("拒绝", buttons)
        calls: list[tuple[str, str]] = []
        with patch(
            "app.ui.pages.task_center.execution_plan_dialog.ConfirmDialog.exec",
            return_value=True,
        ), patch(
            "app.services.services.task.approve_execution_plan",
            side_effect=lambda **kw: calls.append(("approve", kw["plan_id"]))
            or CommandResult.success("已批准执行计划；计划生效不等于任务获准执行"),
        ), patch(
            "app.services.services.task.reject_execution_plan",
            side_effect=lambda **kw: calls.append(("reject", kw["plan_id"]))
            or CommandResult.success("已拒绝"),
        ):
            changed: list[bool] = []
            dialog.changed.connect(lambda: changed.append(True))
            buttons["通过"].click()
            buttons["拒绝"].click()
        self.assertEqual(calls, [("approve", "plan-1"), ("reject", "plan-1")])
        self.assertEqual(len(changed), 2)

    def test_approved_plan_steps_create_task_through_single_entry(self) -> None:
        approved = _plan_view(effective_valid=True, status="approved")
        dialog = self._open_dialog(
            plans=[approved],
            detail={
                "supported": True, "plan": approved,
                "steps": [_plan_step_view()], "reviews": [], "message": "",
            },
        )
        dialog._load_detail("plan-1")
        text = _all_text(dialog)
        self.assertIn("可用于按步骤创建任务", text)
        buttons = {btn.text(): btn for btn in dialog.findChildren(QPushButton)}
        self.assertIn("按此步骤创建任务", buttons)
        calls: list[dict] = []
        with patch(
            "app.services.services.task.create_task_from_plan_step",
            side_effect=lambda **kw: calls.append(kw) or CommandResult.success(
                "已按执行计划步骤创建任务", task_id="t2"),
        ):
            buttons["按此步骤创建任务"].click()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["plan_version_id"], "plan-1")
        self.assertEqual(calls[0]["project_id"], "p1")
        self.assertEqual(calls[0]["step"]["step_key"], "s1")

    def test_invalid_plan_hides_create_task_button(self) -> None:
        invalid = _plan_view(effective_valid=False, status="superseded")
        dialog = self._open_dialog(
            plans=[invalid],
            detail={
                "supported": True, "plan": invalid,
                "steps": [_plan_step_view()], "reviews": [], "message": "",
            },
        )
        dialog._load_detail("plan-1")
        text = _all_text(dialog)
        self.assertIn("不可用于授权", text)
        buttons = {btn.text() for btn in dialog.findChildren(QPushButton)}
        self.assertNotIn("按此步骤创建任务", buttons)

    def test_create_draft_sends_steps_json(self) -> None:
        dialog = self._open_dialog(plans=[])
        calls: list[dict] = []
        dialog.title_input.setText("入口探测计划")
        dialog.goal_input.setText("确认入口")
        with patch(
            "app.services.services.task.create_execution_plan",
            side_effect=lambda **kw: calls.append(kw) or CommandResult.success(
                "已创建执行计划草稿", plan_id="plan-new", plan_key="pk-new", version=1),
        ):
            dialog._on_submit()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["title"], "入口探测计划")
        self.assertEqual(calls[0]["project_name"], "项目A")
        self.assertEqual(len(calls[0]["steps"]), 1)
        self.assertEqual(calls[0]["steps"][0]["step_key"], "step-1")

    def test_old_core_shows_unsupported_execution_plan_message(self) -> None:
        dialog = self._open_dialog(plans=[], supported=False)
        text = _all_text(dialog)
        self.assertIn("当前核心版本不支持执行计划能力", text)


class _PlanFakeClient:
    def __init__(self, *, projects: tuple = ()) -> None:
        self._projects = list(projects)
        self.sent: list[tuple[str, object]] = []
        self.project = SimpleNamespace(ListProjects=self._list_projects)
        self.execution_plan = SimpleNamespace(
            CreateExecutionPlan=self._create,
            SubmitExecutionPlan=self._submit,
            ApproveExecutionPlan=self._approve,
            RejectExecutionPlan=self._reject,
            RevokeExecutionPlan=self._revoke,
        )
        self.task = SimpleNamespace(CreateTask=self._create_task)

    def call(self, method, request):
        return method(request)

    def _list_projects(self, _req):
        return project_pb2.ListProjectsResponse(
            projects=self._projects,
            page=common_pb2.PageResponse(total=len(self._projects)),
        )

    def _create(self, req):
        self.sent.append(("create", req))
        return execution_plan_pb2.CreateExecutionPlanResponse(
            plan=execution_plan_pb2.ExecutionPlan(
                id="plan-new", plan_key=req.plan_key or "plan-new",
                project_id="p1", version=1, status="draft",
                title=req.title, baseline_id="b1", baseline_version=1,
                content_hash="a" * 64, step_count=len(req.steps),
            ),
            steps=[execution_plan_pb2.ExecutionPlanStep(
                id="step-new", plan_id="plan-new", step_key=req.steps[0].step_key,
                step_no=1, action=req.steps[0].action, tool_id=req.steps[0].tool_id,
                target=req.steps[0].target, ports=req.steps[0].ports,
                params_json=req.steps[0].params_json, spec_hash="b" * 64,
            )] if req.steps else [],
            status=common_pb2.Status(),
        )

    def _submit(self, req):
        self.sent.append(("submit", req))
        return execution_plan_pb2.SubmitExecutionPlanResponse(
            plan=execution_plan_pb2.ExecutionPlan(
                id=req.id, plan_key="pk", project_id="p1", version=2,
                status="pending_approval", title="计划"),
            status=common_pb2.Status(),
        )

    def _approve(self, req):
        self.sent.append(("approve", req))
        return execution_plan_pb2.ApproveExecutionPlanResponse(
            plan=execution_plan_pb2.ExecutionPlan(
                id=req.id, plan_key="pk", project_id="p1", version=2,
                status="approved", title="计划", effective_valid=True,
                baseline_current=True),
            status=common_pb2.Status(), superseded_versions=1, stopped_tasks=2,
        )

    def _reject(self, req):
        self.sent.append(("reject", req))
        return execution_plan_pb2.RejectExecutionPlanResponse(
            plan=execution_plan_pb2.ExecutionPlan(
                id=req.id, plan_key="pk", project_id="p1", version=2,
                status="rejected", title="计划"),
            status=common_pb2.Status(),
        )

    def _revoke(self, req):
        self.sent.append(("revoke", req))
        return execution_plan_pb2.RevokeExecutionPlanResponse(
            plan=execution_plan_pb2.ExecutionPlan(
                id=req.id, plan_key="pk", project_id="p1", version=2,
                status="revoked", title="计划"),
            status=common_pb2.Status(), stopped_tasks=1,
        )

    def _create_task(self, req):
        self.sent.append(("task", req))
        return task_pb2.CreateTaskResponse(
            task=task_pb2.Task(
                id="t9", project_id="p1", type=req.type, tool=req.tool,
                target=req.target, status="pending", source="ui",
                plan_version_id=req.plan_version_id,
                plan_step_id=req.plan_step_id,
                authorization_state="allowed",
            ),
            status=common_pb2.Status(),
        )


class TestExecutionPlanCommandsAndViews(unittest.TestCase):
    def test_plan_command_lifecycle_and_task_creation_flow(self) -> None:
        fake = _PlanFakeClient(
            projects=(project_pb2.Project(id="p1", name="项目A", status="active"),)
        )
        cmds = commands.Commands(fake, project_id="p1")
        created = cmds.create_execution_plan(
            title="入口计划", plan_key="pk-1",
            steps=[{
                "step_key": "step-1", "title": "端口探测", "action": "port_scan",
                "tool_id": "内置 portscan", "target": "127.0.0.1",
                "ports": [80], "params_json": '{"x":1}', "risk_level": "low",
            }],
        )
        self.assertTrue(created.ok, created.message)
        self.assertIn("草稿", created.message)
        sent = fake.sent[-1][1]
        self.assertEqual(sent.plan_key, "pk-1")
        self.assertEqual(sent.steps[0].step_key, "step-1")

        submitted = cmds.submit_execution_plan(plan_id="plan-new")
        self.assertTrue(submitted.ok, submitted.message)
        approved = cmds.approve_execution_plan(plan_id="plan-new", reason="同意")
        self.assertTrue(approved.ok, approved.message)
        self.assertIn("不等于任务获准执行", approved.message)
        self.assertIn("已替代旧版本 1 个", approved.message)
        self.assertIn("已请求停止 2 个", approved.message)
        rejected = cmds.reject_execution_plan(plan_id="plan-new")
        self.assertTrue(rejected.ok, rejected.message)
        revoked = cmds.revoke_execution_plan(plan_id="plan-new")
        self.assertTrue(revoked.ok, revoked.message)
        self.assertIn("等待执行器确认", revoked.message)

        step = _plan_step_view()
        step["params_json_exact"] = '{"x":1}'
        task_result = cmds.create_task_from_plan_step(
            plan_version_id="plan-1", step=step,
        )
        self.assertTrue(task_result.ok, task_result.message)
        task_req = fake.sent[-1][1]
        self.assertEqual(task_req.plan_version_id, "plan-1")
        self.assertEqual(task_req.plan_step_id, "step-1")
        self.assertEqual(task_req.config, '{"x":1}')
        self.assertEqual(task_req.origin.channel, "ui")
        self.assertEqual(task_req.origin.root_ref, "plan-1")
        self.assertEqual(task_req.origin.item_ref, "step-1")
        self.assertEqual(task_result.data["task_id"], "t9")

    def test_offline_commands_fail_honestly(self) -> None:
        offline = commands.OfflineCommands("未找到核心程序")
        for method in (
            "create_execution_plan", "submit_execution_plan",
            "approve_execution_plan", "reject_execution_plan",
            "revoke_execution_plan", "create_task_from_plan_step",
        ):
            result = getattr(offline, method)()
            self.assertFalse(result.ok)
            self.assertIn("未找到核心程序", result.message)

    def test_plan_views_map_status_and_redact(self) -> None:
        pb_plan = execution_plan_pb2.ExecutionPlan(
            id="plan-1", plan_key="pk-1", project_id="p1", version=2,
            status="approved", title="入口计划", goal="确认入口",
            baseline_id="b1", baseline_version=1, content_hash="a" * 64,
            effective_valid=False, baseline_current=False,
            invalid_reason="执行计划绑定的授权基线已变化",
        )
        view = api_provider._execution_plan_view(pb_plan)
        self.assertEqual(view["status_label"], "已批准")
        self.assertEqual(view["status_tone"], "danger")
        self.assertFalse(view["effective_valid"])
        self.assertIn("基线已变化", view["invalid_reason"])
        step = api_provider._execution_plan_step_view(
            execution_plan_pb2.ExecutionPlanStep(
                id="s1", step_key="step-1", step_no=1, title="探测",
                action="port_scan", tool_id="内置 portscan", target="127.0.0.1",
                ports=[80], params_json="{}", spec_hash="d" * 64,
                risk_level="low",
            )
        )
        self.assertEqual(step["action_label"], "端口扫描")
        self.assertEqual(step["params_json_exact"], "{}")
        self.assertEqual(step["risk_label"], "低风险")

    def test_provider_old_core_returns_unsupported_without_faking(self) -> None:
        provider = api_provider.ApiProvider(SimpleNamespace())
        result = provider.execution_plans()
        self.assertFalse(result["supported"])
        self.assertEqual(result["plans"], [])
        self.assertIn("不支持执行计划能力", result["message"])
        detail = provider.execution_plan("plan-1")
        self.assertFalse(detail["supported"])
        self.assertIsNone(detail["plan"])


if __name__ == "__main__":
    unittest.main()
