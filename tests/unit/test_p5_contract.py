"""P5 契约收口：Go/Python 方法分类同步 + Python 生成物已删除旧协议面。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.infrastructure.rpc import scope

ROOT = Path(__file__).resolve().parents[2]


def _parse_go_method_tables() -> dict[str, dict[str, str]]:
    """从 methods.go 的 map 字面量里读出四张表（分类与可用性）。"""

    src = (ROOT / "core" / "internal" / "projectscope" / "methods.go").read_text(
        encoding="utf-8")

    def block(name: str) -> str:
        match = re.search(rf"var {name} = map\[string\][^{{]+\{{(.*?)\n\}}", src, re.S)
        if match is None:
            match = re.search(rf"var {name} = map\[string\]bool\{{(.*?)\n\}}", src, re.S)
        assert match is not None, f"methods.go 缺少 {name}"
        return match.group(1)

    normalize = {
        "ClassProject": scope.CLASS_PROJECT,
        "ClassPlatform": scope.CLASS_PLATFORM,
        "ClassInternal": scope.CLASS_INTERNAL,
    }

    def entries(name: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for key, value in re.findall(r'"([^"]+)"\s*:\s*([A-Za-z0-9_.]+)', block(name)):
            out[key] = normalize.get(value, value)
        return out

    return {
        "service_classes": entries("serviceClasses"),
        "method_overrides": entries("methodOverrides"),
        "unavailable_services": entries("p1UnavailableServices"),
        "unavailable_methods": entries("p1UnavailableMethods"),
    }


class MethodClassificationSyncTest(unittest.TestCase):
    """Go 与 Python 的方法分类/可用性表必须逐项一致且 fail-closed。"""

    def test_service_classes_match(self) -> None:
        tables = _parse_go_method_tables()
        self.assertEqual(tables["service_classes"], scope._SERVICE_CLASSES)

    def test_method_overrides_match(self) -> None:
        tables = _parse_go_method_tables()
        self.assertEqual(tables["method_overrides"], scope._METHOD_OVERRIDES)

    def test_unavailable_tables_match(self) -> None:
        tables = _parse_go_method_tables()
        self.assertEqual(set(tables["unavailable_services"]),
                         set(scope._P1_UNAVAILABLE_SERVICES))
        self.assertEqual(set(tables["unavailable_methods"]),
                         set(scope._P1_UNAVAILABLE_METHODS))

    def test_unknown_method_is_fail_closed(self) -> None:
        self.assertEqual(scope.classify_method("/core.v1.UnknownService/Call"),
                         ("", False))
        self.assertFalse(scope.p1_method_available("/core.v1.UnknownService/Call"))

    def test_platform_overrides_are_explicit_and_available(self) -> None:
        for method, klass in scope._METHOD_OVERRIDES.items():
            if klass == scope.CLASS_PLATFORM:
                self.assertTrue(scope.p1_method_available(method), method)


class PythonDescriptorRemovalTest(unittest.TestCase):
    """删除的 RPC/字段/消息不能只留在 Python stub 里。"""

    def test_removed_dashboard_rpcs_and_messages_are_gone(self) -> None:
        from app.infrastructure.rpc.gen.core.v1 import dashboard_pb2, dashboard_pb2_grpc

        servicer = dashboard_pb2_grpc.DashboardServiceServicer
        self.assertFalse(hasattr(servicer, "GetGlobalStats"))
        self.assertFalse(hasattr(servicer, "GetDashboardTrend"))
        self.assertTrue(hasattr(servicer, "GetProjectStats"))
        # stub 的方法在 __init__ 里挂属性；直接查生成源码确保没有旧 RPC 壳。
        grpc_src = (ROOT / "app" / "infrastructure" / "rpc" / "gen" / "core" / "v1"
                    / "dashboard_pb2_grpc.py").read_text(encoding="utf-8")
        self.assertNotIn("GetGlobalStats", grpc_src)
        self.assertNotIn("GetDashboardTrend", grpc_src)
        for name in (
            "GetGlobalStatsRequest", "GetGlobalStatsResponse",
            "GetDashboardTrendRequest", "GetDashboardTrendResponse",
            "TrendDay", "ProjectStats",
        ):
            self.assertFalse(hasattr(dashboard_pb2, name),
                             f"删除的消息仍在 Python 生成物: {name}")

    def test_removed_request_project_selectors_are_gone(self) -> None:
        from app.infrastructure.rpc.gen.core.v1 import (
            agent_pb2, ai_pb2, asset_pb2, audit_pb2, dashboard_pb2,
            event_pb2, execution_plan_pb2, knowledge_pb2, plan_pb2,
            report_pb2, task_pb2, vuln_pb2, workflow_pb2,
        )

        messages = [
            (task_pb2, "CreateTaskRequest"), (task_pb2, "ListTasksRequest"),
            (task_pb2, "WatchTasksRequest"), (task_pb2, "ListScanResultsRequest"),
            (task_pb2, "ListFindingsRequest"),
            (task_pb2, "CreateAuthorizationBaselineRequest"),
            (task_pb2, "GetAuthorizationBaselineRequest"),
            (task_pb2, "ListApprovalRequestsRequest"),
            (asset_pb2, "ListAssetsRequest"), (asset_pb2, "ListAssetChangesRequest"),
            (asset_pb2, "ListAssetRelationsRequest"),
            (vuln_pb2, "ListVulnsRequest"), (vuln_pb2, "CreateVulnRequest"),
            (report_pb2, "GenerateReportRequest"), (report_pb2, "ListReportsRequest"),
            (execution_plan_pb2, "CreateExecutionPlanRequest"),
            (execution_plan_pb2, "ListExecutionPlansRequest"),
            (workflow_pb2, "CreateWorkflowRequest"), (workflow_pb2, "RunWorkflowRequest"),
            (agent_pb2, "RunAgentRequest"),
            (ai_pb2, "CreateAISessionRequest"), (ai_pb2, "ListAISessionsRequest"),
            (knowledge_pb2, "UpsertKnowledgeDocRequest"), (plan_pb2, "UpsertPlanRequest"),
            (event_pb2, "SubscribeEventsRequest"), (audit_pb2, "QueryAuditLogRequest"),
            (dashboard_pb2, "GetProjectStatsRequest"),
        ]
        for module, name in messages:
            desc = getattr(module, name).DESCRIPTOR
            self.assertNotIn("project_id", desc.fields_by_name,
                             f"{name} 仍有 project_id 选择器")
        project = __import__(
            "app.infrastructure.rpc.gen.core.v1.project_pb2", fromlist=["Project"],
        ).Project.DESCRIPTOR
        for removed in ("asset_count", "vuln_count", "high_risk_vuln_count"):
            self.assertNotIn(removed, project.fields_by_name)

    def test_legitimate_project_id_fields_remain(self) -> None:
        from app.infrastructure.rpc.gen.core.v1 import (
            event_pb2, knowledge_pb2, mcp_pb2, project_pb2, task_pb2, vuln_pb2,
        )

        for message, module in (
            ("OpenProjectScopeRequest", project_pb2),
            ("ProjectScope", project_pb2),
            ("DisposeQuarantineItemRequest", knowledge_pb2),
            ("Task", task_pb2), ("Vuln", vuln_pb2),
            ("Event", event_pb2), ("McpProjectBinding", mcp_pb2),
        ):
            desc = getattr(module, message).DESCRIPTOR
            self.assertIn("project_id", desc.fields_by_name, message)


if __name__ == "__main__":
    unittest.main()
