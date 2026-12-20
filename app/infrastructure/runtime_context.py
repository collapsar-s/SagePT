"""Context-local binding from the active window to its service dependencies."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Iterator

from .rpc.scope import RpcScope, bind_scope, current_scope, set_scope


@dataclass(frozen=True)
class RuntimeBinding:
    """Dependencies and degradation guard for one window generation."""

    window_id: str
    generation: int
    provider: Any
    commands: Any
    is_current: Any
    project_id: str = ""
    project_name: str = ""


_current_runtime: ContextVar[RuntimeBinding | None] = ContextVar(
    "sagept_runtime_binding", default=None
)


def current_runtime() -> RuntimeBinding | None:
    return _current_runtime.get()


def set_runtime(binding: RuntimeBinding | None, scope: RpcScope | None) -> None:
    """Set both context values for an application-wide event dispatch bind."""

    _current_runtime.set(binding)
    set_scope(scope)


@contextmanager
def bind_runtime(
    binding: RuntimeBinding | None, scope: RpcScope | None = None
) -> Iterator[None]:
    runtime_token = _current_runtime.set(binding)
    try:
        with bind_scope(scope):
            yield
    finally:
        _current_runtime.reset(runtime_token)


@contextmanager
def capture_runtime() -> Iterator[None]:
    """Re-enter the binding captured at the current point (for worker threads)."""

    binding = current_runtime()
    scope = current_scope()
    with bind_runtime(binding, scope):
        yield


__all__ = [
    "RuntimeBinding",
    "bind_runtime",
    "capture_runtime",
    "current_runtime",
    "set_runtime",
]
