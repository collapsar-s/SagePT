"""工作流弹窗的「真构造」回归（2026-10-11 真机反馈钉子）。

分支标注弹窗是全站第一个单选钮（QRadioButton）用户：选中态样式此前从未
被真用过，真机渲染成一坨圆角方块；文案里的 `**强调**` 是 Markdown 记号，
QLabel 按纯文本渲染会原样露出星号。两条都在这里钉住（样式判据的**像素级**
版本在 `scripts/dev/audit_ui.py` ⑬-t —— 单测钉文本与选择逻辑，audit 钉渲染）。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect, QTimer  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QRadioButton,
    QWidget,
)

from app.ui.components.dialog import ModalDialog  # noqa: E402
from app.ui.pages.workflow.dialogs import (  # noqa: E402
    BranchLabelDialog,
    RunDetailDialog,
    RunWorkflowDialog,
)

_APP = QApplication.instance() or QApplication([])


class BranchLabelDialogTest(unittest.TestCase):
    """「这条连线走哪个分支」：文案、默认值与选择读回。"""

    def _dialog(self) -> BranchLabelDialog:
        return BranchLabelDialog(
            None, node_title="条件判断", target_title="工具")

    def test_radio_text_has_no_markdown_asterisks(self) -> None:
        """`**成立**` 这种记号 QLabel 不渲染 —— 星号原样露给使用者（真机实证）。
        强调一律用「」。"""
        dlg = self._dialog()
        radios = dlg.findChildren(QRadioButton)
        self.assertEqual(len(radios), 2)
        for r in radios:
            self.assertNotIn("**", r.text(),
                             f"单选文案带 Markdown 记号（QLabel 纯文本渲染）：{r.text()!r}")
        self.assertIn("成立", radios[0].text())
        self.assertIn("不成立", radios[1].text())

    def test_default_choice_is_yes_and_reads_back(self) -> None:
        """默认「是」：与"顺着往下走"的直觉一致；读回值与核心规范值同字。"""
        dlg = self._dialog()
        radios = dlg.findChildren(QRadioButton)
        self.assertTrue(radios[0].isChecked(), "默认应选「是」")
        self.assertEqual(dlg.choice(), "是")

    def test_choice_follows_the_picked_radio(self) -> None:
        dlg = self._dialog()
        radios = dlg.findChildren(QRadioButton)
        radios[1].setChecked(True)
        self.assertEqual(dlg.choice(), "否")
        radios[0].setChecked(True)
        self.assertEqual(dlg.choice(), "是")


class RunWorkflowDialogSchemaTest(unittest.TestCase):
    def test_declared_inputs_generate_values_without_legacy_fields(self) -> None:
        dlg = RunWorkflowDialog(
            None, projects=[], requires_project=False, inputs_declared=True,
            input_schema=[
                {"name": "host", "type": "string", "required": True, "description": "目标"},
                {"name": "count", "type": "number", "default": 3},
                {"name": "deep", "type": "boolean"},
                {"name": "ports", "type": "string_list"},
            ],
        )
        self.assertEqual(set(dlg._input_widgets), {"host", "count", "deep", "ports"})
        dlg._input_widgets["host"].setText("example.com")
        dlg._input_widgets["deep"].setText("true")
        dlg._input_widgets["ports"].setText("80,443")
        values = dlg.values()
        self.assertEqual(values["inputs"], {
            "host": "example.com", "count": 3.0, "deep": True,
            "ports": ["80", "443"],
        })


class RunDetailActionsTest(unittest.TestCase):
    def test_core_actions_control_buttons_and_steps_show_origin(self) -> None:
        run = {
            "id": "r2", "workflow": "流程", "status": "失败", "status_tone": "danger",
            "progress": "2 / 3", "cost": "1 秒", "error": "失败",
            "allowed_actions": ["stop_flow", "stop_cancel", "rerun"],
            "steps": [{
                "id": "s1", "node_id": "n1", "title": "上游", "type_name": "工具",
                "status": "已完成", "status_code": "succeeded", "result_origin": "reused",
                "origin_run_id": "old-run", "origin_time": "2026-10-11 10:00:00",
                "started": "2026-10-11 10:00:00", "duration_ms": 5,
                "tasks": [{"task_id": "t1", "relation": "reused"}],
            }, {
                "id": "s2", "node_id": "n2", "title": "失败步", "type_name": "工具",
                "status": "失败", "status_code": "failed", "iteration_index": -1,
                "tasks": [],
            }],
        }
        dlg = RunDetailDialog(
            None, run=run, on_stop=lambda _cancel: None, on_rerun=lambda: None,
            on_resume=lambda _step: None, on_open_task=lambda _task: None)
        labels = [b.text() for b in dlg.findChildren(QPushButton)]
        for expected in ("停止流程", "停止并取消任务", "重新运行", "从这一步继续", "查看任务"):
            self.assertIn(expected, labels)
        texts = [l.text() for l in dlg.findChildren(QLabel)]
        self.assertTrue(any("沿用结果" in t for t in texts))
        self.assertTrue(any("来自运行 old-run" in t for t in texts))

class DraftDialogRefitTest(unittest.TestCase):
    """AI 草稿弹窗：结果区是显示之后才长出来的（生成要等几十秒）——
    exec 的定高不含它，不重算弹窗就把内容裁住、只能滚轮
    （2026-10-11 真机反馈"自动拓展，尽量别用滚轮"）。"""

    def _settle(self) -> None:
        for _ in range(4):
            _APP.processEvents()

    def test_result_grows_dialog_and_failure_shrinks_it_back(self) -> None:
        from PyQt6.QtWidgets import QWidget

        from app.ui.pages.workflow.dialogs import DraftWorkflowDialog

        dlg = DraftWorkflowDialog(None, canvas=QWidget())
        dlg.show()
        self._settle()
        before = dlg.height()

        dlg._on_finished({"ok": True, "definition": "{}", "name": "端口扫描",
                          "notes": "假设「目标」用运行时填的；先扫端口再扫目录。",
                          "attempts": 1, "report": {"ok": True, "issues": []}})
        self._settle()
        grown = dlg.height()
        self.assertGreater(grown, before + 60,
                           f"结果回来后弹窗要自动撑高（{before} → {grown}）")

        dlg._on_finished({"ok": False, "message": "等 AI 回话超时了（超过 240 秒被掐断）"})
        self._settle()
        self.assertLess(dlg.height(), grown,
                        "失败后结果区收起，弹窗要缩回去，不留大块空白")
        dlg.deleteLater()


class ModalDialogGeometryTest(unittest.TestCase):
    def _host(self, width: int = 800, height: int = 700) -> QWidget:
        host = QWidget()
        host.resize(width, height)
        host.move(0, 0)
        host.show()
        _APP.processEvents()
        self.addCleanup(host.close)
        self.addCleanup(host.deleteLater)
        return host

    def test_narrow_panel_centers_on_host_and_overlay_covers_host(self) -> None:
        host = self._host(800, 700)
        panel = QWidget(host)
        panel.setGeometry(520, 70, 240, 580)
        panel.show()
        _APP.processEvents()
        self.addCleanup(panel.deleteLater)

        dialog = ModalDialog(
            "测试弹窗", width=560, max_height=240, parent=panel)
        seen: dict[str, object] = {}

        def inspect() -> None:
            overlays = host.findChildren(QWidget, "ModalOverlay")
            seen["overlay"] = overlays[0].geometry() if overlays else None
            seen["geometry"] = dialog.geometry()
            seen["bounds"] = dialog._available_bounds()
            seen["center"] = dialog.frameGeometry().center()
            dialog.reject()

        QTimer.singleShot(0, inspect)
        dialog.exec()
        dialog.deleteLater()

        host_rect = QRect(
            host.mapToGlobal(QPoint(0, 0)), host.size())
        self.assertEqual(seen["overlay"], host.rect())
        self.assertTrue(seen["bounds"].contains(seen["geometry"]))
        self.assertLess(
            seen["geometry"].left(),
            panel.mapToGlobal(QPoint(0, 0)).x(),
        )
        self.assertLessEqual(
            abs(seen["center"].x() - host_rect.center().x()), 2)

    def test_show_error_and_refit_keep_dialog_inside_bounds(self) -> None:
        host = self._host(500, 480)
        dialog = ModalDialog(
            "边界测试", width=560, max_height=260, parent=host)
        label = QLabel("")
        label.setWordWrap(True)
        label.setVisible(False)
        dialog.add(label)

        dialog._apply_modal_geometry(center=True)
        dialog.show()
        _APP.processEvents()
        dialog.show_error("很长的错误说明" * 30)
        _APP.processEvents()
        bounds = dialog._available_bounds()
        self.assertTrue(
            bounds.contains(dialog.geometry()),
            (bounds, dialog.geometry()),
        )
        self.assertLessEqual(dialog.height(), bounds.height())

        label.setText("后续内容" * 120)
        label.setVisible(True)
        dialog.refit()
        _APP.processEvents()
        bounds = dialog._available_bounds()
        self.assertTrue(
            bounds.contains(dialog.geometry()),
            (bounds, dialog.geometry()),
        )
        self.assertLessEqual(dialog.width(), bounds.width())
        self.assertLessEqual(dialog.height(), bounds.height())
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
