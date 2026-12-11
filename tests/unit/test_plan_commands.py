"""计划任务写命令的单测（环境无关：FakeClient 打桩，照 test_commands.py 同款）。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any

from app.infrastructure.commands import Commands, OfflineCommands
from app.infrastructure.rpc.client import CoreUnavailable
from app.infrastructure.rpc.gen.core.v1 import common_pb2, plan_pb2


def _plan_saved(
    pid: str = "pl1",
    name: str = "每天早上扫一遍",
    next_run_at: str = "2026-10-27T01:00:00Z",
    created: bool = True,
) -> Any:
    return plan_pb2.UpsertPlanResponse(
        plan=plan_pb2.ScheduledPlan(
            id=pid, name=name, next_run_at=next_run_at, enabled=True
        ),
        created=created,
        status=common_pb2.Status(),
    )


def _plan_deleted(name: str = "每天早上扫一遍") -> Any:
    return plan_pb2.DeletePlanResponse(name=name, status=common_pb2.Status())


class FakePlanClient:
    """只实现计划命令链路用到的两个桩：记录请求，回可编排的响应。"""

    def __init__(self, *, resp: Any | None = None, fail: bool = False) -> None:
        self._resp = resp
        self._fail = fail
        self.sent: list[Any] = []
        self.plan = SimpleNamespace(
            UpsertPlan=self._upsert, DeletePlan=self._delete
        )

    def _upsert(self, request):
        self.sent.append(request)
        return self._resp

    def _delete(self, request):
        self.sent.append(request)
        return self._resp

    def call(self, method, request, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("连不上核心")
        return method(request)


class TestPlanUpsert(unittest.TestCase):
    def test_success_reports_next_run(self):
        client = FakePlanClient(resp=_plan_saved())
        result = Commands(client).plan_upsert(
            name="每天早上扫一遍", project_id="p1", tool="内置 portscan",
            target="127.0.0.1", ports=[1],
            schedule_kind="daily", schedule_value="09:00",
        )
        self.assertTrue(result.ok)
        self.assertIn("已新建计划", result.message)
        self.assertIn("下次运行", result.message)
        self.assertEqual(result.data["plan_id"], "pl1")
        req = client.sent[0]
        self.assertEqual(req.name, "每天早上扫一遍")
        self.assertEqual(req.schedule_kind, "daily")
        self.assertEqual(list(req.ports), [1])
        self.assertTrue(req.enabled)

    def test_update_passes_id(self):
        client = FakePlanClient(resp=_plan_saved(created=False))
        result = Commands(client).plan_upsert(
            name="每天早上扫一遍", project_id="p1", tool="内置 portscan",
            target="127.0.0.2", schedule_kind="daily", schedule_value="09:00",
            id="pl9",
        )
        self.assertTrue(result.ok)
        self.assertIn("已更新计划", result.message)
        self.assertEqual(client.sent[0].id, "pl9")

    def test_missing_name_rejected_before_rpc(self):
        client = FakePlanClient(resp=_plan_saved())
        result = Commands(client).plan_upsert(
            name="  ", project_id="p1", tool="t", target="x",
            schedule_kind="daily", schedule_value="09:00",
        )
        self.assertFalse(result.ok)
        self.assertEqual(client.sent, [])

    def test_missing_project_rejected_before_rpc(self):
        client = FakePlanClient(resp=_plan_saved())
        result = Commands(client).plan_upsert(
            name="n", project_id="", tool="t", target="x",
            schedule_kind="daily", schedule_value="09:00",
        )
        self.assertFalse(result.ok)
        self.assertIn("项目", result.message)
        self.assertEqual(client.sent, [])

    def test_core_rejection_passes_through(self):
        rejected = plan_pb2.UpsertPlanResponse(
            status=common_pb2.Status(code="ALREADY_EXISTS", message="计划名已存在：重名")
        )
        result = Commands(FakePlanClient(resp=rejected)).plan_upsert(
            name="重名", project_id="p1", tool="t", target="x",
            schedule_kind="daily", schedule_value="09:00",
        )
        self.assertFalse(result.ok)
        self.assertIn("计划名已存在", result.message)

    def test_core_unavailable_is_failure_not_exception(self):
        result = Commands(FakePlanClient(resp=None, fail=True)).plan_upsert(
            name="n", project_id="p1", tool="t", target="x",
            schedule_kind="daily", schedule_value="09:00",
        )
        self.assertFalse(result.ok)
        self.assertIn("连不上核心", result.message)


class TestPlanDelete(unittest.TestCase):
    def test_success_reports_tasks_kept(self):
        client = FakePlanClient(resp=_plan_deleted())
        result = Commands(client).plan_delete(plan_id="pl1")
        self.assertTrue(result.ok)
        self.assertIn("都还在任务中心", result.message)
        self.assertEqual(client.sent[0].id, "pl1")

    def test_missing_id_rejected_before_rpc(self):
        client = FakePlanClient(resp=_plan_deleted())
        result = Commands(client).plan_delete(plan_id="")
        self.assertFalse(result.ok)
        self.assertEqual(client.sent, [])


class TestPlanOffline(unittest.TestCase):
    def test_offline_upsert_and_delete_fail_honestly(self):
        offline = OfflineCommands("后端未连接")
        self.assertFalse(offline.plan_upsert(name="n").ok)
        self.assertFalse(offline.plan_delete(plan_id="pl1").ok)
        self.assertIn("计划任务", offline.plan_upsert(name="n").message)


if __name__ == "__main__":
    unittest.main()
