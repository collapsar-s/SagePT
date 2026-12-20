"""高危智能体预检确认弹窗：确认按钮就是人工闸门。"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QPushButton  # noqa: E402

from app.ui.pages.agents.dialogs import AgentRunDialog  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class PreflightRunDialogTest(unittest.TestCase):
    def test_preflight_shows_confirm_and_does_not_start_by_opening(self) -> None:
        calls: list[object] = []

        def run_callable(*args, **kwargs):
            calls.append("run")
            return {}

        def resume_callable(*args, **kwargs):
            calls.append("resume")
            return {}

        dlg = AgentRunDialog(
            None,
            agent={"name": "高危智能体"},
            run_callable=run_callable,
            resume_callable=resume_callable,
            abort_callable=lambda _run_id: {"status": "aborted"},
            projects=[],
            existing_run={
                "id": "run-preflight",
                "agent_name": "高危智能体",
                "goal": "执行漏洞扫描",
                "status": "等待确认",
                "finish_reason": "preflight_confirmation",
            },
        )
        self.assertEqual(calls, [])
        self.assertTrue(dlg.was_running())
        buttons = {b.text(): b for b in dlg.findChildren(QPushButton)}
        self.assertIn("确认并启动", buttons)
        self.assertIn("取消启动", buttons)

        started: list[object] = []
        dlg._start = lambda call, *args, **kwargs: started.append(call)
        buttons["确认并启动"].click()
        self.assertEqual(started, [resume_callable])
        self.assertFalse(dlg._preflight)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
