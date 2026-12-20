"""P2 project-entry and window-workspace acceptance tests.

These tests use a real Go core process and headless PyQt windows. They verify
the desktop transport/workspace contract in addition to the Go core's P1
scope enforcement.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QTableView  # noqa: E402

from app.infrastructure import bootstrap  # noqa: E402
from app.infrastructure.providers import backend, reset_provider, set_provider  # noqa: E402
from app.infrastructure.providers.api_provider import ApiProvider  # noqa: E402
from app.infrastructure.rpc.client import (  # noqa: E402
    CoreClient,
    CoreRpcError,
    CoreUnavailable,
)
from app.infrastructure.rpc.endpoint import Endpoint  # noqa: E402
from app.infrastructure.rpc.gen.core.v1 import (  # noqa: E402
    event_pb2,
    project_pb2,
    task_pb2,
)
from app.infrastructure.rpc.scope import (  # noqa: E402
    PROJECT_SCOPE_CLOSED,
    RpcScope,
    SCOPE_ID_HEADER,
    WINDOW_ID_HEADER,
    current_scope,
)
from app.infrastructure.runtime_context import current_runtime, set_runtime  # noqa: E402
from app.services import services  # noqa: E402
from app.services.workspace import WorkspaceState  # noqa: E402
from app.ui.pages.ai_assistant import AIAssistantPage  # noqa: E402
from app.ui.pages.agents import AgentsPage  # noqa: E402
from app.ui.pages.placeholder import (  # noqa: E402
    CapabilityUnavailablePanel,
    UnavailableCapabilityPage,
)
from app.ui.pages.project_management.page import ProjectManagementPage  # noqa: E402
from app.ui.pages.registry import PLATFORM_PAGES, page_keys  # noqa: E402
from app.ui.pages.recon.dialogs import ReconTaskDialog  # noqa: E402
from app.ui.pages.skills import SkillsPage  # noqa: E402
from app.ui.pages.task_center.authorization_dialog import (  # noqa: E402
    AuthorizationBaselineDialog,
)
from app.ui.pages.task_center.execution_plan_dialog import (  # noqa: E402
    ExecutionPlanDialog,
)
from app.ui.pages.vuln_center.dialogs import VulnFormDialog, VulnScanDialog  # noqa: E402
from app.ui.pages.vuln_center.page import VulnCenterPage  # noqa: E402
from app.ui.pages.workflow import WorkflowPage  # noqa: E402
from app.ui.shell import MainWindow  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
_APP = QApplication.instance() or QApplication([])


class _CoreInstance:
    def __init__(self, binary: Path, data_root: Path):
        self.binary = binary
        self.data_root = data_root
        self.process: subprocess.Popen[bytes] | None = None
        self.endpoint: Endpoint | None = None
        self.token = ""

    def start(self) -> None:
        endpoint_file = self.data_root / "runtime" / "endpoint.json"
        try:
            endpoint_file.unlink()
        except FileNotFoundError:
            pass
        self.process = subprocess.Popen(
            [
                str(self.binary),
                "-data-root", str(self.data_root),
                "-migrations", str(ROOT / "migrations" / "sqlite"),
                "-listen", "127.0.0.1:0",
                "-ai-python", str(self.data_root / "missing-python"),
            ],
            cwd=str(ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("测试核心启动失败")
            if endpoint_file.exists():
                try:
                    payload = json.loads(endpoint_file.read_text(encoding="utf-8"))
                    self.endpoint = Endpoint(
                        address=str(payload["endpoint"]),
                        pid=str(payload.get("pid", "")),
                    )
                    self.token = (
                        self.data_root / "runtime" / "ipc_token"
                    ).read_text(encoding="utf-8").strip()
                    if self.endpoint.address and len(self.token) >= 32:
                        return
                except (OSError, ValueError, KeyError):
                    pass
            time.sleep(0.05)
        raise RuntimeError("等待测试核心端点超时")

    def client(self) -> CoreClient:
        assert self.endpoint is not None
        client = CoreClient(self.endpoint, self.token, timeout=5.0)
        client.open()
        return client

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class P2WorkspaceTestBase(unittest.TestCase):
    binary: Path
    _build_dir: tempfile.TemporaryDirectory[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls._build_dir = tempfile.TemporaryDirectory()
        cls.binary = Path(cls._build_dir.name) / "sagept-core-p2-test"
        subprocess.run(
            ["go", "build", "-o", str(cls.binary), "./cmd/sagept-core"],
            cwd=str(ROOT / "core"),
            check=True,
            timeout=120,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._build_dir.cleanup()

    def setUp(self) -> None:
        self._data_dir = tempfile.TemporaryDirectory()
        self.data_root = Path(self._data_dir.name)
        self.core = _CoreInstance(self.binary, self.data_root)
        self.core.start()
        self.base = self.core.client()
        self._old_bootstrap_client = bootstrap._client  # noqa: SLF001
        self._old_provider = None
        bootstrap._client = self.base  # noqa: SLF001
        backend.set_backend_ready(True)
        set_provider(ApiProvider(self.base))
        self.windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            try:
                window.close()
            except Exception:  # noqa: BLE001
                pass
        _APP.processEvents()
        # Qt 事件过滤会把当前窗口写进 ContextVar；测试收尾必须清掉，避免
        # 后续用例误以为「还有一个项目开着」。
        set_runtime(None, None)
        backend.set_backend_ready(False)
        reset_provider()
        bootstrap._client = self._old_bootstrap_client  # noqa: SLF001
        try:
            self.base.close()
        except Exception:  # noqa: BLE001
            pass
        self.core.stop()
        self._data_dir.cleanup()

    # ------------------------------------------------------------------
    def _project(self, name: str) -> project_pb2.Project:
        response = self.base.call(
            self.base.project.CreateProject,
            project_pb2.CreateProjectRequest(name=name, description=f"{name} desc"),
        )
        self.assertEqual(response.status.code, "", response.status.message)
        return response.project

    def _seed_task(
        self,
        project_id: str,
        target: str,
        idem_key: str,
        *,
        window_id: str = "seed-window",
    ) -> task_pb2.Task:
        opened = self.base.call(
            self.base.project.OpenProjectScope,
            project_pb2.OpenProjectScopeRequest(
                project_id=project_id, window_id=window_id
            ),
        )
        self.assertEqual(opened.status.code, "", opened.status.message)
        scope = RpcScope(
            scope_id=opened.scope.scope_id,
            window_id=window_id,
            project_id=opened.scope.project_id,
            generation=1,
        )
        try:
            baseline = self.base.call(
                self.base.task.CreateAuthorizationBaseline,
                task_pb2.CreateAuthorizationBaselineRequest(
                    allowed_actions=[
                        "initial", "manual_retry", "auto_retry",
                        "re_execute", "start",
                    ],
                    allowed_targets=["*"],
                    approval_required_risks=[],
                    budget_json="{}",
                ),
                scope=scope,
            )
            self.assertEqual(baseline.status.code, "", baseline.status.message)
            created = self.base.call(
                self.base.task.CreateTask,
                task_pb2.CreateTaskRequest(
                    type="port_scan",
                    tool="内置 portscan",
                    target=target,
                    ports=[80],
                    source="ui",
                    idem_key=idem_key,
                ),
                scope=scope,
            )
            self.assertEqual(created.status.code, "", created.status.message)
            return created.task
        finally:
            self.base.call(
                self.base.project.CloseProjectScope,
                project_pb2.CloseProjectScopeRequest(
                    scope_id=opened.scope.scope_id, window_id=window_id
                ),
            )

    def _window(self) -> MainWindow:
        window = MainWindow()
        window.show()
        _APP.processEvents()
        self.windows.append(window)
        return window

    def _configure_restarted_core(self, new_core: _CoreInstance, new_base: CoreClient) -> None:
        if self.core is not new_core:
            self.core.stop()
        self.core = new_core
        self.base.close()
        self.base = new_base
        bootstrap._client = new_base  # noqa: SLF001
        set_provider(ApiProvider(new_base))


class TestP2ProjectEntryAndTransport(P2WorkspaceTestBase):
    def test_start_entry_blocks_routes_and_has_no_business_content(self) -> None:
        window = self._window()

        self.assertEqual(window.workspace.state, WorkspaceState.UNOPENED)
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertIsInstance(window.router.current_page(), ProjectManagementPage)
        self.assertEqual(window.topbar.breadcrumb_text(), ("平台", "项目中心"))
        self.assertFalse(window.topbar.search.isVisible())
        self.assertTrue(window.topbar.context_badge.isVisible())
        self.assertEqual(window.sidebar.mode(), "platform")
        self.assertEqual(
            set(window.sidebar.visible_nav_keys()),
            {"project_management", "tools", "preferences"},
        )
        for business_key in (
            "dashboard", "ai_assistant", "workflow", "task_center",
            "recon", "asset_center", "vuln_center",
            "knowledge", "skills", "agents",
        ):
            self.assertNotIn(business_key, window.sidebar._rows)

        self.assertIsNone(window.router.page("task_center"))
        for page_key in sorted(set(page_keys()) - PLATFORM_PAGES):
            self.assertFalse(window.navigate(page_key), page_key)
            self.assertIsNone(window.router.page(page_key), page_key)
        self.assertEqual(window.router.current_page_key(), "project_management")

        self.assertTrue(window.navigate("settings"))
        _APP.processEvents()
        self.assertEqual(window.router.current_page_key(), "settings")

        page = window.router.page("project_management")
        assert isinstance(page, ProjectManagementPage)
        self.assertTrue(page.list_view.is_zero_state())
        self.assertEqual(page.list_view.page_title(), "项目中心")
        self.assertEqual(page.list_view.findChildren(QTableView), [])
        self.assertEqual(page.list_view.empty_guide.create_button.text(), "新建第一个项目")
        self.assertFalse(any(
            button.text() == "新建项目" and button.isVisible()
            for button in page.list_view.findChildren(QPushButton)
        ))

    def test_open_scope_transport_platform_metadata_and_forged_project_rejected(self) -> None:
        project_a = self._project("P2 项目 A")
        project_b = self._project("P2 项目 B")
        sentinel_a = self._seed_task(project_a.id, "a.p2.example", "a-task")
        task_b = self._seed_task(project_b.id, "b.p2.example", "b-task")

        window = self._window()
        self.assertTrue(window.open_project(project_a.id, project_a.name))
        _APP.processEvents()
        self.assertEqual(window.workspace.state, WorkspaceState.OPEN)
        self.assertEqual(window.workspace.project_id, project_a.id)
        self.assertTrue(window.workspace.scope_id)
        self.assertEqual(window.sidebar.project_name(), project_a.name)
        self.assertIn("task_center", window.sidebar.visible_nav_keys())
        self.assertTrue(window.topbar.search.isVisible())
        self.assertIn(window.router.current_page_key(), {"dashboard", "task_center"})

        with window.workspace.bind():
            scope = current_scope()
            assert scope is not None
            project_metadata = self.base.metadata_for(
                self.base.task.ListTasks, scope=scope
            )
            platform_metadata = self.base.metadata_for(
                self.base.project.ListProjects, scope=scope
            )
            headers = dict(project_metadata)
            self.assertEqual(headers[SCOPE_ID_HEADER], scope.scope_id)
            self.assertEqual(headers[WINDOW_ID_HEADER], window.workspace.window_id)
            self.assertNotIn(SCOPE_ID_HEADER, dict(platform_metadata))
            self.assertNotIn(WINDOW_ID_HEADER, dict(platform_metadata))

            rows = services.task.tasks()
            values = {row["id"]: row for row in rows}
            self.assertIn(sentinel_a.id, values)
            self.assertEqual(len(values), 1)
            # A platform call issued while a scope is active must omit scope
            # headers, otherwise P1's interceptor rejects it.
            directory = services.project.list()
            self.assertEqual({row["id"] for row in directory}, {project_a.id, project_b.id})

            client = window.workspace.current_rpc_client()
            assert client is not None
            # P5：项目业务请求已无 project_id 选择器（不能再伪造别的项目 ID）。
            self.assertFalse(hasattr(task_pb2.ListTasksRequest(), "project_id"))
            with self.assertRaises(ValueError):
                task_pb2.ListTasksRequest(project_id=project_b.id)
            # 伪造/不存在的作用域仍被核心统一拒绝。
            forged_scope = RpcScope(
                scope_id="forged-scope", window_id=window.workspace.window_id,
                project_id=project_b.id, generation=1,
            )
            with self.assertRaises(CoreRpcError) as caught:
                self.base.call(
                    self.base.task.ListTasks,
                    task_pb2.ListTasksRequest(),
                    scope=forged_scope,
                )
            self.assertEqual(caught.exception.reason, PROJECT_SCOPE_CLOSED)

        # The display name is never used to resolve an identity: even a stale
        # name for A opens B because the core's returned project_id wins.
        self.assertTrue(window.open_project(project_b.id, project_a.name))
        self.assertEqual(window.workspace.project_id, project_b.id)
        self.assertEqual(window.sidebar.project_name(), project_a.name)
        with window.workspace.bind():
            self.assertEqual([row["id"] for row in services.task.tasks()], [task_b.id])

    def test_transport_classification_fails_closed_without_scope(self) -> None:
        scope = RpcScope(
            scope_id="opaque-scope",
            window_id="window-1",
            project_id="project-a",
            generation=3,
        )
        project_headers = dict(
            self.base.metadata_for(self.base.task.ListTasks, scope=scope)
        )
        self.assertEqual(project_headers[SCOPE_ID_HEADER], "opaque-scope")
        self.assertEqual(project_headers[WINDOW_ID_HEADER], "window-1")
        for platform_method in (
            self.base.project.ListProjects,
            self.base.system.HealthCheck,
            self.base.knowledge.ListPayloadItems,
            self.base.knowledge.ListPlatformKnowledge,
            self.base.skill.ImportPresetSkills,
        ):
            metadata = dict(self.base.metadata_for(platform_method, scope=scope))
            self.assertNotIn(SCOPE_ID_HEADER, metadata)
            self.assertNotIn(WINDOW_ID_HEADER, metadata)

        with self.assertRaises(CoreRpcError) as caught:
            self.base.metadata_for(self.base.task.ListTasks, scope=None)
        self.assertEqual(caught.exception.reason, "PROJECT_SCOPE_REQUIRED")

        with self.assertRaises(CoreRpcError) as unclassified:
            self.base.metadata_for(SimpleNamespace(_method=b"/core.v1.UnknownService/X"))
        self.assertEqual(unclassified.exception.reason, "METHOD_ACCESS_UNCLASSIFIED")


class TestP2WindowLifecycle(P2WorkspaceTestBase):
    def test_close_and_switch_do_not_cancel_started_core_task(self) -> None:
        project = self._project("后台任务项目")
        other_project = self._project("切换后的其他项目")
        task = self._seed_task(project.id, "127.0.0.1", "background-task")
        # Force a quick local connection attempt; the individual task is
        # deliberately managed by core once dispatched.
        project_window = self._window()
        self.assertTrue(project_window.open_project(project.id, project.name))
        with project_window.workspace.bind():
            client = project_window.workspace.current_rpc_client()
            assert client is not None
            started = client.call(
                client.task.StartTask,
                task_pb2.StartTaskRequest(id=task.id),
            )
            self.assertEqual(started.status.code, "", started.status.message)

        # Switching revokes the window's A scope; the task already dispatched
        # by core remains a single task attempt that may finish in A.
        self.assertTrue(
            project_window.open_project(other_project.id, other_project.name)
        )
        self.assertEqual(project_window.workspace.project_id, other_project.id)
        project_window.close()
        _APP.processEvents()
        self.assertEqual(project_window.workspace.state, WorkspaceState.UNOPENED)

        observer = self._window()
        self.assertTrue(observer.open_project(project.id, project.name))
        deadline = time.monotonic() + 6.0
        final_status = ""
        while time.monotonic() < deadline:
            with observer.workspace.bind():
                client = observer.workspace.current_rpc_client()
                assert client is not None
                polled = client.call(
                    client.task.GetTask,
                    task_pb2.GetTaskRequest(id=task.id),
                )
                final_status = polled.task.status
            if final_status in {"succeeded", "failed", "interrupted"}:
                break
            time.sleep(0.15)
        self.assertIn(final_status, {"succeeded", "failed"})
        self.assertNotEqual(final_status, "cancelled")

    def test_switch_cancels_old_window_work_and_discards_late_results(self) -> None:
        project_a = self._project("切换项目 A")
        project_b = self._project("切换项目 B")
        task_a = self._seed_task(project_a.id, "a.switch.example", "switch-a")
        task_b = self._seed_task(project_b.id, "b.switch.example", "switch-b")

        window = self._window()
        self.assertTrue(window.open_project(project_a.id, project_a.name))
        _APP.processEvents()
        self.assertTrue(window.navigate("task_center"))
        _APP.processEvents()

        old_page = window.router.current_page()
        old_scope_id = window.workspace.scope_id
        old_window_id = window.workspace.window_id
        old_bridge = window._event_bridge  # noqa: SLF001
        old_client = window.workspace.current_rpc_client()
        assert old_client is not None
        old_stream = old_client.watch(
            old_client.event.SubscribeEvents,
            event_pb2.SubscribeEventsRequest(),
        )
        stream_ended: dict[str, object] = {}

        def _consume_old_stream() -> None:
            try:
                for event in old_stream:
                    event_project = str(getattr(event, "project_id", "") or "")
                    if event_project and event_project != project_a.id:
                        stream_ended["leak"] = event_project
            except Exception as exc:  # noqa: BLE001 - cancellation is the assertion
                stream_ended["error"] = type(exc).__name__
            finally:
                stream_ended["ended"] = True

        stream_thread = threading.Thread(target=_consume_old_stream, daemon=True)
        stream_thread.start()
        time.sleep(0.08)
        with window.workspace.bind():
            old_provider = current_runtime().provider
        self.assertIsNotNone(old_bridge)

        # Seed a notification in A; switching must clear it.
        window.notifications.set_project(project_a.id)
        with mock.patch("app.ui.notifications.prefs.notify_enabled", return_value=True):
            window.notifications.feed(SimpleNamespace(
                event_id="notify-a",
                type="task_failed",
                project_id=project_a.id,
                task_id=task_a.id,
                timestamp_utc="2026-12-18T00:00:00Z",
                payload='{"status":"failed"}',
            ))
        self.assertEqual(len(window.notifications.items()), 1)

        # A unary response that arrives after the generation changes must be
        # rejected by the window RPC façade, not handed to the new workspace.
        late_started = threading.Event()
        late_release = threading.Event()
        late_outcome: dict[str, object] = {}

        def _blocking_core_call(_method, _request, **_kwargs):
            late_started.set()
            late_release.wait(2.0)
            return SimpleNamespace(tasks=[], page=SimpleNamespace(next_cursor=""))

        def _late_call() -> None:
            try:
                old_client.call(old_client.task.ListTasks, task_pb2.ListTasksRequest())
            except Exception as exc:  # noqa: BLE001 - assertion below checks type
                late_outcome["error"] = exc

        with mock.patch.object(
            old_client._client, "call", side_effect=_blocking_core_call  # noqa: SLF001
        ):
            late_thread = threading.Thread(target=_late_call, daemon=True)
            late_thread.start()
            self.assertTrue(late_started.wait(1.0))
            self.assertTrue(window.open_project(project_b.id, project_b.name))
            _APP.processEvents()
            late_release.set()
            late_thread.join(timeout=2.0)
        self.assertFalse(late_thread.is_alive())
        self.assertIsInstance(late_outcome.get("error"), CoreUnavailable)

        self.assertEqual(window.workspace.project_id, project_b.id)
        self.assertTrue(window.workspace.scope_id)
        self.assertNotEqual(window.workspace.scope_id, old_scope_id)
        self.assertNotIn(old_page, window.router._pages.values())  # noqa: SLF001
        self.assertEqual(window.notifications.items(), [])
        self.assertIsNot(window._event_bridge, old_bridge)  # noqa: SLF001
        self.assertIsNone(old_bridge._client_provider())  # noqa: SLF001
        self.assertTrue(old_bridge._stop.is_set())  # noqa: SLF001
        stream_thread.join(timeout=2.0)
        self.assertFalse(stream_thread.is_alive(), "旧项目事件流必须在切换时取消")
        self.assertTrue(stream_ended.get("ended"))
        self.assertNotIn("leak", stream_ended)

        # Old window client is generation-stale and rejects requests locally.
        with self.assertRaises(CoreUnavailable):
            old_client.call(old_client.task.ListTasks, task_pb2.ListTasksRequest())
        if old_provider is not None:
            stale = old_provider.tasks_page()
            self.assertEqual(stale.get("items"), [])
            self.assertNotIn(task_a.id, str(stale))

        # Core also rejects the old scope on a fresh channel.
        old_scope = RpcScope(
            scope_id=old_scope_id,
            window_id=old_window_id,
            project_id=project_a.id,
            generation=1,
        )
        with self.assertRaises(CoreRpcError) as caught:
            self.base.call(
                self.base.task.ListTasks, task_pb2.ListTasksRequest(), scope=old_scope
            )
        self.assertIn(
            caught.exception.reason,
            {PROJECT_SCOPE_CLOSED, "PROJECT_SCOPE_REQUIRED"},
        )

        # Late A event must not enter B's notifications or page data.
        window._on_project_event(SimpleNamespace(  # noqa: SLF001
            event_id="late-a",
            type="task_status_changed",
            project_id=project_a.id,
            task_id=task_a.id,
            timestamp_utc="2026-12-18T00:00:01Z",
            payload='{"status":"succeeded"}',
        ))
        self.assertEqual(window.notifications.items(), [])
        with window.workspace.bind():
            b_rows = services.task.tasks()
        self.assertEqual([row["id"] for row in b_rows], [task_b.id])
        self.assertNotIn(task_a.id, [row["id"] for row in b_rows])

    def test_two_windows_are_independent_when_one_closes(self) -> None:
        project_a = self._project("多窗口 A")
        project_b = self._project("多窗口 B")
        task_a = self._seed_task(project_a.id, "a.multi.example", "multi-a")
        task_b = self._seed_task(project_b.id, "b.multi.example", "multi-b")

        window_a = self._window()
        window_b = self._window()
        self.assertTrue(window_a.open_project(project_a.id, project_a.name))
        self.assertTrue(window_b.open_project(project_b.id, project_b.name))
        _APP.processEvents()

        self.assertEqual(window_a.workspace.project_id, project_a.id)
        self.assertEqual(window_b.workspace.project_id, project_b.id)
        self.assertNotEqual(window_a.workspace.window_id, window_b.workspace.window_id)
        self.assertNotEqual(window_a.workspace.scope_id, window_b.workspace.scope_id)

        with window_a.workspace.bind():
            self.assertEqual([r["id"] for r in services.task.tasks()], [task_a.id])
        with window_b.workspace.bind():
            self.assertEqual([r["id"] for r in services.task.tasks()], [task_b.id])

        window_a.close_project()
        _APP.processEvents()
        self.assertEqual(window_a.workspace.state, WorkspaceState.UNOPENED)
        self.assertEqual(window_a.router.current_page_key(), "project_management")
        self.assertEqual(window_b.workspace.state, WorkspaceState.OPEN)
        self.assertEqual(window_b.workspace.project_id, project_b.id)
        with window_b.workspace.bind():
            self.assertEqual([r["id"] for r in services.task.tasks()], [task_b.id])

    def test_failed_switch_closes_old_scope_and_exposes_no_old_content(self) -> None:
        project_a = self._project("切换源项目 A")
        project_b = self._project("归档目标 B")
        self._seed_task(project_a.id, "a.fail-switch.example", "fail-switch-a")
        self.base.call(
            self.base.project.ArchiveProject,
            project_pb2.ArchiveProjectRequest(id=project_b.id),
        )

        window = self._window()
        self.assertTrue(window.open_project(project_a.id, project_a.name))
        _APP.processEvents()
        self.assertTrue(window.navigate("task_center"))
        _APP.processEvents()
        old_page = window.router.current_page()
        old_scope_id = window.workspace.scope_id
        old_window_id = window.workspace.window_id

        self.assertFalse(window.switch_project(project_b.id, project_b.name))
        _APP.processEvents()

        self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
        self.assertEqual(window.workspace.project_id, "")
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertNotIn(old_page, window.router._pages.values())  # noqa: SLF001
        self.assertEqual(window.sidebar.mode(), "platform")
        self.assertNotIn("task_center", window.sidebar.visible_nav_keys())
        self.assertIn("归档", window.workspace.snapshot().reason)
        self.assertEqual(window.notifications.items(), [])

        old_scope = RpcScope(
            scope_id=old_scope_id,
            window_id=old_window_id,
            project_id=project_a.id,
            generation=1,
        )
        with self.assertRaises(CoreRpcError) as caught:
            self.base.call(
                self.base.task.ListTasks, task_pb2.ListTasksRequest(), scope=old_scope
            )
        self.assertEqual(caught.exception.reason, PROJECT_SCOPE_CLOSED)

    def test_archive_invalidates_all_windows_and_restore_needs_reopen(self) -> None:
        project = self._project("归档作用域项目")
        window_1 = self._window()
        window_2 = self._window()
        self.assertTrue(window_1.open_project(project.id, project.name))
        self.assertTrue(window_2.open_project(project.id, project.name))
        _APP.processEvents()

        archive_window = self._window()
        page = archive_window.router.current_page()
        assert isinstance(page, ProjectManagementPage)
        with mock.patch.object(page, "_confirm", return_value=True):
            page.archive_project(project.id)
        _APP.processEvents()

        for window in (window_1, window_2):
            self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
            self.assertEqual(window.router.current_page_key(), "project_management")
            self.assertEqual(window.sidebar.mode(), "platform")
            self.assertNotIn("task_center", window.sidebar.visible_nav_keys())
            self.assertIn("归档", window.workspace.snapshot().reason)

        # Restore does not silently reopen an invalidated window.
        restored = self.base.call(
            self.base.project.UpdateProject,
            project_pb2.UpdateProjectRequest(id=project.id, status="active"),
        )
        self.assertEqual(restored.status.code, "", restored.status.message)
        self.assertEqual(window_1.workspace.state, WorkspaceState.INVALID)
        self.assertTrue(window_1.open_project(project.id, project.name))
        self.assertEqual(window_1.workspace.state, WorkspaceState.OPEN)
        self.assertEqual(window_2.workspace.state, WorkspaceState.INVALID)

    def test_core_archive_event_invalidates_every_window_via_event_stream(self) -> None:
        project = self._project("跨窗口归档事件项目")
        window_1 = self._window()
        window_2 = self._window()
        self.assertTrue(window_1.open_project(project.id, project.name))
        self.assertTrue(window_2.open_project(project.id, project.name))

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            _APP.processEvents()
            bridges = [
                getattr(window._event_bridge, "_current", None)  # noqa: SLF001
                for window in (window_1, window_2)
            ]
            if all(bridge is not None for bridge in bridges):
                break
            time.sleep(0.03)
        self.assertTrue(all(
            getattr(window._event_bridge, "_current", None) is not None  # noqa: SLF001
            for window in (window_1, window_2)
        ))

        archived = self.base.call(
            self.base.project.ArchiveProject,
            project_pb2.ArchiveProjectRequest(id=project.id),
        )
        self.assertEqual(archived.status.code, "", archived.status.message)

        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            _APP.processEvents()
            if all(
                window.workspace.state == WorkspaceState.INVALID
                for window in (window_1, window_2)
            ):
                break
            time.sleep(0.03)

        for window in (window_1, window_2):
            self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
            self.assertEqual(window.router.current_page_key(), "project_management")
            self.assertIn("归档", window.workspace.snapshot().reason)

        restored = self.base.call(
            self.base.project.UpdateProject,
            project_pb2.UpdateProjectRequest(id=project.id, status="active"),
        )
        self.assertEqual(restored.status.code, "", restored.status.message)
        _APP.processEvents()
        self.assertEqual(window_1.workspace.state, WorkspaceState.INVALID)
        self.assertEqual(window_2.workspace.state, WorkspaceState.INVALID)

    def test_core_restart_and_revoked_scope_invalidate_without_auto_reopen(self) -> None:
        project = self._project("核心重启项目")
        self._seed_task(project.id, "restart.example", "restart-task")
        window = self._window()
        self.assertTrue(window.open_project(project.id, project.name))
        _APP.processEvents()
        old_scope_id = window.workspace.scope_id
        old_window_id = window.workspace.window_id

        # Stop the old event bridge to isolate the renewal/restart path.
        window._stop_project_event_bridge()  # noqa: SLF001
        new_root = self.data_root
        self.core.stop()
        new_core = _CoreInstance(self.binary, new_root)
        new_core.start()
        new_base = new_core.client()
        self._configure_restarted_core(new_core, new_base)

        old_scope = RpcScope(
            scope_id=old_scope_id,
            window_id=old_window_id,
            project_id=project.id,
            generation=1,
        )
        with self.assertRaises(CoreRpcError) as caught:
            self.base.call(
                self.base.task.ListTasks, task_pb2.ListTasksRequest(), scope=old_scope
            )
        self.assertEqual(caught.exception.reason, PROJECT_SCOPE_CLOSED)

        self.assertFalse(window.workspace.renew_now())
        _APP.processEvents()
        self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
        self.assertEqual(window.router.current_page_key(), "project_management")
        self.assertTrue(window.workspace.snapshot().reason)

        # Explicitly reopen obtains a fresh scope from the restarted core.
        self.assertTrue(window.open_project(project.id, project.name))
        self.assertNotEqual(window.workspace.scope_id, old_scope_id)

        # External revocation (the same core path used by expiry/archive) also
        # invalidates the window on renewal.
        current_scope_id = window.workspace.scope_id
        self.base.call(
            self.base.project.CloseProjectScope,
            project_pb2.CloseProjectScopeRequest(
                scope_id=current_scope_id, window_id=window.workspace.window_id
            ),
        )
        self.assertFalse(window.workspace.renew_now())
        _APP.processEvents()
        self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
        self.assertEqual(window.router.current_page_key(), "project_management")

        # Explicit event-stream loss also returns to entry with a real reason.
        self.assertTrue(window.open_project(project.id, project.name))
        window.workspace.handle_core_stream_loss()
        _APP.processEvents()
        self.assertEqual(window.workspace.state, WorkspaceState.INVALID)
        self.assertIn("事件流", window.workspace.snapshot().reason)


class TestP2FormAndPlatformBoundaries(P2WorkspaceTestBase):
    def test_forms_lists_inherit_scope_and_have_no_project_selectors(self) -> None:
        project_a = self._project("当前项目 A")
        project_b = self._project("其他项目 B")
        task_a = self._seed_task(project_a.id, "forms-a.example", "forms-a")
        window = self._window()
        self.assertTrue(window.open_project(project_a.id, project_a.name))
        _APP.processEvents()

        self.assertTrue(window.navigate("task_center"))
        _APP.processEvents()
        task_list = window.router.current_page().task_list
        self.assertIsNone(task_list.toolbar.select("project"))
        self.assertNotIn("project", [key for key, _ in task_list._filters])  # noqa: SLF001
        # A real button click must activate this window's runtime binding; a
        # UI-triggered service call still reaches the scoped core query.
        captured: dict[str, object] = {}
        probe = QPushButton("scope-probe", window)
        probe.setGeometry(0, 0, 120, 32)
        probe.show()
        _APP.processEvents()

        def _on_probe_clicked() -> None:
            binding = current_runtime()
            captured["project_id"] = binding.project_id if binding else ""
            captured["rows"] = [row["id"] for row in services.task.tasks()]

        probe.clicked.connect(_on_probe_clicked)
        QTest.mouseClick(probe, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        self.assertEqual(captured, {
            "project_id": project_a.id,
            "rows": [task_a.id],
        })
        with window.workspace.bind():
            rows = services.task.tasks()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["project"], project_a.name)
        self.assertNotIn(project_b.name, str(rows))

        self.assertTrue(window.navigate("asset_center"))
        _APP.processEvents()
        asset_list = window.router.current_page().ledger_view
        self.assertIsNone(asset_list.toolbar.select("project"))
        self.assertNotIn("project", [key for key, _ in asset_list._filters])  # noqa: SLF001

        self.assertTrue(window.navigate("vuln_center"))
        _APP.processEvents()
        vuln_list = window.router.current_page().list_view
        self.assertIsNone(vuln_list.toolbar.select("project"))
        self.assertNotIn("project", [key for key, _ in vuln_list._filters])  # noqa: SLF001

        self.assertTrue(window.navigate("recon"))
        _APP.processEvents()
        recon_page = window.router.current_page()
        for list_view in (recon_page.tasks_view, recon_page.results_view):
            self.assertIsNone(list_view.toolbar.select("project"))
            self.assertNotIn(
                "project", [key for key, _ in list_view._filters]  # noqa: SLF001
            )

        with window.workspace.bind():
            recon = ReconTaskDialog(window)
            self.assertFalse(hasattr(recon, "project_select"))
            self.assertEqual(recon.project_label.text(), project_a.name)
            self.assertEqual(recon.values()["project_id"], project_a.id)
            self.assertNotIn("全部项目", recon.values())
            recon.close()

            vuln_form = VulnFormDialog(window)
            self.assertFalse(hasattr(vuln_form, "project_select"))
            self.assertEqual(vuln_form.project_label.text(), project_a.name)
            self.assertEqual(vuln_form.values()["project_name"], project_a.name)
            vuln_form.close()

            vuln_scan = VulnScanDialog(window)
            self.assertFalse(hasattr(vuln_scan, "project_select"))
            self.assertEqual(vuln_scan.project_label.text(), project_a.name)
            vuln_scan.close()

            auth = AuthorizationBaselineDialog(window)
            self.assertFalse(hasattr(auth, "project_select"))
            self.assertEqual(auth.project_label.text(), project_a.name)
            auth.close()

            plan = ExecutionPlanDialog(window)
            self.assertFalse(hasattr(plan, "project_select"))
            self.assertEqual(plan.project_label.text(), project_a.name)
            plan.close()

        # Platform settings do not query or show project-private audit data.
        log_view = None
        with mock.patch.object(
            services.setting,
            "audit_log",
            side_effect=AssertionError("platform settings must not query project audit"),
        ):
            self.assertTrue(window.navigate("settings", tab=2))
            _APP.processEvents()
            settings_page = window.router.current_page()
            log_view = settings_page.log_view
            log_view.on_enter()
        self.assertEqual(
            log_view._audit_empty._title_label.text(),  # noqa: SLF001
            "项目操作记录不在此处展示",
        )
        self.assertNotIn("全部项目", str(log_view._audit_options))

    def test_p1_closed_capabilities_render_explicit_unavailable_state(self) -> None:
        project = self._project("能力边界项目")
        window = self._window()
        self.assertTrue(window.open_project(project.id, project.name))
        _APP.processEvents()

        expected_pages = {
            "ai_assistant": AIAssistantPage,
            "workflow": WorkflowPage,
            "agents": AgentsPage,
            "skills": SkillsPage,
        }
        for page_key, expected in expected_pages.items():
            self.assertTrue(window.navigate(page_key))
            _APP.processEvents()
            page = window.router.current_page()
            self.assertIsInstance(page, expected, page_key)
        self.assertTrue(window.navigate("knowledge"))
        _APP.processEvents()
        # P4 全链路接通后知识页恢复；它必须是项目作用域页面，而不是平台页。
        self.assertNotIsInstance(window.router.current_page(), UnavailableCapabilityPage)
        self.assertEqual(window.router.current_page().page_key, "knowledge")

        self.assertTrue(window.navigate("vuln_center"))
        _APP.processEvents()
        vuln_page = window.router.current_page()
        self.assertIsInstance(vuln_page, VulnCenterPage)
        self.assertIsInstance(vuln_page.poc_view, CapabilityUnavailablePanel)
        self.assertIn(
            "当前不可用",
            " ".join(label.text() for label in vuln_page.poc_view.findChildren(QLabel)),
        )

        self.assertTrue(window.navigate("recon", tab=2))
        _APP.processEvents()
        recon_page = window.router.current_page()
        self.assertIsInstance(recon_page.composite_view, CapabilityUnavailablePanel)
        self.assertIn(
            "P1 已关闭其项目作用域入口",
            " ".join(
                label.text()
                for label in recon_page.composite_view.findChildren(QLabel)
            ),
        )

        with mock.patch.object(
            services.tool,
            "mcp_recent",
            side_effect=AssertionError("platform MCP page must not read project audit"),
        ):
            self.assertTrue(window.navigate("tools", tab=2))
            _APP.processEvents()
            tools_page = window.router.current_page()
            self.assertIn(
                "外部 MCP 不接收项目名称或 ID",
                " ".join(
                    label.text() for label in tools_page.mcp_view.findChildren(QLabel)
                ),
            )
            self.assertEqual(
                tools_page.mcp_view.access_main.text(),
                "外部 MCP 调用记录随项目作用域隔离",
            )


class TestP3AIWorkerScope(P2WorkspaceTestBase):
    def test_chat_worker_captures_scope_and_drops_late_result_after_switch(self) -> None:
        project_a = self._project("P3 对话后台 A")
        project_b = self._project("P3 对话后台 B")
        window = self._window()
        self.assertTrue(window.open_project(project_a.id, project_a.name))
        self.assertTrue(window.navigate("ai_assistant"))
        _APP.processEvents()
        old_page = window.router.current_page()
        self.assertIsInstance(old_page, AIAssistantPage)
        chat = old_page.chat_view

        started = threading.Event()
        release = threading.Event()
        captured: dict[str, object] = {}
        sentinel = "A-LATE-SENTINEL"

        def fake_send(
            session_id: str,
            content: str,
            *,
            on_chunk,
            on_note,
            on_thinking,
            channel_id: str = "",
        ):
            runtime = current_runtime()
            scope = current_scope()
            captured["project_id"] = getattr(runtime, "project_id", "")
            captured["scope_project"] = getattr(scope, "project_id", "")
            captured["thread"] = threading.current_thread().name
            started.set()
            release.wait(2.0)
            on_chunk(sentinel)
            return {
                "text": sentinel,
                "finish_reason": "stop",
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated": False,
                "model": "fake",
                "thinking": "",
                "tool_calls": [],
                "iterations": 1,
            }

        with mock.patch.object(services.chat, "send", side_effect=fake_send):
            with window.workspace.bind():
                chat._on_submit("只应发给 A")  # noqa: SLF001
            self.assertTrue(started.wait(1.0), "后台对话线程没有启动")
            self.assertTrue(window.open_project(project_b.id, project_b.name))
            _APP.processEvents()
            release.set()
            time.sleep(0.15)
            _APP.processEvents()

        self.assertEqual(
            captured,
            {
                "project_id": project_a.id,
                "scope_project": project_a.id,
                "thread": "ai-chat-send",
            },
        )
        self.assertNotIn(sentinel, str(chat._rendered))  # noqa: SLF001
        self.assertTrue(window.navigate("ai_assistant"))
        _APP.processEvents()
        new_page = window.router.current_page()
        self.assertIsNot(new_page, old_page)
        visible = " ".join(label.text() for label in new_page.findChildren(QLabel))
        self.assertNotIn(sentinel, visible)


if __name__ == "__main__":
    unittest.main()
