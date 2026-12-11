from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Poc(_message.Message):
    __slots__ = ("id", "name", "cve", "type", "definition", "template_path", "scope_ports", "severity", "tags", "sha256", "created_at", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    CVE_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    TEMPLATE_PATH_FIELD_NUMBER: _ClassVar[int]
    SCOPE_PORTS_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    TAGS_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    cve: str
    type: str
    definition: str
    template_path: str
    scope_ports: _containers.RepeatedScalarFieldContainer[int]
    severity: str
    tags: _containers.RepeatedScalarFieldContainer[str]
    sha256: str
    created_at: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., cve: _Optional[str] = ..., type: _Optional[str] = ..., definition: _Optional[str] = ..., template_path: _Optional[str] = ..., scope_ports: _Optional[_Iterable[int]] = ..., severity: _Optional[str] = ..., tags: _Optional[_Iterable[str]] = ..., sha256: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class ListPocsRequest(_message.Message):
    __slots__ = ("keyword", "type", "severity", "page")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    type: str
    severity: str
    page: _common_pb2.PageRequest
    def __init__(self, keyword: _Optional[str] = ..., type: _Optional[str] = ..., severity: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListPocsResponse(_message.Message):
    __slots__ = ("pocs", "page", "status")
    POCS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    pocs: _containers.RepeatedCompositeFieldContainer[Poc]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, pocs: _Optional[_Iterable[_Union[Poc, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class InstallPocRequest(_message.Message):
    __slots__ = ("name", "type", "definition", "template_path", "cve", "severity", "scope_ports", "tags")
    NAME_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    TEMPLATE_PATH_FIELD_NUMBER: _ClassVar[int]
    CVE_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    SCOPE_PORTS_FIELD_NUMBER: _ClassVar[int]
    TAGS_FIELD_NUMBER: _ClassVar[int]
    name: str
    type: str
    definition: str
    template_path: str
    cve: str
    severity: str
    scope_ports: _containers.RepeatedScalarFieldContainer[int]
    tags: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, name: _Optional[str] = ..., type: _Optional[str] = ..., definition: _Optional[str] = ..., template_path: _Optional[str] = ..., cve: _Optional[str] = ..., severity: _Optional[str] = ..., scope_ports: _Optional[_Iterable[int]] = ..., tags: _Optional[_Iterable[str]] = ...) -> None: ...

class InstallPocResponse(_message.Message):
    __slots__ = ("poc", "status")
    POC_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    poc: Poc
    status: _common_pb2.Status
    def __init__(self, poc: _Optional[_Union[Poc, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ImportPresetPocsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class PresetPocFailure(_message.Message):
    __slots__ = ("name", "reason")
    NAME_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    name: str
    reason: str
    def __init__(self, name: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class ImportPresetPocsResponse(_message.Message):
    __slots__ = ("total", "installed", "skipped", "failed", "status")
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    INSTALLED_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    total: int
    installed: int
    skipped: int
    failed: _containers.RepeatedCompositeFieldContainer[PresetPocFailure]
    status: _common_pb2.Status
    def __init__(self, total: _Optional[int] = ..., installed: _Optional[int] = ..., skipped: _Optional[int] = ..., failed: _Optional[_Iterable[_Union[PresetPocFailure, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DeletePocRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeletePocResponse(_message.Message):
    __slots__ = ("status",)
    STATUS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
