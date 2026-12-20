from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class AISession(_message.Message):
    __slots__ = ("id", "project_id", "title", "model", "token_used", "created_at", "updated_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    TOKEN_USED_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    title: str
    model: str
    token_used: int
    created_at: str
    updated_at: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., title: _Optional[str] = ..., model: _Optional[str] = ..., token_used: _Optional[int] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ...) -> None: ...

class AIMessage(_message.Message):
    __slots__ = ("id", "session_id", "role", "content", "content_ref", "tool_calls", "rag_refs", "untrusted", "token_used", "audit_seq", "created_at", "model", "thinking", "prompt_tokens", "citations", "legacy_history")
    ID_FIELD_NUMBER: _ClassVar[int]
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    ROLE_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    CONTENT_REF_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    RAG_REFS_FIELD_NUMBER: _ClassVar[int]
    UNTRUSTED_FIELD_NUMBER: _ClassVar[int]
    TOKEN_USED_FIELD_NUMBER: _ClassVar[int]
    AUDIT_SEQ_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    THINKING_FIELD_NUMBER: _ClassVar[int]
    PROMPT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    CITATIONS_FIELD_NUMBER: _ClassVar[int]
    LEGACY_HISTORY_FIELD_NUMBER: _ClassVar[int]
    id: str
    session_id: str
    role: str
    content: str
    content_ref: str
    tool_calls: str
    rag_refs: str
    untrusted: bool
    token_used: int
    audit_seq: int
    created_at: str
    model: str
    thinking: str
    prompt_tokens: int
    citations: _containers.RepeatedCompositeFieldContainer[KnowledgeCitation]
    legacy_history: bool
    def __init__(self, id: _Optional[str] = ..., session_id: _Optional[str] = ..., role: _Optional[str] = ..., content: _Optional[str] = ..., content_ref: _Optional[str] = ..., tool_calls: _Optional[str] = ..., rag_refs: _Optional[str] = ..., untrusted: _Optional[bool] = ..., token_used: _Optional[int] = ..., audit_seq: _Optional[int] = ..., created_at: _Optional[str] = ..., model: _Optional[str] = ..., thinking: _Optional[str] = ..., prompt_tokens: _Optional[int] = ..., citations: _Optional[_Iterable[_Union[KnowledgeCitation, _Mapping]]] = ..., legacy_history: _Optional[bool] = ...) -> None: ...

class KnowledgeCitation(_message.Message):
    __slots__ = ("kind", "doc_id", "chunk_id", "chunk_index", "title", "logical_id", "version_no", "system_version", "content_hash", "availability", "source_note")
    KIND_FIELD_NUMBER: _ClassVar[int]
    DOC_ID_FIELD_NUMBER: _ClassVar[int]
    CHUNK_ID_FIELD_NUMBER: _ClassVar[int]
    CHUNK_INDEX_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    LOGICAL_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_VERSION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    AVAILABILITY_FIELD_NUMBER: _ClassVar[int]
    SOURCE_NOTE_FIELD_NUMBER: _ClassVar[int]
    kind: str
    doc_id: str
    chunk_id: str
    chunk_index: str
    title: str
    logical_id: str
    version_no: int
    system_version: str
    content_hash: str
    availability: str
    source_note: str
    def __init__(self, kind: _Optional[str] = ..., doc_id: _Optional[str] = ..., chunk_id: _Optional[str] = ..., chunk_index: _Optional[str] = ..., title: _Optional[str] = ..., logical_id: _Optional[str] = ..., version_no: _Optional[int] = ..., system_version: _Optional[str] = ..., content_hash: _Optional[str] = ..., availability: _Optional[str] = ..., source_note: _Optional[str] = ...) -> None: ...

class CreateAISessionRequest(_message.Message):
    __slots__ = ("title",)
    TITLE_FIELD_NUMBER: _ClassVar[int]
    title: str
    def __init__(self, title: _Optional[str] = ...) -> None: ...

class CreateAISessionResponse(_message.Message):
    __slots__ = ("session", "status")
    SESSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    session: AISession
    status: _common_pb2.Status
    def __init__(self, session: _Optional[_Union[AISession, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListAISessionsRequest(_message.Message):
    __slots__ = ("keyword", "page")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    page: _common_pb2.PageRequest
    def __init__(self, keyword: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListAISessionsResponse(_message.Message):
    __slots__ = ("sessions", "page", "status")
    SESSIONS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    sessions: _containers.RepeatedCompositeFieldContainer[AISession]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, sessions: _Optional[_Iterable[_Union[AISession, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class RenameAISessionRequest(_message.Message):
    __slots__ = ("id", "title")
    ID_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    id: str
    title: str
    def __init__(self, id: _Optional[str] = ..., title: _Optional[str] = ...) -> None: ...

class RenameAISessionResponse(_message.Message):
    __slots__ = ("session", "status")
    SESSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    session: AISession
    status: _common_pb2.Status
    def __init__(self, session: _Optional[_Union[AISession, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DeleteAISessionRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeleteAISessionResponse(_message.Message):
    __slots__ = ("deleted_messages", "status")
    DELETED_MESSAGES_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    deleted_messages: int
    status: _common_pb2.Status
    def __init__(self, deleted_messages: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListAIMessagesRequest(_message.Message):
    __slots__ = ("session_id", "page")
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    session_id: str
    page: _common_pb2.PageRequest
    def __init__(self, session_id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListAIMessagesResponse(_message.Message):
    __slots__ = ("messages", "page", "status")
    MESSAGES_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    messages: _containers.RepeatedCompositeFieldContainer[AIMessage]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, messages: _Optional[_Iterable[_Union[AIMessage, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ChatRequest(_message.Message):
    __slots__ = ("session_id", "content", "channel_id")
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    CHANNEL_ID_FIELD_NUMBER: _ClassVar[int]
    session_id: str
    content: str
    channel_id: str
    def __init__(self, session_id: _Optional[str] = ..., content: _Optional[str] = ..., channel_id: _Optional[str] = ...) -> None: ...

class ChatToolCall(_message.Message):
    __slots__ = ("id", "name", "arguments", "task_id", "status", "summary", "data_json", "capability_id")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    DATA_JSON_FIELD_NUMBER: _ClassVar[int]
    CAPABILITY_ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    arguments: str
    task_id: str
    status: str
    summary: str
    data_json: str
    capability_id: str
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., arguments: _Optional[str] = ..., task_id: _Optional[str] = ..., status: _Optional[str] = ..., summary: _Optional[str] = ..., data_json: _Optional[str] = ..., capability_id: _Optional[str] = ...) -> None: ...

class ChatError(_message.Message):
    __slots__ = ("code", "message", "what_i_was_doing")
    CODE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    WHAT_I_WAS_DOING_FIELD_NUMBER: _ClassVar[int]
    code: str
    message: str
    what_i_was_doing: str
    def __init__(self, code: _Optional[str] = ..., message: _Optional[str] = ..., what_i_was_doing: _Optional[str] = ...) -> None: ...

class ChatDone(_message.Message):
    __slots__ = ("finish_reason", "prompt_tokens", "completion_tokens", "estimated", "tool_calls", "model", "elapsed_ms", "citations")
    FINISH_REASON_FIELD_NUMBER: _ClassVar[int]
    PROMPT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    COMPLETION_TOKENS_FIELD_NUMBER: _ClassVar[int]
    ESTIMATED_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    ELAPSED_MS_FIELD_NUMBER: _ClassVar[int]
    CITATIONS_FIELD_NUMBER: _ClassVar[int]
    finish_reason: str
    prompt_tokens: int
    completion_tokens: int
    estimated: bool
    tool_calls: _containers.RepeatedCompositeFieldContainer[ChatToolCall]
    model: str
    elapsed_ms: int
    citations: _containers.RepeatedCompositeFieldContainer[KnowledgeCitation]
    def __init__(self, finish_reason: _Optional[str] = ..., prompt_tokens: _Optional[int] = ..., completion_tokens: _Optional[int] = ..., estimated: _Optional[bool] = ..., tool_calls: _Optional[_Iterable[_Union[ChatToolCall, _Mapping]]] = ..., model: _Optional[str] = ..., elapsed_ms: _Optional[int] = ..., citations: _Optional[_Iterable[_Union[KnowledgeCitation, _Mapping]]] = ...) -> None: ...

class ChatEvent(_message.Message):
    __slots__ = ("message_id", "delta", "thinking_delta", "tool_call", "tool_result", "error", "done")
    MESSAGE_ID_FIELD_NUMBER: _ClassVar[int]
    DELTA_FIELD_NUMBER: _ClassVar[int]
    THINKING_DELTA_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALL_FIELD_NUMBER: _ClassVar[int]
    TOOL_RESULT_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    DONE_FIELD_NUMBER: _ClassVar[int]
    message_id: str
    delta: str
    thinking_delta: str
    tool_call: ChatToolCall
    tool_result: ChatToolCall
    error: ChatError
    done: ChatDone
    def __init__(self, message_id: _Optional[str] = ..., delta: _Optional[str] = ..., thinking_delta: _Optional[str] = ..., tool_call: _Optional[_Union[ChatToolCall, _Mapping]] = ..., tool_result: _Optional[_Union[ChatToolCall, _Mapping]] = ..., error: _Optional[_Union[ChatError, _Mapping]] = ..., done: _Optional[_Union[ChatDone, _Mapping]] = ...) -> None: ...

class AICapability(_message.Message):
    __slots__ = ("capability_id", "tool_name", "display_name", "description", "kind", "requires_project", "requires_ai")
    CAPABILITY_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_NAME_FIELD_NUMBER: _ClassVar[int]
    DISPLAY_NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    REQUIRES_PROJECT_FIELD_NUMBER: _ClassVar[int]
    REQUIRES_AI_FIELD_NUMBER: _ClassVar[int]
    capability_id: str
    tool_name: str
    display_name: str
    description: str
    kind: str
    requires_project: bool
    requires_ai: bool
    def __init__(self, capability_id: _Optional[str] = ..., tool_name: _Optional[str] = ..., display_name: _Optional[str] = ..., description: _Optional[str] = ..., kind: _Optional[str] = ..., requires_project: _Optional[bool] = ..., requires_ai: _Optional[bool] = ...) -> None: ...

class AICapabilityContext(_message.Message):
    __slots__ = ("session_id", "project_id", "project_name", "project_status", "project_found", "project_archived", "ai_available", "ai_state", "capabilities", "agent_total", "agent_direct_runnable", "agent_requires_confirmation", "agent_unavailable", "notes")
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_NAME_FIELD_NUMBER: _ClassVar[int]
    PROJECT_STATUS_FIELD_NUMBER: _ClassVar[int]
    PROJECT_FOUND_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ARCHIVED_FIELD_NUMBER: _ClassVar[int]
    AI_AVAILABLE_FIELD_NUMBER: _ClassVar[int]
    AI_STATE_FIELD_NUMBER: _ClassVar[int]
    CAPABILITIES_FIELD_NUMBER: _ClassVar[int]
    AGENT_TOTAL_FIELD_NUMBER: _ClassVar[int]
    AGENT_DIRECT_RUNNABLE_FIELD_NUMBER: _ClassVar[int]
    AGENT_REQUIRES_CONFIRMATION_FIELD_NUMBER: _ClassVar[int]
    AGENT_UNAVAILABLE_FIELD_NUMBER: _ClassVar[int]
    NOTES_FIELD_NUMBER: _ClassVar[int]
    session_id: str
    project_id: str
    project_name: str
    project_status: str
    project_found: bool
    project_archived: bool
    ai_available: bool
    ai_state: str
    capabilities: _containers.RepeatedCompositeFieldContainer[AICapability]
    agent_total: int
    agent_direct_runnable: int
    agent_requires_confirmation: int
    agent_unavailable: int
    notes: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, session_id: _Optional[str] = ..., project_id: _Optional[str] = ..., project_name: _Optional[str] = ..., project_status: _Optional[str] = ..., project_found: _Optional[bool] = ..., project_archived: _Optional[bool] = ..., ai_available: _Optional[bool] = ..., ai_state: _Optional[str] = ..., capabilities: _Optional[_Iterable[_Union[AICapability, _Mapping]]] = ..., agent_total: _Optional[int] = ..., agent_direct_runnable: _Optional[int] = ..., agent_requires_confirmation: _Optional[int] = ..., agent_unavailable: _Optional[int] = ..., notes: _Optional[_Iterable[str]] = ...) -> None: ...

class GetAICapabilityContextRequest(_message.Message):
    __slots__ = ("session_id",)
    SESSION_ID_FIELD_NUMBER: _ClassVar[int]
    session_id: str
    def __init__(self, session_id: _Optional[str] = ...) -> None: ...

class GetAICapabilityContextResponse(_message.Message):
    __slots__ = ("context", "status")
    CONTEXT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    context: AICapabilityContext
    status: _common_pb2.Status
    def __init__(self, context: _Optional[_Union[AICapabilityContext, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
