"""命令层单测：向核心下发操作（新建项目 / 编辑项目 / 归档项目 / 新建任务）。

跑法：

    .venv/bin/python -m unittest discover -s tests/unit -t .

## 这里最要紧的一条

**后台拒绝的原因必须原样带出来**（工具未登记 / 项目已归档 / 参数不合法…）。
吞成"操作失败"等于把排查线索丢掉 —— 使用者不知道该改哪儿。

> 「授权范围」模块已于 2026-09-20 整体移除，原「范围写错整批不建」那一段
> 随之作废；本条改为覆盖现在真实存在的拒绝路径。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from app.infrastructure import commands
from app.infrastructure.rpc.client import CoreUnavailable
from app.infrastructure.rpc.gen.core.v1 import (
    common_pb2,
    project_pb2,
    task_pb2,
    tools_pb2,
)


def _created(pid: str = "p1", name: str = "外网评估") -> Any:
    return project_pb2.CreateProjectResponse(
        project=project_pb2.Project(id=pid, name=name, status="active"),
        status=common_pb2.Status(),
    )


def _task_created(tid: str = "t1") -> Any:
    return task_pb2.CreateTaskResponse(
        task=task_pb2.Task(
            id=tid, type="recon", target="example.com", status="pending"
        ),
        status=common_pb2.Status(),
    )


def _task_controlled(tid: str = "t1", status: str = "cancelled") -> Any:
    return task_pb2.TaskControlResponse(
        task=task_pb2.Task(
            id=tid, type="recon", target="example.com", status=status
        ),
        status=common_pb2.Status(),
    )


def _task_derived(tid: str = "t2") -> Any:
    return task_pb2.RetryTaskResponse(
        task=task_pb2.Task(
            id=tid, type="recon", target="example.com", status="pending",
            retry_of="t1",
        ),
        status=common_pb2.Status(),
    )


def _finding_reviewed(
    fid: str = "f1", value: str = "www.example.com", state: str = "ingested"
) -> Any:
    return task_pb2.ReviewFindingResponse(
        finding=task_pb2.Finding(id=fid, value=value, ingest_state=state),
        status=common_pb2.Status(),
    )


class FakeClient:
    """假的命令通道：记录收到的请求，回一个可编排的响应。"""

    def __init__(
        self,
        *,
        resp: Any | None = None,
        task_resp: Any | None = None,
        update_resp: Any | None = None,
        archive_resp: Any | None = None,
        control_resp: Any | None = None,
        retry_resp: Any | None = None,
        review_resp: Any | None = None,
        tool_resp: Any | None = None,
        projects: tuple = (),
        fail: bool = False,
    ) -> None:
        self._resp = resp
        self._task_resp = task_resp
        self._update_resp = update_resp
        self._archive_resp = archive_resp
        self._control_resp = control_resp
        self._retry_resp = retry_resp
        self._review_resp = review_resp
        self._tool_resp = tool_resp
        self._projects = list(projects)
        self._fail = fail
        self.sent: list[Any] = []
        self.project = SimpleNamespace(
            CreateProject=self._create_project,
            ListProjects=self._list_projects,
            UpdateProject=self._update_project,
            ArchiveProject=self._archive_project,
        )
        self.task = SimpleNamespace(
            CreateTask=self._create_task,
            StartTask=self._start_task,
            CancelTask=self._cancel_task,
            PauseTask=self._pause_task,
            ResumeTask=self._resume_task,
            RetryTask=self._retry_task,
            ReviewFinding=self._review_finding,
            DecideApproval=self._decide_approval,
            CreateAuthorizationBaseline=self._create_authorization_baseline,
            RevokeAuthorizationBaseline=self._revoke_authorization_baseline,
        )
        self.tools = SimpleNamespace(
            RegisterExternalTool=self._register_tool,
            RemoveExternalTool=self._remove_tool,
            SetExternalToolState=self._set_tool_state,
            DetectExternalTool=self._detect_tool,
        )

    def call(self, method, request, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("连不上核心")
        return method(request)

    def _create_project(self, req):
        self.sent.append(req)
        return self._resp if self._resp is not None else _created()

    def _list_projects(self, req):  # noqa: ARG002
        return project_pb2.ListProjectsResponse(
            projects=self._projects,
            page=common_pb2.PageResponse(total=len(self._projects)),
        )

    def _update_project(self, req):
        self.sent.append(req)
        if self._update_resp is not None:
            return self._update_resp
        return project_pb2.UpdateProjectResponse(
            project=project_pb2.Project(id=req.id, name=req.name, status=req.status),
            status=common_pb2.Status(),
        )

    def _archive_project(self, req):
        self.sent.append(req)
        if self._archive_resp is not None:
            return self._archive_resp
        return project_pb2.ArchiveProjectResponse(status=common_pb2.Status())

    def _create_task(self, req):
        self.sent.append(req)
        return self._task_resp if self._task_resp is not None else _task_created()

    def _start_task(self, req):
        self.sent.append(req)
        return self._control_resp if self._control_resp is not None \
            else _task_controlled(status="running")

    def _cancel_task(self, req):
        self.sent.append(req)
        return self._control_resp if self._control_resp is not None \
            else _task_controlled()

    def _pause_task(self, req):
        self.sent.append(req)
        return self._control_resp if self._control_resp is not None \
            else _task_controlled(status="paused")

    def _resume_task(self, req):
        self.sent.append(req)
        return self._control_resp if self._control_resp is not None \
            else _task_controlled(status="queued")

    def _retry_task(self, req):
        self.sent.append(req)
        return self._retry_resp if self._retry_resp is not None else _task_derived()

    def _review_finding(self, req):
        self.sent.append(req)
        return self._review_resp if self._review_resp is not None \
            else _finding_reviewed(state=req.state)

    def _decide_approval(self, req):
        self.sent.append(req)
        return task_pb2.DecideApprovalResponse(
            approval=task_pb2.ApprovalRequest(
                id=req.id,
                status="approved" if req.approve else "rejected",
                decided_by="user",
            ),
            status=common_pb2.Status(),
        )

    def _create_authorization_baseline(self, req):
        self.sent.append(req)
        return task_pb2.CreateAuthorizationBaselineResponse(
            baseline=task_pb2.AuthorizationBaseline(
                id="b-new", project_id="p1", version=2, status="active",
                allowed_targets=list(req.allowed_targets),
                allowed_actions=list(req.allowed_actions),
                allowed_ports=req.allowed_ports,
            ),
            status=common_pb2.Status(),
            stopped_tasks=1,
        )

    def _revoke_authorization_baseline(self, req):
        self.sent.append(req)
        return task_pb2.RevokeAuthorizationBaselineResponse(
            baseline=task_pb2.AuthorizationBaseline(
                id=req.id, version=1, status="revoked",
            ),
            status=common_pb2.Status(),
            stopped_tasks=1,
        )

    # --- 外部工具（批次 A）：响应可编排，默认回显成功 ---
    def _register_tool(self, req):
        self.sent.append(req)
        if self._tool_resp is not None:
            return self._tool_resp
        return tools_pb2.RegisterExternalToolResponse(
            tool=tools_pb2.ExternalTool(
                id=req.id or "t-new", name=req.name, kind=req.kind,
                command=req.command, enabled=True, note=req.note,
            ),
            status=common_pb2.Status(),
        )

    def _remove_tool(self, req):
        self.sent.append(req)
        if self._tool_resp is not None:
            return self._tool_resp
        return tools_pb2.RemoveExternalToolResponse(status=common_pb2.Status())

    def _set_tool_state(self, req):
        self.sent.append(req)
        if self._tool_resp is not None:
            return self._tool_resp
        return tools_pb2.SetExternalToolStateResponse(
            tool=tools_pb2.ExternalTool(id=req.id, name="nmap", enabled=req.enabled),
            status=common_pb2.Status(),
        )

    def _detect_tool(self, req):
        self.sent.append(req)
        if self._tool_resp is not None:
            return self._tool_resp
        return tools_pb2.DetectExternalToolResponse(
            tool=tools_pb2.ExternalTool(
                id=req.id, name="nmap", enabled=True,
                version="7.94", detect_state="ok",
            ),
            status=common_pb2.Status(),
        )
# 「授权范围」模块已整体删除，TestScopeForbiddenSyntax（parse_scope_lines /
# infer_scope_type 的 `!` 禁止语法）随之移除。


class TestCreateProject(unittest.TestCase):
    def test_success_carries_new_id(self) -> None:
        client = FakeClient(resp=_created("p9", "内网评估"))
        result = commands.Commands(client).create_project(name="内网评估")
        self.assertTrue(result.ok)
        self.assertEqual(result.data["project_id"], "p9")
        self.assertIn("内网评估", result.message)

    def test_empty_name_is_rejected_before_sending(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).create_project(name="   ")
        self.assertFalse(result.ok)
        self.assertEqual(client.sent, [])

    def test_backend_status_error_is_surfaced(self) -> None:
        """后台的业务失败写在响应里（不是异常），必须原样变成可读提示。"""
        resp = project_pb2.CreateProjectResponse(
            status=common_pb2.Status(code="INVALID_ARGUMENT", message="项目名称已存在")
        )
        result = commands.Commands(FakeClient(resp=resp)).create_project(name="重名")
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_ARGUMENT")
        self.assertIn("项目名称已存在", result.message)

    def test_unreachable_core_is_not_a_success(self) -> None:
        result = commands.Commands(FakeClient(fail=True)).create_project(name="x")
        self.assertFalse(result.ok)
        self.assertIn("连不上核心", result.message)


# 「授权范围」模块已整体删除，TestSetScope（Commands.set_scope）随之移除。


class TestPortParsing(unittest.TestCase):
    def test_comma_separated(self) -> None:
        self.assertEqual(commands.parse_ports("80,443")[0], [80, 443])
        self.assertEqual(commands.parse_ports("80，443")[0], [80, 443])  # 中文逗号
        self.assertEqual(commands.parse_ports(" 80 ")[0], [80])

    def test_empty_means_no_ports(self) -> None:
        """不填端口 = 空列表。后台据此按**常用端口**处理，不是不限端口。"""
        self.assertEqual(commands.parse_ports(""), ([], ""))
        self.assertEqual(commands.parse_ports("   "), ([], ""))

    def test_bad_input_is_explained(self) -> None:
        ports, error = commands.parse_ports("abc")
        self.assertEqual(ports, [])
        self.assertIn("不是数字", error)

        ports, error = commands.parse_ports("70000")
        self.assertEqual(ports, [])
        self.assertIn("超出范围", error)

    def test_duplicates_are_collapsed(self) -> None:
        self.assertEqual(commands.parse_ports("80,80,443")[0], [80, 443])

    def test_range_syntax_is_supported(self) -> None:
        """范围写法 a-b（★ 2026-10-25 扫描参数批）：展开 + 去重 + 升序，
        与「默认端口范围」设置共用同一门语法（core_settings.parse_ports_spec）。"""
        self.assertEqual(commands.parse_ports("8000-8002")[0], [8000, 8001, 8002])
        self.assertEqual(
            commands.parse_ports("443,80,8000-8002,80")[0],
            [80, 443, 8000, 8001, 8002])

    def test_bad_range_is_explained(self) -> None:
        ports, error = commands.parse_ports("9000-8000")
        self.assertEqual(ports, [])
        self.assertIn("起点大于终点", error)

        ports, error = commands.parse_ports("80-")
        self.assertEqual(ports, [])
        self.assertIn("数字", error)


class TestCreateTask(unittest.TestCase):
    def setUp(self) -> None:
        self.client = FakeClient(
            projects=(project_pb2.Project(id="p1", name="内网评估"),)
        )

    def test_success(self) -> None:
        result = commands.Commands(self.client, project_id="p1").create_task(
            type_code="recon", tool="内置 dnsx",
            target="example.com", ports_text="80",
        )
        self.assertTrue(result.ok, result.message)
        sent = self.client.sent[0]
        self.assertFalse(hasattr(sent, "project_id"),
                         "P5：任务请求不再携带 project_id 选择器")
        self.assertEqual(sent.type, "recon")
        self.assertEqual(sent.tool, "内置 dnsx")
        self.assertEqual(list(sent.ports), [80])
        self.assertEqual(sent.source, "ui")
        self.assertTrue(sent.request_id)
        self.assertEqual(sent.origin.channel, "ui")
        self.assertEqual(sent.origin.label, "人工创建任务")
        self.assertEqual(sent.start_policy, "manual")

    def test_project_comes_from_window_scope_not_display_name(self) -> None:
        """项目名只用于显示；请求里已没有 project_id，项目只由核心作用域决定。"""
        result = commands.Commands(self.client, project_id="p1").create_task(
            type_code="recon", tool="x", target="a.com"
        )
        self.assertTrue(result.ok, result.message)
        self.assertFalse(hasattr(self.client.sent[0], "project_id"))

    def test_no_open_project_is_rejected_without_sending(self) -> None:
        result = commands.Commands(self.client).create_task(
            type_code="recon", tool="x", target="a.com"
        )
        self.assertFalse(result.ok)
        self.assertIn("打开一个项目", result.message)
        self.assertEqual(self.client.sent, [])

    def test_duplicate_display_names_cannot_switch_scope(self) -> None:
        """同名项目不会参与选择；请求只跟随已绑定的窗口 project_id。"""
        client = FakeClient(projects=(
            project_pb2.Project(id="p1", name="同名"),
            project_pb2.Project(id="p2", name="同名"),
        ))
        result = commands.Commands(client, project_id="p1").create_task(
            type_code="recon", tool="x", target="a.com"
        )
        self.assertTrue(result.ok, result.message)
        self.assertFalse(hasattr(client.sent[0], "project_id"))

    # 「授权范围 / RoE 门禁」模块已整体删除：命令层对目标格式的本地识别
    # （原依赖 infer_scope_type）随之移除，create_task 现仅做空值 / 空格校验，
    # 目标合法性交由后台判定，故 test_unrecognised_target_is_rejected 用例删除。

    def test_bad_port_is_rejected(self) -> None:
        result = commands.Commands(self.client, project_id="p1").create_task(
            type_code="recon", tool="x",
            target="a.com", ports_text="abc",
        )
        self.assertFalse(result.ok)
        self.assertEqual(self.client.sent, [])

    def test_backend_rejection_keeps_the_reason(self) -> None:
        """后台拒绝（工具未登记）时，把后台给的原因**原样**带出来。

        吞成"操作失败"等于把排查线索丢掉 —— 用户不知道该改哪儿。
        （原用例拿「授权范围越界」当样例；该模块已整体删除，改用现在
          真实存在的拒绝码 TOOL_UNAVAILABLE，断言语义一条未减。）
        """
        resp = task_pb2.CreateTaskResponse(
            status=common_pb2.Status(
                code="TOOL_UNAVAILABLE", message='工具「x」未登记，拒绝建任务'
            )
        )
        result = commands.Commands(FakeClient(
            resp=None, task_resp=resp,
            projects=(project_pb2.Project(id="p1", name="内网评估"),),
        ), project_id="p1").create_task(
            type_code="recon", tool="x",
            target="192.168.9.9",
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "TOOL_UNAVAILABLE")
        self.assertIn("未登记", result.message)


class TestUpdateProject(unittest.TestCase):
    def test_display_status_is_translated_to_backend_code(self) -> None:
        """界面传中文显示值（暂停），请求里必须是后台代码（paused）——
        与取数筛选共用同一张翻译表，翻译只此一份。"""
        client = FakeClient()
        result = commands.Commands(client).update_project(
            project_id="p1", name="新名", description="新描述", status="暂停"
        )
        self.assertTrue(result.ok, result.message)
        sent = client.sent[0]
        self.assertEqual(sent.id, "p1")
        self.assertEqual(sent.name, "新名")
        self.assertEqual(sent.status, "paused")

    def test_empty_status_means_do_not_touch(self) -> None:
        """状态留空 = 不改状态（恢复归档项目之外的"只改名字"路径）。"""
        client = FakeClient()
        commands.Commands(client).update_project(project_id="p1", name="只改名")
        self.assertEqual(client.sent[0].status, "")

    def test_unknown_status_fails_without_sending(self) -> None:
        """不认识的状态宁可报错，也不能把"改状态"静默变成"没改"。"""
        client = FakeClient()
        result = commands.Commands(client).update_project(
            project_id="p1", status="不存在状态"
        )
        self.assertFalse(result.ok)
        self.assertIn("未知的项目状态", result.message)
        self.assertEqual(client.sent, [], "不该把请求发出去")

    def test_missing_id_is_rejected_before_sending(self) -> None:
        result = commands.Commands(FakeClient()).update_project(project_id="  ")
        self.assertFalse(result.ok)

    def test_backend_error_is_surfaced(self) -> None:
        resp = project_pb2.UpdateProjectResponse(
            status=common_pb2.Status(code="INVALID_ARGUMENT", message="项目状态不合法")
        )
        # 传合法的显示值让请求真正发出去，才会走到"后台返回失败"这条路径
        result = commands.Commands(FakeClient(update_resp=resp)).update_project(
            project_id="p1", status="进行中"
        )
        self.assertFalse(result.ok)
        self.assertEqual(result.code, "INVALID_ARGUMENT")
        self.assertIn("项目状态不合法", result.message)

    def test_unreachable_core_is_not_a_success(self) -> None:
        result = commands.Commands(FakeClient(fail=True)).update_project(
            project_id="p1", name="x"
        )
        self.assertFalse(result.ok)
        self.assertIn("连不上核心", result.message)


class TestArchiveProject(unittest.TestCase):
    def test_archive_sends_id_and_succeeds(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).archive_project(project_id="p7")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(client.sent[0].id, "p7")

    def test_missing_id_is_rejected_before_sending(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).archive_project(project_id="")
        self.assertFalse(result.ok)
        self.assertEqual(client.sent, [])

    def test_backend_error_is_surfaced(self) -> None:
        resp = project_pb2.ArchiveProjectResponse(
            status=common_pb2.Status(code="NOT_FOUND", message="项目不存在")
        )
        result = commands.Commands(FakeClient(archive_resp=resp)).archive_project(
            project_id="p1"
        )
        self.assertFalse(result.ok)
        self.assertIn("项目不存在", result.message)

    def test_unreachable_core_is_not_a_success(self) -> None:
        result = commands.Commands(FakeClient(fail=True)).archive_project(
            project_id="p1"
        )
        self.assertFalse(result.ok)
        self.assertIn("连不上核心", result.message)


class TestControlTask(unittest.TestCase):
    def test_start_sends_start_request(self) -> None:
        """「开始执行」走 StartTask —— 执行器第一批（P0-2 定案：手动触发）。"""
        client = FakeClient()
        result = commands.Commands(client).control_task(
            task_id="t1", action="开始执行"
        )
        self.assertTrue(result.ok, result.message)
        self.assertEqual(client.sent[0].id, "t1")
        self.assertIn("运行中", result.message)

    def test_cancel_sends_control_request(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).control_task(task_id="t1", action="取消")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(client.sent[0].id, "t1")
        # 人话回话里状态必须是中文，不能把 cancelled 直接甩给使用者
        self.assertIn("已取消", result.message)

    def test_re_execute_maps_to_retry_with_flag(self) -> None:
        """「重新执行」走 RetryTask 且带 re_execute 标记 —— 二者当前行为一致，
        标记写进 config 以便追溯（后台注释里的定案）。"""
        client = FakeClient()
        result = commands.Commands(client).control_task(
            task_id="t1", action="重新执行"
        )
        self.assertTrue(result.ok, result.message)
        sent = client.sent[0]
        self.assertTrue(sent.re_execute)
        self.assertEqual(sent.trigger_kind, "re_execute")

    def test_retry_carries_manual_trigger_kind_and_request_key(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).control_task(task_id="t1", action="重试")
        self.assertTrue(result.ok, result.message)
        sent = client.sent[0]
        self.assertFalse(sent.re_execute)
        self.assertEqual(sent.trigger_kind, "manual_retry")
        self.assertTrue(sent.idem_key)

    def test_retry_carries_derived_task_id(self) -> None:
        """派生成功必须带回**新任务编号** —— 界面靠它跳转，不能丢。"""
        client = FakeClient()
        result = commands.Commands(client).control_task(task_id="t1", action="重试")
        self.assertTrue(result.ok)
        self.assertEqual(result.data.get("derived_task_id"), "t2")

    def test_unknown_action_fails_without_sending(self) -> None:
        client = FakeClient()
        result = commands.Commands(client).control_task(task_id="t1", action="删除")
        self.assertFalse(result.ok)
        self.assertIn("未知的任务操作", result.message)
        self.assertEqual(client.sent, [])

    def test_missing_task_id_is_rejected_before_sending(self) -> None:
        result = commands.Commands(FakeClient()).control_task(task_id="", action="取消")
        self.assertFalse(result.ok)

    def test_state_machine_rejection_keeps_the_reason(self) -> None:
        """后台状态机拒绝（例如重复取消）时，把原因原样带出来。"""
        resp = task_pb2.TaskControlResponse(
            status=common_pb2.Status(
                code="INVALID_ARGUMENT", message="当前状态「cancelled」不支持「cancel」"
            )
        )
        result = commands.Commands(FakeClient(control_resp=resp)).control_task(
            task_id="t1", action="取消"
        )
        self.assertFalse(result.ok)
        self.assertIn("不支持", result.message)

    def test_unreachable_core_is_not_a_success(self) -> None:
        result = commands.Commands(FakeClient(fail=True)).control_task(
            task_id="t1", action="取消"
        )
        self.assertFalse(result.ok)
        self.assertIn("连不上核心", result.message)


class TestTaskAuthorizationCommands(unittest.TestCase):
    def test_decide_approval_maps_approve_and_reject(self) -> None:
        fake = FakeClient()
        approved = commands.Commands(fake).decide_approval(
            approval_id="a1", approve=True, reason="确认范围")
        self.assertTrue(approved.ok, approved.message)
        self.assertEqual(fake.sent[-1].id, "a1")
        self.assertTrue(fake.sent[-1].approve)
        self.assertIn("已批准", approved.message)
        rejected = commands.Commands(fake).decide_approval(
            approval_id="a1", approve=False)
        self.assertTrue(rejected.ok, rejected.message)
        self.assertIn("已拒绝", rejected.message)
        self.assertFalse(rejected.data["status"] == "approved")

    def test_create_baseline_parses_targets_and_reports_stop_requests(self) -> None:
        fake = FakeClient(projects=(project_pb2.Project(id="p1", name="项目A"),))
        result = commands.Commands(fake, project_id="p1").create_authorization_baseline(
            allowed_targets="10.0.0.0/24, example.com\n*.test.local",
            allowed_actions=["initial", "start"],
            allowed_ports="80,443",
            approval_required_risks=["high"],
            budget_json='{"max_tasks":3}',
        )
        self.assertTrue(result.ok, result.message)
        req = fake.sent[-1]
        self.assertFalse(hasattr(req, "project_id"))
        self.assertEqual(req.allowed_targets, ["10.0.0.0/24", "example.com", "*.test.local"])
        self.assertEqual(req.allowed_actions, ["initial", "start"])
        self.assertEqual(req.approval_required_risks, ["high"])
        self.assertEqual(req.allowed_ports, "80,443")
        self.assertIn("等待执行器确认", result.message)
        self.assertEqual(result.data["stopped_tasks"], 1)

    def test_revoke_baseline_reports_pending_stop_confirmation(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).revoke_authorization_baseline(
            baseline_id="b1", reason="结束项目")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(fake.sent[-1].id, "b1")
        self.assertIn("已请求停止", result.message)
        self.assertIn("等待执行器确认", result.message)

    def test_create_baseline_requires_targets_and_actions(self) -> None:
        fake = FakeClient(projects=(project_pb2.Project(id="p1", name="项目A"),))
        missing_target = commands.Commands(fake, project_id="p1").create_authorization_baseline(
            allowed_targets=" ", allowed_actions=["initial"])
        self.assertFalse(missing_target.ok)
        missing_action = commands.Commands(fake, project_id="p1").create_authorization_baseline(
            allowed_targets="*", allowed_actions=[])
        self.assertFalse(missing_action.ok)
        self.assertEqual(fake.sent, [])


class TestOfflineCommands(unittest.TestCase):
    def test_reports_reason_instead_of_pretending(self) -> None:
        """没连上核心时必须失败，并且说清原因 —— 不能静默、不能假装成功。"""
        offline = commands.OfflineCommands("未找到核心程序")
        self.assertFalse(offline.create_project(name="x").ok)
        self.assertIn("未找到核心程序", offline.create_project(name="x").message)
        self.assertIn("未找到核心程序", offline.create_task().message)
        self.assertIn("未找到核心程序", offline.update_project(project_id="p1").message)
        self.assertIn("未找到核心程序", offline.archive_project(project_id="p1").message)
        self.assertIn("未找到核心程序", offline.control_task(task_id="t1").message)
        self.assertIn("未找到核心程序", offline.decide_approval().message)
        self.assertIn("未找到核心程序", offline.create_authorization_baseline().message)
        self.assertIn("未找到核心程序", offline.revoke_authorization_baseline().message)
# 「授权范围」模块已整体删除，TestScopeFullPortsFlag（parse_scope_lines /
# allow_full_ports）随之移除。
# 「审批」模块已整体删除，TestDecideApproval / TestExtendApprovalTimeout
# （decide_approval / extend_approval_timeout）随之移除。


class TestReviewFinding(unittest.TestCase):
    """发现结果复核：按钮名 → 状态代号在命令层换算；后台拒绝原样透出。"""

    def test_confirm_maps_to_ingested(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).review_finding(
            finding_id="f1", action="确认入库")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(fake.sent[0].id, "f1")
        self.assertEqual(fake.sent[0].state, "ingested")
        self.assertIn("已确认入库", result.message)
        self.assertIn("www.example.com", result.message)

    def test_ignore_maps_to_ignored(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).review_finding(
            finding_id="f2", action="忽略")
        self.assertTrue(result.ok, result.message)
        self.assertEqual(fake.sent[0].state, "ignored")
        self.assertIn("已忽略", result.message)

    def test_unknown_action_is_rejected_locally(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).review_finding(
            finding_id="f1", action="改成待确认")
        self.assertFalse(result.ok)
        self.assertEqual(fake.sent, [], "认不得的动作不能发往后台")

    def test_missing_id_is_rejected_locally(self) -> None:
        result = commands.Commands(FakeClient()).review_finding(
            finding_id=" ", action="忽略")
        self.assertFalse(result.ok)

    def test_backend_rejection_passes_through(self) -> None:
        """已复核过 / 归档项目等拒绝，原因原样给界面。"""
        resp = task_pb2.ReviewFindingResponse(
            status=common_pb2.Status(code="invalid_argument", message="该发现已复核过"),
        )
        result = commands.Commands(FakeClient(review_resp=resp)).review_finding(
            finding_id="f1", action="确认入库")
        self.assertFalse(result.ok)
        self.assertIn("已复核过", result.message)

    def test_offline_fails_honestly(self) -> None:
        result = commands.OfflineCommands(reason="核心未运行").review_finding(
            finding_id="f1", action="忽略")
        self.assertFalse(result.ok)
        self.assertIn("核心未运行", result.message)


class TestExternalToolCommands(unittest.TestCase):
    """外部工具登记命令（批次 A）：界面值 → 后台请求的翻译与如实反馈。"""

    def test_register_sends_fields_through(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).register_external_tool(
            name="nmap", kind="nmap", command="/usr/bin/nmap", note="常用")
        self.assertTrue(result.ok)
        req = fake.sent[-1]
        self.assertEqual((req.name, req.kind, req.command), ("nmap", "nmap", "/usr/bin/nmap"))
        self.assertEqual(req.id, "", "新增不带 id")
        self.assertIn("已添加", result.message)

    def test_register_edit_carries_id(self) -> None:
        fake = FakeClient()
        result = commands.Commands(fake).register_external_tool(
            tool_id="t-1", name="nmap", kind="nmap", command="/opt/nmap")
        self.assertTrue(result.ok)
        self.assertEqual(fake.sent[-1].id, "t-1")
        self.assertIn("已更新", result.message)

    def test_register_rejects_blank_fields_locally(self) -> None:
        """空字段本地就拦下（不发往后台）。

        ⚠️ **`kind` 不在这里判**（2026-09-20 T-07-C 改的）：这里原先还有一条
        `kind="masscan"` 的用例 —— 对应的是命令层**自己硬编码的一份白名单**。
        加 nuclei 时正是那一份让登记不了（核心白名单与界面下拉都改了，它没改，
        报的还是"第一批只支持 subfinder / httpx / nmap"）→ **删掉本地白名单**。
        现在类型合法性**只在核心单点判**，拒绝原因原样带回
        （见 `test_register_backend_rejection_passes_through`）。
        """
        fake = FakeClient()
        for kwargs in (
            dict(name=" ", kind="nmap", command="/usr/bin/nmap"),
            dict(name="nmap", kind="nmap", command=""),
        ):
            result = commands.Commands(fake).register_external_tool(**kwargs)
            self.assertFalse(result.ok, kwargs)
        self.assertEqual(fake.sent, [], "本地预检不过不能发往后台")

    def test_register_unknown_kind_is_left_to_backend(self) -> None:
        """认不得的类型**发往后台**判（本地不复制白名单）。

        判据是"请求真的发出去了" —— 本地拦下来的话 `fake.sent` 会是空的，
        那就又变成"两处各有一份白名单"了。
        """
        fake = FakeClient()
        result = commands.Commands(fake).register_external_tool(
            name="nmap", kind="masscan", command="/usr/bin/masscan")
        self.assertEqual(len(fake.sent), 1, "类型合法性应由后台单点判定")
        self.assertEqual(fake.sent[-1].kind, "masscan")
        self.assertTrue(result.ok, "假客户端不校验白名单，所以这里应当成功")

    def test_register_backend_rejection_passes_through(self) -> None:
        resp = tools_pb2.RegisterExternalToolResponse(
            status=common_pb2.Status(code="INVALID_ARGUMENT", message="已存在同名工具：nmap"),
        )
        result = commands.Commands(FakeClient(tool_resp=resp)).register_external_tool(
            name="nmap", kind="nmap", command="/opt/other/nmap")
        self.assertFalse(result.ok)
        self.assertIn("同名", result.message)

    def test_remove_and_toggle(self) -> None:
        fake = FakeClient()
        rm = commands.Commands(fake).remove_external_tool(tool_id="t-1", name="nmap")
        self.assertTrue(rm.ok)
        self.assertEqual(fake.sent[-1].id, "t-1")

        off = commands.Commands(fake).set_external_tool_state(
            tool_id="t-1", enabled=False, name="nmap")
        self.assertTrue(off.ok)
        self.assertIn("已禁用", off.message)
        self.assertIn("不会被创建", off.message)

    def test_detect_states_are_conclusions_not_failures(self) -> None:
        """「未安装 / 检测异常」是检测结论：ok=True，消息说人话。"""
        for state, expect in (
            ("ok", "可用"),
            ("not_installed", "未安装"),
            ("detect_error", "检测异常"),
        ):
            resp = tools_pb2.DetectExternalToolResponse(
                tool=tools_pb2.ExternalTool(
                    id="t-1", name="nmap", enabled=True,
                    version="7.94" if state == "ok" else "",
                    detect_state=state,
                ),
                status=common_pb2.Status(),
            )
            result = commands.Commands(FakeClient(tool_resp=resp)).detect_external_tool(
                tool_id="t-1", name="nmap")
            self.assertTrue(result.ok, state)
            self.assertIn(expect, result.message)
            self.assertEqual(result.data.get("detect_state"), state)

    def test_offline_fails_honestly(self) -> None:
        off = commands.OfflineCommands(reason="核心未运行")
        for call in (
            lambda: off.register_external_tool(name="nmap", kind="nmap", command="/x"),
            lambda: off.remove_external_tool(tool_id="t-1"),
            lambda: off.set_external_tool_state(tool_id="t-1", enabled=False),
            lambda: off.detect_external_tool(tool_id="t-1"),
        ):
            result = call()
            self.assertFalse(result.ok)
            self.assertIn("核心未运行", result.message)


if __name__ == "__main__":
    unittest.main()


class TestTaskControlActionsNarrowed(unittest.TestCase):
    """「暂停 / 恢复」撤除（★ 2026-10-25 任务调度与控制批）的防回流钉子。

    它们是幽灵动作：后台没有执行机制，「暂停」只翻状态、扫描照跑，
    「恢复」只是把状态翻回来、没有任何东西去执行。撤除覆盖 proto rpc /
    状态机 / 规格表 / 命令映射四层，这里钉住规格表与命令映射这两层的现状。
    """

    def test_pause_resume_are_gone_from_specs_and_commands(self) -> None:
        from app.infrastructure.providers.specs import tasks as task_specs

        self.assertEqual(task_specs.STATUS_ACTIONS.get("运行中"), ["取消"],
                         "运行中只剩「取消」（急停；同批起取消是真停）")
        self.assertNotIn("已暂停", task_specs.STATUS_ACTIONS,
                         "「已暂停」不再是可选状态（历史行由启动清扫收成 interrupted）")
        for gone in ("暂停", "恢复"):
            self.assertNotIn(gone, commands.Commands._TASK_CONTROLS,
                             f"「{gone}」不许再出现在命令映射里（决定不做不留入口）")

    def test_cancel_maps_to_real_stop(self) -> None:
        self.assertEqual(commands.Commands._TASK_CONTROLS.get("取消"), "cancel")


class TestInterruptedTaskHasActions(unittest.TestCase):
    """「已中断」必须有出路（★ 2026-10-26 收口）。

    来龙去脉：10-25「任务调度与控制批」新增了 interrupted 状态（核心在任务运行期间
    退出过 → 启动清扫把它收成「已中断」），状态词表 / 色调 / 筛选项都加上了，
    **唯独漏了 `STATUS_ACTIONS` 这张镜像表** —— 而界面按钮可用性正是查它
    （`task_center/list_view.py` 与 `detail_view.py` 都调 `available_actions`）。
    症状：中断的任务**一个按钮都不显示**，使用者既不能重试也不能重新执行，
    而核心 `task.AvailableActions` 其实早就把 interrupted 与 failed 同等处理。

    这里钉两件事：镜像表有它；真源（Go 状态机）确实允许它 —— 防止两边再漂。
    """

    def test_interrupted_offers_retry_like_failed(self) -> None:
        from app.infrastructure.providers.specs import tasks as task_specs

        self.assertEqual(task_specs.available_actions("已中断"), ["重试", "重新执行"],
                         "已中断按终态失败处理（可重试 / 重新执行），与核心一致")
        self.assertEqual(task_specs.available_actions("已中断"),
                         task_specs.available_actions("失败"),
                         "已中断与失败同一档操作，别各写一份")

    def test_go_state_machine_still_allows_retry_for_interrupted(self) -> None:
        """真源对照：镜像表说的必须与 Go `AvailableActions` 一致（手工镜像的防漂钉）。"""
        import pathlib

        go = (pathlib.Path(__file__).resolve().parents[2]
              / "core/internal/task/statemachine.go").read_text(encoding="utf-8")
        self.assertIn("case StatusFailed, StatusInterrupted:", go,
                      "核心若把 interrupted 移出「失败同档」，本测试同时提醒改镜像表")
