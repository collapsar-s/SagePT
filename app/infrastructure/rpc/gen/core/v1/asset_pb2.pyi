from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Asset(_message.Message):
    __slots__ = ("id", "project_id", "host", "port", "type", "name", "state", "risk", "tags", "source_task_id", "first_seen_at", "last_seen_at", "value")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    HOST_FIELD_NUMBER: _ClassVar[int]
    PORT_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    RISK_FIELD_NUMBER: _ClassVar[int]
    TAGS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    FIRST_SEEN_AT_FIELD_NUMBER: _ClassVar[int]
    LAST_SEEN_AT_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    host: str
    port: int
    type: str
    name: str
    state: str
    risk: str
    tags: str
    source_task_id: str
    first_seen_at: str
    last_seen_at: str
    value: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., host: _Optional[str] = ..., port: _Optional[int] = ..., type: _Optional[str] = ..., name: _Optional[str] = ..., state: _Optional[str] = ..., risk: _Optional[str] = ..., tags: _Optional[str] = ..., source_task_id: _Optional[str] = ..., first_seen_at: _Optional[str] = ..., last_seen_at: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...

class ListAssetsRequest(_message.Message):
    __slots__ = ("project_id", "state", "keyword", "page")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    state: str
    keyword: str
    page: _common_pb2.PageRequest
    def __init__(self, project_id: _Optional[str] = ..., state: _Optional[str] = ..., keyword: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListAssetsResponse(_message.Message):
    __slots__ = ("assets", "page", "status")
    ASSETS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    assets: _containers.RepeatedCompositeFieldContainer[Asset]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, assets: _Optional[_Iterable[_Union[Asset, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class AssetChange(_message.Message):
    __slots__ = ("id", "asset_id", "asset_name", "project_id", "change_type", "before_value", "after_value", "source_task_id", "changed_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    ASSET_ID_FIELD_NUMBER: _ClassVar[int]
    ASSET_NAME_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    CHANGE_TYPE_FIELD_NUMBER: _ClassVar[int]
    BEFORE_VALUE_FIELD_NUMBER: _ClassVar[int]
    AFTER_VALUE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    CHANGED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    asset_id: str
    asset_name: str
    project_id: str
    change_type: str
    before_value: str
    after_value: str
    source_task_id: str
    changed_at: str
    def __init__(self, id: _Optional[str] = ..., asset_id: _Optional[str] = ..., asset_name: _Optional[str] = ..., project_id: _Optional[str] = ..., change_type: _Optional[str] = ..., before_value: _Optional[str] = ..., after_value: _Optional[str] = ..., source_task_id: _Optional[str] = ..., changed_at: _Optional[str] = ...) -> None: ...

class ListAssetChangesRequest(_message.Message):
    __slots__ = ("project_id", "change_type", "page")
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    CHANGE_TYPE_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    change_type: str
    page: _common_pb2.PageRequest
    def __init__(self, project_id: _Optional[str] = ..., change_type: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListAssetChangesResponse(_message.Message):
    __slots__ = ("changes", "page", "status")
    CHANGES_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    changes: _containers.RepeatedCompositeFieldContainer[AssetChange]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, changes: _Optional[_Iterable[_Union[AssetChange, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class AssetRelation(_message.Message):
    __slots__ = ("id", "project_id", "from_asset_id", "from_asset_name", "from_asset_type", "to_asset_id", "to_asset_name", "to_asset_type", "relation_type", "source_task_id", "first_seen_at", "last_seen_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    FROM_ASSET_ID_FIELD_NUMBER: _ClassVar[int]
    FROM_ASSET_NAME_FIELD_NUMBER: _ClassVar[int]
    FROM_ASSET_TYPE_FIELD_NUMBER: _ClassVar[int]
    TO_ASSET_ID_FIELD_NUMBER: _ClassVar[int]
    TO_ASSET_NAME_FIELD_NUMBER: _ClassVar[int]
    TO_ASSET_TYPE_FIELD_NUMBER: _ClassVar[int]
    RELATION_TYPE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    FIRST_SEEN_AT_FIELD_NUMBER: _ClassVar[int]
    LAST_SEEN_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    from_asset_id: str
    from_asset_name: str
    from_asset_type: str
    to_asset_id: str
    to_asset_name: str
    to_asset_type: str
    relation_type: str
    source_task_id: str
    first_seen_at: str
    last_seen_at: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., from_asset_id: _Optional[str] = ..., from_asset_name: _Optional[str] = ..., from_asset_type: _Optional[str] = ..., to_asset_id: _Optional[str] = ..., to_asset_name: _Optional[str] = ..., to_asset_type: _Optional[str] = ..., relation_type: _Optional[str] = ..., source_task_id: _Optional[str] = ..., first_seen_at: _Optional[str] = ..., last_seen_at: _Optional[str] = ...) -> None: ...

class ListAssetRelationsRequest(_message.Message):
    __slots__ = ("project_id",)
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    project_id: str
    def __init__(self, project_id: _Optional[str] = ...) -> None: ...

class ListAssetRelationsResponse(_message.Message):
    __slots__ = ("relations", "total", "status")
    RELATIONS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    relations: _containers.RepeatedCompositeFieldContainer[AssetRelation]
    total: int
    status: _common_pb2.Status
    def __init__(self, relations: _Optional[_Iterable[_Union[AssetRelation, _Mapping]]] = ..., total: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
