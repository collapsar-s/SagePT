"""任务中心详情：尝试来源卡、同组尝试与对比（离屏真构造）。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.ui.pages.task_center.detail_view import TaskDetailView  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _detail(
    task_id: str = "t2", attempt_no: int = 2, *,
    previous: str = "t1", trigger_label: str = "人工重试",
    status: str = "已完成", target: str = "10.0.0.1",
    tool: str = "内置 portscan", ports: list[int] | None = None,
    spec_hash: str = "b" * 64, summary: str = "发现 2 个开放端口",
    error: dict | None = None, origin: dict | None = None,
    attempts: list[dict] | None = None,
) -> dict:
    origin_value = origin if origin is not None else {
        "channel": "workflow", "channel_label": "Workflow",
        "root_ref": "run-1", "parent_ref": "n2", "item_ref": "step-1",
        "label": "工作流节点 n2", "created_at": "2026-12-16 10:00:00",
    }
    task = {
        "id": task_id,
        "name": f"{tool} · {target}",
        "type": "端口扫描",
        "project": "内网评估",
        "source": "人工",
        "executor": tool,
        "status": status,
        "progress": 100 if status == "已完成" else 0,
        "cost": "2 秒",
        "attempt_group_id": "g1",
        "attempt_no": attempt_no,
        "previous_task_id": previous,
        "trigger_kind": "manual_retry",
        "trigger_label": trigger_label,
        "spec_hash": spec_hash,
        "target": target,
        "ports": ports or [80, 443],
    }
    return {
        "task": task,
        "params": [
            {"label": "任务编号", "value": task_id},
            {"label": "尝试序号", "value": f"第 {attempt_no} 次"},
        ],
        "logs": [],
        "output": [],
        "output_loaded": False,
        "result_summary": summary,
        "result_json": "",
        "transitions": [],
        "timeline_unavailable": False,
        "error": error,
        "origin": origin_value,
        "attempts": attempts or [{
            "id": "t1", "attempt_no": 1, "trigger_label": "首次提交",
            "status": "失败", "created_at": "10:00:00",
            "error_text": "boom", "result_summary": "",
        }, {
            "id": task_id, "attempt_no": attempt_no, "trigger_label": trigger_label,
            "status": status, "created_at": "10:00:05",
            "error_text": "", "result_summary": summary,
        }],
        "attempts_unavailable": False,
        "spec_summary": [
            {"key": "method", "value": "GET", "sensitive": False},
            {"key": "headers", "value": '{"Authorization":"••••••（已脱敏）"}',
             "sensitive": False},
        ],
        "spec_summary_text": '{"method":"GET"}',
    }


def _all_text(widget: TaskDetailView) -> str:
    return "\n".join(label.text() for label in widget.findChildren(QLabel))


class TestTaskDetailAttemptsUI(unittest.TestCase):
    def test_overview_shows_origin_group_and_compare(self) -> None:
        left = _detail(
            "t1", 1, previous="", trigger_label="首次提交", status="失败",
            target="10.0.0.1", tool="内置 portscan", ports=[80],
            spec_hash="a" * 64, summary="失败", error={"message": "连接失败"},
        )
        left["spec_summary"] = [
            {"key": "method", "value": "POST", "sensitive": False},
        ]
        right = _detail()
        details = {"t1": left, "t2": right}
        view = TaskDetailView()
        with patch("app.services.services.task.detail", side_effect=lambda tid: details.get(tid)):
            view.load("t2")
        text = _all_text(view)
        self.assertIn("执行尝试与来源", text)
        self.assertIn("第 2 次", text)
        self.assertIn("人工重试", text)
        self.assertIn("Workflow", text)
        self.assertIn("run-1", text)
        self.assertIn("同组尝试", text)
        self.assertIn("尝试对比", text)

        view._compare_left = "t1"
        view._compare_right = "t2"
        with patch("app.services.services.task.detail", side_effect=lambda tid: details.get(tid)):
            view._run_compare()
        joined = "\n".join(view._compare_lines)
        self.assertIn("目标：一致", joined)
        self.assertIn("端口：不同", joined)
        self.assertIn("参数摘要：不同", joined)
        self.assertIn("已脱敏", _all_text(view))
        self.assertNotIn("super-secret", _all_text(view))

    def test_historical_task_explains_unknown_origin(self) -> None:
        history = _detail(
            "old", 1, previous="", trigger_label="历史尝试",
            spec_hash="", origin={},
            attempts=[{
                "id": "old", "attempt_no": 1, "trigger_label": "历史尝试",
                "status": "已完成", "created_at": "2026-01-01",
                "error_text": "", "result_summary": "",
            }],
        )
        history["task"]["attempt_group_id"] = "old"
        view = TaskDetailView()
        with patch("app.services.services.task.detail", return_value=history):
            view.load("old")
        text = _all_text(view)
        self.assertIn("历史任务", text)
        self.assertIn("未记录结构化来源", text)
        self.assertNotIn("打开来源", text)


if __name__ == "__main__":
    unittest.main()
