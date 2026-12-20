"""A window-generation view over a dedicated core channel.

Every project generation owns one channel and one immutable scope. Closing the
channel cancels all unary calls and server streams issued by that window without
affecting other windows. The wrapper also drops late stream items after a
generation has been replaced.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

import grpc

from .client import CoreClient, CoreRpcError, CoreUnavailable
from .scope import RpcScope


class _WindowStream:
    def __init__(
        self,
        raw: Any,
        *,
        is_current: Callable[[], bool],
        on_error: Callable[[CoreUnavailable], None],
    ) -> None:
        self._raw = raw
        self._is_current = is_current
        self._on_error = on_error
        self._cancelled = False

    def __iter__(self) -> Iterator[Any]:
        try:
            for event in self._raw:
                if self._cancelled or not self._is_current():
                    self.cancel()
                    return
                yield event
        except grpc.RpcError as exc:
            error = CoreClient.rpc_error(exc, "核心事件流中断：")
            self._on_error(error)
            raise error from exc

    def cancel(self) -> None:
        self._cancelled = True
        cancel = getattr(self._raw, "cancel", None)
        if callable(cancel):
            try:
                cancel()
            except Exception:  # noqa: BLE001 - best effort cancellation
                pass


class WindowRpcClient:
    """RPC facade bound to one window generation's scope and channel."""

    def __init__(
        self,
        client: CoreClient,
        *,
        scope: RpcScope,
        is_current: Callable[[], bool],
        on_scope_error: Callable[[CoreUnavailable], None],
    ) -> None:
        self._client = client
        self._scope = scope
        self._is_current = is_current
        self._on_scope_error = on_scope_error

    @property
    def endpoint(self) -> Any:
        return self._client.endpoint

    @property
    def project_id(self) -> str:
        return self._scope.project_id

    @property
    def window_id(self) -> str:
        return self._scope.window_id

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._client, name)

    def _ensure_current(self) -> None:
        if not self._is_current():
            raise CoreUnavailable("项目作用域已失效，请重新打开项目")

    def _handle_error(self, exc: CoreUnavailable) -> None:
        if self._is_current():
            self._on_scope_error(exc)

    def call(self, method, request, *, timeout: float | None = None):
        self._ensure_current()
        try:
            response = self._client.call(
                method, request, timeout=timeout, scope=self._scope
            )
        except CoreUnavailable as exc:
            self._handle_error(exc)
            raise
        if not self._is_current():
            raise CoreUnavailable("项目作用域已失效，请重新打开项目")
        return response

    def watch(self, method, request, *, timeout: float | None = None):
        self._ensure_current()
        try:
            raw = self._client.watch(
                method, request, timeout=timeout, scope=self._scope
            )
        except CoreUnavailable as exc:
            self._handle_error(exc)
            raise
        if not self._is_current():
            cancel = getattr(raw, "cancel", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:  # noqa: BLE001 - stream is already stale
                    pass
            raise CoreUnavailable("项目作用域已失效，请重新打开项目")
        return _WindowStream(
            raw,
            is_current=self._is_current,
            on_error=self._handle_error,
        )

    def health(self, *, timeout: float | None = None):
        return self._client.health(timeout=timeout)

    def storage_usage(self, *, timeout: float | None = None):
        return self._client.storage_usage(timeout=timeout)

    def verify(self, *, timeout: float | None = None):
        return self._client.verify(timeout=timeout)


__all__ = ["WindowRpcClient"]
