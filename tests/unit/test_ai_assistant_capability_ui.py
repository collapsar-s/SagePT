"""AI 助手 P5：真实权限右栏与能力工具结果卡。"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QFrame, QLabel  # noqa: E402

_APP = QApplication.instance() or QApplication([])

from app.ui.components.chat import ToolResultCard, tool_result_card  # noqa: E402
from app.ui.pages.ai_assistant.chat_view import ChatView  # noqa: E402
from app.ui.pages.ai_assistant.context_panel import ContextPanel  # noqa: E402


def _workflow_call() -> dict:
    return {
        "name": "workflow_draft_create",
        "capability_id": "workflow.draft.create",
        "status": "succeeded",
        "data": {
            "workflow_id": "wf-1",
            "name": "端口排查",
            "status": "draft",
            "definition": '{"nodes":[{"secret":"不要上屏"}]}',
        },
    }


class TestToolResultCards(unittest.TestCase):
    def test_workflow_card_uses_whitelist_not_full_definition(self) -> None:
        card = tool_result_card(_workflow_call())
        self.assertIsNotNone(card)
        self.assertEqual(card["title"], "已保存工作流")
        self.assertEqual(
            [(row["label"], row["value"]) for row in card["rows"]],
            [("工作流编号", "wf-1"), ("名称", "端口排查"), ("草稿状态", "草稿")],
        )
        self.assertNotIn("definition", repr(card))
        self.assertNotIn("不要上屏", repr(card))

    def test_report_card_shows_origin_and_format(self) -> None:
        card = tool_result_card({
            "name": "report_generate",
            "capability_id": "report.generate",
            "status": "succeeded",
            "data": {
                "report_id": "rep-1",
                "title": "评估报告",
                "format": "md",
                "origin": "ai",
                "ai_generated": True,
            },
        })
        self.assertEqual(card["title"], "已生成报告")
        rows = {row["label"]: row["value"] for row in card["rows"]}
        self.assertEqual(rows["报告编号"], "rep-1")
        self.assertEqual(rows["格式"], "Markdown（md）")
        self.assertEqual(rows["AI 来源"], "AI 生成")

    def test_agent_card_distinguishes_running_and_confirmation(self) -> None:
        running = tool_result_card({
            "name": "agent_run_start",
            "capability_id": "agent.run_start",
            "status": "running",
            "data": {
                "run_id": "run-1", "agent_name": "侦察智能体", "status": "running",
            },
        })
        self.assertEqual(running["title"], "已启动智能体")
        self.assertEqual(running["tone"], "success")

        waiting = tool_result_card({
            "name": "agent_run_start",
            "capability_id": "agent.run_start",
            "status": "confirmation_required",
            "data": {
                "run_id": "run-2", "agent_name": "高危智能体",
                "status": "waiting_confirmation", "requires_confirmation": True,
            },
        })
        self.assertEqual(waiting["title"], "等待人工确认")
        self.assertEqual(waiting["tone"], "warning")
        rows = {row["label"]: row["value"] for row in waiting["rows"]}
        self.assertEqual(rows["状态"], "等待确认")

    def test_card_widget_and_chat_history_renderer(self) -> None:
        widget = ToolResultCard(tool_result_card(_workflow_call()))
        labels = [label.text() for label in widget.findChildren(QLabel)]
        self.assertIn("已保存工作流", labels)
        self.assertIn("wf-1", labels)

        view = ChatView()
        view._add_message({
            "role": "assistant",
            "text": "完成。",
            "tool_calls": [_workflow_call()],
        })
        self.assertEqual(len(view.findChildren(ToolResultCard)), 1)
        view.deleteLater()


class TestCapabilityContextPanel(unittest.TestCase):
    def _rows(self, context: dict) -> list[dict]:
        fake = SimpleNamespace(
            _current_session_id=lambda: "s1",
            _capability_context=lambda: (context, ""),
            _capability_meta=ContextPanel._capability_meta,
            _capability_icon=ContextPanel._capability_icon,
        )
        return ContextPanel._capability_rows(fake)

    def test_rows_are_core_catalog_and_agent_readiness(self) -> None:
        rows = self._rows({
            "capabilities": [
                {"capability_id": "workflow.draft.create",
                 "display_name": "生成工作流草稿", "kind": "draft",
                 "requires_project": True},
                {"capability_id": "agent.run_start",
                 "display_name": "启动智能体", "kind": "execute",
                 "requires_project": True, "requires_ai": True},
            ],
            "agent_total": 3, "agent_direct_runnable": 1,
            "agent_requires_confirmation": 1, "agent_unavailable": 1,
            "notes": ["项目已归档：只开放只读能力"],
        })
        by_label = {row["label"]: row for row in rows}
        self.assertEqual(by_label["工作流"]["value"], "1 项")
        self.assertEqual(
            by_label["智能体"]["meta"],
            "1 可启动 · 1 需确认 · 1 不可启动",
        )
        self.assertEqual(by_label["权限边界"]["meta"],
                         "项目已归档：只开放只读能力")

    def test_capability_card_single_open_and_detail_names(self) -> None:
        context = {
            "capabilities": [
                {"capability_id": "workflow.list", "display_name": "查询工作流列表",
                 "kind": "read", "requires_project": True},
                {"capability_id": "workflow.run", "display_name": "运行工作流",
                 "kind": "execute", "requires_project": True},
                {"capability_id": "agent.run_start", "display_name": "启动智能体",
                 "kind": "execute", "requires_project": True},
            ],
            "agent_total": 1, "agent_direct_runnable": 0,
            "agent_requires_confirmation": 1, "agent_unavailable": 0,
        }
        panel = ContextPanel()
        panel._bound_session_id = "s1"
        panel._cap_ctx_session = "s1"
        panel._cap_ctx = context
        panel._cap_ctx_error = ""
        panel._project_rows = lambda: []
        panel._platform_rows = lambda: []
        panel._session_rows = lambda: []
        try:
            panel._rebuild()
            groups = panel.findChildren(QFrame, "CapabilityGroupRow")
            self.assertEqual(len(groups), 2)
            self.assertEqual(
                panel.findChildren(QFrame, "CapabilityDetail"), [])
            panel._toggle_capability_group("workflow")
            labels = [label.text() for label in panel.findChildren(QLabel)]
            self.assertIn("查询工作流列表", labels)
            self.assertIn("运行工作流", labels)
            self.assertNotIn("启动智能体", labels)
            panel._toggle_capability_group("agent")
            labels = [label.text() for label in panel.findChildren(QLabel)]
            self.assertIn("启动智能体", labels)
            self.assertNotIn("查询工作流列表", labels)
            self.assertEqual(
                len(panel.findChildren(QFrame, "CapabilityDetail")), 1)
        finally:
            panel.deleteLater()

    def test_project_row_reports_archived_bound_project(self) -> None:
        context = {
            "project_id": "p1", "project_name": "内网评估",
            "project_status": "已归档", "project_found": True,
            "project_archived": True,
        }
        fake = SimpleNamespace(
            _current_session_id=lambda: "s1",
            _capability_context=lambda: (context, ""),
        )
        rows = ContextPanel._project_rows(fake)
        self.assertEqual(rows[0]["value"], "内网评估")
        self.assertIn("项目已归档", rows[0]["meta"])


if __name__ == "__main__":
    unittest.main()
