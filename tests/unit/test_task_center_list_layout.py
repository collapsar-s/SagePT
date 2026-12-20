"""任务中心任务列表：列收敛、主列保底、列设置与导出完整性（离屏真构造）。"""

from __future__ import annotations

import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PyQt6.QtGui import QPainter, QPixmap  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QStyleOptionViewItem  # noqa: E402

from app.ui.components.exporter import csv_report_text  # noqa: E402
from app.ui.components.table import DataTable, _elided  # noqa: E402
from app.ui.pages.task_center.list_view import TaskListView  # noqa: E402
from app.ui.widgets.badge import BadgeSpec  # noqa: E402

_APP = QApplication.instance() or QApplication([])


def _item(**overrides):
    base = {
        "id": "t1",
        "name": "端口扫描 · example.com",
        "source": "人工",
        "type": "端口扫描",
        "project": "项目A",
        "status": "已完成",
        "progress": 100,
        "started": "2026-10-25 21:50",
        "cost": "3 秒",
        "attempt_no": 2,
        "auth_state": "approval_required",
        "auth_label": "待审批",
        "auth_short_label": "待审批",
        "auth_tone": "warning",
        "auth_reason": "命中高风险审批",
        "stop_state": "",
        "stop_label": "",
    }
    base.update(overrides)
    return base


def _settle(times: int = 5) -> None:
    for _ in range(times):
        _APP.processEvents()


@contextmanager
def _task_view(items):
    payload = {"items": items, "total": len(items), "next_cursor": "", "page": 1}
    with patch("app.services.services.task.stats", return_value=[]), \
         patch("app.services.services.task.tasks_page", return_value=payload), \
         patch("app.ui.components.table.prefs.table_column_widths", return_value={}):
        yield TaskListView()


class TestTaskListColumns(unittest.TestCase):
    def test_default_columns_are_converged_to_eight_visible(self) -> None:
        with _task_view([_item()]) as view:
            cols = TaskListView._columns()
            self.assertEqual(
                [col.key for col in cols],
                [
                    "name", "attempt", "source_type", "project", "status",
                    "authorization", "progress", "started_short", "cost", "actions",
                ],
            )
            self.assertEqual(
                view.visible_column_keys(),
                [
                    "name", "source_type", "project", "status",
                    "authorization", "progress", "started_short", "actions",
                ],
            )
            self.assertTrue(view.table.isColumnHidden(view.table._column_index("attempt")))
            self.assertTrue(view.table.isColumnHidden(view.table._column_index("cost")))

            by_key = {col.key: col for col in cols}
            self.assertTrue(by_key["name"].stretch)
            self.assertEqual(by_key["name"].min_width, 180)
            self.assertEqual(by_key["source_type"].width, 136)
            self.assertEqual(by_key["project"].width, 140)
            self.assertEqual(by_key["status"].width, 104)
            self.assertEqual(by_key["authorization"].width, 100)
            self.assertEqual(by_key["progress"].width, 120)
            self.assertEqual(by_key["started_short"].width, 112)
            self.assertEqual(by_key["started_short"].tooltip_key, "started")
            self.assertEqual(by_key["actions"].width, 100)

            self.assertFalse(view.set_column_visible("name", False))
            self.assertFalse(view.set_column_visible("actions", False))
            self.assertTrue(view.table.is_column_visible("name"))
            self.assertTrue(view.table.is_column_visible("actions"))

    def test_row_view_keeps_full_data_and_builds_readable_tooltips(self) -> None:
        item = _item(stop_label="已请求停止，待确认")
        with _task_view([item]) as view:
            row = view.page_rows()[0]
            self.assertEqual(row["source_type"], "人工 · 端口扫描")
            self.assertEqual(row["attempt"], "第 2 次")
            self.assertEqual(row["source"], "人工")
            self.assertEqual(row["type"], "端口扫描")
            self.assertEqual(row["started"], "2026-10-25 21:50")
            self.assertEqual(row["started_short"], "10-25 21:50")
            self.assertEqual(row["cost"], "3 秒")
            self.assertEqual(row["auth_full"], "待审批")

            auth = row["authorization"]
            self.assertIsInstance(auth, BadgeSpec)
            self.assertEqual(auth.text, "待审批")
            self.assertIn("命中高风险审批", auth.tooltip)
            self.assertIn("停止状态：已请求停止，待确认", auth.tooltip)

            model = view.table.model()

            def index(key: str):
                return model.index(0, view.table._column_index(key))

            self.assertEqual(
                index("source_type").data(Qt.ItemDataRole.ToolTipRole),
                "人工 · 端口扫描",
            )
            self.assertEqual(
                index("started_short").data(Qt.ItemDataRole.DisplayRole),
                "10-25 21:50",
            )
            self.assertEqual(
                index("started_short").data(Qt.ItemDataRole.ToolTipRole),
                "2026-10-25 21:50",
            )
            auth_tip = index("authorization").data(Qt.ItemDataRole.ToolTipRole)
            self.assertIn("待审批", auth_tip)
            self.assertIn("命中高风险审批", auth_tip)
            self.assertNotIn("BadgeSpec", auth_tip)
            self.assertEqual(
                index("name").data(Qt.ItemDataRole.ToolTipRole),
                "端口扫描 · example.com",
            )
            self.assertTrue(index("name").data(Qt.ItemDataRole.ToolTipRole))

    def test_delegates_paint_with_elision_in_narrow_cells(self) -> None:
        long_name = "一个非常非常长的任务名称用于验证省略号绘制"
        with _task_view([_item(name=long_name)]) as view:
            view.resize(1360, 600)
            view.show()
            _settle()
            model = view.table.model()
            for key, width in (("name", 86), ("authorization", 44)):
                index = model.index(0, view.table._column_index(key))
                delegate = view.table.itemDelegateForColumn(index.column())
                option = QStyleOptionViewItem()
                option.rect = QRect(0, 0, width, 26)
                pixmap = QPixmap(width, 26)
                painter = QPainter(pixmap)
                delegate.paint(painter, option, index)
                painter.end()

            metrics = view.table.fontMetrics()
            shown = _elided(metrics, long_name, 60)
            self.assertNotEqual(shown, long_name)
            self.assertLessEqual(metrics.horizontalAdvance(shown), 60)
            self.assertTrue(shown.endswith("…") or shown.endswith("..."))

    def test_column_menu_toggles_visibility_and_reset_defaults(self) -> None:
        with _task_view([_item()]) as view:
            menu = view._build_column_menu()
            actions = {action.text(): action for action in menu.actions() if action.text()}
            self.assertNotIn("任务名称", actions)
            self.assertNotIn("操作", actions)
            self.assertTrue(actions["尝试"].isCheckable())
            self.assertFalse(actions["尝试"].isChecked())
            self.assertTrue(actions["来源/类型"].isChecked())
            self.assertIn("恢复默认列宽", actions)

            actions["尝试"].trigger()
            _settle()
            self.assertIn("attempt", view.visible_column_keys())
            actions["尝试"].trigger()
            _settle()
            self.assertNotIn("attempt", view.visible_column_keys())

            view.set_column_visible("cost", True)
            self.assertIn("cost", view.visible_column_keys())
            view.reset_column_display()
            self.assertEqual(
                view.visible_column_keys(),
                [
                    "name", "source_type", "project", "status",
                    "authorization", "progress", "started_short", "actions",
                ],
            )

    def test_export_keeps_all_fields_and_full_start_time(self) -> None:
        item = _item(
            attempt_no=2,
            status="已完成",
            progress=100,
            cost="18 秒",
            auth_state="revoked",
            auth_label="授权已撤销",
            auth_short_label="已撤销",
            auth_tone="danger",
            auth_reason="基线已撤销",
        )
        with _task_view([item]) as view:
            spec = view.export_spec()
            self.assertIsNotNone(spec)
            keys = [key for key, _title in spec.columns]
            self.assertEqual(
                keys,
                [
                    "name", "attempt", "source", "type", "project",
                    "status", "auth_full", "progress", "started", "cost",
                ],
            )
            text = csv_report_text(view.rows(), spec)
            for header in (
                "任务名称", "尝试", "来源", "类型", "所属项目",
                "状态", "授权/审批", "进度", "开始时间", "耗时",
            ):
                self.assertIn(header, text)
            for value in (
                "端口扫描 · example.com", "第 2 次", "人工", "端口扫描",
                "已完成", "授权已撤销", "100%", "2026-10-25 21:50", "18 秒",
            ):
                self.assertIn(value, text)
            self.assertNotIn("BadgeSpec", text)


class TestDataTableStretchColumns(unittest.TestCase):
    def test_header_drag_is_not_interrupted_and_commits_after_release(self) -> None:
        with _task_view([_item()]) as view:
            view.resize(1360, 600)
            view.show()
            _settle(8)
            table = view.table
            header = table.horizontalHeader()
            keys = {
                col.key: index for index, col in enumerate(TaskListView._columns())
            }
            name_idx = keys["name"]
            src_idx = keys["source_type"]
            project_idx = keys["project"]

            initial_name = table.columnWidth(name_idx)
            initial_src = table.columnWidth(src_idx)
            x = header.sectionViewportPosition(src_idx) + header.sectionSize(src_idx)
            y = header.height() // 2
            QTest.mousePress(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1, y),
            )
            for step in range(1, 5):
                QTest.mouseMove(
                    header.viewport(), QPoint(x - 1 + step * 15, y)
                )
                _APP.processEvents()
            # 拖拽期间主列不得被重算逻辑改写（否则真实鼠标拖拽会被打断）
            self.assertEqual(table.columnWidth(name_idx), initial_name)
            self.assertGreater(table.columnWidth(src_idx), initial_src)
            QTest.mouseRelease(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1 + 60, y),
            )
            _settle(8)
            self.assertGreater(table.columnWidth(src_idx), initial_src)
            self.assertLess(table.columnWidth(name_idx), initial_name)
            self.assertEqual(table.horizontalScrollBar().maximum(), 0)

            auto_name = table.columnWidth(name_idx)
            x = header.sectionViewportPosition(name_idx) + header.sectionSize(name_idx)
            QTest.mousePress(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1, y),
            )
            for step in range(1, 5):
                QTest.mouseMove(
                    header.viewport(), QPoint(x - 1 + step * 15, y)
                )
                _APP.processEvents()
            QTest.mouseRelease(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1 + 60, y),
            )
            _settle(8)
            self.assertGreater(table.columnWidth(name_idx), auto_name)
            self.assertGreater(table.horizontalScrollBar().maximum(), 0)

            widened_name = table.columnWidth(name_idx)
            initial_project = table.columnWidth(project_idx)
            x = header.sectionViewportPosition(project_idx) + header.sectionSize(project_idx)
            QTest.mousePress(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1, y),
            )
            for step in range(1, 4):
                QTest.mouseMove(
                    header.viewport(), QPoint(x - 1 + step * 10, y)
                )
                _APP.processEvents()
            QTest.mouseRelease(
                header.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, QPoint(x - 1 + 30, y),
            )
            _settle(8)
            self.assertGreater(table.columnWidth(project_idx), initial_project)
            self.assertLess(table.columnWidth(name_idx), widened_name)
            self.assertEqual(table.horizontalScrollBar().maximum(), 0)

    def test_stretch_column_respects_min_width_and_scrolls_on_narrow(self) -> None:
        with patch(
            "app.ui.components.table.prefs.table_column_widths",
            return_value={"name": 60, "project": 300},
        ):
            table = DataTable(TaskListView._columns(), table_id="任务记录")
        table.set_column_visible("attempt", False)
        table.set_column_visible("cost", False)
        keys = {col.key: index for index, col in enumerate(TaskListView._columns())}

        table.resize(1360, 500)
        table.show()
        _settle(8)
        self.assertEqual(table.columnWidth(keys["project"]), 300)
        self.assertGreaterEqual(table.columnWidth(keys["name"]), 180)
        self.assertEqual(
            table.columnWidth(keys["name"]),
            table.viewport().width() - 972,
        )
        self.assertEqual(table.horizontalScrollBar().maximum(), 0)

        with patch(
            "app.ui.components.table.prefs.clear_table_column_widths",
            return_value=True,
        ) as clear:
            table.reset_column_widths()
            _settle(8)
            clear.assert_called_once_with("任务记录")
        self.assertEqual(table.columnWidth(keys["project"]), 140)
        self.assertGreaterEqual(table.columnWidth(keys["name"]), 180)
        self.assertEqual(table.horizontalScrollBar().maximum(), 0)

        table.resize(900, 500)
        _settle(8)
        self.assertEqual(table.columnWidth(keys["name"]), 180)
        self.assertGreater(table.horizontalScrollBar().maximum(), 0)

        table.resize(1600, 500)
        _settle(8)
        self.assertGreater(table.columnWidth(keys["name"]), 180)
        self.assertEqual(table.horizontalScrollBar().maximum(), 0)


if __name__ == "__main__":
    unittest.main()
