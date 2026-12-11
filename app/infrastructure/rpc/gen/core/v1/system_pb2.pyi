from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ComponentHealth(_message.Message):
    __slots__ = ("name", "healthy", "note")
    NAME_FIELD_NUMBER: _ClassVar[int]
    HEALTHY_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    name: str
    healthy: bool
    note: str
    def __init__(self, name: _Optional[str] = ..., healthy: _Optional[bool] = ..., note: _Optional[str] = ...) -> None: ...

class HealthCheckRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class HealthCheckResponse(_message.Message):
    __slots__ = ("healthy", "version", "started_at", "components", "audit_chain_state", "status", "build_fingerprint")
    HEALTHY_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STARTED_AT_FIELD_NUMBER: _ClassVar[int]
    COMPONENTS_FIELD_NUMBER: _ClassVar[int]
    AUDIT_CHAIN_STATE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    BUILD_FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    healthy: bool
    version: str
    started_at: str
    components: _containers.RepeatedCompositeFieldContainer[ComponentHealth]
    audit_chain_state: str
    status: _common_pb2.Status
    build_fingerprint: str
    def __init__(self, healthy: _Optional[bool] = ..., version: _Optional[str] = ..., started_at: _Optional[str] = ..., components: _Optional[_Iterable[_Union[ComponentHealth, _Mapping]]] = ..., audit_chain_state: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., build_fingerprint: _Optional[str] = ...) -> None: ...

class GetConfigRequest(_message.Message):
    __slots__ = ("keys",)
    KEYS_FIELD_NUMBER: _ClassVar[int]
    keys: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, keys: _Optional[_Iterable[str]] = ...) -> None: ...

class GetConfigResponse(_message.Message):
    __slots__ = ("endpoint", "data_root", "audit_chain_head", "audit_records", "status", "settings")
    class SettingsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    ENDPOINT_FIELD_NUMBER: _ClassVar[int]
    DATA_ROOT_FIELD_NUMBER: _ClassVar[int]
    AUDIT_CHAIN_HEAD_FIELD_NUMBER: _ClassVar[int]
    AUDIT_RECORDS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SETTINGS_FIELD_NUMBER: _ClassVar[int]
    endpoint: str
    data_root: str
    audit_chain_head: str
    audit_records: int
    status: _common_pb2.Status
    settings: _containers.ScalarMap[str, str]
    def __init__(self, endpoint: _Optional[str] = ..., data_root: _Optional[str] = ..., audit_chain_head: _Optional[str] = ..., audit_records: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., settings: _Optional[_Mapping[str, str]] = ...) -> None: ...

class UpdateConfigRequest(_message.Message):
    __slots__ = ("entries", "expected_version")
    class EntriesEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    EXPECTED_VERSION_FIELD_NUMBER: _ClassVar[int]
    entries: _containers.ScalarMap[str, str]
    expected_version: int
    def __init__(self, entries: _Optional[_Mapping[str, str]] = ..., expected_version: _Optional[int] = ...) -> None: ...

class UpdateConfigResponse(_message.Message):
    __slots__ = ("version", "status")
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    version: int
    status: _common_pb2.Status
    def __init__(self, version: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DeleteConfigRequest(_message.Message):
    __slots__ = ("keys",)
    KEYS_FIELD_NUMBER: _ClassVar[int]
    keys: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, keys: _Optional[_Iterable[str]] = ...) -> None: ...

class DeleteConfigResponse(_message.Message):
    __slots__ = ("deleted", "status")
    DELETED_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    deleted: _containers.RepeatedScalarFieldContainer[str]
    status: _common_pb2.Status
    def __init__(self, deleted: _Optional[_Iterable[str]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ResetBusinessDataRequest(_message.Message):
    __slots__ = ("factory",)
    FACTORY_FIELD_NUMBER: _ClassVar[int]
    factory: bool
    def __init__(self, factory: _Optional[bool] = ...) -> None: ...

class ResetBusinessDataResponse(_message.Message):
    __slots__ = ("deleted", "total", "status", "vector_swept")
    class DeletedEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: int
        def __init__(self, key: _Optional[str] = ..., value: _Optional[int] = ...) -> None: ...
    DELETED_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    VECTOR_SWEPT_FIELD_NUMBER: _ClassVar[int]
    deleted: _containers.ScalarMap[str, int]
    total: int
    status: _common_pb2.Status
    vector_swept: bool
    def __init__(self, deleted: _Optional[_Mapping[str, int]] = ..., total: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., vector_swept: _Optional[bool] = ...) -> None: ...

class ReloadConfigRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReloadConfigResponse(_message.Message):
    __slots__ = ("status",)
    STATUS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class BackupDataRequest(_message.Message):
    __slots__ = ("dest_dir",)
    DEST_DIR_FIELD_NUMBER: _ClassVar[int]
    dest_dir: str
    def __init__(self, dest_dir: _Optional[str] = ...) -> None: ...

class BackupDataProgress(_message.Message):
    __slots__ = ("percent", "current", "done", "path", "status")
    PERCENT_FIELD_NUMBER: _ClassVar[int]
    CURRENT_FIELD_NUMBER: _ClassVar[int]
    DONE_FIELD_NUMBER: _ClassVar[int]
    PATH_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    percent: int
    current: str
    done: bool
    path: str
    status: _common_pb2.Status
    def __init__(self, percent: _Optional[int] = ..., current: _Optional[str] = ..., done: _Optional[bool] = ..., path: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class RestoreDataRequest(_message.Message):
    __slots__ = ("backup_path",)
    BACKUP_PATH_FIELD_NUMBER: _ClassVar[int]
    backup_path: str
    def __init__(self, backup_path: _Optional[str] = ...) -> None: ...

class RestoreDataResponse(_message.Message):
    __slots__ = ("status", "staged", "restart_required", "message", "pre_backup")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STAGED_FIELD_NUMBER: _ClassVar[int]
    RESTART_REQUIRED_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    PRE_BACKUP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    staged: bool
    restart_required: bool
    message: str
    pre_backup: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., staged: _Optional[bool] = ..., restart_required: _Optional[bool] = ..., message: _Optional[str] = ..., pre_backup: _Optional[str] = ...) -> None: ...

class BackupFile(_message.Message):
    __slots__ = ("name", "bytes", "created_at")
    NAME_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    name: str
    bytes: int
    created_at: str
    def __init__(self, name: _Optional[str] = ..., bytes: _Optional[int] = ..., created_at: _Optional[str] = ...) -> None: ...

class ListBackupsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ListBackupsResponse(_message.Message):
    __slots__ = ("items", "target", "kept", "status")
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    KEPT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    items: _containers.RepeatedCompositeFieldContainer[BackupFile]
    target: str
    kept: int
    status: _common_pb2.Status
    def __init__(self, items: _Optional[_Iterable[_Union[BackupFile, _Mapping]]] = ..., target: _Optional[str] = ..., kept: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DeleteBackupRequest(_message.Message):
    __slots__ = ("name",)
    NAME_FIELD_NUMBER: _ClassVar[int]
    name: str
    def __init__(self, name: _Optional[str] = ...) -> None: ...

class DeleteBackupResponse(_message.Message):
    __slots__ = ("status",)
    STATUS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetStorageUsageRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class StorageUsage(_message.Message):
    __slots__ = ("key", "bytes", "measurable", "healthy", "note", "path")
    KEY_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    MEASURABLE_FIELD_NUMBER: _ClassVar[int]
    HEALTHY_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    PATH_FIELD_NUMBER: _ClassVar[int]
    key: str
    bytes: int
    measurable: bool
    healthy: bool
    note: str
    path: str
    def __init__(self, key: _Optional[str] = ..., bytes: _Optional[int] = ..., measurable: _Optional[bool] = ..., healthy: _Optional[bool] = ..., note: _Optional[str] = ..., path: _Optional[str] = ...) -> None: ...

class GetStorageUsageResponse(_message.Message):
    __slots__ = ("items", "status")
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    items: _containers.RepeatedCompositeFieldContainer[StorageUsage]
    status: _common_pb2.Status
    def __init__(self, items: _Optional[_Iterable[_Union[StorageUsage, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class LogFileInfo(_message.Message):
    __slots__ = ("name", "component", "bytes", "updated_at", "writable", "note", "level")
    NAME_FIELD_NUMBER: _ClassVar[int]
    COMPONENT_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    WRITABLE_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    name: str
    component: str
    bytes: int
    updated_at: str
    writable: bool
    note: str
    level: str
    def __init__(self, name: _Optional[str] = ..., component: _Optional[str] = ..., bytes: _Optional[int] = ..., updated_at: _Optional[str] = ..., writable: _Optional[bool] = ..., note: _Optional[str] = ..., level: _Optional[str] = ...) -> None: ...

class ListLogFilesRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ListLogFilesResponse(_message.Message):
    __slots__ = ("files", "root", "status")
    FILES_FIELD_NUMBER: _ClassVar[int]
    ROOT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    files: _containers.RepeatedCompositeFieldContainer[LogFileInfo]
    root: str
    status: _common_pb2.Status
    def __init__(self, files: _Optional[_Iterable[_Union[LogFileInfo, _Mapping]]] = ..., root: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class LogLine(_message.Message):
    __slots__ = ("time", "level", "component", "message", "file")
    TIME_FIELD_NUMBER: _ClassVar[int]
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    COMPONENT_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    FILE_FIELD_NUMBER: _ClassVar[int]
    time: str
    level: str
    component: str
    message: str
    file: str
    def __init__(self, time: _Optional[str] = ..., level: _Optional[str] = ..., component: _Optional[str] = ..., message: _Optional[str] = ..., file: _Optional[str] = ...) -> None: ...

class QueryLogsRequest(_message.Message):
    __slots__ = ("component", "level", "keyword", "limit", "since")
    COMPONENT_FIELD_NUMBER: _ClassVar[int]
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    SINCE_FIELD_NUMBER: _ClassVar[int]
    component: str
    level: str
    keyword: str
    limit: int
    since: str
    def __init__(self, component: _Optional[str] = ..., level: _Optional[str] = ..., keyword: _Optional[str] = ..., limit: _Optional[int] = ..., since: _Optional[str] = ...) -> None: ...

class QueryLogsResponse(_message.Message):
    __slots__ = ("lines", "scanned", "truncated", "note", "status")
    LINES_FIELD_NUMBER: _ClassVar[int]
    SCANNED_FIELD_NUMBER: _ClassVar[int]
    TRUNCATED_FIELD_NUMBER: _ClassVar[int]
    NOTE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    lines: _containers.RepeatedCompositeFieldContainer[LogLine]
    scanned: int
    truncated: bool
    note: str
    status: _common_pb2.Status
    def __init__(self, lines: _Optional[_Iterable[_Union[LogLine, _Mapping]]] = ..., scanned: _Optional[int] = ..., truncated: _Optional[bool] = ..., note: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
