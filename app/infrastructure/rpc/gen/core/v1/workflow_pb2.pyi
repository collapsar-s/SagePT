from core.v1 import common_pb2 as _common_pb2
from google.protobuf.internal import containers as _containers
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class Workflow(_message.Message):
    __slots__ = ("id", "project_id", "name", "description", "trigger_type", "definition", "version", "status", "created_at", "updated_at", "node_count", "run_count", "last_run_at", "inputs_declared", "inputs", "requires_project")
    ID_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_TYPE_FIELD_NUMBER: _ClassVar[int]
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    NODE_COUNT_FIELD_NUMBER: _ClassVar[int]
    RUN_COUNT_FIELD_NUMBER: _ClassVar[int]
    LAST_RUN_AT_FIELD_NUMBER: _ClassVar[int]
    INPUTS_DECLARED_FIELD_NUMBER: _ClassVar[int]
    INPUTS_FIELD_NUMBER: _ClassVar[int]
    REQUIRES_PROJECT_FIELD_NUMBER: _ClassVar[int]
    id: str
    project_id: str
    name: str
    description: str
    trigger_type: str
    definition: str
    version: int
    status: str
    created_at: str
    updated_at: str
    node_count: int
    run_count: int
    last_run_at: str
    inputs_declared: bool
    inputs: _containers.RepeatedCompositeFieldContainer[WorkflowInput]
    requires_project: bool
    def __init__(self, id: _Optional[str] = ..., project_id: _Optional[str] = ..., name: _Optional[str] = ..., description: _Optional[str] = ..., trigger_type: _Optional[str] = ..., definition: _Optional[str] = ..., version: _Optional[int] = ..., status: _Optional[str] = ..., created_at: _Optional[str] = ..., updated_at: _Optional[str] = ..., node_count: _Optional[int] = ..., run_count: _Optional[int] = ..., last_run_at: _Optional[str] = ..., inputs_declared: _Optional[bool] = ..., inputs: _Optional[_Iterable[_Union[WorkflowInput, _Mapping]]] = ..., requires_project: _Optional[bool] = ...) -> None: ...

class WorkflowInput(_message.Message):
    __slots__ = ("name", "type", "required", "default_json", "description")
    NAME_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    REQUIRED_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_JSON_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    name: str
    type: str
    required: bool
    default_json: str
    description: str
    def __init__(self, name: _Optional[str] = ..., type: _Optional[str] = ..., required: _Optional[bool] = ..., default_json: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class WorkflowNode(_message.Message):
    __slots__ = ("id", "type", "title", "config", "output_fields", "position", "width")
    ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    CONFIG_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELDS_FIELD_NUMBER: _ClassVar[int]
    POSITION_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    id: str
    type: str
    title: str
    config: str
    output_fields: _containers.RepeatedCompositeFieldContainer[OutputFieldInfo]
    position: NodePosition
    width: int
    def __init__(self, id: _Optional[str] = ..., type: _Optional[str] = ..., title: _Optional[str] = ..., config: _Optional[str] = ..., output_fields: _Optional[_Iterable[_Union[OutputFieldInfo, _Mapping]]] = ..., position: _Optional[_Union[NodePosition, _Mapping]] = ..., width: _Optional[int] = ...) -> None: ...

class NodePosition(_message.Message):
    __slots__ = ("x", "y")
    X_FIELD_NUMBER: _ClassVar[int]
    Y_FIELD_NUMBER: _ClassVar[int]
    x: int
    y: int
    def __init__(self, x: _Optional[int] = ..., y: _Optional[int] = ...) -> None: ...

class OutputFieldInfo(_message.Message):
    __slots__ = ("node_id", "tool", "name", "type", "desc")
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    DESC_FIELD_NUMBER: _ClassVar[int]
    node_id: str
    tool: str
    name: str
    type: str
    desc: str
    def __init__(self, node_id: _Optional[str] = ..., tool: _Optional[str] = ..., name: _Optional[str] = ..., type: _Optional[str] = ..., desc: _Optional[str] = ...) -> None: ...

class ValidationIssue(_message.Message):
    __slots__ = ("code", "level", "node_id", "message")
    CODE_FIELD_NUMBER: _ClassVar[int]
    LEVEL_FIELD_NUMBER: _ClassVar[int]
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    code: str
    level: str
    node_id: str
    message: str
    def __init__(self, code: _Optional[str] = ..., level: _Optional[str] = ..., node_id: _Optional[str] = ..., message: _Optional[str] = ...) -> None: ...

class ValidationReport(_message.Message):
    __slots__ = ("node_count", "edge_count", "risk_level", "destructive_tools", "issues", "ok")
    NODE_COUNT_FIELD_NUMBER: _ClassVar[int]
    EDGE_COUNT_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    DESTRUCTIVE_TOOLS_FIELD_NUMBER: _ClassVar[int]
    ISSUES_FIELD_NUMBER: _ClassVar[int]
    OK_FIELD_NUMBER: _ClassVar[int]
    node_count: int
    edge_count: int
    risk_level: str
    destructive_tools: _containers.RepeatedScalarFieldContainer[str]
    issues: _containers.RepeatedCompositeFieldContainer[ValidationIssue]
    ok: bool
    def __init__(self, node_count: _Optional[int] = ..., edge_count: _Optional[int] = ..., risk_level: _Optional[str] = ..., destructive_tools: _Optional[_Iterable[str]] = ..., issues: _Optional[_Iterable[_Union[ValidationIssue, _Mapping]]] = ..., ok: _Optional[bool] = ...) -> None: ...

class ListWorkflowsRequest(_message.Message):
    __slots__ = ("keyword", "status", "page")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    status: str
    page: _common_pb2.PageRequest
    def __init__(self, keyword: _Optional[str] = ..., status: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class ListWorkflowsResponse(_message.Message):
    __slots__ = ("workflows", "page", "status")
    WORKFLOWS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflows: _containers.RepeatedCompositeFieldContainer[Workflow]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, workflows: _Optional[_Iterable[_Union[Workflow, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class GetWorkflowRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetWorkflowResponse(_message.Message):
    __slots__ = ("workflow", "status")
    WORKFLOW_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflow: Workflow
    status: _common_pb2.Status
    def __init__(self, workflow: _Optional[_Union[Workflow, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListWorkflowNodesRequest(_message.Message):
    __slots__ = ("workflow_id",)
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    workflow_id: str
    def __init__(self, workflow_id: _Optional[str] = ...) -> None: ...

class ListWorkflowNodesResponse(_message.Message):
    __slots__ = ("nodes", "status", "edges")
    NODES_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    EDGES_FIELD_NUMBER: _ClassVar[int]
    nodes: _containers.RepeatedCompositeFieldContainer[WorkflowNode]
    status: _common_pb2.Status
    edges: _containers.RepeatedCompositeFieldContainer[WorkflowEdge]
    def __init__(self, nodes: _Optional[_Iterable[_Union[WorkflowNode, _Mapping]]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ..., edges: _Optional[_Iterable[_Union[WorkflowEdge, _Mapping]]] = ...) -> None: ...

class WorkflowEdge(_message.Message):
    __slots__ = ("to", "label")
    FROM_FIELD_NUMBER: _ClassVar[int]
    TO_FIELD_NUMBER: _ClassVar[int]
    LABEL_FIELD_NUMBER: _ClassVar[int]
    to: str
    label: str
    def __init__(self, to: _Optional[str] = ..., label: _Optional[str] = ..., **kwargs) -> None: ...

class CreateWorkflowRequest(_message.Message):
    __slots__ = ("name", "description")
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    name: str
    description: str
    def __init__(self, name: _Optional[str] = ..., description: _Optional[str] = ...) -> None: ...

class CreateWorkflowResponse(_message.Message):
    __slots__ = ("workflow", "status")
    WORKFLOW_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflow: Workflow
    status: _common_pb2.Status
    def __init__(self, workflow: _Optional[_Union[Workflow, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ValidateWorkflowRequest(_message.Message):
    __slots__ = ("definition",)
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    definition: str
    def __init__(self, definition: _Optional[str] = ...) -> None: ...

class ValidateWorkflowResponse(_message.Message):
    __slots__ = ("report", "status")
    REPORT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    report: ValidationReport
    status: _common_pb2.Status
    def __init__(self, report: _Optional[_Union[ValidationReport, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class SaveWorkflowRequest(_message.Message):
    __slots__ = ("id", "definition", "version")
    ID_FIELD_NUMBER: _ClassVar[int]
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    id: str
    definition: str
    version: int
    def __init__(self, id: _Optional[str] = ..., definition: _Optional[str] = ..., version: _Optional[int] = ...) -> None: ...

class SaveWorkflowResponse(_message.Message):
    __slots__ = ("workflow", "report", "status")
    WORKFLOW_FIELD_NUMBER: _ClassVar[int]
    REPORT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflow: Workflow
    report: ValidationReport
    status: _common_pb2.Status
    def __init__(self, workflow: _Optional[_Union[Workflow, _Mapping]] = ..., report: _Optional[_Union[ValidationReport, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ListWorkflowRunsRequest(_message.Message):
    __slots__ = ("keyword", "status", "trigger", "workflow_id", "page")
    KEYWORD_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_FIELD_NUMBER: _ClassVar[int]
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    keyword: str
    status: str
    trigger: str
    workflow_id: str
    page: _common_pb2.PageRequest
    def __init__(self, keyword: _Optional[str] = ..., status: _Optional[str] = ..., trigger: _Optional[str] = ..., workflow_id: _Optional[str] = ..., page: _Optional[_Union[_common_pb2.PageRequest, _Mapping]] = ...) -> None: ...

class WorkflowRun(_message.Message):
    __slots__ = ("id", "workflow_id", "workflow_name", "trigger_type", "status", "settled_nodes", "total_nodes", "error", "created_at", "finished_at", "project_id", "input", "resumed_from_run_id", "resumed_from_step_id", "resume_target_node_id", "active_task_count")
    ID_FIELD_NUMBER: _ClassVar[int]
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    WORKFLOW_NAME_FIELD_NUMBER: _ClassVar[int]
    TRIGGER_TYPE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SETTLED_NODES_FIELD_NUMBER: _ClassVar[int]
    TOTAL_NODES_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    FINISHED_AT_FIELD_NUMBER: _ClassVar[int]
    PROJECT_ID_FIELD_NUMBER: _ClassVar[int]
    INPUT_FIELD_NUMBER: _ClassVar[int]
    RESUMED_FROM_RUN_ID_FIELD_NUMBER: _ClassVar[int]
    RESUMED_FROM_STEP_ID_FIELD_NUMBER: _ClassVar[int]
    RESUME_TARGET_NODE_ID_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_TASK_COUNT_FIELD_NUMBER: _ClassVar[int]
    id: str
    workflow_id: str
    workflow_name: str
    trigger_type: str
    status: str
    settled_nodes: int
    total_nodes: int
    error: str
    created_at: str
    finished_at: str
    project_id: str
    input: str
    resumed_from_run_id: str
    resumed_from_step_id: str
    resume_target_node_id: str
    active_task_count: int
    def __init__(self, id: _Optional[str] = ..., workflow_id: _Optional[str] = ..., workflow_name: _Optional[str] = ..., trigger_type: _Optional[str] = ..., status: _Optional[str] = ..., settled_nodes: _Optional[int] = ..., total_nodes: _Optional[int] = ..., error: _Optional[str] = ..., created_at: _Optional[str] = ..., finished_at: _Optional[str] = ..., project_id: _Optional[str] = ..., input: _Optional[str] = ..., resumed_from_run_id: _Optional[str] = ..., resumed_from_step_id: _Optional[str] = ..., resume_target_node_id: _Optional[str] = ..., active_task_count: _Optional[int] = ...) -> None: ...

class ListWorkflowRunsResponse(_message.Message):
    __slots__ = ("runs", "page", "status")
    RUNS_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[WorkflowRun]
    page: _common_pb2.PageResponse
    status: _common_pb2.Status
    def __init__(self, runs: _Optional[_Iterable[_Union[WorkflowRun, _Mapping]]] = ..., page: _Optional[_Union[_common_pb2.PageResponse, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class RunWorkflowRequest(_message.Message):
    __slots__ = ("workflow_id", "target", "ports", "loop_overrides", "input_json")
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    LOOP_OVERRIDES_FIELD_NUMBER: _ClassVar[int]
    INPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    workflow_id: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    loop_overrides: _containers.RepeatedCompositeFieldContainer[LoopOverride]
    input_json: str
    def __init__(self, workflow_id: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., loop_overrides: _Optional[_Iterable[_Union[LoopOverride, _Mapping]]] = ..., input_json: _Optional[str] = ...) -> None: ...

class LoopOverride(_message.Message):
    __slots__ = ("node_id", "items_json")
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    ITEMS_JSON_FIELD_NUMBER: _ClassVar[int]
    node_id: str
    items_json: str
    def __init__(self, node_id: _Optional[str] = ..., items_json: _Optional[str] = ...) -> None: ...

class RunWorkflowResponse(_message.Message):
    __slots__ = ("run", "status")
    RUN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    run: WorkflowRun
    status: _common_pb2.Status
    def __init__(self, run: _Optional[_Union[WorkflowRun, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DryRunWorkflowRequest(_message.Message):
    __slots__ = ("workflow_id", "target", "ports", "input_json")
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    TARGET_FIELD_NUMBER: _ClassVar[int]
    PORTS_FIELD_NUMBER: _ClassVar[int]
    INPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    workflow_id: str
    target: str
    ports: _containers.RepeatedScalarFieldContainer[int]
    input_json: str
    def __init__(self, workflow_id: _Optional[str] = ..., target: _Optional[str] = ..., ports: _Optional[_Iterable[int]] = ..., input_json: _Optional[str] = ...) -> None: ...

class DryRunWorkflowResponse(_message.Message):
    __slots__ = ("nodes", "output", "run_status", "error", "status")
    NODES_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    RUN_STATUS_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    nodes: _containers.RepeatedCompositeFieldContainer[WorkflowNodeState]
    output: str
    run_status: str
    error: str
    status: _common_pb2.Status
    def __init__(self, nodes: _Optional[_Iterable[_Union[WorkflowNodeState, _Mapping]]] = ..., output: _Optional[str] = ..., run_status: _Optional[str] = ..., error: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class WorkflowNodeState(_message.Message):
    __slots__ = ("node_id", "type", "title", "status", "started_at", "finished_at", "duration_ms", "error_code", "error", "reason", "task_id", "output", "simulated")
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    STARTED_AT_FIELD_NUMBER: _ClassVar[int]
    FINISHED_AT_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    SIMULATED_FIELD_NUMBER: _ClassVar[int]
    node_id: str
    type: str
    title: str
    status: str
    started_at: str
    finished_at: str
    duration_ms: int
    error_code: str
    error: str
    reason: str
    task_id: str
    output: str
    simulated: bool
    def __init__(self, node_id: _Optional[str] = ..., type: _Optional[str] = ..., title: _Optional[str] = ..., status: _Optional[str] = ..., started_at: _Optional[str] = ..., finished_at: _Optional[str] = ..., duration_ms: _Optional[int] = ..., error_code: _Optional[str] = ..., error: _Optional[str] = ..., reason: _Optional[str] = ..., task_id: _Optional[str] = ..., output: _Optional[str] = ..., simulated: _Optional[bool] = ...) -> None: ...

class WorkflowRunDetail(_message.Message):
    __slots__ = ("nodes", "output", "error", "steps", "allowed_actions", "active_task_count")
    NODES_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    STEPS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_ACTIONS_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_TASK_COUNT_FIELD_NUMBER: _ClassVar[int]
    nodes: _containers.RepeatedCompositeFieldContainer[WorkflowNodeState]
    output: str
    error: str
    steps: _containers.RepeatedCompositeFieldContainer[WorkflowStep]
    allowed_actions: _containers.RepeatedScalarFieldContainer[str]
    active_task_count: int
    def __init__(self, nodes: _Optional[_Iterable[_Union[WorkflowNodeState, _Mapping]]] = ..., output: _Optional[str] = ..., error: _Optional[str] = ..., steps: _Optional[_Iterable[_Union[WorkflowStep, _Mapping]]] = ..., allowed_actions: _Optional[_Iterable[str]] = ..., active_task_count: _Optional[int] = ...) -> None: ...

class WorkflowStep(_message.Message):
    __slots__ = ("id", "node_id", "parent_step_id", "iteration_index", "title", "type", "status", "reason", "error_code", "error", "input_sources", "result_summary", "output", "decision", "result_origin", "origin_run_id", "origin_step_id", "origin_time", "started_at", "finished_at", "duration_ms", "tasks")
    ID_FIELD_NUMBER: _ClassVar[int]
    NODE_ID_FIELD_NUMBER: _ClassVar[int]
    PARENT_STEP_ID_FIELD_NUMBER: _ClassVar[int]
    ITERATION_INDEX_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    TYPE_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    INPUT_SOURCES_FIELD_NUMBER: _ClassVar[int]
    RESULT_SUMMARY_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_FIELD_NUMBER: _ClassVar[int]
    DECISION_FIELD_NUMBER: _ClassVar[int]
    RESULT_ORIGIN_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_STEP_ID_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_TIME_FIELD_NUMBER: _ClassVar[int]
    STARTED_AT_FIELD_NUMBER: _ClassVar[int]
    FINISHED_AT_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    TASKS_FIELD_NUMBER: _ClassVar[int]
    id: str
    node_id: str
    parent_step_id: str
    iteration_index: int
    title: str
    type: str
    status: str
    reason: str
    error_code: str
    error: str
    input_sources: str
    result_summary: str
    output: str
    decision: str
    result_origin: str
    origin_run_id: str
    origin_step_id: str
    origin_time: str
    started_at: str
    finished_at: str
    duration_ms: int
    tasks: _containers.RepeatedCompositeFieldContainer[WorkflowStepTask]
    def __init__(self, id: _Optional[str] = ..., node_id: _Optional[str] = ..., parent_step_id: _Optional[str] = ..., iteration_index: _Optional[int] = ..., title: _Optional[str] = ..., type: _Optional[str] = ..., status: _Optional[str] = ..., reason: _Optional[str] = ..., error_code: _Optional[str] = ..., error: _Optional[str] = ..., input_sources: _Optional[str] = ..., result_summary: _Optional[str] = ..., output: _Optional[str] = ..., decision: _Optional[str] = ..., result_origin: _Optional[str] = ..., origin_run_id: _Optional[str] = ..., origin_step_id: _Optional[str] = ..., origin_time: _Optional[str] = ..., started_at: _Optional[str] = ..., finished_at: _Optional[str] = ..., duration_ms: _Optional[int] = ..., tasks: _Optional[_Iterable[_Union[WorkflowStepTask, _Mapping]]] = ...) -> None: ...

class WorkflowStepTask(_message.Message):
    __slots__ = ("task_id", "relation", "cancel_requested_at", "cancel_result")
    TASK_ID_FIELD_NUMBER: _ClassVar[int]
    RELATION_FIELD_NUMBER: _ClassVar[int]
    CANCEL_REQUESTED_AT_FIELD_NUMBER: _ClassVar[int]
    CANCEL_RESULT_FIELD_NUMBER: _ClassVar[int]
    task_id: str
    relation: str
    cancel_requested_at: str
    cancel_result: str
    def __init__(self, task_id: _Optional[str] = ..., relation: _Optional[str] = ..., cancel_requested_at: _Optional[str] = ..., cancel_result: _Optional[str] = ...) -> None: ...

class GetWorkflowRunRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class GetWorkflowRunResponse(_message.Message):
    __slots__ = ("run", "detail", "status")
    RUN_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    run: WorkflowRun
    detail: WorkflowRunDetail
    status: _common_pb2.Status
    def __init__(self, run: _Optional[_Union[WorkflowRun, _Mapping]] = ..., detail: _Optional[_Union[WorkflowRunDetail, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class CancelWorkflowRunRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class CancelWorkflowRunResponse(_message.Message):
    __slots__ = ("run", "status")
    RUN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    run: WorkflowRun
    status: _common_pb2.Status
    def __init__(self, run: _Optional[_Union[WorkflowRun, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class StopWorkflowRunRequest(_message.Message):
    __slots__ = ("id", "cancel_tasks")
    ID_FIELD_NUMBER: _ClassVar[int]
    CANCEL_TASKS_FIELD_NUMBER: _ClassVar[int]
    id: str
    cancel_tasks: bool
    def __init__(self, id: _Optional[str] = ..., cancel_tasks: _Optional[bool] = ...) -> None: ...

class StopWorkflowRunResponse(_message.Message):
    __slots__ = ("run", "status")
    RUN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    run: WorkflowRun
    status: _common_pb2.Status
    def __init__(self, run: _Optional[_Union[WorkflowRun, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class PreviewWorkflowResumeRequest(_message.Message):
    __slots__ = ("run_id", "step_id")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    STEP_ID_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    step_id: str
    def __init__(self, run_id: _Optional[str] = ..., step_id: _Optional[str] = ...) -> None: ...

class PreviewWorkflowResumeResponse(_message.Message):
    __slots__ = ("allowed", "warnings", "reason", "status")
    ALLOWED_FIELD_NUMBER: _ClassVar[int]
    WARNINGS_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    allowed: bool
    warnings: _containers.RepeatedScalarFieldContainer[str]
    reason: str
    status: _common_pb2.Status
    def __init__(self, allowed: _Optional[bool] = ..., warnings: _Optional[_Iterable[str]] = ..., reason: _Optional[str] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class ResumeWorkflowRunRequest(_message.Message):
    __slots__ = ("run_id", "step_id", "confirm")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    STEP_ID_FIELD_NUMBER: _ClassVar[int]
    CONFIRM_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    step_id: str
    confirm: bool
    def __init__(self, run_id: _Optional[str] = ..., step_id: _Optional[str] = ..., confirm: _Optional[bool] = ...) -> None: ...

class ResumeWorkflowRunResponse(_message.Message):
    __slots__ = ("run", "status")
    RUN_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    run: WorkflowRun
    status: _common_pb2.Status
    def __init__(self, run: _Optional[_Union[WorkflowRun, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class UpdateWorkflowRequest(_message.Message):
    __slots__ = ("id", "name", "status")
    ID_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    id: str
    name: str
    status: str
    def __init__(self, id: _Optional[str] = ..., name: _Optional[str] = ..., status: _Optional[str] = ...) -> None: ...

class UpdateWorkflowResponse(_message.Message):
    __slots__ = ("workflow", "status")
    WORKFLOW_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflow: Workflow
    status: _common_pb2.Status
    def __init__(self, workflow: _Optional[_Union[Workflow, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DeleteWorkflowRequest(_message.Message):
    __slots__ = ("id",)
    ID_FIELD_NUMBER: _ClassVar[int]
    id: str
    def __init__(self, id: _Optional[str] = ...) -> None: ...

class DeleteWorkflowResponse(_message.Message):
    __slots__ = ("workflow", "kept_runs", "status")
    WORKFLOW_FIELD_NUMBER: _ClassVar[int]
    KEPT_RUNS_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    workflow: Workflow
    kept_runs: int
    status: _common_pb2.Status
    def __init__(self, workflow: _Optional[_Union[Workflow, _Mapping]] = ..., kept_runs: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class PurgeWorkflowRunsRequest(_message.Message):
    __slots__ = ("workflow_id",)
    WORKFLOW_ID_FIELD_NUMBER: _ClassVar[int]
    workflow_id: str
    def __init__(self, workflow_id: _Optional[str] = ...) -> None: ...

class PurgeWorkflowRunsResponse(_message.Message):
    __slots__ = ("deleted", "skipped_running", "status")
    DELETED_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_RUNNING_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    deleted: int
    skipped_running: int
    status: _common_pb2.Status
    def __init__(self, deleted: _Optional[int] = ..., skipped_running: _Optional[int] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...

class DraftWorkflowRequest(_message.Message):
    __slots__ = ("description",)
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    description: str
    def __init__(self, description: _Optional[str] = ...) -> None: ...

class DraftWorkflowResponse(_message.Message):
    __slots__ = ("definition", "name", "notes", "attempts", "report", "status")
    DEFINITION_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    NOTES_FIELD_NUMBER: _ClassVar[int]
    ATTEMPTS_FIELD_NUMBER: _ClassVar[int]
    REPORT_FIELD_NUMBER: _ClassVar[int]
    STATUS_FIELD_NUMBER: _ClassVar[int]
    definition: str
    name: str
    notes: str
    attempts: int
    report: ValidationReport
    status: _common_pb2.Status
    def __init__(self, definition: _Optional[str] = ..., name: _Optional[str] = ..., notes: _Optional[str] = ..., attempts: _Optional[int] = ..., report: _Optional[_Union[ValidationReport, _Mapping]] = ..., status: _Optional[_Union[_common_pb2.Status, _Mapping]] = ...) -> None: ...
