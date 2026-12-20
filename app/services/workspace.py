"""Per-window project workspace lifecycle and core-issued scope ownership.

This module deliberately has no process-wide "current project".  Each
``WorkspaceController`` belongs to one desktop window, owns at most one active
core scope, and creates a dedicated RPC channel for the active generation.
Closing or switching that window closes its channel (cancelling all in-flight
requests/streams) before revoking the core scope.
"""

from __future__ import annotations

import logging
import threading
import uuid
import weakref
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Iterator

from ..infrastructure.runtime_context import RuntimeBinding, bind_runtime, set_runtime
from ..infrastructure.rpc.client import CoreClient, CoreUnavailable
from ..infrastructure.rpc.gen.core.v1 import common_pb2, project_pb2
from ..infrastructure.rpc.scope import (
    ISOLATION_MIGRATION_REQUIRED,
    PROJECT_ARCHIVED,
    PROJECT_SCOPE_CLOSED,
    PROJECT_SCOPE_REQUIRED,
    RpcScope,
    is_scope_lost_reason,
)
from ..infrastructure.rpc.window_client import WindowRpcClient
from .base import Signal

_LOG = logging.getLogger(__name__)


class WorkspaceState(str, Enum):
    UNOPENED = "unopened"
    OPENING = "opening"
    OPEN = "open"
    CLOSING = "closing"
    INVALID = "invalid"


STATE_LABELS: dict[WorkspaceState, str] = {
    WorkspaceState.UNOPENED: "未打开",
    WorkspaceState.OPENING: "正在打开",
    WorkspaceState.OPEN: "已打开",
    WorkspaceState.CLOSING: "正在关闭",
    WorkspaceState.INVALID: "已失效",
}


@dataclass(frozen=True)
class WorkspaceSnapshot:
    state: WorkspaceState
    state_label: str
    window_id: str
    generation: int
    project_id: str = ""
    project_name: str = ""
    scope_id: str = ""
    expires_at: datetime | None = None
    reason: str = ""
    reason_code: str = ""

    @property
    def is_open(self) -> bool:
        return self.state == WorkspaceState.OPEN and bool(
            self.scope_id and self.project_id
        )


@dataclass(frozen=True)
class OpenResult:
    ok: bool
    message: str
    code: str
    snapshot: WorkspaceSnapshot


@dataclass
class _WindowGeneration:
    generation: int
    scope: RpcScope
    core_client: CoreClient
    rpc_client: WindowRpcClient
    provider: Any
    commands: Any
    project_name: str
    expires_at: datetime | None


_registry_lock = threading.Lock()
_registry: "weakref.WeakSet[WorkspaceController]" = weakref.WeakSet()


def _parse_utc(value: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


class WorkspaceController:
    """One desktop window's project state machine."""

    def __init__(
        self,
        *,
        client_provider: Callable[[], CoreClient | None] | None = None,
        client_factory: Callable[[CoreClient], CoreClient] | None = None,
        window_id: str | None = None,
    ) -> None:
        # Per-window signals: a state change in one window must never notify
        # another window's chrome/bridge lifecycle.
        self.stateChanged = Signal()
        self.projectChanged = Signal()
        self.window_id = (window_id or uuid.uuid4().hex).strip()
        self._client_provider = client_provider or self._default_client
        self._client_factory = client_factory or self._default_fork
        self._lock = threading.RLock()
        self._operation_lock = threading.RLock()
        self._state = WorkspaceState.UNOPENED
        self._generation = 0
        self._active: _WindowGeneration | None = None
        self._project_id = ""
        self._project_name = ""
        self._last_project_id = ""
        self._scope_id = ""
        self._expires_at: datetime | None = None
        self._reason = ""
        self._reason_code = ""
        self._before_transition: (
            Callable[[str, str, int], None] | None
        ) = None
        with _registry_lock:
            _registry.add(self)

    # ------------------------------------------------------------------
    # Registry / callbacks
    # ------------------------------------------------------------------
    @staticmethod
    def _default_client() -> CoreClient | None:
        from ..infrastructure import bootstrap

        return bootstrap.active_client()

    @staticmethod
    def _default_fork(client: CoreClient) -> CoreClient:
        fork = getattr(client, "fork", None)
        if callable(fork):
            return fork()
        fresh = CoreClient(client.endpoint, client._token)  # noqa: SLF001
        fresh.open()
        return fresh

    def set_before_transition(
        self, callback: Callable[[str, str, int], None] | None
    ) -> None:
        """Install UI cleanup invoked before cancelling/closing the old scope."""

        self._before_transition = callback

    def _notify_before_transition(self, code: str, reason: str, generation: int) -> None:
        callback = self._before_transition
        if callback is None:
            return
        try:
            callback(code, reason, generation)
        except Exception:  # noqa: BLE001 - cleanup must never block revocation
            _LOG.exception("窗口作用域切换前的界面清理失败")

    # ------------------------------------------------------------------
    # Read-only state
    # ------------------------------------------------------------------
    def snapshot(self) -> WorkspaceSnapshot:
        with self._lock:
            return WorkspaceSnapshot(
                state=self._state,
                state_label=STATE_LABELS[self._state],
                window_id=self.window_id,
                generation=self._generation,
                project_id=self._project_id,
                project_name=self._project_name,
                scope_id=self._scope_id,
                expires_at=self._expires_at,
                reason=self._reason,
                reason_code=self._reason_code,
            )

    @property
    def state(self) -> WorkspaceState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def project_id(self) -> str:
        with self._lock:
            return self._project_id

    @property
    def project_name(self) -> str:
        with self._lock:
            return self._project_name

    @property
    def scope_id(self) -> str:
        with self._lock:
            return self._scope_id

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._state == WorkspaceState.OPEN and bool(
                self._active is not None and self._scope_id and self._project_id
            )

    def is_generation_current(self, generation: int) -> bool:
        with self._lock:
            return (
                self._state == WorkspaceState.OPEN
                and self._generation == generation
                and self._active is not None
                and self._active.generation == generation
            )

    def current_rpc_client(self) -> WindowRpcClient | None:
        with self._lock:
            if self._state != WorkspaceState.OPEN or self._active is None:
                return None
            return self._active.rpc_client

    def update_project_name(self, name: str) -> None:
        """Update display name only; project identity remains the scoped ID."""

        clean = (name or "").strip()
        if not clean:
            return
        with self._lock:
            if not self._project_id:
                return
            self._project_name = clean
            if self._active is not None:
                self._active.project_name = clean
            project_id = self._project_id
        self.projectChanged.emit(clean, project_id)

    # ------------------------------------------------------------------
    # Context binding for services and RPC transport
    # ------------------------------------------------------------------
    @contextmanager
    def bind(self) -> Iterator[None]:
        binding, scope = self._binding_state()
        with bind_runtime(binding, scope):
            yield

    def activate(self) -> None:
        """Bind this window for the current Qt event without a reset token."""

        binding, scope = self._binding_state()
        set_runtime(binding, scope)

    def _binding_state(
        self,
    ) -> tuple[RuntimeBinding | None, RpcScope | None]:
        with self._lock:
            active = self._active if self._state == WorkspaceState.OPEN else None
            binding = (
                RuntimeBinding(
                    window_id=self.window_id,
                    generation=active.generation,
                    provider=active.provider,
                    commands=active.commands,
                    is_current=(
                        lambda generation=active.generation: self.is_generation_current(
                            generation
                        )
                    ),
                    project_id=active.scope.project_id,
                    project_name=active.project_name,
                )
                if active is not None
                else None
            )
            scope = active.scope if active is not None else None
        return binding, scope

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def open_project(
        self, project_id: str, *, project_name: str = ""
    ) -> OpenResult:
        """Close any current scope, then open ``project_id`` with a fresh scope."""

        requested_id = (project_id or "").strip()
        if not requested_id:
            with self._lock:
                snap = self.snapshot()
            return OpenResult(False, "缺少项目编号", "INVALID_ARGUMENT", snap)

        with self._operation_lock:
            old = self._detach_active_for_transition(
                "PROJECT_SWITCH", "关闭当前项目作用域"
            )
            self._close_generation_resources(old, revoke_scope=True)

            with self._lock:
                self._generation += 1
                generation = self._generation
                self._state = WorkspaceState.OPENING
                self._project_id = ""
                self._project_name = ""
                self._last_project_id = ""
                self._scope_id = ""
                self._expires_at = None
                self._reason = ""
                self._reason_code = ""
            self.stateChanged.emit()

            base = self._client_provider()
            if base is None:
                return self._fail_open(
                    generation,
                    "核心未连接，无法打开项目",
                    "CORE_UNAVAILABLE",
                )

            try:
                response = base.call(
                    base.project.OpenProjectScope,
                    project_pb2.OpenProjectScopeRequest(
                        project_id=requested_id, window_id=self.window_id
                    ),
                )
            except CoreUnavailable as exc:
                return self._fail_open(
                    generation,
                    f"打开项目失败：{exc}",
                    getattr(exc, "reason", "") or "CORE_UNAVAILABLE",
                )
            except Exception as exc:  # noqa: BLE001 - never leave OPENING behind
                return self._fail_open(
                    generation,
                    f"打开项目失败：{exc}",
                    "CORE_UNAVAILABLE",
                )

            status = getattr(response, "status", None)
            code = str(getattr(status, "code", "") or "")
            message = str(getattr(status, "message", "") or "")
            if code:
                return self._fail_open(
                    generation, self._status_message(code, message), code
                )

            pb_scope = getattr(response, "scope", None)
            scope_id = str(getattr(pb_scope, "scope_id", "") or "").strip()
            returned_project = str(getattr(pb_scope, "project_id", "") or "").strip()
            returned_window = str(getattr(pb_scope, "window_id", "") or "").strip()
            if not scope_id or not returned_project:
                return self._fail_open(
                    generation,
                    "核心未返回有效的项目作用域",
                    "PROJECT_SCOPE_REQUIRED",
                )
            if returned_window and returned_window != self.window_id:
                self._close_scope_on_base(base, scope_id, returned_window)
                return self._fail_open(
                    generation,
                    "核心返回的作用域与当前窗口不一致",
                    PROJECT_SCOPE_CLOSED,
                )

            try:
                window_core = self._client_factory(base)
            except Exception as exc:  # noqa: BLE001
                self._close_scope_on_base(base, scope_id, self.window_id)
                return self._fail_open(
                    generation,
                    f"无法建立窗口项目通道：{exc}",
                    "CORE_UNAVAILABLE",
                )

            scope = RpcScope(
                scope_id=scope_id,
                window_id=self.window_id,
                project_id=returned_project,
                generation=generation,
            )
            rpc_client = WindowRpcClient(
                window_core,
                scope=scope,
                is_current=(
                    lambda gen=generation: self.is_generation_current(gen)
                ),
                on_scope_error=(
                    lambda exc, gen=generation: self._on_generation_error(gen, exc)
                ),
            )
            # Import lazily to keep service/infrastructure initialization acyclic.
            from ..infrastructure.commands import Commands
            from ..infrastructure.providers.api_provider import ApiProvider

            provider = ApiProvider(rpc_client)
            commands = Commands(rpc_client, project_id=scope.project_id)
            expires_at = _parse_utc(getattr(pb_scope, "expires_at", ""))

            with self._lock:
                if self._generation != generation:
                    stale = True
                else:
                    stale = False
                    self._state = WorkspaceState.OPEN
                    self._project_id = returned_project
                    self._last_project_id = returned_project
                    self._project_name = (project_name or "").strip()
                    self._scope_id = scope_id
                    self._expires_at = expires_at
                    self._reason = ""
                    self._reason_code = ""
                    self._active = _WindowGeneration(
                        generation=generation,
                        scope=scope,
                        core_client=window_core,
                        rpc_client=rpc_client,
                        provider=provider,
                        commands=commands,
                        project_name=self._project_name,
                        expires_at=expires_at,
                    )
            if stale:
                try:
                    window_core.close()
                finally:
                    self._close_scope_on_base(base, scope_id, self.window_id)
                with self._lock:
                    snap = self.snapshot()
                return OpenResult(False, "打开操作已被新的窗口动作取代", "CANCELLED", snap)

            if not self._project_name:
                resolved = self._lookup_project_name(self._active, returned_project)
                if resolved:
                    with self._lock:
                        self._project_name = resolved
                        self._active.project_name = resolved
            self.stateChanged.emit()
            self.projectChanged.emit(self._project_name, returned_project)
            return OpenResult(True, "", "", self.snapshot())

    def _fail_open(self, generation: int, message: str, code: str) -> OpenResult:
        with self._lock:
            if self._generation != generation:
                snap = self.snapshot()
                return OpenResult(False, "打开操作已被新的窗口动作取代", "CANCELLED", snap)
            self._state = WorkspaceState.INVALID
            self._active = None
            self._scope_id = ""
            self._project_id = ""
            self._project_name = ""
            self._last_project_id = ""
            self._expires_at = None
            self._reason = message
            self._reason_code = code
        self.stateChanged.emit()
        return OpenResult(False, message, code, self.snapshot())

    def close_project(self, reason: str = "已关闭项目") -> None:
        """Close the current project, clear its pages, and revoke its scope."""

        with self._operation_lock:
            old = self._detach_active_for_transition("PROJECT_CLOSED", reason)
            self._close_generation_resources(old, revoke_scope=True)
            with self._lock:
                self._state = WorkspaceState.UNOPENED
                self._project_id = ""
                self._project_name = ""
                self._last_project_id = ""
                self._scope_id = ""
                self._expires_at = None
                self._reason = ""
                self._reason_code = ""
                self._active = None
                self._generation += 1
            self.stateChanged.emit()
            self.projectChanged.emit("", "")

    def invalidate(self, reason: str, *, code: str = "") -> None:
        """Revoke this window's scope after expiry, archive, or core loss."""

        if not reason:
            reason = "项目作用域已失效，请重新打开项目"
        with self._operation_lock:
            if self._state in (WorkspaceState.UNOPENED, WorkspaceState.INVALID):
                return
            old = self._detach_active_for_transition(code or "PROJECT_SCOPE_CLOSED", reason)
            last_project = self._project_id or (
                old.scope.project_id if old is not None else ""
            )
            self._close_generation_resources(old, revoke_scope=True)
            with self._lock:
                self._state = WorkspaceState.INVALID
                self._project_id = ""
                self._project_name = ""
                self._last_project_id = last_project
                self._scope_id = ""
                self._expires_at = None
                self._reason = reason
                self._reason_code = code or "PROJECT_SCOPE_CLOSED"
                self._active = None
                self._generation += 1
            self.stateChanged.emit()
            self.projectChanged.emit("", "")

    def shutdown(self) -> None:
        """App/window shutdown: cancel UI work and revoke the core scope."""

        with self._operation_lock:
            old = self._detach_active_for_transition(
                "WINDOW_DESTROYED", "窗口关闭", emit_state=False
            )
            self._close_generation_resources(old, revoke_scope=True)
            with self._lock:
                self._state = WorkspaceState.UNOPENED
                self._project_id = ""
                self._project_name = ""
                self._last_project_id = ""
                self._scope_id = ""
                self._expires_at = None
                self._reason = ""
                self._reason_code = ""
                self._active = None
                self._generation += 1

    def _detach_active_for_transition(
        self, code: str, reason: str, *, emit_state: bool = True
    ) -> _WindowGeneration | None:
        with self._lock:
            old = self._active
            had_context = (
                self._state not in (WorkspaceState.UNOPENED,)
                or old is not None
            )
            self._state = WorkspaceState.CLOSING
            self._generation += 1
            generation = self._generation
            self._active = None
            self._scope_id = ""
            self._expires_at = None
        if had_context:
            self._notify_before_transition(code, reason, generation)
            if emit_state:
                self.stateChanged.emit()
        return old

    def _close_generation_resources(
        self, generation: _WindowGeneration | None, *, revoke_scope: bool
    ) -> None:
        if generation is None:
            return
        try:
            generation.core_client.close()
        except Exception:  # noqa: BLE001 - close is best effort
            pass
        if not revoke_scope:
            return
        base = self._client_provider()
        if base is None:
            return
        self._close_scope_on_base(
            base, generation.scope.scope_id, generation.scope.window_id
        )

    @staticmethod
    def _close_scope_on_base(base: CoreClient, scope_id: str, window_id: str) -> None:
        if not scope_id or not window_id:
            return
        try:
            base.call(
                base.project.CloseProjectScope,
                project_pb2.CloseProjectScopeRequest(
                    scope_id=scope_id, window_id=window_id
                ),
            )
        except Exception:  # noqa: BLE001 - best-effort revocation on teardown
            pass

    # ------------------------------------------------------------------
    # Lease renewal
    # ------------------------------------------------------------------
    def renew_now(self) -> bool:
        with self._lock:
            active = self._active
            if self._state != WorkspaceState.OPEN or active is None:
                return False
            generation = active.generation
            scope_id = active.scope.scope_id

        base = self._client_provider()
        if base is None:
            if self.is_generation_current(generation):
                self.invalidate(
                    "核心已断开，项目作用域无法续租，请重新打开项目",
                    code="CORE_UNAVAILABLE",
                )
            return False
        try:
            response = base.call(
                base.project.RenewProjectScope,
                project_pb2.RenewProjectScopeRequest(
                    scope_id=scope_id, window_id=self.window_id
                ),
            )
        except CoreUnavailable as exc:
            if self.is_generation_current(generation):
                self.invalidate(
                    f"项目作用域续租失败：{exc}。请重新打开项目",
                    code=getattr(exc, "reason", "") or "CORE_UNAVAILABLE",
                )
            return False

        status = getattr(response, "status", None)
        code = str(getattr(status, "code", "") or "")
        message = str(getattr(status, "message", "") or "")
        if code and self.is_generation_current(generation):
            self.invalidate(
                self._status_message(code, message),
                code=code,
            )
            return False
        if self.is_generation_current(generation):
            with self._lock:
                if self._active is not None:
                    self._expires_at = _parse_utc(
                        getattr(response.scope, "expires_at", "")
                    )
                    self._active.expires_at = self._expires_at
            return True
        return False

    def _on_generation_error(
        self, generation: int, exc: CoreUnavailable
    ) -> None:
        if not self.is_generation_current(generation):
            return
        reason = str(getattr(exc, "reason", "") or "")
        grpc_code = str(getattr(exc, "grpc_code", "") or "")
        if reason in (PROJECT_ARCHIVED, ISOLATION_MIGRATION_REQUIRED):
            self.invalidate(
                self._status_message(reason, str(exc)),
                code=reason,
            )
        elif is_scope_lost_reason(reason):
            self.invalidate(str(exc), code=reason)
        elif grpc_code == "UNAVAILABLE":
            self.invalidate(
                "与核心的连接中断，项目作用域已失效，请重新打开项目",
                code="CORE_UNAVAILABLE",
            )

    def handle_core_stream_loss(self) -> None:
        with self._lock:
            active = self._active
            if self._state != WorkspaceState.OPEN or active is None:
                return
            generation = active.generation
            project_id = active.scope.project_id

        archived = False
        expired = False
        reason = "与核心的事件流已中断，核心可能已重启；请重新打开项目"
        reason_code = "CORE_UNAVAILABLE"
        base = self._client_provider()
        if base is not None:
            try:
                renewed = base.call(
                    base.project.RenewProjectScope,
                    project_pb2.RenewProjectScopeRequest(
                        scope_id=active.scope.scope_id,
                        window_id=active.scope.window_id,
                    ),
                    timeout=0.75,
                )
                renew_status = getattr(renewed, "status", None)
                renew_code = str(getattr(renew_status, "code", "") or "")
                renew_message = str(getattr(renew_status, "message", "") or "")
                if renew_code and ("租约" in renew_message or "过期" in renew_message):
                    reason = (
                        f"{renew_message or '项目作用域租约已过期'}；请重新打开项目"
                    )
                    reason_code = renew_code
                    expired = True
            except CoreUnavailable:
                pass
            if not expired:
                try:
                    project = self._lookup_project(
                        base, project_id, timeout=0.75
                    )
                    archived = (
                        str(getattr(project, "status", "") or "") == "archived"
                    )
                except CoreUnavailable:
                    pass
        if not self.is_generation_current(generation):
            return
        if expired:
            self.invalidate(reason, code=reason_code)
            return
        if archived:
            self.invalidate(
                "项目已归档，先在项目管理中恢复再重新打开",
                code=PROJECT_ARCHIVED,
            )
            return
        self.invalidate(reason, code=reason_code)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _status_message(code: str, message: str) -> str:
        text = (message or "").strip()
        if code == PROJECT_ARCHIVED:
            return text or "项目已归档，先在项目管理中恢复再打开"
        if code == ISOLATION_MIGRATION_REQUIRED:
            return text or "项目隔离迁移尚未完成，暂时不能打开项目"
        if code == PROJECT_SCOPE_CLOSED:
            return text or "项目作用域已关闭或失效，请重新打开项目"
        if code == PROJECT_SCOPE_REQUIRED:
            return text or "缺少有效项目作用域，请从项目入口重新打开"
        return text or code or "项目操作失败"

    @staticmethod
    def _lookup_project_name(
        active: _WindowGeneration | None, project_id: str
    ) -> str:
        if active is None or not project_id:
            return ""
        try:
            project = WorkspaceController._lookup_project(
                active.rpc_client, project_id
            )
        except CoreUnavailable:
            return ""
        return str(getattr(project, "name", "") or "") if project is not None else ""

    @staticmethod
    def _lookup_project(
        client: CoreClient,
        project_id: str,
        *,
        timeout: float | None = None,
    ) -> project_pb2.Project | None:
        """Look up project metadata by ID for display/status only.

        Platform directory calls carry no project scope. Pagination keeps the
        lookup honest even when the directory exceeds one page.
        """

        if not project_id:
            return None
        cursor = ""
        while True:
            response = client.call(
                client.project.ListProjects,
                project_pb2.ListProjectsRequest(
                    page=common_pb2.PageRequest(page_size=200, cursor=cursor)
                ),
                timeout=timeout,
            )
            rows = list(getattr(response, "projects", ()) or ())
            for row in rows:
                if row.id == project_id:
                    return row
            cursor = str(getattr(getattr(response, "page", None), "next_cursor", "") or "")
            if not cursor or not rows:
                return None

    @classmethod
    def invalidate_project_everywhere(
        cls, project_id: str, reason: str
    ) -> None:
        with _registry_lock:
            workspaces = list(_registry)
        for workspace in workspaces:
            if workspace.project_id == project_id:
                workspace.invalidate(reason, code=PROJECT_ARCHIVED)
            else:
                workspace._refresh_invalid_reason_for_project(  # noqa: SLF001
                    project_id, reason, PROJECT_ARCHIVED
                )

    def _refresh_invalid_reason_for_project(
        self, project_id: str, reason: str, code: str
    ) -> None:
        changed = False
        with self._lock:
            if (
                self._state == WorkspaceState.INVALID
                and self._last_project_id == project_id
                and (self._reason != reason or self._reason_code != code)
            ):
                self._reason = reason
                self._reason_code = code
                changed = True
        if changed:
            self.stateChanged.emit()

    @classmethod
    def invalidate_all_windows(cls, reason: str) -> None:
        with _registry_lock:
            workspaces = list(_registry)
        for workspace in workspaces:
            if workspace.is_open:
                workspace.invalidate(reason, code="CORE_UNAVAILABLE")


__all__ = [
    "OpenResult",
    "STATE_LABELS",
    "WorkspaceController",
    "WorkspaceSnapshot",
    "WorkspaceState",
]
