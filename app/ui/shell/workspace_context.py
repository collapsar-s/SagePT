"""Bind the owning window's workspace for Qt event dispatch.

An application-wide event filter activates the workspace of the window that
owns the event receiver. This does not depend on when ``QApplication`` was
constructed, and it covers button slots, queued callbacks and window-local
timers. Background threads carry their own captured/explicit scope.
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QApplication, QWidget

_CONTEXT_EVENTS = frozenset({
    event_type
    for name in (
        "MouseButtonPress", "MouseButtonRelease", "MouseButtonDblClick",
        "MouseMove", "Wheel", "KeyPress", "KeyRelease", "ShortcutOverride",
        "ContextMenu", "DragEnter", "DragMove", "Drop", "TouchBegin",
        "TouchUpdate", "TouchEnd", "Timer", "MetaCall",
    )
    if (event_type := getattr(QEvent.Type, name, None)) is not None
})

def workspace_for_receiver(receiver: Any) -> Any:
    current = receiver
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        workspace = getattr(current, "workspace", None)
        if workspace is not None:
            return workspace
        if isinstance(current, QWidget):
            top = current.window()
            workspace = getattr(top, "workspace", None)
            if workspace is not None:
                return workspace
        if isinstance(current, QObject):
            current = current.parent()
        else:
            break
    return None


def install_workspace_event_context(app: QApplication | None = None) -> None:
    app = app or QApplication.instance()
    if app is None:
        return
    if getattr(app, "_sagept_workspace_event_filter", None) is not None:
        return

    class _WorkspaceEventFilter(QObject):
        def eventFilter(self, watched, event):  # noqa: N802
            if event.type() not in _CONTEXT_EVENTS:
                return False
            workspace = workspace_for_receiver(watched)
            if workspace is not None:
                workspace.activate()
            return False

    event_filter = _WorkspaceEventFilter(app)
    app.installEventFilter(event_filter)
    app._sagept_workspace_event_filter = event_filter  # type: ignore[attr-defined]


__all__ = ["install_workspace_event_context", "workspace_for_receiver"]
