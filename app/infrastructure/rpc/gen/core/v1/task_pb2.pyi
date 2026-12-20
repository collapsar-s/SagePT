from core.v1 import common_pb2 as _common_pb2
from core.v1 import execution_plan_pb2 as _execution_plan_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class TaskOrigin(_message.Message):
    __slots__ = ("channel", "root_ref", "parent_ref", "item_ref", "label", "created_at")
    CHANNEL_FIELD_NUMBER: _ClassVar[int]
    ROOT_REF_FIELD_NUMBER: _ClassVar[int]
    PARENT_REF_FIELD_NUMBER: _ClassVar[int]
    ITEM_REF_FIELD_NUMBER: _ClassVar[int]
    LABEL_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    channel: str
    root_ref: str
    parent_ref: str
    item_ref: str
    label: str
    created_at: str
    def __init__(self, channel: _Optional[str] = ..., root_ref: _Optional[str] = ..., parent_ref: _Optional[str] = ..., item_ref: _Optional[str] = ..., label: _Optional[str] = ..., created_at: _Optional[str] = ...) -> None: ...

class AuthorizationBaseline(_message.Message):
    __slots__ = ("id", "project_id", "version", "status", "allowed_actions", "allowed_targets", "allowed_ports", "approval_required_risks", "not_before", "expires_at", "budget_json", "created_by", "created_at", "superseded_by", "revoked_by", "revoked_at", "revoke_reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_ACTIONS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_TARGETS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_PORTS_FIELD_NUMBER: _ClassVar[int]
    APPROVAL_REQUIRED_RISKS_FIELD_NUMBER: _ClassVar[int]
    NOT_BEFORE_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    BUDGET_JSON_FIELD_NUMBER: _ClassVar[int]
    CREATED_BY_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    SUPERSEDED_BY_FIELD_NUMBER: _ClassVar[int]
    REVOKED_BY_FIELD_NUMBER: _ClassVar[int]
    REVOKED_AT_FIELD_NUMBER: _ClassVar[int]
    REVOKE_REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    version: int
    status: str
    allowed_actions: _containers.RepeatedScalarFieldContainer[str]
    allowed_targets: _containers.RepeatedScalarFieldContainer[str]
    allowed_ports: str
    approval_required_risks: _containers.RepeatedScalarFieldContainer[str]
    not_before: str
    expires_at: str
    budget_json: str
    created_by: str
    created_at: str
    superseded_by: str
    revoked_by: str
    revoked_at: str
    revoke_reason: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., version: _Optional[int] = ..., status: _Optional[str] = ..., allowed_actions: _Optional[_Iterable[str]] = ..., allowed_targets: _Optional[_Iterable[str]] = ..., allowed_ports: _Optional[str] = ..., approval_required_risks: _Optional[_Iterable[str]] = ..., not_before: _Optional[str] = ..., expires_at: _Optional[str] = ..., budget_json: _Optional[str] = ..., created_by: _Optional[str] = ..., created_at: _Optional[str] = ..., superseded_by: _Optional[str] = ..., revoked_by: _Optional[str] = ..., revoked_at: _Optional[str] = ..., revoke_reason: _Optional[str] = ...) -> None: ...

class AuthorizationDecision(_message.Message):
    __slots__ = ("id", "project_id", "baseline_id", "baseline_version", "task_id", "attempt_group_id", "attempt_no", "action", "trigger_kind", "tool_id", "tool_version", "tool_fingerprint", "risk_level", "target", "ports", "spec_hash", "origin_summary", "decision", "reason_code", "reason_message", "expires_at", "created_by", "created_at", "plan_ref", "step_ref")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    BASELINE_ID_FIELD_NUMBER: _ClassVar[int]
    BASELINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_GROUP_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_NO_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_KIND_FIELD_NUMBER: _ClassVar[int]
    TOOL_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    TOOL_FINGERPRINT_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    SPEC_HASH_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_SUMMARY_FIELD_NUMBER: _ClassVar[int]
    DECISION_FIELD_NUMBER: _ClassVar[int]
    REASON_CODE_FIELD_NUMBER: _ClassVar[int]
    REASON_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    CREATED_BY_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    PLAN_REF_FIELD_NUMBER: _ClassVar[int]
    STEP_REF_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    baseline_id: str
    baseline_version: int
    task_id: str
    attempt_group_id: str
    attempt_no: int
    action: str
    trigger_kind: str
    tool_id: str
    tool_version: str
    tool_fingerprint: str
    risk_level: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    spec_hash: str
    origin_summary: str
    decision: str
    reason_code: str
    reason_message: str
    expires_at: str
    created_by: str
    created_at: str
    plan_ref: str
    step_ref: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., baseline_id: _Optional[str] = ..., baseline_version: _Optional[int] = ..., task_id: _Optional[str] = ..., attempt_group_id: _Optional[str] = ..., attempt_no: _Optional[int] = ..., action: _Optional[str] = ..., trigger_kind: _Optional[str] = ..., tool_id: _Optional[str] = ..., tool_version: _Optional[str] = ..., tool_fingerprint: _Optional[str] = ..., risk_level: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., spec_hash: _Optional[str] = ..., origin_summary: _Optional[str] = ..., decision: _Optional[str] = ..., reason_code: _Optional[str] = ..., reason_message: _Optional[str] = ..., expires_at: _Optional[str] = ..., created_by: _Optional[str] = ..., created_at: _Optional[str] = ..., plan_ref: _Optional[str] = ..., step_ref: _Optional[str] = ...) -> None: ...

class ApprovalRequest(_message.Message):
    __slots__ = ("id", "project_id", "decision_id", "task_id", "attempt_group_id", "attempt_no", "spec_hash", "scope_snapshot", "status", "requested_by", "requested_at", "decided_by", "decided_at", "decision_reason", "expires_at", "consumed_at", "consumed_by")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    DECISION_ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_GROUP_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_NO_FIELD_NUMBER: _ClassVar[int]
    SPEC_HASH_FIELD_NUMBER: _ClassVar[int]
    SCOPE_SNAPSHOT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REQUESTED_BY_FIELD_NUMBER: _ClassVar[int]
    REQUESTED_AT_FIELD_NUMBER: _ClassVar[int]
    DECIDED_BY_FIELD_NUMBER: _ClassVar[int]
    DECIDED_AT_FIELD_NUMBER: _ClassVar[int]
    DECISION_REASON_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    CONSUMED_AT_FIELD_NUMBER: _ClassVar[int]
    CONSUMED_BY_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    decision_id: str
    task_id: str
    attempt_group_id: str
    attempt_no: int
    spec_hash: str
    scope_snapshot: str
    status: str
    requested_by: str
    requested_at: str
    decided_by: str
    decided_at: str
    decision_reason: str
    expires_at: str
    consumed_at: str
    consumed_by: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., decision_id: _Optional[str] = ..., task_id: _Optional[str] = ..., attempt_group_id: _Optional[str] = ..., attempt_no: _Optional[int] = ..., spec_hash: _Optional[str] = ..., scope_snapshot: _Optional[str] = ..., status: _Optional[str] = ..., requested_by: _Optional[str] = ..., requested_at: _Optional[str] = ..., decided_by: _Optional[str] = ..., decided_at: _Optional[str] = ..., decision_reason: _Optional[str] = ..., expires_at: _Optional[str] = ..., consumed_at: _Optional[str] = ..., consumed_by: _Optional[str] = ...) -> None: ...

class Task(_message.Message):
    __slots__ = ("id", "project_id", "parent_task_id", "retry_of", "type", "tool", "target", "ports", "source", "idem_key", "status", "progress", "config", "result_summary", "committed_batches", "total_batches", "result_complete", "error", "created_at", "started_at", "finished_at", "result_json", "attempt_group_id", "attempt_no", "previous_task_id", "trigger_kind", "spec_hash", "origin", "authorization_decision_id", "approval_request_id", "authorization_state", "stop_state", "authorization_reason", "stop_reason", "plan_version_id", "plan_step_id", "plan_key", "plan_version_no", "plan_status", "plan_step_no", "plan_step_key", "plan_title", "plan_step_title", "plan_step_action", "plan_baseline_id", "plan_baseline_version", "plan_content_hash", "plan_step_spec_hash")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    PARENT_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    RETRY_OF_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    CONFIG_FIELD_NUMBER: _ClassVar[int]
    RESULT_SUMMARY_FIELD_NUMBER: _ClassVar[int]
    COMMITTED_BATCHES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_BATCHES_FIELD_NUMBER: _ClassVar[int]
    RESULT_COMPLETE_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    STARTED_AT_FIELD_NUMBER: _ClassVar[int]
    FINISHED_AT_FIELD_NUMBER: _ClassVar[int]
    RESULT_JSON_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_GROUP_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_NO_FIELD_NUMBER: _ClassVar[int]
    PREVIOUS_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_KIND_FIELD_NUMBER: _ClassVar[int]
    SPEC_HASH_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_FIELD_NUMBER: _ClassVar[int]
    AUTHORIZATION_DECISION_ID_FIELD_NUMBER: _ClassVar[int]
    APPROVAL_REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    AUTHORIZATION_STATE_FIELD_NUMBER: _ClassVar[int]
    STOP_STATE_FIELD_NUMBER: _ClassVar[int]
    AUTHORIZATION_REASON_FIELD_NUMBER: _ClassVar[int]
    STOP_REASON_FIELD_NUMBER: _ClassVar[int]
    PLAN_VERSION_ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_KEY_FIELD_NUMBER: _ClassVar[int]
    PLAN_VERSION_NO_FIELD_NUMBER: _ClassVar[int]
    PLAN_STATUS_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_NO_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_KEY_FIELD_NUMBER: _ClassVar[int]
    PLAN_TITLE_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_TITLE_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_ACTION_FIELD_NUMBER: _ClassVar[int]
    PLAN_BASELINE_ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_BASELINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    PLAN_CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_SPEC_HASH_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    parent_task_id: str
    retry_of: str
    type: str
    tool: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    source: str
    idem_key: str
    status: str
    progress: int
    config: str
    result_summary: str
    committed_batches: int
    total_batches: int
    result_complete: bool
    error: str
    created_at: str
    started_at: str
    finished_at: str
    result_json: str
    attempt_group_id: str
    attempt_no: int
    previous_task_id: str
    trigger_kind: str
    spec_hash: str
    origin: TaskOrigin
    authorization_decision_id: str
    approval_request_id: str
    authorization_state: str
    stop_state: str
    authorization_reason: str
    stop_reason: str
    plan_version_id: str
    plan_step_id: str
    plan_key: str
    plan_version_no: int
    plan_status: str
    plan_step_no: int
    plan_step_key: str
    plan_title: str
    plan_step_title: str
    plan_step_action: str
    plan_baseline_id: str
    plan_baseline_version: int
    plan_content_hash: str
    plan_step_spec_hash: str
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., parent_task_id: _Optional[str] = ..., retry_of: _Optional[str] = ..., type: _Optional[str] = ..., tool: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., source: _Optional[str] = ..., idem_key: _Optional[str] = ..., status: _Optional[str] = ..., progress: _Optional[int] = ..., config: _Optional[str] = ..., result_summary: _Optional[str] = ..., committed_batches: _Optional[int] = ..., total_batches: _Optional[int] = ..., result_complete: _Optional[bool] = ..., error: _Optional[str] = ..., created_at: _Optional[str] = ..., started_at: _Optional[str] = ..., finished_at: _Optional[str] = ..., result_json: _Optional[str] = ..., attempt_group_id: _Optional[str] = ..., attempt_no: _Optional[int] = ..., previous_task_id: _Optional[str] = ..., trigger_kind: _Optional[str] = ..., spec_hash: _Optional[str] = ..., origin: _Optional[_Union[TaskOrigin, _Mapping]] = ..., authorization_decision_id: _Optional[str] = ..., approval_request_id: _Optional[str] = ..., authorization_state: _Optional[str] = ..., stop_state: _Optional[str] = ..., authorization_reason: _Optional[str] = ..., stop_reason: _Optional[str] = ..., plan_version_id: _Optional[str] = ..., plan_step_id: _Optional[str] = ..., plan_key: _Optional[str] = ..., plan_version_no: _Optional[int] = ..., plan_status: _Optional[str] = ..., plan_step_no: _Optional[int] = ..., plan_step_key: _Optional[str] = ..., plan_title: _Optional[str] = ..., plan_step_title: _Optional[str] = ..., plan_step_action: _Optional[str] = ..., plan_baseline_id: _Optional[str] = ..., plan_baseline_version: _Optional[int] = ..., plan_content_hash: _Optional[str] = ..., plan_step_spec_hash: _Optional[str] = ...) -> None: ...

class CreateTaskRequest(_message.Message):
    __slots__ = ("parent_task_id", "type", "tool", "target", "ports", "source", "idem_key", "config", "request_id", "origin", "trigger_kind", "start_policy", "plan_version_id", "plan_step_id")
    PARENT_TASK_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    CONFIG_FIELD_NUMBER: _ClassVar[int]
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_KIND_FIELD_NUMBER: _ClassVar[int]
    START_POLICY_FIELD_NUMBER: _ClassVar[int]
    PLAN_VERSION_ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_ID_FIELD_NUMBER: _ClassVar[int]
    parent_task_id: str
    type: str
    tool: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    source: str
    idem_key: str
    config: str
    request_id: str
    origin: TaskOrigin
    trigger_kind: str
    start_policy: str
    plan_version_id: str
    plan_step_id: str
    def __init__(self, parent_task_id: _Optional[str] = ..., type: _Optional[str] = ..., tool: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., source: _Optional[str] = ..., idem_key: _Optional[str] = ..., config: _Optional[str] = ..., request_id: _Optional[str] = ..., origin: _Optional[_Union[TaskOrigin, _Mapping]] = ..., trigger_kind: _Optional[str] = ..., start_policy: _Optional[str] = ..., plan_version_id: _Optional[str] = ..., plan_step_id: _Optional[str] = ...) -> None: ...

class CreateTaskResponse(_message.Message):
    __slots__ = ("task", "status")
    TASK_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    task: Task
    status: _common_pb2.Status
    def __init__(self, task: _Optional[_Union[Task, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetTaskRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetTaskResponse(_message.Message):
    __slots__ = ("task", "status")
    TASK_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    task: Task
    status: _common_pb2.Status
    def __init__(self, task: _Optional[_Union[Task, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListTasksRequest(_message.Message):
    __slots__ = ("status", "source", "type", "keyword", "page", "statuses")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUSES_FIELD_NUMBER: _ClassVar[int]
    status: str
    source: str
    type: str
    keyword: str
    page: _common_pb2.PageRequest
    statuses: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, status: _Optional[str] = ..., source: _Optional[str] = ..., type: _Optional[str] = ..., keyword: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ..., statuses: _Optional[_Iterable[str]] = ...) -> None: ...

class ListTasksResponse(_message.Message):
    __slots__ = ("tasks", "page", "status")
    TASKS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    tasks: _containers.RepeatedCompositeFieldContainer[Task]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, tasks: _Optional[_Iterable[_Union[Task, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListTaskAttemptsRequest(_message.Message):
    __slots__ = ("task_id", "attempt_group_id")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    ATTEMPT_GROUP_ID_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    attempt_group_id: str
    def __init__(self, task_id: _Optional[str] = ..., attempt_group_id: _Optional[str] = ...) -> None: ...

class ListTaskAttemptsResponse(_message.Message):
    __slots__ = ("attempts", "status")
    ATTEMPTS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    attempts: _containers.RepeatedCompositeFieldContainer[Task]
    status: _common_pb2.Status
    def __init__(self, attempts: _Optional[_Iterable[_Union[Task, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class WatchTasksRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class TaskEvent(_message.Message):
    __slots__ = ("task_id", "status", "progress", "ts_utc", "error_code")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PROGRESS_FIELD_NUMBER: _ClassVar[int]
    TS_UTC_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    status: str
    progress: int
    ts_utc: str
    error_code: str
    def __init__(self, task_id: _Optional[str] = ..., status: _Optional[str] = ..., progress: _Optional[int] = ..., ts_utc: _Optional[str] = ..., error_code: _Optional[str] = ...) -> None: ...

class TaskControlRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class TaskControlResponse(_message.Message):
    __slots__ = ("task", "status")
    TASK_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    task: Task
    status: _common_pb2.Status
    def __init__(self, task: _Optional[_Union[Task, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class RetryTaskRequest(_message.Message):
    __slots__ = ("id", "re_execute", "idem_key", "trigger_kind")
    ID_FIELD_NUMBER: _ClassVar[int]
    RE_EXECUTE_FIELD_NUMBER: _ClassVar[int]
    IDEM_KEY_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_KIND_FIELD_NUMBER: _ClassVar[int]
    id: str
    re_execute: bool
    idem_key: str
    trigger_kind: str
    def __init__(self, id: _Optional[str] = ..., re_execute: _Optional[bool] = ..., idem_key: _Optional[str] = ..., trigger_kind: _Optional[str] = ...) -> None: ...

class RetryTaskResponse(_message.Message):
    __slots__ = ("task", "status")
    TASK_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    task: Task
    status: _common_pb2.Status
    def __init__(self, task: _Optional[_Union[Task, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class StartTaskRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class StartTaskResponse(_message.Message):
    __slots__ = ("task", "status")
    TASK_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    task: Task
    status: _common_pb2.Status
    def __init__(self, task: _Optional[_Union[Task, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ScanResult(_message.Message):
    __slots__ = ("id", "task_id", "project_id", "host", "port", "state", "scanned_at", "target", "asset_id")
    ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    HOST_FIELD_NUMBER: _ClassVar[int]
    PORT_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    SCANNED_AT_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    ASSET_ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    task_id: str
    project_id: str
    host: str
    port: int
    state: str
    scanned_at: str
    target: str
    asset_id: str
    def __init__(self, id: _Optional[str] = ..., task_id: _Optional[str] = ..., project_id: _Optional[str] = ..., host: _Optional[str] = ..., port: _Optional[int] = ..., state: _Optional[str] = ..., scanned_at: _Optional[str] = ..., target: _Optional[str] = ..., asset_id: _Optional[str] = ...) -> None: ...

class TaskLog(_message.Message):
    __slots__ = ("seq", "line", "logged_at")
    SEQ_FIELD_NUMBER: _ClassVar[int]
    LINE_FIELD_NUMBER: _ClassVar[int]
    LOGGED_AT_FIELD_NUMBER: _ClassVar[int]
    seq: int
    line: str
    logged_at: str
    def __init__(self, seq: _Optional[int] = ..., line: _Optional[str] = ..., logged_at: _Optional[str] = ...) -> None: ...

class GetTaskOutputRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetTaskOutputResponse(_message.Message):
    __slots__ = ("results", "logs", "status")
    RESULTS_FIELD_NUMBER: _ClassVar[int]
    LOGS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    results: _containers.RepeatedCompositeFieldContainer[ScanResult]
    logs: _containers.RepeatedCompositeFieldContainer[TaskLog]
    status: _common_pb2.Status
    def __init__(self, results: _Optional[_Iterable[_Union[ScanResult, _Mapping]]] = ..., logs: _Optional[_Iterable[_Union[TaskLog, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetTaskLogsRequest(_message.Message):
    __slots__ = ("id", "after_seq", "limit")
    ID_FIELD_NUMBER: _ClassVar[int]
    AFTER_SEQ_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    id: str
    after_seq: int
    limit: int
    def __init__(self, id: _Optional[str] = ..., after_seq: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class GetTaskLogsResponse(_message.Message):
    __slots__ = ("logs", "status")
    LOGS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    logs: _containers.RepeatedCompositeFieldContainer[TaskLog]
    status: _common_pb2.Status
    def __init__(self, logs: _Optional[_Iterable[_Union[TaskLog, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class TaskTransition(_message.Message):
    __slots__ = ("id", "task_id", "seq", "from_status", "to_status", "event", "occurred_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    SEQ_FIELD_NUMBER: _ClassVar[int]
    FROM_STATUS_FIELD_NUMBER: _ClassVar[int]
    TO_STATUS_FIELD_NUMBER: _ClassVar[int]
    EVENT_FIELD_NUMBER: _ClassVar[int]
    OCCURRED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    task_id: str
    seq: int
    from_status: str
    to_status: str
    event: str
    occurred_at: str
    def __init__(self, id: _Optional[str] = ..., task_id: _Optional[str] = ..., seq: _Optional[int] = ..., from_status: _Optional[str] = ..., to_status: _Optional[str] = ..., event: _Optional[str] = ..., occurred_at: _Optional[str] = ...) -> None: ...

class ListTaskTransitionsRequest(_message.Message):
    __slots__ = ("id", "after_seq", "limit")
    ID_FIELD_NUMBER: _ClassVar[int]
    AFTER_SEQ_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    id: str
    after_seq: int
    limit: int
    def __init__(self, id: _Optional[str] = ..., after_seq: _Optional[int] = ..., limit: _Optional[int] = ...) -> None: ...

class ListTaskTransitionsResponse(_message.Message):
    __slots__ = ("transitions", "status")
    TRANSITIONS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    transitions: _containers.RepeatedCompositeFieldContainer[TaskTransition]
    status: _common_pb2.Status
    def __init__(self, transitions: _Optional[_Iterable[_Union[TaskTransition, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListTaskResultsRequest(_message.Message):
    __slots__ = ("id", "page")
    ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    id: str
    page: _common_pb2.PageRequest
    def __init__(self, id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListTaskResultsResponse(_message.Message):
    __slots__ = ("results", "page", "status")
    RESULTS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    results: _containers.RepeatedCompositeFieldContainer[ScanResult]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, results: _Optional[_Iterable[_Union[ScanResult, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListScanResultsRequest(_message.Message):
    __slots__ = ("task_id", "page")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    page: _common_pb2.PageRequest
    def __init__(self, task_id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListScanResultsResponse(_message.Message):
    __slots__ = ("results", "page", "status")
    RESULTS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    results: _containers.RepeatedCompositeFieldContainer[ScanResult]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, results: _Optional[_Iterable[_Union[ScanResult, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class Finding(_message.Message):
    __slots__ = ("id", "task_id", "project_id", "finding_type", "value", "source_target", "ingest_state", "found_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    FINDING_TYPE_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_TARGET_FIELD_NUMBER: _ClassVar[int]
    INGEST_STATE_FIELD_NUMBER: _ClassVar[int]
    FOUND_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    task_id: str
    project_id: str
    finding_type: str
    value: str
    source_target: str
    ingest_state: str
    found_at: str
    def __init__(self, id: _Optional[str] = ..., task_id: _Optional[str] = ..., project_id: _Optional[str] = ..., finding_type: _Optional[str] = ..., value: _Optional[str] = ..., source_target: _Optional[str] = ..., ingest_state: _Optional[str] = ..., found_at: _Optional[str] = ...) -> None: ...

class ListFindingsRequest(_message.Message):
    __slots__ = ("task_id", "finding_type", "page")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    FINDING_TYPE_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    finding_type: str
    page: _common_pb2.PageRequest
    def __init__(self, task_id: _Optional[str] = ..., finding_type: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListFindingsResponse(_message.Message):
    __slots__ = ("findings", "page", "status")
    FINDINGS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    findings: _containers.RepeatedCompositeFieldContainer[Finding]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, findings: _Optional[_Iterable[_Union[Finding, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ReviewFindingRequest(_message.Message):
    __slots__ = ("id", "state")
    ID_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    id: str
    state: str
    def __init__(self, id: _Optional[str] = ..., state: _Optional[str] = ...) -> None: ...

class ReviewFindingResponse(_message.Message):
    __slots__ = ("finding", "status")
    FINDING_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    finding: Finding
    status: _common_pb2.Status
    def __init__(self, finding: _Optional[_Union[Finding, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetAuthorizationBaselineRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class GetAuthorizationBaselineResponse(_message.Message):
    __slots__ = ("active", "history", "status")
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    HISTORY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    active: AuthorizationBaseline
    history: _containers.RepeatedCompositeFieldContainer[AuthorizationBaseline]
    status: _common_pb2.Status
    def __init__(self, active: _Optional[_Union[AuthorizationBaseline, _Mapping]] = ..., history: _Optional[_Iterable[_Union[AuthorizationBaseline, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class CreateAuthorizationBaselineRequest(_message.Message):
    __slots__ = ("allowed_actions", "allowed_targets", "allowed_ports", "approval_required_risks", "not_before", "expires_at", "budget_json")
    ALLOWED_ACTIONS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_TARGETS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_PORTS_FIELD_NUMBER: _ClassVar[int]
    APPROVAL_REQUIRED_RISKS_FIELD_NUMBER: _ClassVar[int]
    NOT_BEFORE_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    BUDGET_JSON_FIELD_NUMBER: _ClassVar[int]
    allowed_actions: _containers.RepeatedScalarFieldContainer[str]
    allowed_targets: _containers.RepeatedScalarFieldContainer[str]
    allowed_ports: str
    approval_required_risks: _containers.RepeatedScalarFieldContainer[str]
    not_before: str
    expires_at: str
    budget_json: str
    def __init__(self, allowed_actions: _Optional[_Iterable[str]] = ..., allowed_targets: _Optional[_Iterable[str]] = ..., allowed_ports: _Optional[str] = ..., approval_required_risks: _Optional[_Iterable[str]] = ..., not_before: _Optional[str] = ..., expires_at: _Optional[str] = ..., budget_json: _Optional[str] = ...) -> None: ...

class CreateAuthorizationBaselineResponse(_message.Message):
    __slots__ = ("baseline", "status", "stopped_tasks")
    BASELINE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STOPPED_TASKS_FIELD_NUMBER: _ClassVar[int]
    baseline: AuthorizationBaseline
    status: _common_pb2.Status
    stopped_tasks: int
    def __init__(self, baseline: _Optional[_Union[AuthorizationBaseline, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., stopped_tasks: _Optional[int] = ...) -> None: ...

class RevokeAuthorizationBaselineRequest(_message.Message):
    __slots__ = ("id", "reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    reason: str
    def __init__(self, id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class RevokeAuthorizationBaselineResponse(_message.Message):
    __slots__ = ("baseline", "status", "stopped_tasks")
    BASELINE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STOPPED_TASKS_FIELD_NUMBER: _ClassVar[int]
    baseline: AuthorizationBaseline
    status: _common_pb2.Status
    stopped_tasks: int
    def __init__(self, baseline: _Optional[_Union[AuthorizationBaseline, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., stopped_tasks: _Optional[int] = ...) -> None: ...

class GetTaskAuthorizationRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetTaskAuthorizationResponse(_message.Message):
    __slots__ = ("decision", "approval", "baseline", "current_baseline", "authorization_state", "authorization_reason", "stop_state", "stop_requested_at", "stop_confirmed_at", "stop_unconfirmed_at", "stop_reason", "status", "plan", "plan_step", "plan_status", "plan_supported")
    DECISION_FIELD_NUMBER: _ClassVar[int]
    APPROVAL_FIELD_NUMBER: _ClassVar[int]
    BASELINE_FIELD_NUMBER: _ClassVar[int]
    CURRENT_BASELINE_FIELD_NUMBER: _ClassVar[int]
    AUTHORIZATION_STATE_FIELD_NUMBER: _ClassVar[int]
    AUTHORIZATION_REASON_FIELD_NUMBER: _ClassVar[int]
    STOP_STATE_FIELD_NUMBER: _ClassVar[int]
    STOP_REQUESTED_AT_FIELD_NUMBER: _ClassVar[int]
    STOP_CONFIRMED_AT_FIELD_NUMBER: _ClassVar[int]
    STOP_UNCONFIRMED_AT_FIELD_NUMBER: _ClassVar[int]
    STOP_REASON_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PLAN_FIELD_NUMBER: _ClassVar[int]
    PLAN_STEP_FIELD_NUMBER: _ClassVar[int]
    PLAN_STATUS_FIELD_NUMBER: _ClassVar[int]
    PLAN_SUPPORTED_FIELD_NUMBER: _ClassVar[int]
    decision: AuthorizationDecision
    approval: ApprovalRequest
    baseline: AuthorizationBaseline
    current_baseline: AuthorizationBaseline
    authorization_state: str
    authorization_reason: str
    stop_state: str
    stop_requested_at: str
    stop_confirmed_at: str
    stop_unconfirmed_at: str
    stop_reason: str
    status: _common_pb2.Status
    plan: _execution_plan_pb2.ExecutionPlan
    plan_step: _execution_plan_pb2.ExecutionPlanStep
    plan_status: str
    plan_supported: bool
    def __init__(self, decision: _Optional[_Union[AuthorizationDecision, _Mapping]] = ..., approval: _Optional[_Union[ApprovalRequest, _Mapping]] = ..., baseline: _Optional[_Union[AuthorizationBaseline, _Mapping]] = ..., current_baseline: _Optional[_Union[AuthorizationBaseline, _Mapping]] = ..., authorization_state: _Optional[str] = ..., authorization_reason: _Optional[str] = ..., stop_state: _Optional[str] = ..., stop_requested_at: _Optional[str] = ..., stop_confirmed_at: _Optional[str] = ..., stop_unconfirmed_at: _Optional[str] = ..., stop_reason: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., plan: _Optional[_Union[_execution_plan_pb2.ExecutionPlan, _Mapping]] = ..., plan_step: _Optional[_Union[_execution_plan_pb2.ExecutionPlanStep, _Mapping]] = ..., plan_status: _Optional[str] = ..., plan_supported: _Optional[bool] = ...) -> None: ...

class ListApprovalRequestsRequest(_message.Message):
    __slots__ = ("status", "task_id")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    status: str
    task_id: str
    def __init__(self, status: _Optional[str] = ..., task_id: _Optional[str] = ...) -> None: ...

class ListApprovalRequestsResponse(_message.Message):
    __slots__ = ("approvals", "status")
    APPROVALS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    approvals: _containers.RepeatedCompositeFieldContainer[ApprovalRequest]
    status: _common_pb2.Status
    def __init__(self, approvals: _Optional[_Iterable[_Union[ApprovalRequest, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DecideApprovalRequest(_message.Message):
    __slots__ = ("id", "approve", "reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    APPROVE_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    approve: bool
    reason: str
    def __init__(self, id: _Optional[str] = ..., approve: _Optional[bool] = ..., reason: _Optional[str] = ...) -> None: ...

class DecideApprovalResponse(_message.Message):
    __slots__ = ("approval", "status")
    APPROVAL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    approval: ApprovalRequest
    status: _common_pb2.Status
    def __init__(self, approval: _Optional[_Union[ApprovalRequest, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
