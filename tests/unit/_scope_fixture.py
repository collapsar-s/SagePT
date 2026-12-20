"""Test-only runtime binding for the window project scope."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from app.infrastructure.rpc.scope import RpcScope
from app.infrastructure.runtime_context import RuntimeBinding, bind_runtime


@contextmanager
def scoped_project(
    project_id: str = "p1",
    project_name: str = "项目A",
    *,
    window_id: str = "test-window",
) -> Iterator[None]:
    binding = RuntimeBinding(
        window_id=window_id,
        generation=1,
        provider=None,
        commands=None,
        is_current=lambda: True,
        project_id=project_id,
        project_name=project_name,
    )
    scope = RpcScope(
        scope_id="test-scope",
        window_id=window_id,
        project_id=project_id,
        generation=1,
    )
    with bind_runtime(binding, scope):
        yield
