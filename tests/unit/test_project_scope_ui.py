"""项目上下文分层 UI 验收（离线、无真实核心）。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QLabel,
    QPushButton,
    QTableView,
)

from app.infrastructure.providers import backend  # noqa: E402
from app.infrastructure.rpc.scope import RpcScope, PROJECT_ARCHIVED  # noqa: E402
from app.infrastructure.runtime_context import set_runtime  # noqa: E402
from app.infrastructure.commands import CommandResult  # noqa: E402
from app.services import services  # noqa: E402
from app.services.workspace import (  # noqa: E402
    WorkspaceState,
    _WindowGeneration,
)
from app.ui.navigation import PROJECT_NAV_GROUPS  # noqa: E402
from app.ui.pages.dashboard import DashboardPage  # noqa: E402
from app.ui.pages.project_management.list_view import ProjectListView  # noqa: E402
from app.ui.pages.project_management.page import ProjectManagementPage  # noqa: E402
from app.ui.shell import MainWindow  # noqa: E402
from app.ui.theme import apply_theme, theme  # noqa: E402

_APP = QApplication.instance() or QApplication([])
apply_theme(_APP)
theme().set_mode("light", persist=False)


class _NoopClient:
    def close(self) -> None:
        pass


def _process(rounds: int = 6) -> None:
    for _ in range(rounds):
        _APP.processEvents()


def _activate_workspace(
    window: MainWindow,
    *,
    project_id: str = "project-a",
    name: str = "核心业务渗透测试",
) -> None:
    scope = RpcScope(
        scope_id=f"scope-{window.workspace.window_id}-{project_id}",
        window_id=window.workspace.window_id,
        project_id=project_id,
        generation=1,
    )
    window.workspace._state = WorkspaceState.OPEN  # noqa: SLF001
    window.workspace._generation = 1  # noqa: SLF001
    window.workspace._project_id = project_id  # noqa: SLF001
    window.workspace._project_name = name  # noqa: SLF001
    window.workspace._scope_id = scope.scope_id  # noqa: SLF001
    window.workspace._reason = ""  # noqa: SLF001
    window.workspace._reason_code = ""  # noqa: SLF001
    window.workspace._active = _WindowGeneration(  # noqa: SLF001
        generation=1,
        scope=scope,
        core_client=_NoopClient(),
        rpc_client=object(),
        provider=None,
        commands=None,
        project_name=name,
        expires_at=None,
    )
    window._apply_workspace_chrome()  # noqa: SLF001
    window.router.on_workspace_opened()
    _process()


def _visible_button_texts(root) -> list[str]:
    return [
        button.text()
        for button in root.findChildren(QPushButton)
        if button.isVisible()
    ]


class _FakeCreateDialog:
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def exec(self) -> int:
        return 1

    def values(self) -> dict[str, str]:
        return {"name": "新项目", "description": "新项目说明"}


class ProjectScopeUITest(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_ready = backend.BACKEND_READY
        backend.set_backend_ready(False)
        theme().set_mode("light", persist=False)
        self._patches = [
            mock.patch("app.ui.shell.main_window.prefs.remember_page"),
            mock.patch.object(services.dashboard, "runtime", return_value={}),
        ]
        for patcher in self._patches:
            patcher.start()
        self.windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            try:
                window.close()
            except Exception:  # noqa: BLE001
                pass
        _process(2)
        for patcher in reversed(self._patches):
            patcher.stop()
        set_runtime(None, None)
        backend.set_backend_ready(self._orig_ready)

    def _window(self) -> MainWindow:
        window = MainWindow()
        window.resize(1280, 800)
        window.show()
        _process()
        self.windows.append(window)
        return window

    # ------------------------------------------------------------------
    def test_startup_platform_mode_has_only_platform_chrome(self) -> None:
        window = self._window()

        self.assertEqual(window.workspace.state, WorkspaceState.UNOPENED)
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertEqual(window.sidebar.mode(), "platform")
        self.assertIsNone(window.sidebar.project_card)
        self.assertEqual(
            window.sidebar.visible_nav_keys(),
            ["project_management", "tools", "preferences"],
        )
        self.assertEqual(window.sidebar.group_titles(), ["平台功能"])
        for key in ("dashboard", "ai_assistant", "workflow", "task_center",
                    "recon", "asset_center", "vuln_center", "knowledge",
                    "skills", "agents"):
            self.assertNotIn(key, window.sidebar._rows)  # noqa: SLF001
        self.assertEqual(window.topbar.breadcrumb_text(), ("平台", "项目中心"))
        self.assertFalse(window.topbar.search.isVisible())
        self.assertTrue(window.topbar.context_badge.isVisible())
        self.assertNotIn("切换项目", _visible_button_texts(window.topbar))
        self.assertNotIn("关闭", _visible_button_texts(window.topbar))
        self.assertEqual(window.topbar.project_label.text(), "")
        page = window.router.current_page()
        assert isinstance(page, ProjectManagementPage)
        self.assertEqual(page.list_view.page_title(), "项目中心")

    def test_platform_mode_never_queries_project_business_services(self) -> None:
        row = {
            "id": "p1",
            "name": "平台可见项目",
            "description": "项目元数据",
            "status": "进行中",
            "updated": "2026-12-20",
        }
        with (
            mock.patch.object(services.project, "list", return_value=[row]),
            mock.patch.object(
                services.dashboard, "overview",
                side_effect=AssertionError("平台模式不得读取仪表盘业务数据"),
            ),
            mock.patch.object(
                services.dashboard, "recent_activities",
                side_effect=AssertionError("平台模式不得读取项目活动"),
            ),
            mock.patch.object(
                services.task, "tasks",
                side_effect=AssertionError("平台模式不得读取项目任务"),
            ),
            mock.patch.object(
                services.vuln, "vulns",
                side_effect=AssertionError("平台模式不得读取项目漏洞"),
            ),
            mock.patch.object(
                services.asset, "assets",
                side_effect=AssertionError("平台模式不得读取项目资产"),
            ),
            mock.patch.object(
                services.knowledge, "scope_summary",
                side_effect=AssertionError("平台模式不得读取项目知识"),
            ),
        ):
            window = self._window()
            self.assertEqual(window.router.current_page_key(), "project_management")
            self.assertEqual(window.sidebar.mode(), "platform")
            page = window.router.current_page()
            assert isinstance(page, ProjectManagementPage)
            self.assertEqual(len(page.list_view.visible_cards()), 1)

    def test_zero_project_state_is_guide_without_table_or_dead_buttons(self) -> None:
        window = self._window()
        page = window.router.current_page()
        assert isinstance(page, ProjectManagementPage)
        view = page.list_view

        self.assertTrue(view.is_zero_state())
        self.assertEqual(view.findChildren(QTableView), [])
        self.assertIsNone(view.tabs)
        self.assertIsNone(view.search)
        self.assertEqual(view.create_button.isVisible(), False)
        visible_buttons = _visible_button_texts(view)
        self.assertEqual(
            sorted(set(visible_buttons)),
            ["了解项目隔离", "新建第一个项目"],
        )
        primary_visible = [
            button
            for button in view.findChildren(QPushButton)
            if button.isVisible() and button.property("role") == "primary"
        ]
        self.assertEqual(
            [button.text() for button in primary_visible],
            ["新建第一个项目"],
        )
        # 两个按钮都真实可用：一个打开说明弹窗，一个进入创建流程。
        with mock.patch(
            "app.ui.pages.project_management.list_view.InfoDialog.exec",
            return_value=0,
        ) as info_exec:
            view.empty_guide.help_button.click()
            self.assertEqual(info_exec.call_count, 1)
        with mock.patch(
            "app.ui.pages.project_management.page.ProjectCreateDialog",
            _FakeCreateDialog,
        ):
            with mock.patch.object(
                services.project, "create",
                return_value=CommandResult.success("已创建", project_id="new", name="新项目"),
            ):
                view.empty_guide.create_button.click()

    def test_platform_projects_render_cards_notice_tabs_and_collapsed_archive(self) -> None:
        rows = [
            {
                "id": "p1",
                "name": "核心业务渗透测试",
                "description": "面向生产域 Web 与 API 的授权安全测试",
                "status": "进行中",
                "updated": "2026-12-20 10:00",
            },
            {
                "id": "p2",
                "name": "供应链安全专项",
                "description": "关键供应商接口与版本暴露面复测",
                "status": "已完成",
                "updated": "2026-12-18 09:00",
            },
            {
                "id": "p3",
                "name": "历史归档项目",
                "description": "归档留档",
                "status": "已归档",
                "updated": "2026-12-01 09:00",
            },
        ]
        with mock.patch.object(services.project, "list", return_value=rows):
            window = self._window()
            page = window.router.current_page()
            assert isinstance(page, ProjectManagementPage)
            view = page.list_view

            self.assertFalse(view.is_zero_state())
            self.assertEqual(view.findChildren(QTableView), [])
            self.assertTrue(view.workspace_notice.isVisible())
            notice_title = view.workspace_notice.findChild(QLabel, "NoticeTitle")
            self.assertEqual(notice_title.text(), "尚未进入项目工作空间")
            self.assertEqual(
                [view.tabs.button(k).text() for k in ("all", "active", "done", "archived")],
                ["全部 3", "进行中 1", "已完成 1", "已归档 1"],
            )
            self.assertEqual(
                [card.name_label.text() for card in view.visible_cards()],
                ["核心业务渗透测试", "供应链安全专项"],
            )
            self.assertEqual(view.archived_cards(), [])
            self.assertTrue(view._archived_toggle.isVisible())  # noqa: SLF001
            self.assertIn("1 个", view._archived_toggle._note.text())  # noqa: SLF001
            for card in view.visible_cards():
                self.assertIsNotNone(card.open_button)
                self.assertEqual(card.open_button.text(), "打开工作空间")
                menu_texts = [a.text() for a in card.build_more_menu().actions() if not a.isSeparator()]
                self.assertEqual(menu_texts, ["编辑项目", "归档项目"])
                card_text = " ".join(
                    label.text() for label in card.findChildren(QLabel)
                )
                self.assertNotIn("资产数", card_text)
                self.assertNotIn("漏洞数", card_text)
                self.assertNotIn("任务数", card_text)

            view._archived_toggle.toggled.emit()  # noqa: SLF001
            _process(2)
            self.assertEqual(len(view.archived_cards()), 1)
            archived_card = view.archived_cards()[0]
            self.assertIsNone(archived_card.open_button)
            self.assertIsNotNone(archived_card.restore_button)
            self.assertEqual(archived_card.restore_button.text(), "恢复项目")
            archived_menu = [
                a.text() for a in archived_card.build_more_menu().actions()
                if not a.isSeparator()
            ]
            self.assertEqual(archived_menu, ["编辑项目", "恢复项目"])
            with (
                mock.patch.object(page, "_confirm", return_value=True),
                mock.patch.object(
                    services.project, "update",
                    return_value=CommandResult.success("已恢复项目"),
                ) as update,
            ):
                archived_card.restore_button.click()
                update.assert_called_once_with(project_id="p3", status="进行中")

            view.tabs.set_value("archived")
            _process(2)
            self.assertEqual(view.visible_cards(), [])
            self.assertEqual(len(view.archived_cards()), 1)

            view.tabs.set_value("active")
            view.search.set_text("核心")
            _process(2)
            self.assertEqual(
                [card.name_label.text() for card in view.visible_cards()],
                ["核心业务渗透测试"],
            )

    def test_batch_management_keeps_batch_archive_capability(self) -> None:
        rows = [
            {"id": "p1", "name": "项目一", "description": "", "status": "进行中", "updated": ""},
            {"id": "p2", "name": "项目二", "description": "", "status": "进行中", "updated": ""},
        ]
        with mock.patch.object(services.project, "list", return_value=rows):
            window = self._window()
            page = window.router.current_page()
            assert isinstance(page, ProjectManagementPage)
            view = page.list_view
            view.batch_button.click()
            _process(2)
            self.assertTrue(view._batch_bar.isVisible())  # noqa: SLF001
            first = view.visible_cards()[0]
            self.assertIsNotNone(first.checkbox)
            first.checkbox.setChecked(True)
            _process(2)
            self.assertEqual(view.selected_project_ids(), ["p1"])
            self.assertTrue(view.batch_archive_button.isEnabled())
            self.assertEqual(view._batch_count.text(), "已选择 1 个项目")  # noqa: SLF001

    def test_create_success_opens_and_failures_stay_with_real_reason(self) -> None:
        window = self._window()
        page = window.router.current_page()
        assert isinstance(page, ProjectManagementPage)

        with (
            mock.patch("app.ui.pages.project_management.page.ProjectCreateDialog", _FakeCreateDialog),
            mock.patch.object(
                services.project, "create",
                return_value=CommandResult.success(
                    "已创建项目「新项目」", project_id="new-1", name="新项目"
                ),
            ),
            mock.patch.object(window, "open_project", return_value=True) as opener,
        ):
            page.create_project()
            opener.assert_called_once_with("new-1", "新项目")

        with (
            mock.patch("app.ui.pages.project_management.page.ProjectCreateDialog", _FakeCreateDialog),
            mock.patch.object(
                services.project, "create",
                return_value=CommandResult.failure("项目名称已存在"),
            ),
            mock.patch.object(window, "open_project") as opener_fail,
        ):
            page.create_project()
            opener_fail.assert_not_called()
            self.assertEqual(window.router.current_page_key(), "project_management")
            self.assertTrue(page.list_view.notice.isVisible())
            notice_text = " ".join(
                label.text() for label in page.list_view.notice.findChildren(QLabel)
            )
            self.assertIn("项目名称已存在", notice_text)

        def fail_open(_project_id: str, _name: str) -> bool:
            window.workspace._state = WorkspaceState.INVALID  # noqa: SLF001
            window.workspace._reason = "项目已归档，无法打开"  # noqa: SLF001
            window.workspace._reason_code = PROJECT_ARCHIVED  # noqa: SLF001
            return False

        with (
            mock.patch("app.ui.pages.project_management.page.ProjectCreateDialog", _FakeCreateDialog),
            mock.patch.object(
                services.project, "create",
                return_value=CommandResult.success(
                    "已创建项目「新项目」", project_id="new-2", name="新项目"
                ),
            ),
            mock.patch.object(window, "open_project", side_effect=fail_open),
        ):
            page.create_project()
            self.assertEqual(window.router.current_page_key(), "project_management")
            self.assertEqual(window.sidebar.mode(), "platform")
            self.assertTrue(page.list_view.notice.isVisible())
            reason_text = " ".join(
                label.text() for label in page.list_view.notice.findChildren(QLabel)
            )
            self.assertIn("项目已归档", reason_text)

    def test_return_to_project_center_closes_scope_and_discards_pages(self) -> None:
        window = self._window()
        _activate_workspace(window, project_id="pid-return", name="待返回项目")
        window.navigate("task_center")
        _process(2)
        old_page = window.router.current_page()
        self.assertIsNotNone(old_page)
        old_page._draft_marker = "must-not-survive"  # noqa: SLF001
        self.assertEqual(window.sidebar.mode(), "project")
        self.assertTrue(window.topbar.search.isVisible())

        row = window.sidebar.nav_row("project_management")
        self.assertIsNotNone(row)
        row.activated.emit("project_management")
        _process(3)

        self.assertEqual(window.workspace.state, WorkspaceState.UNOPENED)
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertEqual(window.sidebar.mode(), "platform")
        self.assertFalse(window.topbar.search.isVisible())
        self.assertTrue(window.topbar.context_badge.isVisible())
        self.assertNotIn(old_page, window.router._pages.values())  # noqa: SLF001
        page = window.router.current_page()
        self.assertIsNot(page, old_page)
        self.assertFalse(hasattr(page, "_draft_marker"))
        self.assertEqual(window.notifications.items(), [])

        # navigate("project_management") 入口同样先关闭项目作用域。
        _activate_workspace(window, project_id="pid-return-2", name="再次返回项目")
        self.assertTrue(window.navigate("project_management"))
        _process(3)
        self.assertEqual(window.workspace.state, WorkspaceState.UNOPENED)
        self.assertEqual(window.sidebar.mode(), "platform")

    def test_invalidated_scope_returns_to_platform_and_shows_reason(self) -> None:
        window = self._window()
        _activate_workspace(window, project_id="pid-archive", name="将归档项目")
        self.assertEqual(window.sidebar.mode(), "project")

        window.workspace.invalidate(
            "项目已归档，先在项目中心恢复再重新打开",
            code=PROJECT_ARCHIVED,
        )
        _process(3)

        self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertEqual(window.sidebar.mode(), "platform")
        self.assertFalse(window.topbar.search.isVisible())
        self.assertTrue(window.topbar.context_badge.isVisible())
        page = window.router.current_page()
        assert isinstance(page, ProjectManagementPage)
        self.assertTrue(page.list_view.notice.isVisible())
        text = " ".join(label.text() for label in page.list_view.notice.findChildren(QLabel))
        self.assertIn("归档", text)

    def test_project_mode_chrome_navigation_groups_and_dashboard_scope(self) -> None:
        with (
            mock.patch.object(services.dashboard, "overview", return_value={}),
            mock.patch.object(services.knowledge, "scope_summary", return_value={}),
            mock.patch.object(services.task, "tasks", return_value=[]),
        ):
            window = self._window()
            _activate_workspace(window, project_id="pid-project", name="项目工作空间测试")

        self.assertEqual(window.sidebar.mode(), "project")
        self.assertEqual(
            window.sidebar.visible_nav_keys(),
            [item["key"] for group in PROJECT_NAV_GROUPS for item in group["items"]],
        )
        self.assertEqual(
            window.sidebar.group_titles(),
            ["项目工作空间", "安全业务", "AI 与知识", "平台管理"],
        )
        self.assertEqual(
            window.sidebar.nav_row("project_management").title(),
            "返回项目中心",
        )
        self.assertEqual(window.sidebar.project_name(), "项目工作空间测试")
        self.assertIn("已打开", window.sidebar.project_card.state_text())
        self.assertIn("切换项目", window.sidebar.project_card.state_text())
        self.assertTrue(window.topbar.search.isVisible())
        self.assertEqual(window.topbar.search._edit.placeholderText(), "在当前项目中搜索...")  # noqa: SLF001
        self.assertFalse(window.topbar.context_badge.isVisible())
        self.assertEqual(window.topbar.breadcrumb_text(), ("项目工作空间", "仪表盘"))
        page = window.router.current_page()
        assert isinstance(page, DashboardPage)
        self.assertEqual(page._scope_name.text(), "项目工作空间测试")  # noqa: SLF001
        self.assertIn("项目工作空间测试", page.scope_kicker.text())
        labels = [
            label.text()
            for label in window.findChildren(QLabel)
            if label.isVisible()
        ]
        self.assertFalse(any(text in {"未打开项目", "未打开"} for text in labels))

        with mock.patch.object(window.topbar, "show_project_menu") as menu:
            window.sidebar.project_card.clicked.emit()
            menu.assert_called_once()

    def test_dashboard_renders_real_data_and_updates_without_sample_numbers(self) -> None:
        first = {
            "overview": {
                "tasks": [
                    {"label": "运行中", "value": 4},
                    {"label": "等待中", "value": 2},
                    {"label": "已完成", "value": 7},
                    {"label": "失败", "value": 1},
                ],
                "security": [
                    {"label": "资产总数", "value": 146},
                    {"label": "漏洞总数", "value": 28},
                    {"label": "严重", "value": 4},
                    {"label": "高危", "value": 6},
                ],
            },
            "risk": {
                "total": 28,
                "segments": [
                    {"name": "严重", "severity": "critical", "value": 4},
                    {"name": "高危", "severity": "high", "value": 6},
                    {"name": "中危", "severity": "medium", "value": 12},
                    {"name": "低危", "severity": "low", "value": 6},
                    {"name": "信息", "severity": "info", "value": 0},
                ],
            },
        }
        second = {
            "overview": {
                "tasks": [
                    {"label": "运行中", "value": 9},
                    {"label": "等待中", "value": 1},
                    {"label": "已完成", "value": 3},
                    {"label": "失败", "value": 0},
                ],
                "security": [
                    {"label": "资产总数", "value": 12},
                    {"label": "漏洞总数", "value": 5},
                    {"label": "严重", "value": 1},
                    {"label": "高危", "value": 2},
                ],
            },
            "risk": {
                "total": 5,
                "segments": [
                    {"name": "严重", "severity": "critical", "value": 1},
                    {"name": "高危", "severity": "high", "value": 2},
                    {"name": "中危", "severity": "medium", "value": 2},
                    {"name": "低危", "severity": "low", "value": 0},
                    {"name": "信息", "severity": "info", "value": 0},
                ],
            },
        }
        tasks = [
            {
                "id": "t1",
                "name": "真实任务一",
                "type": "端口扫描",
                "source": "人工",
                "status": "运行中",
                "started": "今天 10:00",
            }
        ]
        backend.set_backend_ready(True)
        try:
            with (
                mock.patch.object(services.dashboard, "overview", return_value=first),
                mock.patch.object(
                    services.knowledge, "scope_summary",
                    return_value={"project_docs": 9, "selected_platform_docs": 3},
                ),
                mock.patch.object(services.task, "tasks", return_value=tasks),
            ):
                page = DashboardPage(None)
                page.resize(1200, 720)
                page.show()
                _process(3)
                self.assertEqual(
                    {key: card.value_label.text() for key, card in page._metric_cards.items()},
                    {"tasks": "4", "vulns": "28", "assets": "146", "knowledge": "9"},
                )
                self.assertIn("等待中 2", page._metric_cards["tasks"].hint_label.text())
                self.assertIn("严重 4", page._metric_cards["vulns"].hint_label.text())
                self.assertEqual(page._risk_stack.currentIndex(), 0)
                self.assertEqual(page._risk_footer_right.text(), "高危及以上占比 35.7%")
                self.assertFalse(page._tasks_empty.isVisible())
                titles = [
                    label.text() for label in page._task_rows_host.findChildren(QLabel)
                ]
                self.assertIn("真实任务一", titles)

                with (
                    mock.patch.object(services.dashboard, "overview", return_value=second),
                    mock.patch.object(
                        services.knowledge, "scope_summary",
                        return_value={"project_docs": 2, "selected_platform_docs": 1},
                    ),
                    mock.patch.object(services.task, "tasks", return_value=[]),
                ):
                    page.on_enter()
                    _process(2)
                    self.assertEqual(
                        {key: card.value_label.text() for key, card in page._metric_cards.items()},
                        {"tasks": "9", "vulns": "5", "assets": "12", "knowledge": "2"},
                    )
                    self.assertEqual(page._risk_footer_right.text(), "高危及以上占比 60.0%")
                    self.assertTrue(page._tasks_empty.isVisible())
                page.close()
        finally:
            backend.set_backend_ready(False)

    def test_two_windows_hold_independent_modes_and_projects(self) -> None:
        window_a = self._window()
        window_b = self._window()
        self.assertEqual(window_a.sidebar.mode(), "platform")
        self.assertEqual(window_b.sidebar.mode(), "platform")

        _activate_workspace(window_b, project_id="pid-b", name="项目B")
        self.assertEqual(window_a.sidebar.mode(), "platform")
        self.assertEqual(window_b.sidebar.mode(), "project")
        self.assertFalse(window_a.topbar.search.isVisible())
        self.assertTrue(window_b.topbar.search.isVisible())
        self.assertEqual(window_b.sidebar.project_name(), "项目B")

        _activate_workspace(window_a, project_id="pid-a", name="项目A")
        self.assertEqual(window_a.sidebar.project_name(), "项目A")
        self.assertEqual(window_b.sidebar.project_name(), "项目B")
        self.assertEqual(window_a.workspace.project_id, "pid-a")
        self.assertEqual(window_b.workspace.project_id, "pid-b")

        window_b.close_project()
        _process(2)
        self.assertEqual(window_b.sidebar.mode(), "platform")
        self.assertEqual(window_a.sidebar.mode(), "project")
        self.assertEqual(window_a.sidebar.project_name(), "项目A")
        self.assertEqual(window_a.workspace.project_id, "pid-a")


if __name__ == "__main__":
    unittest.main()
