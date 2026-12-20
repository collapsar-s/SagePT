from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ProjectStats(_message.Message):
    __slots__ = ("total", "active", "completed", "high_risk")
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    COMPLETED_FIELD_NUMBER: _ClassVar[int]
    HIGH_RISK_FIELD_NUMBER: _ClassVar[int]
    total: int
    active: int
    completed: int
    high_risk: int
    def __init__(self, total: _Optional[int] = ..., active: _Optional[int] = ..., completed: _Optional[int] = ..., high_risk: _Optional[int] = ...) -> None: ...

class SecurityStats(_message.Message):
    __slots__ = ("assets", "vulns", "critics", "high")
    ASSETS_FIELD_NUMBER: _ClassVar[int]
    VULNS_FIELD_NUMBER: _ClassVar[int]
    CRITICS_FIELD_NUMBER: _ClassVar[int]
    HIGH_FIELD_NUMBER: _ClassVar[int]
    assets: int
    vulns: int
    critics: int
    high: int
    def __init__(self, assets: _Optional[int] = ..., vulns: _Optional[int] = ..., critics: _Optional[int] = ..., high: _Optional[int] = ...) -> None: ...

class TaskStats(_message.Message):
    __slots__ = ("total", "running", "pending", "succeeded", "failed")
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    RUNNING_FIELD_NUMBER: _ClassVar[int]
    PENDING_FIELD_NUMBER: _ClassVar[int]
    SUCCEEDED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    total: int
    running: int
    pending: int
    succeeded: int
    failed: int
    def __init__(self, total: _Optional[int] = ..., running: _Optional[int] = ..., pending: _Optional[int] = ..., succeeded: _Optional[int] = ..., failed: _Optional[int] = ...) -> None: ...

class GetGlobalStatsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetGlobalStatsResponse(_message.Message):
    __slots__ = ("projects", "security", "tasks", "status")
    PROJECTS_FIELD_NUMBER: _ClassVar[int]
    SECURITY_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    projects: ProjectStats
    security: SecurityStats
    tasks: TaskStats
    status: _common_pb2.Status
    def __init__(self, projects: _Optional[_Union[ProjectStats, _Mapping]] = ..., security: _Optional[_Union[SecurityStats, _Mapping]] = ..., tasks: _Optional[_Union[TaskStats, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetProjectStatsRequest(_message.Message):
    __slots__ = ("project_id",)
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    def __init__(self, project_id: _Optional[str] = ...) -> None: ...

class GetProjectStatsResponse(_message.Message):
    __slots__ = ("security", "tasks", "status")
    SECURITY_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    security: SecurityStats
    tasks: TaskStats
    status: _common_pb2.Status
    def __init__(self, security: _Optional[_Union[SecurityStats, _Mapping]] = ..., tasks: _Optional[_Union[TaskStats, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class TrendDay(_message.Message):
    __slots__ = ("day", "assets", "vulns", "high_risk", "tasks")
    DAY_FIELD_NUMBER: _ClassVar[int]
    ASSETS_FIELD_NUMBER: _ClassVar[int]
    VULNS_FIELD_NUMBER: _ClassVar[int]
    HIGH_RISK_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    day: str
    assets: int
    vulns: int
    high_risk: int
    tasks: int
    def __init__(self, day: _Optional[str] = ..., assets: _Optional[int] = ..., vulns: _Optional[int] = ..., high_risk: _Optional[int] = ..., tasks: _Optional[int] = ...) -> None: ...

class GetDashboardTrendRequest(_message.Message):
    __slots__ = ("days",)
    DAYS_FIELD_NUMBER: _ClassVar[int]
    days: int
    def __init__(self, days: _Optional[int] = ...) -> None: ...

class GetDashboardTrendResponse(_message.Message):
    __slots__ = ("days", "status")
    DAYS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    days: _containers.RepeatedCompositeFieldContainer[TrendDay]
    status: _common_pb2.Status
    def __init__(self, days: _Optional[_Iterable[_Union[TrendDay, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
