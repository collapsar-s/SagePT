from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Vuln(_message.Message):
    __slots__ = ("id", "project_id", "title", "vuln_type", "severity", "status", "cve_id", "affected_asset", "description", "source", "found_at", "created_at", "updated_at", "poc_id", "poc_result")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    VULN_TYPE_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CVE_ID_FIELD_NUMBER: _ClassVar[int]
    AFFECTED_ASSET_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    FOUND_AT_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    POC_ID_FIELD_NUMBER: _ClassVar[int]
    POC_RESULT_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    title: str
    vuln_type: str
    severity: str
    status: str
    cve_id: str
    affected_asset: str
    description: str
    source: str
    found_at: str
    created_at: str
    updated_at: str
    poc_id: str
    poc_result: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., title: _Optional[str] = ..., vuln_type: _Optional[str] = ..., severity: _Optional[str] = ..., status: _Optional[str] = ..., cve_id: _Optional[str] = ..., affected_asset: _Optional[str] = ..., description: _Optional[str] = ..., source: _Optional[str] = ..., found_at: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., poc_id: _Optional[str] = ..., poc_result: _Optional[str] = ...) -> None: ...

class VulnEvidence(_message.Message):
    __slots__ = ("raw_request", "raw_response", "notes")
    RAW_REQUEST_FIELD_NUMBER: _ClassVar[int]
    RAW_RESPONSE_FIELD_NUMBER: _ClassVar[int]
    NOTES_FIELD_NUMBER: _ClassVar[int]
    raw_request: str
    raw_response: str
    notes: str
    def __init__(self, raw_request: _Optional[str] = ..., raw_response: _Optional[str] = ..., notes: _Optional[str] = ...) -> None: ...

class UpdateVulnRequest(_message.Message):
    __slots__ = ("id", "title", "vuln_type", "severity", "cve_id", "affected_asset", "description")
    ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    VULN_TYPE_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    CVE_ID_FIELD_NUMBER: _ClassVar[int]
    AFFECTED_ASSET_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    id: str
    title: str
    vuln_type: str
    severity: str
    cve_id: str
    affected_asset: str
    description: str
    def __init__(self, id: _Optional[str] = ..., title: _Optional[str] = ..., vuln_type: _Optional[str] = ..., severity: _Optional[str] = ..., cve_id: _Optional[str] = ..., affected_asset: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class UpdateVulnResponse(_message.Message):
    __slots__ = ("vuln", "status")
    VULN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    vuln: Vuln
    status: _common_pb2.Status
    def __init__(self, vuln: _Optional[_Union[Vuln, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListVulnsRequest(_message.Message):
    __slots__ = ("project_id", "severity", "status", "keyword", "page")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    severity: str
    status: str
    keyword: str
    page: _common_pb2.PageRequest
    def __init__(self, project_id: _Optional[str] = ..., severity: _Optional[str] = ..., status: _Optional[str] = ..., keyword: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListVulnsResponse(_message.Message):
    __slots__ = ("vulns", "page", "status")
    VULNS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    vulns: _containers.RepeatedCompositeFieldContainer[Vuln]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, vulns: _Optional[_Iterable[_Union[Vuln, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class CreateVulnRequest(_message.Message):
    __slots__ = ("project_id", "title", "vuln_type", "severity", "cve_id", "affected_asset", "description")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    VULN_TYPE_FIELD_NUMBER: _ClassVar[int]
    SEVERITY_FIELD_NUMBER: _ClassVar[int]
    CVE_ID_FIELD_NUMBER: _ClassVar[int]
    AFFECTED_ASSET_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    title: str
    vuln_type: str
    severity: str
    cve_id: str
    affected_asset: str
    description: str
    def __init__(self, project_id: _Optional[str] = ..., title: _Optional[str] = ..., vuln_type: _Optional[str] = ..., severity: _Optional[str] = ..., cve_id: _Optional[str] = ..., affected_asset: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class CreateVulnResponse(_message.Message):
    __slots__ = ("vuln", "status")
    VULN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    vuln: Vuln
    status: _common_pb2.Status
    def __init__(self, vuln: _Optional[_Union[Vuln, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetVulnRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetVulnResponse(_message.Message):
    __slots__ = ("vuln", "evidence", "allowed_next", "status")
    VULN_FIELD_NUMBER: _ClassVar[int]
    EVIDENCE_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_NEXT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    vuln: Vuln
    evidence: VulnEvidence
    allowed_next: _containers.RepeatedScalarFieldContainer[str]
    status: _common_pb2.Status
    def __init__(self, vuln: _Optional[_Union[Vuln, _Mapping]] = ..., evidence: _Optional[_Union[VulnEvidence, _Mapping]] = ..., allowed_next: _Optional[_Iterable[str]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class UpdateVulnStatusRequest(_message.Message):
    __slots__ = ("id", "to_status", "note", "evidence")
    ID_FIELD_NUMBER: _ClassVar[int]
    TO_STATUS_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    EVIDENCE_FIELD_NUMBER: _ClassVar[int]
    id: str
    to_status: str
    note: str
    evidence: VulnEvidence
    def __init__(self, id: _Optional[str] = ..., to_status: _Optional[str] = ..., note: _Optional[str] = ..., evidence: _Optional[_Union[VulnEvidence, _Mapping]] = ...) -> None: ...

class UpdateVulnStatusResponse(_message.Message):
    __slots__ = ("vuln", "status")
    VULN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    vuln: Vuln
    status: _common_pb2.Status
    def __init__(self, vuln: _Optional[_Union[Vuln, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
