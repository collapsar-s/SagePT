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

from PyQt6.QtWidgets import QApplication, QRadioButton  # noqa: E402

from app.ui.pages.workflow.dialogs import BranchLabelDialog  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
