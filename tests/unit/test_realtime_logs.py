"""执行日志「实时跟随」的两块纯逻辑回归（★ 2026-10-26「实时输出」批）。

这一批把"跑完才能看日志"改成了"边跑边看"，两块逻辑最容易悄悄坏掉：

1. `LogView.append_rows` —— 追加、上限、**省略计数**。
   省略计数是诚实性的关键：界面只留最近 N 行时可以，但**必须能说出省了多少**
   （静默丢行会让人以为日志就这么多）。
2. `TaskDetailView.follow_logs` 的**三态**（有新行 / 没有新行 / 连不上）。
   "连不上"必须与"没有新行"分开：混成一种的话，核心断了界面会安静地停在
   半截日志上，看起来像任务卡住了 —— 本项目最忌的那种"看起来正常"。

构造方式沿 `test_workflow_run_detail.py` 先例：离屏、真构造、不 exec。
"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app.ui.components.log_view import LogView  # noqa: E402
from app.ui.pages.task_center.detail_view import TaskDetailView  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _rows(start: int, n: int) -> list[dict]:
    return [{"seq": s, "line": f"第 {s} 行", "time": "10:00:00"} for s in range(start, start + n)]


class TestLogViewAppend(unittest.TestCase):
    def test_append_keeps_order_and_can_exceed_initial(self) -> None:
        view = LogView(_rows(1, 3))
        view.append_rows(_rows(4, 2))
        self.assertEqual(view.line_count(), 5)
        self.assertEqual(view.omitted_rows(), 0)
        self.assertTrue(view.text().endswith("第 5 行"))

    def test_append_drops_oldest_and_reports_omitted(self) -> None:
        view = LogView(_rows(1, 3), keep_rows=5)
        view.append_rows(_rows(4, 2))   # 5 行，正好到上限
        self.assertEqual(view.omitted_rows(), 0)
        view.append_rows(_rows(6, 4))   # 9 行 → 只留 6~9 共 4 行? 上限 5 → 留 5~9
        self.assertEqual(view.line_count(), 5)
        self.assertEqual(view.omitted_rows(), 4)
        # 留下的是**最新的**那些
        self.assertTrue(view.text().endswith("第 9 行"))
        self.assertNotIn("第 1 行", view.text())

    def test_append_empty_is_noop(self) -> None:
        view = LogView(_rows(1, 2))
        view.append_rows([])
        self.assertEqual(view.line_count(), 2)


class TestFollowLogsTriState(unittest.TestCase):
    """`follow_logs` 的三态 —— 每一态对应界面一句不同的话。"""

    def _view(self, last_seq: int = 5) -> TaskDetailView:
        view = TaskDetailView()
        view._detail = {"task": {"id": "t-1"}, "logs": _rows(1, last_seq)}
        view._follow_state = "following"
        view._last_seq = last_seq
        return view

    def test_new_rows_are_appended(self) -> None:
        view = self._view()
        with patch.object(type(view), "_paint_follow_state", lambda self: None):
            with patch("app.services.services.task.logs",
                       lambda tid, *, after_seq=0, limit=0: _rows(after_seq + 1, 2)):
                self.assertTrue(view.follow_logs())
        self.assertEqual(view._last_seq, 7)
        self.assertEqual(len(view._detail["logs"]), 7)
        self.assertEqual(view._follow_state, "following")

    def test_no_new_rows_is_not_a_failure(self) -> None:
        view = self._view()
        with patch("app.services.services.task.logs",
                   lambda tid, *, after_seq=0, limit=0: []):
            self.assertFalse(view.follow_logs())
        # 状态**不许**被改成断开 —— 没有新行不等于连不上
        self.assertEqual(view._follow_state, "following")

    def test_core_unreachable_marks_disconnected(self) -> None:
        view = self._view()
        with patch.object(type(view), "_paint_follow_state", lambda self: None):
            with patch("app.services.services.task.logs",
                       lambda tid, *, after_seq=0, limit=0: None):
                self.assertFalse(view.follow_logs())
        self.assertEqual(view._follow_state, "disconnected")
        self.assertFalse(view.is_running())

    def test_follow_does_nothing_when_not_running(self) -> None:
        view = self._view()
        view._follow_state = "done"
        called = {"n": 0}

        def _logs(tid, *, after_seq=0, limit=0):
            called["n"] += 1
            return _rows(6, 1)

        with patch("app.services.services.task.logs", _logs):
            self.assertFalse(view.follow_logs())
        # 已经不在跟随状态就不该再发请求（任务结束后每 1.5 秒打一次空请求是浪费）
        self.assertEqual(called["n"], 0)
        self.assertEqual(len(view._detail["logs"]), 5)


if __name__ == "__main__":
    unittest.main()
