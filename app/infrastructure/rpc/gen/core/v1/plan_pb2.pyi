from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ScheduledPlan(_message.Message):
    __slots__ = ("id", "name", "project_id", "project_name", "tool", "target", "ports", "schedule_kind", "schedule_value", "enabled", "next_run_at", "last_run_at", "last_task_id", "last_task_status", "last_skip_reason", "run_count", "created_at", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_NAME_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    SCHEDULE_KIND_FIELD_NUMBER: _ClassVar[int]
    SCHEDULE_VALUE_FIELD_NUMBER: _ClassVar[int]
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    NEXT_RUN_AT_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_AT_FIELD_NUMBER: _ClassVar[int]
    LAST_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    LAST_TASK_STATUS_FIELD_NUMBER: _ClassVar[int]
    LAST_SKIP_REASON_FIELD_NUMBER: _ClassVar[int]
    RUN_COUNT_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    project_id: str
    project_name: str
    tool: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    schedule_kind: str
    schedule_value: str
    enabled: bool
    next_run_at: str
    last_run_at: str
    last_task_id: str
    last_task_status: str
    last_skip_reason: str
    run_count: int
    created_at: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., project_id: _Optional[str] = ..., project_name: _Optional[str] = ..., tool: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., schedule_kind: _Optional[str] = ..., schedule_value: _Optional[str] = ..., enabled: _Optional[bool] = ..., next_run_at: _Optional[str] = ..., last_run_at: _Optional[str] = ..., last_task_id: _Optional[str] = ..., last_task_status: _Optional[str] = ..., last_skip_reason: _Optional[str] = ..., run_count: _Optional[int] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class ListPlansRequest(_message.Message):
    __slots__ = ("page", "keyword")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    keyword: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., keyword: _Optional[str] = ...) -> None: ...

class ListPlansResponse(_message.Message):
    __slots__ = ("status", "plans", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PLANS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    plans: _containers.RepeatedCompositeFieldContainer[ScheduledPlan]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., plans: _Optional[_Iterable[_Union[ScheduledPlan, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class UpsertPlanRequest(_message.Message):
    __slots__ = ("id", "name", "project_id", "tool", "target", "ports", "schedule_kind", "schedule_value", "enabled")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    SCHEDULE_KIND_FIELD_NUMBER: _ClassVar[int]
    SCHEDULE_VALUE_FIELD_NUMBER: _ClassVar[int]
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    project_id: str
    tool: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    schedule_kind: str
    schedule_value: str
    enabled: bool
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., project_id: _Optional[str] = ..., tool: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., schedule_kind: _Optional[str] = ..., schedule_value: _Optional[str] = ..., enabled: _Optional[bool] = ...) -> None: ...

class UpsertPlanResponse(_message.Message):
    __slots__ = ("status", "plan", "created")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PLAN_FIELD_NUMBER: _ClassVar[int]
    CREATED_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    plan: ScheduledPlan
    created: bool
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., plan: _Optional[_Union[ScheduledPlan, _Mapping]] = ..., created: _Optional[bool] = ...) -> None: ...

class DeletePlanRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeletePlanResponse(_message.Message):
    __slots__ = ("status", "name")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    name: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., name: _Optional[str] = ...) -> None: ...
