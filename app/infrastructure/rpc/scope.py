"""Project-scope metadata and the core's public method classification.

The classification intentionally mirrors ``core/internal/projectscope/methods.go``.
It is enforced at the transport boundary so callers cannot accidentally attach
project scope headers to platform methods (which the core rejects) or omit them
from project methods.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator

SCOPE_ID_HEADER = "x-sagept-scope-id"
WINDOW_ID_HEADER = "x-sagept-window-id"

CLASS_PROJECT = "project"
CLASS_PLATFORM = "platform"
CLASS_INTERNAL = "internal"

_SERVICE_CLASSES: dict[str, str] = {
    "/core.v1.AIService": CLASS_PROJECT,
    "/core.v1.AgentService": CLASS_PROJECT,
    "/core.v1.AssetService": CLASS_PROJECT,
    "/core.v1.AuditService": CLASS_PROJECT,
    "/core.v1.DashboardService": CLASS_PROJECT,
    "/core.v1.EventService": CLASS_PROJECT,
    "/core.v1.ExecutionPlanService": CLASS_PROJECT,
    "/core.v1.KnowledgeService": CLASS_PROJECT,
    "/core.v1.McpService": CLASS_PLATFORM,
    "/core.v1.PlanService": CLASS_PROJECT,
    "/core.v1.PocService": CLASS_PLATFORM,
    "/core.v1.ProjectService": CLASS_PLATFORM,
    "/core.v1.ReportService": CLASS_PROJECT,
    "/core.v1.SkillService": CLASS_PROJECT,
    "/core.v1.SystemService": CLASS_PLATFORM,
    "/core.v1.TaskService": CLASS_PROJECT,
    "/core.v1.ToolService": CLASS_PLATFORM,
    "/core.v1.VulnService": CLASS_PROJECT,
    "/core.v1.WorkflowService": CLASS_PROJECT,
}

_METHOD_OVERRIDES: dict[str, str] = {
    "/core.v1.KnowledgeService/ListPayloadCategories": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/ListPayloadItems": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/GetPayloadDetail": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/ImportPayloadData": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/ListPlatformKnowledge": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/SavePlatformKnowledgeDraft": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/PublishPlatformKnowledge": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/WithdrawPlatformKnowledgeVersion": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/DeletePlatformKnowledgeVersion": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/GetPlatformKnowledgeVersion": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/RebuildPlatformKnowledgeIndex": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/ListQuarantineItems": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/GetQuarantineItem": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/DisposeQuarantineItem": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/GetIsolationStatus": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/PlaceVectorModel": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/DownloadVectorModel": CLASS_PLATFORM,
    "/core.v1.KnowledgeService/DeleteVectorModel": CLASS_PLATFORM,
    "/core.v1.SkillService/ImportPresetSkills": CLASS_PLATFORM,
    "/core.v1.McpService/BindMcpToCurrentProject": CLASS_PROJECT,
    "/core.v1.McpService/UnbindMcpFromCurrentProject": CLASS_PROJECT,
}

_P1_UNAVAILABLE_SERVICES = frozenset({
    "/core.v1.PlanService",
    "/core.v1.PocService",
})

_P1_UNAVAILABLE_METHODS = frozenset({
    "/core.v1.SystemService/ListLogFiles",
    "/core.v1.SystemService/QueryLogs",
})

PROJECT_SCOPE_REQUIRED = "PROJECT_SCOPE_REQUIRED"
PROJECT_SCOPE_CLOSED = "PROJECT_SCOPE_CLOSED"
PROJECT_ARCHIVED = "PROJECT_ARCHIVED"
ISOLATION_MIGRATION_REQUIRED = "ISOLATION_MIGRATION_REQUIRED"

_SCOPE_LOST_REASONS = frozenset({
    PROJECT_SCOPE_REQUIRED,
    PROJECT_SCOPE_CLOSED,
    PROJECT_ARCHIVED,
    ISOLATION_MIGRATION_REQUIRED,
})


@dataclass(frozen=True)
class RpcScope:
    """Opaque core scope plus the immutable window binding for one request."""

    scope_id: str
    window_id: str
    project_id: str
    generation: int


_current_scope: ContextVar[RpcScope | None] = ContextVar(
    "sagept_rpc_scope", default=None
)


def classify_method(full_method: str) -> tuple[str, bool]:
    """Return ``(class, known)`` for a full gRPC method path."""

    if full_method in _METHOD_OVERRIDES:
        return _METHOD_OVERRIDES[full_method], True
    service = full_method.rsplit("/", 1)[0] if "/" in full_method else full_method
    value = _SERVICE_CLASSES.get(service)
    if value is None:
        return "", False
    return value, True


def p1_method_available(full_method: str) -> bool:
    """Mirror the P1 fail-closed availability table (unknown methods rejected)."""

    _, known = classify_method(full_method)
    if not known:
        return False
    if full_method in _P1_UNAVAILABLE_METHODS:
        return False
    if full_method in _METHOD_OVERRIDES:
        return True
    service = full_method.rsplit("/", 1)[0] if "/" in full_method else full_method
    return service not in _P1_UNAVAILABLE_SERVICES


def method_path(method: object) -> str:
    """Extract the full method path from a generated gRPC stub callable."""

    raw = getattr(method, "_method", "")
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw or "")


def current_scope() -> RpcScope | None:
    return _current_scope.get()


def set_scope(scope: RpcScope | None) -> None:
    """Set the thread-local scope for event-dispatch binding (no reset token)."""

    _current_scope.set(scope)


@contextmanager
def bind_scope(scope: RpcScope | None) -> Iterator[None]:
    token = _current_scope.set(scope)
    try:
        yield
    finally:
        _current_scope.reset(token)


def is_scope_lost_reason(reason: str) -> bool:
    return reason in _SCOPE_LOST_REASONS


__all__ = [
    "CLASS_INTERNAL",
    "CLASS_PLATFORM",
    "CLASS_PROJECT",
    "ISOLATION_MIGRATION_REQUIRED",
    "PROJECT_ARCHIVED",
    "PROJECT_SCOPE_CLOSED",
    "PROJECT_SCOPE_REQUIRED",
    "RpcScope",
    "SCOPE_ID_HEADER",
    "WINDOW_ID_HEADER",
    "bind_scope",
    "classify_method",
    "current_scope",
    "is_scope_lost_reason",
    "method_path",
    "p1_method_available",
    "set_scope",
]
