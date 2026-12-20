from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class KnowledgeDoc(_message.Message):
    __slots__ = ("id", "collection", "source_type", "source_id", "title", "content_hash", "chunk_count", "meta", "vector_status", "tokenizer_version", "updated_at", "owner_kind", "logical_id", "version_no", "system_version", "origin_kind", "origin_logical_id", "origin_version_no", "origin_title", "origin_doc_id", "withdrawn_at", "withdrawn_reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TYPE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    CHUNK_COUNT_FIELD_NUMBER: _ClassVar[int]
    META_FIELD_NUMBER: _ClassVar[int]
    VECTOR_STATUS_FIELD_NUMBER: _ClassVar[int]
    TOKENIZER_VERSION_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    OWNER_KIND_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_VERSION_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_KIND_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_TITLE_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_DOC_ID_FIELD_NUMBER: _ClassVar[int]
    WITHDRAWN_AT_FIELD_NUMBER: _ClassVar[int]
    WITHDRAWN_REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    collection: str
    source_type: str
    source_id: str
    title: str
    content_hash: str
    chunk_count: int
    meta: str
    vector_status: str
    tokenizer_version: str
    updated_at: str
    owner_kind: str
    logical_id: str
    version_no: int
    system_version: str
    origin_kind: str
    origin_logical_id: str
    origin_version_no: int
    origin_title: str
    origin_doc_id: str
    withdrawn_at: str
    withdrawn_reason: str
    def __init__(self, id: _Optional[str] = ..., collection: _Optional[str] = ..., source_type: _Optional[str] = ..., source_id: _Optional[str] = ..., title: _Optional[str] = ..., content_hash: _Optional[str] = ..., chunk_count: _Optional[int] = ..., meta: _Optional[str] = ..., vector_status: _Optional[str] = ..., tokenizer_version: _Optional[str] = ..., updated_at: _Optional[str] = ..., owner_kind: _Optional[str] = ..., logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., system_version: _Optional[str] = ..., origin_kind: _Optional[str] = ..., origin_logical_id: _Optional[str] = ..., origin_version_no: _Optional[int] = ..., origin_title: _Optional[str] = ..., origin_doc_id: _Optional[str] = ..., withdrawn_at: _Optional[str] = ..., withdrawn_reason: _Optional[str] = ...) -> None: ...

class KnowledgeChunk(_message.Message):
    __slots__ = ("id", "chunk_index", "text", "token_count")
    ID_FIELD_NUMBER: _ClassVar[int]
    CHUNK_INDEX_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    TOKEN_COUNT_FIELD_NUMBER: _ClassVar[int]
    id: str
    chunk_index: int
    text: str
    token_count: int
    def __init__(self, id: _Optional[str] = ..., chunk_index: _Optional[int] = ..., text: _Optional[str] = ..., token_count: _Optional[int] = ...) -> None: ...

class KnowledgeHit(_message.Message):
    __slots__ = ("chunk_id", "doc_id", "doc_title", "collection", "chunk_index", "text", "rank", "source_type", "source_id", "meta", "owner_kind", "logical_id", "version_no", "system_version", "content_hash")
    CHUNK_ID_FIELD_NUMBER: _ClassVar[int]
    DOC_ID_FIELD_NUMBER: _ClassVar[int]
    DOC_TITLE_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    CHUNK_INDEX_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    RANK_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TYPE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_ID_FIELD_NUMBER: _ClassVar[int]
    META_FIELD_NUMBER: _ClassVar[int]
    OWNER_KIND_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_VERSION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    chunk_id: str
    doc_id: str
    doc_title: str
    collection: str
    chunk_index: str
    text: str
    rank: float
    source_type: str
    source_id: str
    meta: str
    owner_kind: str
    logical_id: str
    version_no: int
    system_version: str
    content_hash: str
    def __init__(self, chunk_id: _Optional[str] = ..., doc_id: _Optional[str] = ..., doc_title: _Optional[str] = ..., collection: _Optional[str] = ..., chunk_index: _Optional[str] = ..., text: _Optional[str] = ..., rank: _Optional[float] = ..., source_type: _Optional[str] = ..., source_id: _Optional[str] = ..., meta: _Optional[str] = ..., owner_kind: _Optional[str] = ..., logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., system_version: _Optional[str] = ..., content_hash: _Optional[str] = ...) -> None: ...

class ListKnowledgeDocsRequest(_message.Message):
    __slots__ = ("page", "keyword", "file_type")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    FILE_TYPE_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    keyword: str
    file_type: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., keyword: _Optional[str] = ..., file_type: _Optional[str] = ...) -> None: ...

class ListKnowledgeDocsResponse(_message.Message):
    __slots__ = ("status", "docs", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DOCS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    docs: _containers.RepeatedCompositeFieldContainer[KnowledgeDoc]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., docs: _Optional[_Iterable[_Union[KnowledgeDoc, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class GetKnowledgeDocRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetKnowledgeDocResponse(_message.Message):
    __slots__ = ("status", "doc", "chunks")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DOC_FIELD_NUMBER: _ClassVar[int]
    CHUNKS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    doc: KnowledgeDoc
    chunks: _containers.RepeatedCompositeFieldContainer[KnowledgeChunk]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., doc: _Optional[_Union[KnowledgeDoc, _Mapping]] = ..., chunks: _Optional[_Iterable[_Union[KnowledgeChunk, _Mapping]]] = ...) -> None: ...

class UpsertKnowledgeDocRequest(_message.Message):
    __slots__ = ("title", "file_type", "content")
    TITLE_FIELD_NUMBER: _ClassVar[int]
    FILE_TYPE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    title: str
    file_type: str
    content: str
    def __init__(self, title: _Optional[str] = ..., file_type: _Optional[str] = ..., content: _Optional[str] = ...) -> None: ...

class UpsertKnowledgeDocResponse(_message.Message):
    __slots__ = ("status", "doc")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DOC_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    doc: KnowledgeDoc
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., doc: _Optional[_Union[KnowledgeDoc, _Mapping]] = ...) -> None: ...

class DeleteKnowledgeDocRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeleteKnowledgeDocResponse(_message.Message):
    __slots__ = ("status", "title", "chunk_count")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CHUNK_COUNT_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    title: str
    chunk_count: int
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., title: _Optional[str] = ..., chunk_count: _Optional[int] = ...) -> None: ...

class PayloadCategoryCount(_message.Message):
    __slots__ = ("category", "subcategory", "count")
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    SUBCATEGORY_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    category: str
    subcategory: str
    count: int
    def __init__(self, category: _Optional[str] = ..., subcategory: _Optional[str] = ..., count: _Optional[int] = ...) -> None: ...

class ListPayloadCategoriesRequest(_message.Message):
    __slots__ = ("kind",)
    KIND_FIELD_NUMBER: _ClassVar[int]
    kind: str
    def __init__(self, kind: _Optional[str] = ...) -> None: ...

class ListPayloadCategoriesResponse(_message.Message):
    __slots__ = ("status", "categories")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CATEGORIES_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    categories: _containers.RepeatedCompositeFieldContainer[PayloadCategoryCount]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., categories: _Optional[_Iterable[_Union[PayloadCategoryCount, _Mapping]]] = ...) -> None: ...

class PayloadItem(_message.Message):
    __slots__ = ("id", "external_id", "title", "category", "subcategory", "tags", "platform", "difficulty", "waf_count", "cmd_count", "sync_status", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    SUBCATEGORY_FIELD_NUMBER: _ClassVar[int]
    TAGS_FIELD_NUMBER: _ClassVar[int]
    PLATFORM_FIELD_NUMBER: _ClassVar[int]
    DIFFICULTY_FIELD_NUMBER: _ClassVar[int]
    WAF_COUNT_FIELD_NUMBER: _ClassVar[int]
    CMD_COUNT_FIELD_NUMBER: _ClassVar[int]
    SYNC_STATUS_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    external_id: str
    title: str
    category: str
    subcategory: str
    tags: str
    platform: str
    difficulty: str
    waf_count: int
    cmd_count: int
    sync_status: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., external_id: _Optional[str] = ..., title: _Optional[str] = ..., category: _Optional[str] = ..., subcategory: _Optional[str] = ..., tags: _Optional[str] = ..., platform: _Optional[str] = ..., difficulty: _Optional[str] = ..., waf_count: _Optional[int] = ..., cmd_count: _Optional[int] = ..., sync_status: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class ListPayloadItemsRequest(_message.Message):
    __slots__ = ("kind", "category", "subcategory", "keyword", "limit")
    KIND_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    SUBCATEGORY_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    kind: str
    category: str
    subcategory: str
    keyword: str
    limit: int
    def __init__(self, kind: _Optional[str] = ..., category: _Optional[str] = ..., subcategory: _Optional[str] = ..., keyword: _Optional[str] = ..., limit: _Optional[int] = ...) -> None: ...

class ListPayloadItemsResponse(_message.Message):
    __slots__ = ("status", "items")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    items: _containers.RepeatedCompositeFieldContainer[PayloadItem]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., items: _Optional[_Iterable[_Union[PayloadItem, _Mapping]]] = ...) -> None: ...

class PayloadWafVariant(_message.Message):
    __slots__ = ("title", "command", "description", "platform")
    TITLE_FIELD_NUMBER: _ClassVar[int]
    COMMAND_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    PLATFORM_FIELD_NUMBER: _ClassVar[int]
    title: str
    command: str
    description: str
    platform: str
    def __init__(self, title: _Optional[str] = ..., command: _Optional[str] = ..., description: _Optional[str] = ..., platform: _Optional[str] = ...) -> None: ...

class PayloadDetail(_message.Message):
    __slots__ = ("id", "external_id", "title", "category", "subcategory", "tags", "platform", "difficulty", "content", "waf_variants", "extra", "origin", "sync_status", "kb_doc_id", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    SUBCATEGORY_FIELD_NUMBER: _ClassVar[int]
    TAGS_FIELD_NUMBER: _ClassVar[int]
    PLATFORM_FIELD_NUMBER: _ClassVar[int]
    DIFFICULTY_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    WAF_VARIANTS_FIELD_NUMBER: _ClassVar[int]
    EXTRA_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_FIELD_NUMBER: _ClassVar[int]
    SYNC_STATUS_FIELD_NUMBER: _ClassVar[int]
    KB_DOC_ID_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    external_id: str
    title: str
    category: str
    subcategory: str
    tags: str
    platform: str
    difficulty: str
    content: str
    waf_variants: _containers.RepeatedCompositeFieldContainer[PayloadWafVariant]
    extra: str
    origin: str
    sync_status: str
    kb_doc_id: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., external_id: _Optional[str] = ..., title: _Optional[str] = ..., category: _Optional[str] = ..., subcategory: _Optional[str] = ..., tags: _Optional[str] = ..., platform: _Optional[str] = ..., difficulty: _Optional[str] = ..., content: _Optional[str] = ..., waf_variants: _Optional[_Iterable[_Union[PayloadWafVariant, _Mapping]]] = ..., extra: _Optional[str] = ..., origin: _Optional[str] = ..., sync_status: _Optional[str] = ..., kb_doc_id: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class ToolCommandDetail(_message.Message):
    __slots__ = ("id", "external_id", "tool_name", "category", "platform", "install", "commands", "refs", "extra", "origin", "sync_status", "kb_doc_id", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    EXTERNAL_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_NAME_FIELD_NUMBER: _ClassVar[int]
    CATEGORY_FIELD_NUMBER: _ClassVar[int]
    PLATFORM_FIELD_NUMBER: _ClassVar[int]
    INSTALL_FIELD_NUMBER: _ClassVar[int]
    COMMANDS_FIELD_NUMBER: _ClassVar[int]
    REFS_FIELD_NUMBER: _ClassVar[int]
    EXTRA_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_FIELD_NUMBER: _ClassVar[int]
    SYNC_STATUS_FIELD_NUMBER: _ClassVar[int]
    KB_DOC_ID_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    external_id: str
    tool_name: str
    category: str
    platform: str
    install: str
    commands: str
    refs: str
    extra: str
    origin: str
    sync_status: str
    kb_doc_id: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., external_id: _Optional[str] = ..., tool_name: _Optional[str] = ..., category: _Optional[str] = ..., platform: _Optional[str] = ..., install: _Optional[str] = ..., commands: _Optional[str] = ..., refs: _Optional[str] = ..., extra: _Optional[str] = ..., origin: _Optional[str] = ..., sync_status: _Optional[str] = ..., kb_doc_id: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class GetPayloadDetailRequest(_message.Message):
    __slots__ = ("kind", "id")
    KIND_FIELD_NUMBER: _ClassVar[int]
    ID_FIELD_NUMBER: _ClassVar[int]
    kind: str
    id: str
    def __init__(self, kind: _Optional[str] = ..., id: _Optional[str] = ...) -> None: ...

class GetPayloadDetailResponse(_message.Message):
    __slots__ = ("status", "payload", "tool")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    payload: PayloadDetail
    tool: ToolCommandDetail
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., payload: _Optional[_Union[PayloadDetail, _Mapping]] = ..., tool: _Optional[_Union[ToolCommandDetail, _Mapping]] = ...) -> None: ...

class ImportPayloadDataRequest(_message.Message):
    __slots__ = ("dry_run", "mode", "data")
    DRY_RUN_FIELD_NUMBER: _ClassVar[int]
    MODE_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    dry_run: bool
    mode: str
    data: bytes
    def __init__(self, dry_run: _Optional[bool] = ..., mode: _Optional[str] = ..., data: _Optional[bytes] = ...) -> None: ...

class ImportBadItem(_message.Message):
    __slots__ = ("kind", "name", "reason")
    KIND_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    kind: str
    name: str
    reason: str
    def __init__(self, kind: _Optional[str] = ..., name: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class ImportPayloadDataResponse(_message.Message):
    __slots__ = ("status", "dry_run", "payloads_total", "tools_total", "payloads_written", "tools_written", "payloads_skipped", "tools_skipped", "bad_payloads", "bad_tools", "bad_items")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DRY_RUN_FIELD_NUMBER: _ClassVar[int]
    PAYLOADS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    TOOLS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    PAYLOADS_WRITTEN_FIELD_NUMBER: _ClassVar[int]
    TOOLS_WRITTEN_FIELD_NUMBER: _ClassVar[int]
    PAYLOADS_SKIPPED_FIELD_NUMBER: _ClassVar[int]
    TOOLS_SKIPPED_FIELD_NUMBER: _ClassVar[int]
    BAD_PAYLOADS_FIELD_NUMBER: _ClassVar[int]
    BAD_TOOLS_FIELD_NUMBER: _ClassVar[int]
    BAD_ITEMS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    dry_run: bool
    payloads_total: int
    tools_total: int
    payloads_written: int
    tools_written: int
    payloads_skipped: int
    tools_skipped: int
    bad_payloads: int
    bad_tools: int
    bad_items: _containers.RepeatedCompositeFieldContainer[ImportBadItem]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., dry_run: _Optional[bool] = ..., payloads_total: _Optional[int] = ..., tools_total: _Optional[int] = ..., payloads_written: _Optional[int] = ..., tools_written: _Optional[int] = ..., payloads_skipped: _Optional[int] = ..., tools_skipped: _Optional[int] = ..., bad_payloads: _Optional[int] = ..., bad_tools: _Optional[int] = ..., bad_items: _Optional[_Iterable[_Union[ImportBadItem, _Mapping]]] = ...) -> None: ...

class SearchKnowledgeRequest(_message.Message):
    __slots__ = ("keyword", "top_k")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    TOP_K_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    top_k: int
    def __init__(self, keyword: _Optional[str] = ..., top_k: _Optional[int] = ...) -> None: ...

class SearchKnowledgeResponse(_message.Message):
    __slots__ = ("status", "hits")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    HITS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    hits: _containers.RepeatedCompositeFieldContainer[KnowledgeHit]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., hits: _Optional[_Iterable[_Union[KnowledgeHit, _Mapping]]] = ...) -> None: ...

class HybridSearchRequest(_message.Message):
    __slots__ = ("query", "top_k", "offset")
    QUERY_FIELD_NUMBER: _ClassVar[int]
    TOP_K_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    query: str
    top_k: int
    offset: int
    def __init__(self, query: _Optional[str] = ..., top_k: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class HybridSearchResponse(_message.Message):
    __slots__ = ("status", "hits", "semantic_used", "semantic_note", "total_hits")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    HITS_FIELD_NUMBER: _ClassVar[int]
    SEMANTIC_USED_FIELD_NUMBER: _ClassVar[int]
    SEMANTIC_NOTE_FIELD_NUMBER: _ClassVar[int]
    TOTAL_HITS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    hits: _containers.RepeatedCompositeFieldContainer[KnowledgeHit]
    semantic_used: bool
    semantic_note: str
    total_hits: int
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., hits: _Optional[_Iterable[_Union[KnowledgeHit, _Mapping]]] = ..., semantic_used: _Optional[bool] = ..., semantic_note: _Optional[str] = ..., total_hits: _Optional[int] = ...) -> None: ...

class RebuildVectorIndexRequest(_message.Message):
    __slots__ = ("fresh",)
    FRESH_FIELD_NUMBER: _ClassVar[int]
    fresh: bool
    def __init__(self, fresh: _Optional[bool] = ...) -> None: ...

class RebuildVectorIndexResponse(_message.Message):
    __slots__ = ("status", "started", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STARTED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    started: bool
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., started: _Optional[bool] = ..., detail: _Optional[str] = ...) -> None: ...

class ReconcileVectorIndexRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ReconcileVectorIndexResponse(_message.Message):
    __slots__ = ("status", "removed", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REMOVED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    removed: int
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., removed: _Optional[int] = ..., detail: _Optional[str] = ...) -> None: ...

class GetVectorIndexStatusRequest(_message.Message):
    __slots__ = ("deep",)
    DEEP_FIELD_NUMBER: _ClassVar[int]
    deep: bool
    def __init__(self, deep: _Optional[bool] = ...) -> None: ...

class GetVectorIndexStatusResponse(_message.Message):
    __slots__ = ("status", "registered", "registered_model", "registered_dim", "registered_docs", "registered_chunks", "registered_at", "model_available", "model_state", "local_model", "local_dim", "model_note", "consistent", "docs_total", "docs_pending", "docs_in_progress", "docs_done", "docs_failed", "download_failed", "model_downloading", "model_repo_url", "model_dir", "model_download_done_bytes", "model_download_total_bytes", "model_download_stalled_seconds", "index_running", "index_run_total", "index_run_done", "index_stalled_seconds", "index_current_title")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_MODEL_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_DIM_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_DOCS_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_CHUNKS_FIELD_NUMBER: _ClassVar[int]
    REGISTERED_AT_FIELD_NUMBER: _ClassVar[int]
    MODEL_AVAILABLE_FIELD_NUMBER: _ClassVar[int]
    MODEL_STATE_FIELD_NUMBER: _ClassVar[int]
    LOCAL_MODEL_FIELD_NUMBER: _ClassVar[int]
    LOCAL_DIM_FIELD_NUMBER: _ClassVar[int]
    MODEL_NOTE_FIELD_NUMBER: _ClassVar[int]
    CONSISTENT_FIELD_NUMBER: _ClassVar[int]
    DOCS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    DOCS_PENDING_FIELD_NUMBER: _ClassVar[int]
    DOCS_IN_PROGRESS_FIELD_NUMBER: _ClassVar[int]
    DOCS_DONE_FIELD_NUMBER: _ClassVar[int]
    DOCS_FAILED_FIELD_NUMBER: _ClassVar[int]
    DOWNLOAD_FAILED_FIELD_NUMBER: _ClassVar[int]
    MODEL_DOWNLOADING_FIELD_NUMBER: _ClassVar[int]
    MODEL_REPO_URL_FIELD_NUMBER: _ClassVar[int]
    MODEL_DIR_FIELD_NUMBER: _ClassVar[int]
    MODEL_DOWNLOAD_DONE_BYTES_FIELD_NUMBER: _ClassVar[int]
    MODEL_DOWNLOAD_TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    MODEL_DOWNLOAD_STALLED_SECONDS_FIELD_NUMBER: _ClassVar[int]
    INDEX_RUNNING_FIELD_NUMBER: _ClassVar[int]
    INDEX_RUN_TOTAL_FIELD_NUMBER: _ClassVar[int]
    INDEX_RUN_DONE_FIELD_NUMBER: _ClassVar[int]
    INDEX_STALLED_SECONDS_FIELD_NUMBER: _ClassVar[int]
    INDEX_CURRENT_TITLE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    registered: bool
    registered_model: str
    registered_dim: int
    registered_docs: int
    registered_chunks: int
    registered_at: str
    model_available: bool
    model_state: str
    local_model: str
    local_dim: int
    model_note: str
    consistent: bool
    docs_total: int
    docs_pending: int
    docs_in_progress: int
    docs_done: int
    docs_failed: int
    download_failed: bool
    model_downloading: bool
    model_repo_url: str
    model_dir: str
    model_download_done_bytes: int
    model_download_total_bytes: int
    model_download_stalled_seconds: int
    index_running: bool
    index_run_total: int
    index_run_done: int
    index_stalled_seconds: int
    index_current_title: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., registered: _Optional[bool] = ..., registered_model: _Optional[str] = ..., registered_dim: _Optional[int] = ..., registered_docs: _Optional[int] = ..., registered_chunks: _Optional[int] = ..., registered_at: _Optional[str] = ..., model_available: _Optional[bool] = ..., model_state: _Optional[str] = ..., local_model: _Optional[str] = ..., local_dim: _Optional[int] = ..., model_note: _Optional[str] = ..., consistent: _Optional[bool] = ..., docs_total: _Optional[int] = ..., docs_pending: _Optional[int] = ..., docs_in_progress: _Optional[int] = ..., docs_done: _Optional[int] = ..., docs_failed: _Optional[int] = ..., download_failed: _Optional[bool] = ..., model_downloading: _Optional[bool] = ..., model_repo_url: _Optional[str] = ..., model_dir: _Optional[str] = ..., model_download_done_bytes: _Optional[int] = ..., model_download_total_bytes: _Optional[int] = ..., model_download_stalled_seconds: _Optional[int] = ..., index_running: _Optional[bool] = ..., index_run_total: _Optional[int] = ..., index_run_done: _Optional[int] = ..., index_stalled_seconds: _Optional[int] = ..., index_current_title: _Optional[str] = ...) -> None: ...

class DownloadVectorModelRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class DownloadVectorModelResponse(_message.Message):
    __slots__ = ("status", "started", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STARTED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    started: bool
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., started: _Optional[bool] = ..., detail: _Optional[str] = ...) -> None: ...

class DeleteVectorModelRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class DeleteVectorModelResponse(_message.Message):
    __slots__ = ("status", "deleted", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DELETED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    deleted: bool
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., deleted: _Optional[bool] = ..., detail: _Optional[str] = ...) -> None: ...

class PlaceVectorModelRequest(_message.Message):
    __slots__ = ("source_dir",)
    SOURCE_DIR_FIELD_NUMBER: _ClassVar[int]
    source_dir: str
    def __init__(self, source_dir: _Optional[str] = ...) -> None: ...

class PlaceVectorModelResponse(_message.Message):
    __slots__ = ("status", "ok", "problems", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    OK_FIELD_NUMBER: _ClassVar[int]
    PROBLEMS_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    ok: bool
    problems: _containers.RepeatedScalarFieldContainer[str]
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., ok: _Optional[bool] = ..., problems: _Optional[_Iterable[str]] = ..., detail: _Optional[str] = ...) -> None: ...

class PlatformKnowledgeVersion(_message.Message):
    __slots__ = ("logical_id", "version_no", "doc_id", "title", "collection", "content_hash", "meta", "source_kind", "source_ref", "created_at", "withdrawn_at", "withdrawn_reason", "in_use", "selectable")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    DOC_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    META_FIELD_NUMBER: _ClassVar[int]
    SOURCE_KIND_FIELD_NUMBER: _ClassVar[int]
    SOURCE_REF_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    WITHDRAWN_AT_FIELD_NUMBER: _ClassVar[int]
    WITHDRAWN_REASON_FIELD_NUMBER: _ClassVar[int]
    IN_USE_FIELD_NUMBER: _ClassVar[int]
    SELECTABLE_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    doc_id: str
    title: str
    collection: str
    content_hash: str
    meta: str
    source_kind: str
    source_ref: str
    created_at: str
    withdrawn_at: str
    withdrawn_reason: str
    in_use: bool
    selectable: bool
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., doc_id: _Optional[str] = ..., title: _Optional[str] = ..., collection: _Optional[str] = ..., content_hash: _Optional[str] = ..., meta: _Optional[str] = ..., source_kind: _Optional[str] = ..., source_ref: _Optional[str] = ..., created_at: _Optional[str] = ..., withdrawn_at: _Optional[str] = ..., withdrawn_reason: _Optional[str] = ..., in_use: _Optional[bool] = ..., selectable: _Optional[bool] = ...) -> None: ...

class PlatformKnowledgeDraft(_message.Message):
    __slots__ = ("logical_id", "collection", "title", "content", "meta", "updated_at")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    META_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    collection: str
    title: str
    content: str
    meta: str
    updated_at: str
    def __init__(self, logical_id: _Optional[str] = ..., collection: _Optional[str] = ..., title: _Optional[str] = ..., content: _Optional[str] = ..., meta: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class PlatformKnowledgeEntry(_message.Message):
    __slots__ = ("logical_id", "collection", "title", "created_at", "updated_at", "draft", "versions")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    DRAFT_FIELD_NUMBER: _ClassVar[int]
    VERSIONS_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    collection: str
    title: str
    created_at: str
    updated_at: str
    draft: PlatformKnowledgeDraft
    versions: _containers.RepeatedCompositeFieldContainer[PlatformKnowledgeVersion]
    def __init__(self, logical_id: _Optional[str] = ..., collection: _Optional[str] = ..., title: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., draft: _Optional[_Union[PlatformKnowledgeDraft, _Mapping]] = ..., versions: _Optional[_Iterable[_Union[PlatformKnowledgeVersion, _Mapping]]] = ...) -> None: ...

class ListPlatformKnowledgeRequest(_message.Message):
    __slots__ = ("keyword", "limit", "offset")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    limit: int
    offset: int
    def __init__(self, keyword: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class ListPlatformKnowledgeResponse(_message.Message):
    __slots__ = ("status", "entries", "total", "catalog_projection_docs")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ENTRIES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    CATALOG_PROJECTION_DOCS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    entries: _containers.RepeatedCompositeFieldContainer[PlatformKnowledgeEntry]
    total: int
    catalog_projection_docs: int
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., entries: _Optional[_Iterable[_Union[PlatformKnowledgeEntry, _Mapping]]] = ..., total: _Optional[int] = ..., catalog_projection_docs: _Optional[int] = ...) -> None: ...

class SavePlatformKnowledgeDraftRequest(_message.Message):
    __slots__ = ("logical_id", "collection", "title", "content", "meta")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    META_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    collection: str
    title: str
    content: str
    meta: str
    def __init__(self, logical_id: _Optional[str] = ..., collection: _Optional[str] = ..., title: _Optional[str] = ..., content: _Optional[str] = ..., meta: _Optional[str] = ...) -> None: ...

class SavePlatformKnowledgeDraftResponse(_message.Message):
    __slots__ = ("status", "draft")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DRAFT_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    draft: PlatformKnowledgeDraft
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., draft: _Optional[_Union[PlatformKnowledgeDraft, _Mapping]] = ...) -> None: ...

class PublishPlatformKnowledgeRequest(_message.Message):
    __slots__ = ("logical_id", "idem_key")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    idem_key: str
    def __init__(self, logical_id: _Optional[str] = ..., idem_key: _Optional[str] = ...) -> None: ...

class PublishPlatformKnowledgeResponse(_message.Message):
    __slots__ = ("status", "version")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    version: PlatformKnowledgeVersion
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., version: _Optional[_Union[PlatformKnowledgeVersion, _Mapping]] = ...) -> None: ...

class WithdrawPlatformKnowledgeVersionRequest(_message.Message):
    __slots__ = ("logical_id", "version_no", "reason")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    reason: str
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., reason: _Optional[str] = ...) -> None: ...

class WithdrawPlatformKnowledgeVersionResponse(_message.Message):
    __slots__ = ("status", "version")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    version: PlatformKnowledgeVersion
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., version: _Optional[_Union[PlatformKnowledgeVersion, _Mapping]] = ...) -> None: ...

class DeletePlatformKnowledgeVersionRequest(_message.Message):
    __slots__ = ("logical_id", "version_no")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ...) -> None: ...

class DeletePlatformKnowledgeVersionResponse(_message.Message):
    __slots__ = ("status", "deleted")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DELETED_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    deleted: bool
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., deleted: _Optional[bool] = ...) -> None: ...

class GetPlatformKnowledgeVersionRequest(_message.Message):
    __slots__ = ("logical_id", "version_no")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ...) -> None: ...

class GetPlatformKnowledgeVersionResponse(_message.Message):
    __slots__ = ("status", "version", "content", "chunks")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    CHUNKS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    version: PlatformKnowledgeVersion
    content: str
    chunks: _containers.RepeatedCompositeFieldContainer[KnowledgeChunk]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., version: _Optional[_Union[PlatformKnowledgeVersion, _Mapping]] = ..., content: _Optional[str] = ..., chunks: _Optional[_Iterable[_Union[KnowledgeChunk, _Mapping]]] = ...) -> None: ...

class RebuildPlatformKnowledgeIndexRequest(_message.Message):
    __slots__ = ("fresh",)
    FRESH_FIELD_NUMBER: _ClassVar[int]
    fresh: bool
    def __init__(self, fresh: _Optional[bool] = ...) -> None: ...

class RebuildPlatformKnowledgeIndexResponse(_message.Message):
    __slots__ = ("status", "started", "detail")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STARTED_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    started: bool
    detail: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., started: _Optional[bool] = ..., detail: _Optional[str] = ...) -> None: ...

class ListSelectablePlatformKnowledgeRequest(_message.Message):
    __slots__ = ("page", "keyword")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    keyword: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., keyword: _Optional[str] = ...) -> None: ...

class ListSelectablePlatformKnowledgeResponse(_message.Message):
    __slots__ = ("status", "versions", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    VERSIONS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    versions: _containers.RepeatedCompositeFieldContainer[PlatformKnowledgeVersion]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., versions: _Optional[_Iterable[_Union[PlatformKnowledgeVersion, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class KnowledgeSelection(_message.Message):
    __slots__ = ("logical_id", "version_no", "title", "collection", "content_hash", "selected_at", "withdrawn", "upgrade_available", "latest_version_no")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    SELECTED_AT_FIELD_NUMBER: _ClassVar[int]
    WITHDRAWN_FIELD_NUMBER: _ClassVar[int]
    UPGRADE_AVAILABLE_FIELD_NUMBER: _ClassVar[int]
    LATEST_VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    title: str
    collection: str
    content_hash: str
    selected_at: str
    withdrawn: bool
    upgrade_available: bool
    latest_version_no: int
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., title: _Optional[str] = ..., collection: _Optional[str] = ..., content_hash: _Optional[str] = ..., selected_at: _Optional[str] = ..., withdrawn: _Optional[bool] = ..., upgrade_available: _Optional[bool] = ..., latest_version_no: _Optional[int] = ...) -> None: ...

class ListKnowledgeSelectionsRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ListKnowledgeSelectionsResponse(_message.Message):
    __slots__ = ("status", "selections")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SELECTIONS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    selections: _containers.RepeatedCompositeFieldContainer[KnowledgeSelection]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., selections: _Optional[_Iterable[_Union[KnowledgeSelection, _Mapping]]] = ...) -> None: ...

class SetKnowledgeSelectionRequest(_message.Message):
    __slots__ = ("logical_id", "version_no", "action")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    action: str
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., action: _Optional[str] = ...) -> None: ...

class SetKnowledgeSelectionResponse(_message.Message):
    __slots__ = ("status", "selection")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SELECTION_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    selection: KnowledgeSelection
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., selection: _Optional[_Union[KnowledgeSelection, _Mapping]] = ...) -> None: ...

class CopyPlatformKnowledgeRequest(_message.Message):
    __slots__ = ("logical_id", "version_no", "idem_key", "title")
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    logical_id: str
    version_no: int
    idem_key: str
    title: str
    def __init__(self, logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., idem_key: _Optional[str] = ..., title: _Optional[str] = ...) -> None: ...

class CopyPlatformKnowledgeResponse(_message.Message):
    __slots__ = ("status", "doc")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DOC_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    doc: KnowledgeDoc
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., doc: _Optional[_Union[KnowledgeDoc, _Mapping]] = ...) -> None: ...

class PublishProjectKnowledgeRequest(_message.Message):
    __slots__ = ("doc_id", "preview", "title", "collection", "idem_key")
    DOC_ID_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    doc_id: str
    preview: bool
    title: str
    collection: str
    idem_key: str
    def __init__(self, doc_id: _Optional[str] = ..., preview: _Optional[bool] = ..., title: _Optional[str] = ..., collection: _Optional[str] = ..., idem_key: _Optional[str] = ...) -> None: ...

class PublishProjectKnowledgeResponse(_message.Message):
    __slots__ = ("status", "preview", "sanitized_title", "sanitized_content", "sanitized_meta", "redacted_fields", "logical_id", "version_no", "version")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FIELD_NUMBER: _ClassVar[int]
    SANITIZED_TITLE_FIELD_NUMBER: _ClassVar[int]
    SANITIZED_CONTENT_FIELD_NUMBER: _ClassVar[int]
    SANITIZED_META_FIELD_NUMBER: _ClassVar[int]
    REDACTED_FIELDS_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    preview: bool
    sanitized_title: str
    sanitized_content: str
    sanitized_meta: str
    redacted_fields: _containers.RepeatedScalarFieldContainer[str]
    logical_id: str
    version_no: int
    version: PlatformKnowledgeVersion
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., preview: _Optional[bool] = ..., sanitized_title: _Optional[str] = ..., sanitized_content: _Optional[str] = ..., sanitized_meta: _Optional[str] = ..., redacted_fields: _Optional[_Iterable[str]] = ..., logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., version: _Optional[_Union[PlatformKnowledgeVersion, _Mapping]] = ...) -> None: ...

class GetKnowledgeScopeRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class KnowledgeScope(_message.Message):
    __slots__ = ("system_release", "system_manifest_hash", "system_docs", "selected_platform_docs", "project_docs", "selected_versions")
    SYSTEM_RELEASE_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_MANIFEST_HASH_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_DOCS_FIELD_NUMBER: _ClassVar[int]
    SELECTED_PLATFORM_DOCS_FIELD_NUMBER: _ClassVar[int]
    PROJECT_DOCS_FIELD_NUMBER: _ClassVar[int]
    SELECTED_VERSIONS_FIELD_NUMBER: _ClassVar[int]
    system_release: str
    system_manifest_hash: str
    system_docs: int
    selected_platform_docs: int
    project_docs: int
    selected_versions: _containers.RepeatedCompositeFieldContainer[PlatformKnowledgeVersion]
    def __init__(self, system_release: _Optional[str] = ..., system_manifest_hash: _Optional[str] = ..., system_docs: _Optional[int] = ..., selected_platform_docs: _Optional[int] = ..., project_docs: _Optional[int] = ..., selected_versions: _Optional[_Iterable[_Union[PlatformKnowledgeVersion, _Mapping]]] = ...) -> None: ...

class GetKnowledgeScopeResponse(_message.Message):
    __slots__ = ("status", "scope")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SCOPE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    scope: KnowledgeScope
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., scope: _Optional[_Union[KnowledgeScope, _Mapping]] = ...) -> None: ...

class QuarantineItem(_message.Message):
    __slots__ = ("id", "kind", "legacy_id", "reason", "status", "title", "summary", "created_at", "updated_at", "disposition", "disposition_ref")
    ID_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    LEGACY_ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    DISPOSITION_FIELD_NUMBER: _ClassVar[int]
    DISPOSITION_REF_FIELD_NUMBER: _ClassVar[int]
    id: int
    kind: str
    legacy_id: str
    reason: str
    status: str
    title: str
    summary: str
    created_at: str
    updated_at: str
    disposition: str
    disposition_ref: str
    def __init__(self, id: _Optional[int] = ..., kind: _Optional[str] = ..., legacy_id: _Optional[str] = ..., reason: _Optional[str] = ..., status: _Optional[str] = ..., title: _Optional[str] = ..., summary: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., disposition: _Optional[str] = ..., disposition_ref: _Optional[str] = ...) -> None: ...

class ListQuarantineItemsRequest(_message.Message):
    __slots__ = ("page", "kind", "status")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    kind: str
    status: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., kind: _Optional[str] = ..., status: _Optional[str] = ...) -> None: ...

class ListQuarantineItemsResponse(_message.Message):
    __slots__ = ("status", "items", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ITEMS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    items: _containers.RepeatedCompositeFieldContainer[QuarantineItem]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., items: _Optional[_Iterable[_Union[QuarantineItem, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class GetQuarantineItemRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: int
    def __init__(self, id: _Optional[int] = ...) -> None: ...

class GetQuarantineItemResponse(_message.Message):
    __slots__ = ("status", "item", "preview", "preview_format", "preview_meta", "available_actions")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ITEM_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FORMAT_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_META_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_ACTIONS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    item: QuarantineItem
    preview: str
    preview_format: str
    preview_meta: str
    available_actions: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., item: _Optional[_Union[QuarantineItem, _Mapping]] = ..., preview: _Optional[str] = ..., preview_format: _Optional[str] = ..., preview_meta: _Optional[str] = ..., available_actions: _Optional[_Iterable[str]] = ...) -> None: ...

class DisposeQuarantineItemRequest(_message.Message):
    __slots__ = ("id", "action", "project_id", "dest_dir", "preview", "confirm", "idem_key", "title", "collection")
    ID_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    DEST_DIR_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FIELD_NUMBER: _ClassVar[int]
    CONFIRM_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    COLLECTION_FIELD_NUMBER: _ClassVar[int]
    id: int
    action: str
    project_id: str
    dest_dir: str
    preview: bool
    confirm: bool
    idem_key: str
    title: str
    collection: str
    def __init__(self, id: _Optional[int] = ..., action: _Optional[str] = ..., project_id: _Optional[str] = ..., dest_dir: _Optional[str] = ..., preview: _Optional[bool] = ..., confirm: _Optional[bool] = ..., idem_key: _Optional[str] = ..., title: _Optional[str] = ..., collection: _Optional[str] = ...) -> None: ...

class DisposeQuarantineItemResponse(_message.Message):
    __slots__ = ("status", "preview", "action", "result_ref", "message", "preview_title", "preview_content", "preview_meta", "redacted_fields")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    RESULT_REF_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_TITLE_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_CONTENT_FIELD_NUMBER: _ClassVar[int]
    PREVIEW_META_FIELD_NUMBER: _ClassVar[int]
    REDACTED_FIELDS_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    preview: bool
    action: str
    result_ref: str
    message: str
    preview_title: str
    preview_content: str
    preview_meta: str
    redacted_fields: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., preview: _Optional[bool] = ..., action: _Optional[str] = ..., result_ref: _Optional[str] = ..., message: _Optional[str] = ..., preview_title: _Optional[str] = ..., preview_content: _Optional[str] = ..., preview_meta: _Optional[str] = ..., redacted_fields: _Optional[_Iterable[str]] = ...) -> None: ...

class QuarantineKindCount(_message.Message):
    __slots__ = ("kind", "count")
    KIND_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    kind: str
    count: int
    def __init__(self, kind: _Optional[str] = ..., count: _Optional[int] = ...) -> None: ...

class GetIsolationStatusRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetIsolationStatusResponse(_message.Message):
    __slots__ = ("status", "state", "quarantined_items", "by_kind", "updated_at")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    QUARANTINED_ITEMS_FIELD_NUMBER: _ClassVar[int]
    BY_KIND_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    state: str
    quarantined_items: int
    by_kind: _containers.RepeatedCompositeFieldContainer[QuarantineKindCount]
    updated_at: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., state: _Optional[str] = ..., quarantined_items: _Optional[int] = ..., by_kind: _Optional[_Iterable[_Union[QuarantineKindCount, _Mapping]]] = ..., updated_at: _Optional[str] = ...) -> None: ...
