"""授权基线弹窗：紧凑布局、占位文案、滚动可见性与错误定位（离屏真构造）。"""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

from app.ui.pages.task_center.authorization_dialog import (  # noqa: E402
    _APPROVAL_HINT,
    _RISK_HINT,
    _RISKS,
    AuthorizationBaselineDialog,
)
from tests.unit._scope_fixture import scoped_project  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_NO_ACTIVE = {"supported": True, "active": None, "history": []}

_ACTIVE = {
    "supported": True,
    "active": {
        "id": "b1",
        "project_id": "p1",
        "version": 3,
        "status": "active",
        "status_label": "生效中",
        "allowed_targets": ["10.10.10.0/24", "example.com"],
        "allowed_ports": "80,443,8000-9000",
        "allowed_actions_codes": [
            "initial", "manual_retry", "auto_retry", "re_execute", "start",
        ],
        "allowed_actions": ["首次提交", "人工重试", "自动重试", "重新执行", "开始执行"],
        "approval_required_risks": ["high", "destructive"],
        "expires_at": "2026-12-31 23:59",
        "expires_at_raw": "2026-12-31T15:59:00Z",
        "budget_json": '{"max_tasks":20,"max_attempts":3}',
    },
    "history": [],
}


def _settle(times: int = 5) -> None:
    for _ in range(times):
        _APP.processEvents()


def _dialog(baseline: dict) -> AuthorizationBaselineDialog:
    with patch(
        "app.services.services.task.authorization_baseline",
        return_value=baseline,
    ):
        with scoped_project("p1", "项目A"):
            return AuthorizationBaselineDialog()


def _fit(dialog: AuthorizationBaselineDialog, width: int, height: int) -> None:
    bounds = QRect(16, 16, width - 32, height - 32)
    with patch.object(dialog, "_available_bounds", return_value=bounds):
        dialog._apply_modal_geometry(center=False)
        _settle()


class TestAuthorizationDialogLayout(unittest.TestCase):
    def test_placeholders_hints_and_single_row_switches(self) -> None:
        dialog = _dialog(_NO_ACTIVE)
        dialog.show()
        _settle()
        _fit(dialog, 1440, 900)

        self.assertEqual(dialog.root.width(), 720)
        self.assertEqual(dialog.expires_input.placeholderText(), "留空 = 不过期")
        self.assertEqual(dialog.max_tasks_input.placeholderText(), "留空 = 不限")
        self.assertEqual(dialog.max_attempts_input.placeholderText(), "留空 = 不限")
        self.assertTrue(dialog.expires_input.toolTip())
        self.assertTrue(dialog.max_tasks_input.toolTip())
        self.assertTrue(dialog.max_attempts_input.toolTip())
        subtitle = next(
            label for label in dialog.findChildren(QLabel)
            if label.objectName() == "DialogSubtitle"
        )
        self.assertLessEqual(
            subtitle.height(), 2 * subtitle.fontMetrics().height() + 4
        )

        hints = [
            label for label in dialog.findChildren(QLabel)
            if label.objectName() == "FormHint"
        ]
        hint_texts = [label.text() for label in hints]
        self.assertTrue(any("格式 YYYY-MM-DD HH:MM（本机时间）" in text for text in hint_texts))
        self.assertTrue(any("同一任务组最多尝试次数，如 3" in text for text in hint_texts))
        self.assertTrue(any(_RISK_HINT in text for text in hint_texts))
        self.assertTrue(any(_APPROVAL_HINT in text for text in hint_texts))
        for label in hints:
            if not label.isHidden():
                self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))

        action_ys = {
            switch.mapTo(dialog.action_holder, QPoint(0, 0)).y()
            for switch in dialog.action_switches.values()
        }
        risk_ys = {
            switch.mapTo(dialog.risk_holder, QPoint(0, 0)).y()
            for switch in dialog.risk_switches.values()
        }
        self.assertEqual(len(action_ys), 1)
        self.assertEqual(len(risk_ys), 1)
        self.assertEqual([label for _code, label in _RISKS], ["低风险", "高风险", "破坏性"])

        for widget in (
            dialog.expires_input, dialog.max_tasks_input, dialog.max_attempts_input,
        ):
            text = widget.placeholderText()
            self.assertLess(widget.fontMetrics().horizontalAdvance(text), widget.width() - 12)
        dialog.close()

    def test_content_fits_1440x900_and_bottom_hint_visible_on_small_screen(self) -> None:
        dialog = _dialog(_NO_ACTIVE)
        dialog.show()
        _settle()

        _fit(dialog, 1440, 900)
        self.assertEqual(dialog._scroll.verticalScrollBar().maximum(), 0)
        scroll_bottom = dialog._scroll.mapTo(
            dialog.root, QPoint(0, dialog._scroll.height())
        ).y()
        footer_top = dialog._footer.mapTo(dialog.root, QPoint(0, 0)).y()
        self.assertLessEqual(scroll_bottom, footer_top)
        viewport = dialog._scroll.viewport()
        top = dialog._approval_note.mapTo(viewport, QPoint(0, 0))
        self.assertGreaterEqual(top.y(), 0)
        self.assertLessEqual(top.y() + dialog._approval_note.height(), viewport.height())
        self.assertEqual(dialog._approval_note.text(), _APPROVAL_HINT)

        _fit(dialog, 1280, 800)
        scrollbar = dialog._scroll.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())
        _settle()
        viewport = dialog._scroll.viewport()
        top = dialog._approval_note.mapTo(viewport, QPoint(0, 0))
        self.assertGreaterEqual(top.y(), 0)
        self.assertLessEqual(top.y() + dialog._approval_note.height(), viewport.height())
        dialog.close()

    def test_active_baseline_summary_is_compact_with_full_tooltip(self) -> None:
        dialog = _dialog(_ACTIVE)
        dialog.show()
        _settle()
        _fit(dialog, 1440, 900)

        text = dialog._baseline_note.text()
        self.assertEqual(text.count("\n"), 1)
        for token in (
            "v3", "到期 2026-12-31 23:59", "任务 20", "尝试 3",
            "目标 2 个", "端口 3 项", "动作 5/5", "审批风险 2 项",
        ):
            self.assertIn(token, text)
        tooltip = dialog._baseline_note.toolTip()
        self.assertIn("10.10.10.0/24, example.com", tooltip)
        self.assertIn("80,443,8000-9000", tooltip)
        self.assertIn("首次提交", tooltip)
        self.assertTrue(dialog.revoke_btn.isEnabled())
        self.assertEqual(dialog.targets_input.text(), "10.10.10.0/24, example.com")
        self.assertEqual(dialog._scroll.verticalScrollBar().maximum(), 0)

        note = dialog._baseline_note
        self.assertGreaterEqual(note.height(), note.heightForWidth(note.width()))
        self.assertLessEqual(note.height(), 2 * note.fontMetrics().height() + 4)
        dialog.close()

    def test_validation_error_scrolls_field_into_view(self) -> None:
        dialog = _dialog(_NO_ACTIVE)
        dialog.show()
        _settle()
        bounds = QRect(16, 16, 520, 380)
        with patch.object(dialog, "_available_bounds", return_value=bounds):
            dialog._apply_modal_geometry(center=False)
            _settle()
            scrollbar = dialog._scroll.verticalScrollBar()
            self.assertGreater(scrollbar.maximum(), 0)
            scrollbar.setValue(0)
            _settle()
            dialog.show_error("请填写最大同组尝试数", dialog.max_attempts_input)
            _settle()
            self.assertGreater(scrollbar.value(), 0)
            viewport = dialog._scroll.viewport()
            top = dialog.max_attempts_input.mapTo(viewport, QPoint(0, 0))
            self.assertGreaterEqual(top.y(), 0)
            self.assertLessEqual(
                top.y() + dialog.max_attempts_input.height(), viewport.height()
            )
        dialog.close()


if __name__ == "__main__":
    unittest.main()
