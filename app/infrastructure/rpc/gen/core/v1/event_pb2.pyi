from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Event(_message.Message):
    __slots__ = ("event_id", "type", "source", "actor", "project_id", "task_id", "timestamp_utc", "payload", "critical")
    EVENT_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    ACTOR_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    TIMESTAMP_UTC_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    CRITICAL_FIELD_NUMBER: _ClassVar[int]
    event_id: str
    type: str
    source: str
    actor: str
    project_id: str
    task_id: str
    timestamp_utc: str
    payload: str
    critical: bool
    def __init__(self, event_id: _Optional[str] = ..., type: _Optional[str] = ..., source: _Optional[str] = ..., actor: _Optional[str] = ..., project_id: _Optional[str] = ..., task_id: _Optional[str] = ..., timestamp_utc: _Optional[str] = ..., payload: _Optional[str] = ..., critical: _Optional[bool] = ...) -> None: ...

class SubscribeEventsRequest(_message.Message):
    __slots__ = ("types", "project_id")
    TYPES_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    types: _containers.RepeatedScalarFieldContainer[str]
    project_id: str
    def __init__(self, types: _Optional[_Iterable[str]] = ..., project_id: _Optional[str] = ...) -> None: ...

class GetRecentEventsRequest(_message.Message):
    __slots__ = ("since_utc", "limit")
    SINCE_UTC_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    since_utc: str
    limit: int
    def __init__(self, since_utc: _Optional[str] = ..., limit: _Optional[int] = ...) -> None: ...

class GetRecentEventsResponse(_message.Message):
    __slots__ = ("events", "status")
    EVENTS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    events: _containers.RepeatedCompositeFieldContainer[Event]
    status: _common_pb2.Status
    def __init__(self, events: _Optional[_Iterable[_Union[Event, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
