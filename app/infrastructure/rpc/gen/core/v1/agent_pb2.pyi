from core.v1 import common_pb2 as _common_pb2
from core.v1 import ai_pb2 as _ai_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Agent(_message.Message):
    __slots__ = ("id", "name", "description", "system_prompt", "channel_id", "max_iterations", "created_at", "updated_at", "skills", "tool_call_limit", "step_timeout_seconds", "run_timeout_seconds", "max_retries", "use_knowledge")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_PROMPT_FIELD_NUMBER: _ClassVar[int]
    CHANNEL_ID_FIELD_NUMBER: _ClassVar[int]
    MAX_ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    SKILLS_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALL_LIMIT_FIELD_NUMBER: _ClassVar[int]
    STEP_TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    RUN_TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    MAX_RETRIES_FIELD_NUMBER: _ClassVar[int]
    USE_KNOWLEDGE_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    description: str
    system_prompt: str
    channel_id: str
    max_iterations: int
    created_at: str
    updated_at: str
    skills: _containers.RepeatedCompositeFieldContainer[AgentSkillBinding]
    tool_call_limit: int
    step_timeout_seconds: int
    run_timeout_seconds: int
    max_retries: int
    use_knowledge: bool
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., system_prompt: _Optional[str] = ..., channel_id: _Optional[str] = ..., max_iterations: _Optional[int] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., skills: _Optional[_Iterable[_Union[AgentSkillBinding, _Mapping]]] = ..., tool_call_limit: _Optional[int] = ..., step_timeout_seconds: _Optional[int] = ..., run_timeout_seconds: _Optional[int] = ..., max_retries: _Optional[int] = ..., use_knowledge: _Optional[bool] = ...) -> None: ...

class AgentSkillBinding(_message.Message):
    __slots__ = ("skill_id", "skill_name", "tool", "tool_display_name", "status", "tool_resolved")
    SKILL_ID_FIELD_NUMBER: _ClassVar[int]
    SKILL_NAME_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    TOOL_DISPLAY_NAME_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TOOL_RESOLVED_FIELD_NUMBER: _ClassVar[int]
    skill_id: str
    skill_name: str
    tool: str
    tool_display_name: str
    status: str
    tool_resolved: bool
    def __init__(self, skill_id: _Optional[str] = ..., skill_name: _Optional[str] = ..., tool: _Optional[str] = ..., tool_display_name: _Optional[str] = ..., status: _Optional[str] = ..., tool_resolved: _Optional[bool] = ...) -> None: ...

class ListAgentsRequest(_message.Message):
    __slots__ = ("page", "keyword")
    PAGE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    page: _common_pb2.PageRequest
    keyword: str
    def __init__(self, page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., keyword: _Optional[str] = ...) -> None: ...

class ListAgentsResponse(_message.Message):
    __slots__ = ("status", "agents", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    AGENTS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    agents: _containers.RepeatedCompositeFieldContainer[Agent]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., agents: _Optional[_Iterable[_Union[Agent, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class UpsertAgentRequest(_message.Message):
    __slots__ = ("id", "name", "description", "system_prompt", "channel_id", "max_iterations", "skill_ids", "tool_call_limit", "step_timeout_seconds", "run_timeout_seconds", "max_retries", "use_knowledge")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    SYSTEM_PROMPT_FIELD_NUMBER: _ClassVar[int]
    CHANNEL_ID_FIELD_NUMBER: _ClassVar[int]
    MAX_ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    SKILL_IDS_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALL_LIMIT_FIELD_NUMBER: _ClassVar[int]
    STEP_TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    RUN_TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    MAX_RETRIES_FIELD_NUMBER: _ClassVar[int]
    USE_KNOWLEDGE_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    description: str
    system_prompt: str
    channel_id: str
    max_iterations: int
    skill_ids: _containers.RepeatedScalarFieldContainer[str]
    tool_call_limit: int
    step_timeout_seconds: int
    run_timeout_seconds: int
    max_retries: int
    use_knowledge: bool
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., system_prompt: _Optional[str] = ..., channel_id: _Optional[str] = ..., max_iterations: _Optional[int] = ..., skill_ids: _Optional[_Iterable[str]] = ..., tool_call_limit: _Optional[int] = ..., step_timeout_seconds: _Optional[int] = ..., run_timeout_seconds: _Optional[int] = ..., max_retries: _Optional[int] = ..., use_knowledge: _Optional[bool] = ...) -> None: ...

class UpsertAgentResponse(_message.Message):
    __slots__ = ("status", "agent", "created")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    AGENT_FIELD_NUMBER: _ClassVar[int]
    CREATED_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    agent: Agent
    created: bool
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., agent: _Optional[_Union[Agent, _Mapping]] = ..., created: _Optional[bool] = ...) -> None: ...

class DeleteAgentRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeleteAgentResponse(_message.Message):
    __slots__ = ("status", "name")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    name: str
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., name: _Optional[str] = ...) -> None: ...

class AgentRun(_message.Message):
    __slots__ = ("id", "agent_id", "agent_name", "goal", "project_id", "status", "finish_reason", "iterations", "max_iterations", "model", "text", "thinking", "tool_calls", "untrusted", "prompt_tokens", "token_used", "error", "elapsed_ms", "created_at", "updated_at", "max_tool_calls")
    ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    AGENT_NAME_FIELD_NUMBER: _ClassVar[int]
    GOAL_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    FINISH_REASON_FIELD_NUMBER: _ClassVar[int]
    ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    MAX_ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    THINKING_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    UNTRUSTED_FIELD_NUMBER: _ClassVar[int]
    PROMPT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    TOKEN_USED_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    ELAPSED_MS_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    MAX_TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    id: str
    agent_id: str
    agent_name: str
    goal: str
    project_id: str
    status: str
    finish_reason: str
    iterations: int
    max_iterations: int
    model: str
    text: str
    thinking: str
    tool_calls: str
    untrusted: bool
    prompt_tokens: int
    token_used: int
    error: str
    elapsed_ms: int
    created_at: str
    updated_at: str
    max_tool_calls: int
    def __init__(self, id: _Optional[str] = ..., agent_id: _Optional[str] = ..., agent_name: _Optional[str] = ..., goal: _Optional[str] = ..., project_id: _Optional[str] = ..., status: _Optional[str] = ..., finish_reason: _Optional[str] = ..., iterations: _Optional[int] = ..., max_iterations: _Optional[int] = ..., model: _Optional[str] = ..., text: _Optional[str] = ..., thinking: _Optional[str] = ..., tool_calls: _Optional[str] = ..., untrusted: _Optional[bool] = ..., prompt_tokens: _Optional[int] = ..., token_used: _Optional[int] = ..., error: _Optional[str] = ..., elapsed_ms: _Optional[int] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., max_tool_calls: _Optional[int] = ...) -> None: ...

class RunAgentRequest(_message.Message):
    __slots__ = ("agent_id", "goal", "project_id", "channel_id")
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    GOAL_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    CHANNEL_ID_FIELD_NUMBER: _ClassVar[int]
    agent_id: str
    goal: str
    project_id: str
    channel_id: str
    def __init__(self, agent_id: _Optional[str] = ..., goal: _Optional[str] = ..., project_id: _Optional[str] = ..., channel_id: _Optional[str] = ...) -> None: ...

class AgentRunEvent(_message.Message):
    __slots__ = ("run_id", "delta", "thinking_delta", "tool_call", "tool_result", "error", "done", "retry")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    DELTA_FIELD_NUMBER: _ClassVar[int]
    THINKING_DELTA_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALL_FIELD_NUMBER: _ClassVar[int]
    TOOL_RESULT_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    DONE_FIELD_NUMBER: _ClassVar[int]
    RETRY_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    delta: str
    thinking_delta: str
    tool_call: _ai_pb2.ChatToolCall
    tool_result: _ai_pb2.ChatToolCall
    error: AgentRunError
    done: AgentRunDone
    retry: AgentRunRetry
    def __init__(self, run_id: _Optional[str] = ..., delta: _Optional[str] = ..., thinking_delta: _Optional[str] = ..., tool_call: _Optional[_Union[_ai_pb2.ChatToolCall, _Mapping]] = ..., tool_result: _Optional[_Union[_ai_pb2.ChatToolCall, _Mapping]] = ..., error: _Optional[_Union[AgentRunError, _Mapping]] = ..., done: _Optional[_Union[AgentRunDone, _Mapping]] = ..., retry: _Optional[_Union[AgentRunRetry, _Mapping]] = ...) -> None: ...

class AgentRunRetry(_message.Message):
    __slots__ = ("step", "attempt", "max_attempts", "reason")
    STEP_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_FIELD_NUMBER: _ClassVar[int]
    MAX_ATTEMPTS_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    step: int
    attempt: int
    max_attempts: int
    reason: str
    def __init__(self, step: _Optional[int] = ..., attempt: _Optional[int] = ..., max_attempts: _Optional[int] = ..., reason: _Optional[str] = ...) -> None: ...

class AgentRunError(_message.Message):
    __slots__ = ("code", "message", "what_i_was_doing")
    CODE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    WHAT_I_WAS_DOING_FIELD_NUMBER: _ClassVar[int]
    code: str
    message: str
    what_i_was_doing: str
    def __init__(self, code: _Optional[str] = ..., message: _Optional[str] = ..., what_i_was_doing: _Optional[str] = ...) -> None: ...

class AgentRunDone(_message.Message):
    __slots__ = ("status", "finish_reason", "iterations", "max_iterations", "model", "text", "prompt_tokens", "completion_tokens", "estimated", "elapsed_ms", "tool_calls", "max_tool_calls")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    FINISH_REASON_FIELD_NUMBER: _ClassVar[int]
    ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    MAX_ITERATIONS_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    PROMPT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    COMPLETION_TOKENS_FIELD_NUMBER: _ClassVar[int]
    ESTIMATED_FIELD_NUMBER: _ClassVar[int]
    ELAPSED_MS_FIELD_NUMBER: _ClassVar[int]
    TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    MAX_TOOL_CALLS_FIELD_NUMBER: _ClassVar[int]
    status: str
    finish_reason: str
    iterations: int
    max_iterations: int
    model: str
    text: str
    prompt_tokens: int
    completion_tokens: int
    estimated: bool
    elapsed_ms: int
    tool_calls: int
    max_tool_calls: int
    def __init__(self, status: _Optional[str] = ..., finish_reason: _Optional[str] = ..., iterations: _Optional[int] = ..., max_iterations: _Optional[int] = ..., model: _Optional[str] = ..., text: _Optional[str] = ..., prompt_tokens: _Optional[int] = ..., completion_tokens: _Optional[int] = ..., estimated: _Optional[bool] = ..., elapsed_ms: _Optional[int] = ..., tool_calls: _Optional[int] = ..., max_tool_calls: _Optional[int] = ...) -> None: ...

class ResumeAgentRunRequest(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class AbortAgentRequest(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class AbortAgentResponse(_message.Message):
    __slots__ = ("status", "run")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RUN_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    run: AgentRun
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., run: _Optional[_Union[AgentRun, _Mapping]] = ...) -> None: ...

class ListAgentRunsRequest(_message.Message):
    __slots__ = ("agent_id", "page")
    AGENT_ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    agent_id: str
    page: _common_pb2.PageRequest
    def __init__(self, agent_id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListAgentRunsResponse(_message.Message):
    __slots__ = ("status", "runs", "page")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RUNS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    runs: _containers.RepeatedCompositeFieldContainer[AgentRun]
    page: _common_pb2.PageResponse
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., runs: _Optional[_Iterable[_Union[AgentRun, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ...) -> None: ...

class GetAgentTraceRequest(_message.Message):
    __slots__ = ("run_id",)
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    def __init__(self, run_id: _Optional[str] = ...) -> None: ...

class GetAgentTraceResponse(_message.Message):
    __slots__ = ("status", "run")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    RUN_FIELD_NUMBER: _ClassVar[int]
    status: _common_pb2.Status
    run: AgentRun
    def __init__(self, status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., run: _Optional[_Union[AgentRun, _Mapping]] = ...) -> None: ...
