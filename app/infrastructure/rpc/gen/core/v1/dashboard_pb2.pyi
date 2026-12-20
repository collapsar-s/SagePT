from core.v1 import common_pb2 as _common_pb2
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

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

class GetProjectStatsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetProjectStatsResponse(_message.Message):
    __slots__ = ("security", "tasks", "status")
    SECURITY_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    security: SecurityStats
    tasks: TaskStats
    status: _common_pb2.Status
    def __init__(self, security: _Optional[_Union[SecurityStats, _Mapping]] = ..., tasks: _Optional[_Union[TaskStats, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
