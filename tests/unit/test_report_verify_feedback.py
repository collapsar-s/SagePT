"""报告「校验」反馈修复的钉子（2026-10-05 真机验收："点校验像没反应"）。

事故链：成功时唯一反馈是一条 2.6s 即逝的 toast，而台账「完整性」列按设计
恒显示「尚未校验」→ 使用者感知 = 什么都没发生；且非 CoreUnavailable 的
意外异常会直接抛出 Qt 槽被**静默吞掉**（离屏探针实证）—— 同样"没反应"。

为什么单测用 `__new__` 桩件驱动 handler 而不真构造整页：
`_on_report_action` 是**纯编排**（调服务 → 记结论 → 弹窗/提示），真构造
ProjectDetailView 要拉起整棵项目详情树，成本高且测的还是同一行代码；
桩件只喂 handler 用到的三个属性（window_ref / _verify_overlay /
_reload_reports），逻辑链是生产原件。

弹窗本体（show_verify_problem）则**按生产签名真构造**一次（exec 打桩），
与 test_knowledge_dialogs.py 同一纪律 —— 谁改坏签名/组件参数，这里当场咬红。
"""

from __future__ import annotations

import os
import unittest
import unittest.mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.infrastructure.rpc.client import CoreUnavailable  # noqa: E402
from app.ui.components import dialog as dialog_mod  # noqa: E402
from app.ui.pages.project_management import detail_view as dv  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _make_view() -> dv.ProjectDetailView:
    """只喂 handler 用到的属性的桩件视图（见模块 docstring 的取舍说明）。"""
    view = dv.ProjectDetailView.__new__(dv.ProjectDetailView)

    class _FakeWindow:
        def __init__(self):
            self.toasts: list[str] = []

        def show_toast(self, text, *, icon="info"):  # noqa: ANN001
            self.toasts.append(text)

    view.window_ref = _FakeWindow()
    view._verify_overlay = {}
    view._reload_reports = lambda: None
    return view


class VerifyFeedbackOrchestrationTest(unittest.TestCase):
    """_on_report_action 的反馈编排：结论落徽标 / 坏结论弹窗 / 异常不静默。"""

    def setUp(self) -> None:
        self._orig_verify = dv.services.project.verify_report
        self._orig_problem = dv.show_verify_problem
        self.problems: list[tuple[str, dict]] = []
        dv.show_verify_problem = lambda parent, title, result: self.problems.append(
            (title, dict(result)))
        self.addCleanup(setattr, dv.services.project, "verify_report", self._orig_verify)
        self.addCleanup(setattr, dv, "show_verify_problem", self._orig_problem)

    def test_ok_conclusion_lands_in_badge_overlay_without_dialog(self) -> None:
        view = _make_view()
        dv.services.project.verify_report = lambda rid: {
            "verify_status": "ok", "verify_text": "完整", "file_path": "/x.md"}
        view._on_report_action({"_id": "r1", "title": "报告A"}, "校验")
        self.assertEqual(view._verify_overlay.get("r1"), ("ok", "完整"),
                         "结论必须写回徽标数据（只靠 toast = '像没反应'的根因）")
        self.assertEqual(self.problems, [], "完整结论不弹窗（所有者 2026-10-05 拍板）")
        self.assertTrue(view.window_ref.toasts, "完整结论保留轻提示")

    def test_bad_conclusion_opens_problem_dialog(self) -> None:
        for status, text in (("file_missing", "文件缺失"),
                             ("hash_mismatch", "内容已被改动"),
                             ("hmac_mismatch", "签名不符")):
            with self.subTest(status=status):
                view = _make_view()
                dv.services.project.verify_report = lambda rid, s=status, t=text: {
                    "verify_status": s, "verify_text": t, "file_path": "/x.md"}
                view._on_report_action({"_id": "r1", "title": "报告A"}, "校验")
                self.assertEqual(view._verify_overlay.get("r1"), (status, text))
                self.assertEqual(len(self.problems), 1,
                                 "坏结论必须弹窗（要人处置的事不许只闪一条 toast）")
                title, result = self.problems[0]
                self.assertEqual(title, "报告A")
                self.assertEqual(result["verify_status"], status)
                self.problems.clear()

    def test_unexpected_exception_never_dies_silently(self) -> None:
        """意外异常兜底：以前抛出 Qt 槽被静默吞掉（探针实证），现在必须人话提示。"""
        view = _make_view()

        def _boom(rid):
            raise RuntimeError("假想的意外异常")

        dv.services.project.verify_report = _boom
        view._on_report_action({"_id": "r1", "title": "报告A"}, "校验")  # 不许抛
        self.assertTrue(view.window_ref.toasts,
                        "意外异常必须留下人话提示，不许静默")
        self.assertIn("校验出错", view.window_ref.toasts[-1])
        self.assertEqual(view._verify_overlay, {}, "失败不产结论 —— 徽标保持「尚未校验」")
        self.assertEqual(self.problems, [])

    def test_core_unavailable_reports_reason(self) -> None:
        view = _make_view()

        def _down(rid):
            raise CoreUnavailable("核心失联")

        dv.services.project.verify_report = _down
        view._on_report_action({"_id": "r1", "title": "报告A"}, "校验")
        self.assertIn("校验失败", view.window_ref.toasts[-1])
        self.assertEqual(view._verify_overlay, {})

    def test_missing_report_id_is_reported(self) -> None:
        view = _make_view()
        view._on_report_action({"_id": "", "title": "报告A"}, "校验")
        self.assertIn("没能校验", view.window_ref.toasts[-1])


class VerifyProblemDialogConstructTest(unittest.TestCase):
    """坏结论弹窗的真构造回归（exec 打桩，与知识库弹窗钉子同一纪律）。"""

    def setUp(self) -> None:
        captured: dict = {}

        def _fake_exec(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
            captured["dialog"] = self
            return 1

        self._captured = captured
        patcher = unittest.mock.patch.object(
            dialog_mod.ModalDialog, "exec", _fake_exec, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_constructs_with_file_and_advice(self) -> None:
        dv.show_verify_problem(None, "项目报告 · 示例", {
            "verify_status": "hash_mismatch", "verify_text": "内容已被改动",
            "file_path": "/tmp/report.md"})
        dlg = self._captured.get("dialog")
        self.assertIsNotNone(dlg, "坏结论弹窗没有被构造出来")
        body = "\n".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        self.assertIn("内容已被改动", body, "结论人话必须出现")
        self.assertIn("/tmp/report.md", body, "文件路径必须出现（值标签可选中复制）")
        self.assertIn("重新生成", body, "必须给处置建议")
        self.assertIn("项目报告 · 示例", body, "标题要带上是哪份报告")


if __name__ == "__main__":
    unittest.main()
