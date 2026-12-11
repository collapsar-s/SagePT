from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ReportTable(_message.Message):
    __slots__ = ("columns", "rows")
    COLUMNS_FIELD_NUMBER: _ClassVar[int]
    ROWS_FIELD_NUMBER: _ClassVar[int]
    columns: _containers.RepeatedScalarFieldContainer[str]
    rows: _containers.RepeatedCompositeFieldContainer[ReportRow]
    def __init__(self, columns: _Optional[_Iterable[str]] = ..., rows: _Optional[_Iterable[_Union[ReportRow, _Mapping]]] = ...) -> None: ...

class ReportRow(_message.Message):
    __slots__ = ("cells",)
    CELLS_FIELD_NUMBER: _ClassVar[int]
    cells: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, cells: _Optional[_Iterable[str]] = ...) -> None: ...

class ReportBlock(_message.Message):
    __slots__ = ("kind", "text", "code", "code_title", "table")
    KIND_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    CODE_FIELD_NUMBER: _ClassVar[int]
    CODE_TITLE_FIELD_NUMBER: _ClassVar[int]
    TABLE_FIELD_NUMBER: _ClassVar[int]
    kind: str
    text: str
    code: str
    code_title: str
    table: ReportTable
    def __init__(self, kind: _Optional[str] = ..., text: _Optional[str] = ..., code: _Optional[str] = ..., code_title: _Optional[str] = ..., table: _Optional[_Union[ReportTable, _Mapping]] = ...) -> None: ...

class ReportContent(_message.Message):
    __slots__ = ("title", "meta_lines", "blocks")
    TITLE_FIELD_NUMBER: _ClassVar[int]
    META_LINES_FIELD_NUMBER: _ClassVar[int]
    BLOCKS_FIELD_NUMBER: _ClassVar[int]
    title: str
    meta_lines: _containers.RepeatedScalarFieldContainer[str]
    blocks: _containers.RepeatedCompositeFieldContainer[ReportBlock]
    def __init__(self, title: _Optional[str] = ..., meta_lines: _Optional[_Iterable[str]] = ..., blocks: _Optional[_Iterable[_Union[ReportBlock, _Mapping]]] = ...) -> None: ...

class GenerateReportRequest(_message.Message):
    __slots__ = ("project_id", "title", "format", "file_path", "text_payload", "content")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    FORMAT_FIELD_NUMBER: _ClassVar[int]
    FILE_PATH_FIELD_NUMBER: _ClassVar[int]
    TEXT_PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    title: str
    format: str
    file_path: str
    text_payload: str
    content: ReportContent
    def __init__(self, project_id: _Optional[str] = ..., title: _Optional[str] = ..., format: _Optional[str] = ..., file_path: _Optional[str] = ..., text_payload: _Optional[str] = ..., content: _Optional[_Union[ReportContent, _Mapping]] = ...) -> None: ...

class GenerateReportResponse(_message.Message):
    __slots__ = ("status", "record")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    record: ReportRecord
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., record: _Optional[_Union[ReportRecord, _Mapping]] = ...) -> None: ...

class ReportRecord(_message.Message):
    __slots__ = ("id", "project_id", "title", "format", "file_path", "file_sha256", "file_hmac", "chain_seq", "created_at", "verify_status")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    FORMAT_FIELD_NUMBER: _ClassVar[int]
    FILE_PATH_FIELD_NUMBER: _ClassVar[int]
    FILE_SHA256_FIELD_NUMBER: _ClassVar[int]
    FILE_HMAC_FIELD_NUMBER: _ClassVar[int]
    CHAIN_SEQ_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    VERIFY_STATUS_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    title: str
    format: str
    file_path: str
    file_sha256: str
    file_hmac: str
    chain_seq: int
    created_at: str
    verify_status: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., title: _Optional[str] = ..., format: _Optional[str] = ..., file_path: _Optional[str] = ..., file_sha256: _Optional[str] = ..., file_hmac: _Optional[str] = ..., chain_seq: _Optional[int] = ..., created_at: _Optional[str] = ..., verify_status: _Optional[str] = ...) -> None: ...

class ListReportsRequest(_message.Message):
    __slots__ = ("project_id", "page")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    page: _common_pb2.PageRequest
    def __init__(self, project_id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListReportsResponse(_message.Message):
    __slots__ = ("status", "reports", "total")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REPORTS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    reports: _containers.RepeatedCompositeFieldContainer[ReportRecord]
    total: int
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., reports: _Optional[_Iterable[_Union[ReportRecord, _Mapping]]] = ..., total: _Optional[int] = ...) -> None: ...

class VerifyReportRequest(_message.Message):
    __slots__ = ("report_id",)
    REPORT_ID_FIELD_NUMBER: _ClassVar[int]
    report_id: str
    def __init__(self, report_id: _Optional[str] = ...) -> None: ...

class VerifyReportResponse(_message.Message):
    __slots__ = ("status", "record", "verify_status")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RECORD_FIELD_NUMBER: _ClassVar[int]
    VERIFY_STATUS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    record: ReportRecord
    verify_status: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., record: _Optional[_Union[ReportRecord, _Mapping]] = ..., verify_status: _Optional[str] = ...) -> None: ...
