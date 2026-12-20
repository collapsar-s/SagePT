from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Skill(_message.Message):
    __slots__ = ("id", "name", "category", "description", "version", "status", "tool", "input_schema", "timeout_seconds", "max_concurrency", "created_at", "updated_at", "risk_level", "tool_display_name", "tool_resolved", "output_schema")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    INPUT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    MAX_CONCURRENCY_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    TOOL_DISPLAY_NAME_FIELD_NUMBER: _ClassVar[int]
    TOOL_RESOLVED_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    category: str
    description: str
    version: str
    status: str
    tool: str
    input_schema: str
    timeout_seconds: int
    max_concurrency: int
    created_at: str
    updated_at: str
    risk_level: str
    tool_display_name: str
    tool_resolved: bool
    output_schema: _containers.RepeatedCompositeFieldContainer[SkillOutputField]
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., category: _Optional[str] = ..., description: _Optional[str] = ..., version: _Optional[str] = ..., status: _Optional[str] = ..., tool: _Optional[str] = ..., input_schema: _Optional[str] = ..., timeout_seconds: _Optional[int] = ..., max_concurrency: _Optional[int] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., risk_level: _Optional[str] = ..., tool_display_name: _Optional[str] = ..., tool_resolved: _Optional[bool] = ..., output_schema: _Optional[_Iterable[_Union[SkillOutputField, _Mapping]]] = ...) -> None: ...

class SkillOutputField(_message.Message):
    __slots__ = ("field", "type", "desc", "optional")
    FIELD_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    DESC_FIELD_NUMBER: _ClassVar[int]
    OPTIONAL_FIELD_NUMBER: _ClassVar[int]
    field: str
    type: str
    desc: str
    optional: bool
    def __init__(self, field: _Optional[str] = ..., type: _Optional[str] = ..., desc: _Optional[str] = ..., optional: _Optional[bool] = ...) -> None: ...

class ListSkillsRequest(_message.Message):
    __slots__ = ("page", "keyword", "category", "status")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    keyword: str
    category: str
    status: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., keyword: _Optional[str] = ..., category: _Optional[str] = ..., status: _Optional[str] = ...) -> None: ...

class ListSkillsResponse(_message.Message):
    __slots__ = ("status", "skills", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SKILLS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    skills: _containers.RepeatedCompositeFieldContainer[Skill]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., skills: _Optional[_Iterable[_Union[Skill, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class UpsertSkillRequest(_message.Message):
    __slots__ = ("id", "name", "category", "description", "version", "tool", "input_schema", "timeout_seconds", "max_concurrency")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    INPUT_SCHEMA_FIELD_NUMBER: _ClassVar[int]
    TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    MAX_CONCURRENCY_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    category: str
    description: str
    version: str
    tool: str
    input_schema: str
    timeout_seconds: int
    max_concurrency: int
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., category: _Optional[str] = ..., description: _Optional[str] = ..., version: _Optional[str] = ..., tool: _Optional[str] = ..., input_schema: _Optional[str] = ..., timeout_seconds: _Optional[int] = ..., max_concurrency: _Optional[int] = ...) -> None: ...

class UpsertSkillResponse(_message.Message):
    __slots__ = ("status", "skill", "created")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SKILL_FIELD_NUMBER: _ClassVar[int]
    CREATED_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    skill: Skill
    created: bool
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., skill: _Optional[_Union[Skill, _Mapping]] = ..., created: _Optional[bool] = ...) -> None: ...

class SetSkillEnabledRequest(_message.Message):
    __slots__ = ("id", "enabled")
    ID_FIELD_NUMBER: _ClassVar[int]
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    id: str
    enabled: bool
    def __init__(self, id: _Optional[str] = ..., enabled: _Optional[bool] = ...) -> None: ...

class SetSkillEnabledResponse(_message.Message):
    __slots__ = ("status", "skill")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SKILL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    skill: Skill
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., skill: _Optional[_Union[Skill, _Mapping]] = ...) -> None: ...

class DeleteSkillRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeleteSkillResponse(_message.Message):
    __slots__ = ("status", "name")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    name: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., name: _Optional[str] = ...) -> None: ...

class ImportPresetSkillsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ImportPresetSkillsResponse(_message.Message):
    __slots__ = ("status", "total", "installed", "skipped", "failed")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    INSTALLED_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    total: int
    installed: int
    skipped: int
    failed: _containers.RepeatedCompositeFieldContainer[PresetSkillFailure]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., total: _Optional[int] = ..., installed: _Optional[int] = ..., skipped: _Optional[int] = ..., failed: _Optional[_Iterable[_Union[PresetSkillFailure, _Mapping]]] = ...) -> None: ...

class PresetSkillFailure(_message.Message):
    __slots__ = ("name", "reason")
    NAME_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    name: str
    reason: str
    def __init__(self, name: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...
