from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class McpTool(_message.Message):
    __slots__ = ("name", "alias", "display_name", "risk_level", "tier", "description")
    NAME_FIELD_NUMBER: _ClassVar[int]
    ALIAS_FIELD_NUMBER: _ClassVar[int]
    DISPLAY_NAME_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    TIER_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    name: str
    alias: str
    display_name: str
    risk_level: str
    tier: str
    description: str
    def __init__(self, name: _Optional[str] = ..., alias: _Optional[str] = ..., display_name: _Optional[str] = ..., risk_level: _Optional[str] = ..., tier: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class McpStatus(_message.Message):
    __slots__ = ("enabled", "listening", "state", "port", "endpoint", "protocol_version", "token", "token_masked", "error", "notice", "high_risk_allowed", "tools", "last_seen_utc", "last_seen_client", "last_reject_utc", "last_reject_reason", "reject_count", "last_denied_utc", "last_denied_tool", "last_denied_reason", "project_bound", "bound_project_id")
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    LISTENING_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    PORT_FIELD_NUMBER: _ClassVar[int]
    ENDPOINT_FIELD_NUMBER: _ClassVar[int]
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    TOKEN_FIELD_NUMBER: _ClassVar[int]
    TOKEN_MASKED_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    NOTICE_FIELD_NUMBER: _ClassVar[int]
    HIGH_RISK_ALLOWED_FIELD_NUMBER: _ClassVar[int]
    TOOLS_FIELD_NUMBER: _ClassVar[int]
    LAST_SEEN_UTC_FIELD_NUMBER: _ClassVar[int]
    LAST_SEEN_CLIENT_FIELD_NUMBER: _ClassVar[int]
    LAST_REJECT_UTC_FIELD_NUMBER: _ClassVar[int]
    LAST_REJECT_REASON_FIELD_NUMBER: _ClassVar[int]
    REJECT_COUNT_FIELD_NUMBER: _ClassVar[int]
    LAST_DENIED_UTC_FIELD_NUMBER: _ClassVar[int]
    LAST_DENIED_TOOL_FIELD_NUMBER: _ClassVar[int]
    LAST_DENIED_REASON_FIELD_NUMBER: _ClassVar[int]
    PROJECT_BOUND_FIELD_NUMBER: _ClassVar[int]
    BOUND_PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    enabled: bool
    listening: bool
    state: str
    port: int
    endpoint: str
    protocol_version: str
    token: str
    token_masked: str
    error: str
    notice: str
    high_risk_allowed: bool
    tools: _containers.RepeatedCompositeFieldContainer[McpTool]
    last_seen_utc: str
    last_seen_client: str
    last_reject_utc: str
    last_reject_reason: str
    reject_count: int
    last_denied_utc: str
    last_denied_tool: str
    last_denied_reason: str
    project_bound: bool
    bound_project_id: str
    def __init__(self, enabled: _Optional[bool] = ..., listening: _Optional[bool] = ..., state: _Optional[str] = ..., port: _Optional[int] = ..., endpoint: _Optional[str] = ..., protocol_version: _Optional[str] = ..., token: _Optional[str] = ..., token_masked: _Optional[str] = ..., error: _Optional[str] = ..., notice: _Optional[str] = ..., high_risk_allowed: _Optional[bool] = ..., tools: _Optional[_Iterable[_Union[McpTool, _Mapping]]] = ..., last_seen_utc: _Optional[str] = ..., last_seen_client: _Optional[str] = ..., last_reject_utc: _Optional[str] = ..., last_reject_reason: _Optional[str] = ..., reject_count: _Optional[int] = ..., last_denied_utc: _Optional[str] = ..., last_denied_tool: _Optional[str] = ..., last_denied_reason: _Optional[str] = ..., project_bound: _Optional[bool] = ..., bound_project_id: _Optional[str] = ...) -> None: ...

class McpProjectBinding(_message.Message):
    __slots__ = ("binding_id", "project_id", "scope_id", "window_id", "service", "created_at")
    BINDING_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    SCOPE_ID_FIELD_NUMBER: _ClassVar[int]
    WINDOW_ID_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    binding_id: str
    project_id: str
    scope_id: str
    window_id: str
    service: str
    created_at: str
    def __init__(self, binding_id: _Optional[str] = ..., project_id: _Optional[str] = ..., scope_id: _Optional[str] = ..., window_id: _Optional[str] = ..., service: _Optional[str] = ..., created_at: _Optional[str] = ...) -> None: ...

class GetMcpStatusRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetMcpStatusResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class SetMcpEnabledRequest(_message.Message):
    __slots__ = ("enabled",)
    ENABLED_FIELD_NUMBER: _ClassVar[int]
    enabled: bool
    def __init__(self, enabled: _Optional[bool] = ...) -> None: ...

class SetMcpEnabledResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class SetMcpPortRequest(_message.Message):
    __slots__ = ("port",)
    PORT_FIELD_NUMBER: _ClassVar[int]
    port: int
    def __init__(self, port: _Optional[int] = ...) -> None: ...

class SetMcpPortResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class SetMcpHighRiskAllowedRequest(_message.Message):
    __slots__ = ("allowed",)
    ALLOWED_FIELD_NUMBER: _ClassVar[int]
    allowed: bool
    def __init__(self, allowed: _Optional[bool] = ...) -> None: ...

class SetMcpHighRiskAllowedResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class RegenerateMcpTokenRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class RegenerateMcpTokenResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class BindMcpToCurrentProjectRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class BindMcpToCurrentProjectResponse(_message.Message):
    __slots__ = ("status", "binding", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    BINDING_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    binding: McpProjectBinding
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., binding: _Optional[_Union[McpProjectBinding, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class UnbindMcpFromCurrentProjectRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class UnbindMcpFromCurrentProjectResponse(_message.Message):
    __slots__ = ("status", "mcp")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    MCP_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    mcp: McpStatus
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., mcp: _Optional[_Union[McpStatus, _Mapping]] = ...) -> None: ...

class GetMcpDocRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetMcpDocResponse(_message.Message):
    __slots__ = ("status", "doc", "suggested_name")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    DOC_FIELD_NUMBER: _ClassVar[int]
    SUGGESTED_NAME_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    doc: str
    suggested_name: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., doc: _Optional[str] = ..., suggested_name: _Optional[str] = ...) -> None: ...
