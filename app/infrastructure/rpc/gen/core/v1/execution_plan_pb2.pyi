from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ExecutionPlan(_message.Message):
    __slots__ = ("id", "plan_key", "project_id", "version", "status", "title", "goal", "description", "baseline_id", "baseline_version", "content_hash", "budget_json", "created_by", "created_at", "submitted_by", "submitted_at", "decided_by", "decided_at", "decision_reason", "expires_at", "superseded_by", "revoked_by", "revoked_at", "revoke_reason", "step_count", "baseline_current", "effective_valid", "invalid_reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_KEY_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    GOAL_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    BASELINE_ID_FIELD_NUMBER: _ClassVar[int]
    BASELINE_VERSION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    BUDGET_JSON_FIELD_NUMBER: _ClassVar[int]
    CREATED_BY_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    SUBMITTED_BY_FIELD_NUMBER: _ClassVar[int]
    SUBMITTED_AT_FIELD_NUMBER: _ClassVar[int]
    DECIDED_BY_FIELD_NUMBER: _ClassVar[int]
    DECIDED_AT_FIELD_NUMBER: _ClassVar[int]
    DECISION_REASON_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    SUPERSEDED_BY_FIELD_NUMBER: _ClassVar[int]
    REVOKED_BY_FIELD_NUMBER: _ClassVar[int]
    REVOKED_AT_FIELD_NUMBER: _ClassVar[int]
    REVOKE_REASON_FIELD_NUMBER: _ClassVar[int]
    STEP_COUNT_FIELD_NUMBER: _ClassVar[int]
    BASELINE_CURRENT_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_VALID_FIELD_NUMBER: _ClassVar[int]
    INVALID_REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    plan_key: str
    project_id: str
    version: int
    status: str
    title: str
    goal: str
    description: str
    baseline_id: str
    baseline_version: int
    content_hash: str
    budget_json: str
    created_by: str
    created_at: str
    submitted_by: str
    submitted_at: str
    decided_by: str
    decided_at: str
    decision_reason: str
    expires_at: str
    superseded_by: str
    revoked_by: str
    revoked_at: str
    revoke_reason: str
    step_count: int
    baseline_current: bool
    effective_valid: bool
    invalid_reason: str
    def __init__(self, id: _Optional[str] = ..., plan_key: _Optional[str] = ..., project_id: _Optional[str] = ..., version: _Optional[int] = ..., status: _Optional[str] = ..., title: _Optional[str] = ..., goal: _Optional[str] = ..., description: _Optional[str] = ..., baseline_id: _Optional[str] = ..., baseline_version: _Optional[int] = ..., content_hash: _Optional[str] = ..., budget_json: _Optional[str] = ..., created_by: _Optional[str] = ..., created_at: _Optional[str] = ..., submitted_by: _Optional[str] = ..., submitted_at: _Optional[str] = ..., decided_by: _Optional[str] = ..., decided_at: _Optional[str] = ..., decision_reason: _Optional[str] = ..., expires_at: _Optional[str] = ..., superseded_by: _Optional[str] = ..., revoked_by: _Optional[str] = ..., revoked_at: _Optional[str] = ..., revoke_reason: _Optional[str] = ..., step_count: _Optional[int] = ..., baseline_current: _Optional[bool] = ..., effective_valid: _Optional[bool] = ..., invalid_reason: _Optional[str] = ...) -> None: ...

class ExecutionPlanStep(_message.Message):
    __slots__ = ("id", "plan_id", "step_key", "step_no", "title", "action", "tool_id", "target", "ports", "params_json", "spec_hash", "risk_level", "expected_outputs", "depends_on", "stop_condition", "content_hash", "created_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_ID_FIELD_NUMBER: _ClassVar[int]
    STEP_KEY_FIELD_NUMBER: _ClassVar[int]
    STEP_NO_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    TOOL_ID_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    PARAMS_JSON_FIELD_NUMBER: _ClassVar[int]
    SPEC_HASH_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    EXPECTED_OUTPUTS_FIELD_NUMBER: _ClassVar[int]
    DEPENDS_ON_FIELD_NUMBER: _ClassVar[int]
    STOP_CONDITION_FIELD_NUMBER: _ClassVar[int]
    CONTENT_HASH_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    plan_id: str
    step_key: str
    step_no: int
    title: str
    action: str
    tool_id: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    params_json: str
    spec_hash: str
    risk_level: str
    expected_outputs: str
    depends_on: str
    stop_condition: str
    content_hash: str
    created_at: str
    def __init__(self, id: _Optional[str] = ..., plan_id: _Optional[str] = ..., step_key: _Optional[str] = ..., step_no: _Optional[int] = ..., title: _Optional[str] = ..., action: _Optional[str] = ..., tool_id: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., params_json: _Optional[str] = ..., spec_hash: _Optional[str] = ..., risk_level: _Optional[str] = ..., expected_outputs: _Optional[str] = ..., depends_on: _Optional[str] = ..., stop_condition: _Optional[str] = ..., content_hash: _Optional[str] = ..., created_at: _Optional[str] = ...) -> None: ...

class ExecutionPlanStepInput(_message.Message):
    __slots__ = ("step_key", "step_no", "title", "action", "tool_id", "target", "ports", "params_json", "risk_level", "expected_outputs", "depends_on", "stop_condition")
    STEP_KEY_FIELD_NUMBER: _ClassVar[int]
    STEP_NO_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    TOOL_ID_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    PARAMS_JSON_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    EXPECTED_OUTPUTS_FIELD_NUMBER: _ClassVar[int]
    DEPENDS_ON_FIELD_NUMBER: _ClassVar[int]
    STOP_CONDITION_FIELD_NUMBER: _ClassVar[int]
    step_key: str
    step_no: int
    title: str
    action: str
    tool_id: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    params_json: str
    risk_level: str
    expected_outputs: str
    depends_on: str
    stop_condition: str
    def __init__(self, step_key: _Optional[str] = ..., step_no: _Optional[int] = ..., title: _Optional[str] = ..., action: _Optional[str] = ..., tool_id: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., params_json: _Optional[str] = ..., risk_level: _Optional[str] = ..., expected_outputs: _Optional[str] = ..., depends_on: _Optional[str] = ..., stop_condition: _Optional[str] = ...) -> None: ...

class ExecutionPlanReview(_message.Message):
    __slots__ = ("id", "plan_id", "action", "actor", "reason", "created_at")
    ID_FIELD_NUMBER: _ClassVar[int]
    PLAN_ID_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    ACTOR_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    id: str
    plan_id: str
    action: str
    actor: str
    reason: str
    created_at: str
    def __init__(self, id: _Optional[str] = ..., plan_id: _Optional[str] = ..., action: _Optional[str] = ..., actor: _Optional[str] = ..., reason: _Optional[str] = ..., created_at: _Optional[str] = ...) -> None: ...

class CreateExecutionPlanRequest(_message.Message):
    __slots__ = ("plan_key", "title", "goal", "description", "baseline_id", "budget_json", "expires_at", "steps")
    PLAN_KEY_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    GOAL_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    BASELINE_ID_FIELD_NUMBER: _ClassVar[int]
    BUDGET_JSON_FIELD_NUMBER: _ClassVar[int]
    EXPIRES_AT_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    plan_key: str
    title: str
    goal: str
    description: str
    baseline_id: str
    budget_json: str
    expires_at: str
    steps: _containers.RepeatedCompositeFieldContainer[ExecutionPlanStepInput]
    def __init__(self, plan_key: _Optional[str] = ..., title: _Optional[str] = ..., goal: _Optional[str] = ..., description: _Optional[str] = ..., baseline_id: _Optional[str] = ..., budget_json: _Optional[str] = ..., expires_at: _Optional[str] = ..., steps: _Optional[_Iterable[_Union[ExecutionPlanStepInput, _Mapping]]] = ...) -> None: ...

class CreateExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "steps", "status")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    steps: _containers.RepeatedCompositeFieldContainer[ExecutionPlanStep]
    status: _common_pb2.Status
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., steps: _Optional[_Iterable[_Union[ExecutionPlanStep, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetExecutionPlanRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "steps", "reviews", "status")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    REVIEWS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    steps: _containers.RepeatedCompositeFieldContainer[ExecutionPlanStep]
    reviews: _containers.RepeatedCompositeFieldContainer[ExecutionPlanReview]
    status: _common_pb2.Status
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., steps: _Optional[_Iterable[_Union[ExecutionPlanStep, _Mapping]]] = ..., reviews: _Optional[_Iterable[_Union[ExecutionPlanReview, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListExecutionPlansRequest(_message.Message):
    __slots__ = ("plan_key", "status", "keyword")
    PLAN_KEY_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    plan_key: str
    status: str
    keyword: str
    def __init__(self, plan_key: _Optional[str] = ..., status: _Optional[str] = ..., keyword: _Optional[str] = ...) -> None: ...

class ListExecutionPlansResponse(_message.Message):
    __slots__ = ("plans", "status")
    PLANS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    plans: _containers.RepeatedCompositeFieldContainer[ExecutionPlan]
    status: _common_pb2.Status
    def __init__(self, plans: _Optional[_Iterable[_Union[ExecutionPlan, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListExecutionPlanStepsRequest(_message.Message):
    __slots__ = ("plan_id",)
    PLAN_ID_FIELD_NUMBER: _ClassVar[int]
    plan_id: str
    def __init__(self, plan_id: _Optional[str] = ...) -> None: ...

class ListExecutionPlanStepsResponse(_message.Message):
    __slots__ = ("steps", "status")
    STEPS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    steps: _containers.RepeatedCompositeFieldContainer[ExecutionPlanStep]
    status: _common_pb2.Status
    def __init__(self, steps: _Optional[_Iterable[_Union[ExecutionPlanStep, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class SubmitExecutionPlanRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class SubmitExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "status")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    status: _common_pb2.Status
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ApproveExecutionPlanRequest(_message.Message):
    __slots__ = ("id", "reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    reason: str
    def __init__(self, id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class ApproveExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "status", "superseded_versions", "stopped_tasks")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SUPERSEDED_VERSIONS_FIELD_NUMBER: _ClassVar[int]
    STOPPED_TASKS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    status: _common_pb2.Status
    superseded_versions: int
    stopped_tasks: int
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., superseded_versions: _Optional[int] = ..., stopped_tasks: _Optional[int] = ...) -> None: ...

class RejectExecutionPlanRequest(_message.Message):
    __slots__ = ("id", "reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    reason: str
    def __init__(self, id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class RejectExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "status")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    status: _common_pb2.Status
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class RevokeExecutionPlanRequest(_message.Message):
    __slots__ = ("id", "reason")
    ID_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    id: str
    reason: str
    def __init__(self, id: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class RevokeExecutionPlanResponse(_message.Message):
    __slots__ = ("plan", "status", "stopped_tasks")
    PLAN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STOPPED_TASKS_FIELD_NUMBER: _ClassVar[int]
    plan: ExecutionPlan
    status: _common_pb2.Status
    stopped_tasks: int
    def __init__(self, plan: _Optional[_Union[ExecutionPlan, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., stopped_tasks: _Optional[int] = ...) -> None: ...

class ListExecutionPlanReviewsRequest(_message.Message):
    __slots__ = ("plan_id",)
    PLAN_ID_FIELD_NUMBER: _ClassVar[int]
    plan_id: str
    def __init__(self, plan_id: _Optional[str] = ...) -> None: ...

class ListExecutionPlanReviewsResponse(_message.Message):
    __slots__ = ("reviews", "status")
    REVIEWS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    reviews: _containers.RepeatedCompositeFieldContainer[ExecutionPlanReview]
    status: _common_pb2.Status
    def __init__(self, reviews: _Optional[_Iterable[_Union[ExecutionPlanReview, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
