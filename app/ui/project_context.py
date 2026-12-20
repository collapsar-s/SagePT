"""Read the owning window's active project for display and form inheritance."""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QLabel, QWidget

from ..infrastructure.runtime_context import current_runtime
from ..services.workspace import WorkspaceSnapshot, WorkspaceState


def workspace_of(widget: Any) -> Any:
    current = widget
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        workspace = getattr(current, "workspace", None)
        if workspace is not None:
            return workspace
        window_ref = getattr(current, "window_ref", None)
        if window_ref is not None and window_ref is not current:
            current = window_ref
            continue
        parent = current.parent() if hasattr(current, "parent") else None
        current = parent() if callable(parent) else parent
    return None


def active_project(widget: Any) -> WorkspaceSnapshot | None:
    workspace = workspace_of(widget)
    if workspace is not None:
        snapshot = workspace.snapshot()
        return snapshot if snapshot.is_open else None
    runtime = current_runtime()
    if runtime is not None and runtime.project_id:
        return WorkspaceSnapshot(
            state=WorkspaceState.OPEN,
            state_label="已打开",
            window_id=runtime.window_id,
            generation=runtime.generation,
            project_id=runtime.project_id,
            project_name=runtime.project_name,
            scope_id="runtime",
        )
    return None


def current_project_name(widget: Any) -> str:
    snapshot = active_project(widget)
    if snapshot is None:
        return "未打开项目"
    return snapshot.project_name or snapshot.project_id


def current_project_id(widget: Any) -> str:
    snapshot = active_project(widget)
    return snapshot.project_id if snapshot is not None else ""


def current_project_label(widget: Any) -> QLabel:
    snapshot = active_project(widget)
    text = (
        (snapshot.project_name or snapshot.project_id)
        if snapshot is not None
        else "未打开项目"
    )
    label = QLabel(text)
    label.setObjectName("ReadOnlyValue")
    if snapshot is not None:
        label.setToolTip(f"{snapshot.project_name}（{snapshot.project_id}）")
    return label


__all__ = [
    "active_project",
    "current_project_id",
    "current_project_label",
    "current_project_name",
    "workspace_of",
]
