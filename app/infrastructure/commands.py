"""向核心**下发操作**（写），与"取数"分开。

## 为什么不塞进 DataProvider

`DataProvider` 是**取数**契约（101 个方法全是读），而且它被几十个页面依赖。
往里加"写"的方法，会让"界面能不能读"和"界面能不能写"这两件事绑在一起 ——
将来只读模式、演示模式就没法单独开关。

## 失败怎么表达

**不用异常**：调用方是界面，它要做的只有一件事 —— 把结果告诉使用者。
所以统一返回 `CommandResult`：

    result.ok      成功与否
    result.message 一句人话（成功或失败都要能直接显示）
    result.code    后台错误码（供排查，不显示给使用者）

后台的业务失败（工具未登记 / 项目已归档 / 参数不合法…）本来就写在响应的 `Status` 字段里，
**不抛异常** —— 见 `proto/core/v1/common.proto`。本层只做翻译，不改语义。

## 没连上核心时怎么办

不静默、不伪造成功：`OfflineCommands` 每个方法都返回"连不上"的失败结果，
并带上原因（例如"未找到核心程序"）。界面照常提示，使用者知道该去查什么。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..core import core_settings
from .rpc import mapping
from .rpc.client import CoreClient, CoreUnavailable
from .rpc.gen.core.v1 import (
    common_pb2,
    execution_plan_pb2,
    plan_pb2,
    poc_pb2,
    project_pb2,
    task_pb2,
    tools_pb2,
    vuln_pb2,
    workflow_pb2,
)


@dataclass(frozen=True)
class CommandResult:
    """一次操作的结果。`message` 必须是可以直接显示给人看的一句话。"""

    ok: bool
    message: str
    code: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, message: str, **data: Any) -> "CommandResult":
        return cls(ok=True, message=message, data=data)

    @classmethod
    def failure(cls, message: str, code: str = "", **data: Any) -> "CommandResult":
        """失败结果。

        ⚠️ `**data` 是 2026-09-22 加的（工作流保存批次）：失败时**也要能带回
        结构化信息** —— 工作流保存被拒时，界面要能把"哪几个节点有问题"
        一次说全。没有它的话，失败路径只剩一句话，界面就没法展开细节。
        既有调用方不受影响（多出来的是可选参数，默认空 dict）。
        """
        return cls(ok=False, message=message, code=code, data=data)


def parse_ports(text: str) -> tuple[list[int], str]:
    """把 `80,443` / `8000-8100` 这样的文本变成端口列表（**去重升序**）。

    ⚠️ 解析只有一处（★ 2026-10-25 扫描参数批起）：语法与实现都在
    `core_settings.parse_ports_spec` —— 任务创建框与「默认端口范围」共用**一门语法**
    （范围写法 a-b 就是本批加的，此前 `8000-9000` 会被拒"不是数字"）。
    返回 `(端口, 错误说明)`。

    不填 = 空列表 = 后台按「系统设置 → 扫描范围 → 默认端口范围」处理
    （出厂为常用五端口 22 / 80 / 443 / 8080 / 8443）。
    """
    return core_settings.parse_ports_spec(text)


# ---------------------------------------------------------------------------
# 命令实现
# ---------------------------------------------------------------------------
def _status_of(resp: Any) -> tuple[str, str]:
    st = getattr(resp, "status", None)
    if st is None or not st.code:
        return "", ""
    return st.code, st.message


def _task_display_title(t: Any) -> str:
    """任务的界面标识：「类型 · 目标」（与任务列表的命名一致）。"""
    return f"{mapping.task_type(t.type)} · {t.target}"


class Commands:
    """连着核心时的命令实现。"""

    def __init__(self, client: CoreClient, *, project_id: str = "") -> None:
        self._client = client
        self._project_id = (
            project_id or str(getattr(client, "project_id", "") or "")
        ).strip()

    # ------------------------------------------------------------------ 查找
    def _require_open_project(self) -> str:
        """Return an error text when no project is open in this window."""
        from .runtime_context import current_runtime

        runtime = current_runtime()
        project_id = self._project_id or (
            runtime.project_id if runtime is not None else ""
        )
        return "" if project_id else "请先从项目入口打开一个项目"

    # ------------------------------------------------------------------ 项目
    def create_project(
        self,
        *,
        name: str,
        description: str = "",
        roe_level: str = "",
    ) -> CommandResult:
        """新建项目（名称 / 说明 / RoE 档位）。"""
        clean_name = (name or "").strip()
        if not clean_name:
            return CommandResult.failure("请填写项目名称")

        req = project_pb2.CreateProjectRequest(
            name=clean_name,
            description=(description or "").strip(),
            roe_level=roe_level,
        )
        try:
            resp = self._client.call(self._client.project.CreateProject, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"创建项目失败：{message or code}", code)

        return CommandResult.success(
            f"已创建项目「{resp.project.name}」",
            project_id=resp.project.id,
            name=resp.project.name,
        )

    def update_project(
        self,
        *,
        project_id: str,
        name: str = "",
        description: str = "",
        status: str = "",
    ) -> CommandResult:
        """修改项目（名称 / 描述 / 状态）。

        `status` 接收**界面显示值**（进行中 / 暂停…），这里换成后台代码再发 ——
        与取数的翻译方向相反、共用同一张表（`mapping.BACKEND_PROJECT_STATUS`），
        翻译只此一份。状态合法性最终由后台单点校验（`ValidProjectStatus`）。

        后台是**只更新填了的字段**（空字符串不覆盖旧值，见
        `core/internal/storage/project.go` 的 `UpdateProjectTx`）。由此有一个
        语义边界：**清空描述做不到** —— 后台把空描述理解为"不更新这一项"，
        清空后保存的仍是旧值。
        """
        if not (project_id or "").strip():
            return CommandResult.failure("缺少项目编号，无法保存")

        status_code = ""
        if (status or "").strip():
            status_code = mapping.BACKEND_PROJECT_STATUS.get(status.strip(), "")
            if not status_code:
                # 只在下拉里给合法值，正常走不到这里；真走到说明调用方传错了，
                # 宁可报错也不把"改状态"静默变成"没改"。
                return CommandResult.failure(f"未知的项目状态「{status.strip()}」")

        req = project_pb2.UpdateProjectRequest(
            id=project_id,
            name=(name or "").strip(),
            description=(description or "").strip(),
            status=status_code,
        )
        try:
            resp = self._client.call(self._client.project.UpdateProject, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"保存失败：{message or code}", code)
        return CommandResult.success(
            f"已保存项目「{resp.project.name}」",
            project_id=resp.project.id,
            name=resp.project.name,
            status=resp.project.status,
        )

    def archive_project(self, *, project_id: str) -> CommandResult:
        """归档项目（只读留档；归档后核心会拒绝再对它建任务）。"""
        if not (project_id or "").strip():
            return CommandResult.failure("缺少项目编号，无法归档")
        try:
            resp = self._client.call(
                self._client.project.ArchiveProject,
                project_pb2.ArchiveProjectRequest(id=project_id),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"归档失败：{message or code}", code)
        return CommandResult.success("项目已归档")

    # ------------------------------------------------------------------ 任务控制
    #: 界面显示动作 → 后台 RPC 与参数。动作合法性由后台状态机单点校验，
    #: 这里只负责"把界面上的按钮名换成要调的指令"，不重复维护一张允许表。
    # ⚠️ 「暂停」「恢复」已撤（★ 2026-10-25 任务调度与控制批）：后台是幽灵动作
    #    （没有执行机制支撑），连同 proto rpc 一并删除 —— 急停由「取消」承担
    #    （同批起取消是真停）。这里不留映射，点了会走"未知的任务操作"报错。
    _TASK_CONTROLS: dict[str, str] = {
        "开始执行": "start",
        "取消": "cancel",
    }
    _TASK_DERIVED: dict[str, bool] = {
        "重试": False,
        "重新执行": True,
    }

    def control_task(self, *, task_id: str, action: str) -> CommandResult:
        """任务控制（取消 / 暂停 / 恢复 / 重试 / 重新执行）。

        ## 动作到指令的对应

        取消 / 暂停 / 恢复改变任务自身状态（后台状态机会拒绝非法组合，
        例如"等待中只能取消"）；重试 / 重新执行**派生一条新任务**——
        原任务原样保留，新任务走与新建完全相同的校验（所有者 2026-09-19 确认）。

        派生成功时 `data["derived_task_id"]` 带回新任务编号，界面用它跳转。
        """
        if not (task_id or "").strip():
            return CommandResult.failure("缺少任务编号，无法执行操作")
        action = (action or "").strip()

        if action in self._TASK_CONTROLS:
            req = task_pb2.TaskControlRequest(id=task_id)
            rpc = {
                "start": self._client.task.StartTask,
                "cancel": self._client.task.CancelTask,
            }[self._TASK_CONTROLS[action]]
        elif action in self._TASK_DERIVED:
            req = task_pb2.RetryTaskRequest(
                id=task_id,
                re_execute=self._TASK_DERIVED[action],
                idem_key=uuid.uuid4().hex,
                trigger_kind=("re_execute" if self._TASK_DERIVED[action]
                              else "manual_retry"),
            )
            rpc = self._client.task.RetryTask
        else:
            # 按钮名对不上：宁可报错也不能静默当成"没点"
            return CommandResult.failure(f"未知的任务操作「{action}」")

        try:
            resp = self._client.call(rpc, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 后台状态机拒绝（例如取消已取消的任务）时，原样显示它给的原因
            return CommandResult.failure(message or code, code)

        t = resp.task
        display_status = mapping.task_status(t.status)
        if action in self._TASK_DERIVED:
            title = _task_display_title(t)
            return CommandResult.success(
                f"已创建{action}任务「{title}」，当前状态：{display_status}",
                derived_task_id=t.id,
            )
        if action == "取消" and t.status == "running":
            return CommandResult.success(
                f"已请求取消任务，当前状态：{display_status}（等待执行器确认停止）",
                task_id=t.id, status=t.status,
            )
        return CommandResult.success(
            f"已{action}任务，当前状态：{display_status}",
            task_id=t.id,
            status=t.status,
        )

    # ------------------------------------------------------------------ 任务
    def create_task(
        self,
        *,
        type_code: str,
        tool: str,
        target: str,
        ports_text: str = "",
        source: str = "ui",
    ) -> CommandResult:
        """新建一条任务。

        ## 为什么一次只建一条

        界面那个表单原本是"多个目标 × 多个能力"（一次能勾好几项），
        而后台的任务模型是**一条任务 = 一个目标**。一个表单该拆成几条、
        谁当父任务、失败一半怎么办 —— 这些规则设计方案里没有定。

        所以当前版本**把表单收窄成一次建一条**（所有者 2026-09-18 选定），
        语义清楚、不需要猜规则。将来要做批量，先定规则再放开。

        ## 合法性由后台单点判定

        工具是否已登记、项目是否已归档，都由 Go Core 在创建时判定并原样回传原因。
        界面这一侧只做最基础的"不许交空值"。
        """
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)

        clean_target = (target or "").strip()
        if not clean_target:
            return CommandResult.failure("请填写探测目标")
        if any(ch.isspace() for ch in clean_target):
            return CommandResult.failure(f"目标「{clean_target}」不能含空格")

        ports, port_error = parse_ports(ports_text)
        if port_error:
            return CommandResult.failure(port_error)

        req = task_pb2.CreateTaskRequest(
            type=type_code,
            tool=tool,
            target=clean_target,
            ports=ports,
            source=source,
            request_id=uuid.uuid4().hex,
            origin=task_pb2.TaskOrigin(
                channel="ui",
                label="人工创建任务",
            ),
            start_policy="manual",
        )
        try:
            resp = self._client.call(self._client.task.CreateTask, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 后台拒绝（工具未登记 / 项目已归档…）会走到这里。
            # **原样显示后台给的原因** —— 只说"操作失败"等于把排查线索丢掉。
            return CommandResult.failure(message or code, code)

        # 提示里显示**中文类型名**，不是落库代号 —— 使用者不该看到 `port_scan`
        display_type = mapping.task_type(resp.task.type)
        if resp.task.authorization_state == "approval_required":
            note = (f"已创建任务「{display_type} · {resp.task.target}」，"
                    "当前状态：等待人工审批（请到任务中心审批后再开始执行）")
        else:
            note = f"已创建任务「{display_type} · {resp.task.target}」，当前状态：等待中"
        return CommandResult.success(
            note,
            task_id=resp.task.id,
        )

    # ------------------------------------------------------------------ 授权与审批
    def decide_approval(
        self, *, approval_id: str, approve: bool, reason: str = ""
    ) -> CommandResult:
        """通过 / 拒绝一条待审批执行请求（不自动启动任务）。"""
        if not (approval_id or "").strip():
            return CommandResult.failure("缺少审批单编号")
        req = task_pb2.DecideApprovalRequest(
            id=approval_id.strip(),
            approve=bool(approve),
            reason=(reason or "").strip(),
        )
        try:
            resp = self._client.call(self._client.task.DecideApproval, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        label = mapping.approval_status(resp.approval.status)
        return CommandResult.success(
            ("已批准" if approve else "已拒绝") + f"该次执行（审批状态：{label}）",
            approval_id=resp.approval.id,
            status=resp.approval.status,
            status_label=label,
        )

    def create_authorization_baseline(
        self,
        *,
        allowed_targets: str,
        allowed_actions: list[str] | None = None,
        allowed_ports: str = "",
        approval_required_risks: list[str] | None = None,
        expires_at: str = "",
        budget_json: str = "",
    ) -> CommandResult:
        """创建（或替代）项目授权基线的新版本。"""
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)
        targets = [
            item.strip()
            for item in (allowed_targets or "").replace("\n", ",").split(",")
            if item.strip()
        ]
        if not targets:
            return CommandResult.failure("请至少填写一个允许目标（可用 * 表示全部目标）")
        actions = [str(a).strip().lower() for a in (allowed_actions or []) if str(a).strip()]
        if not actions:
            return CommandResult.failure("请至少勾选一个允许动作")
        req = task_pb2.CreateAuthorizationBaselineRequest(
            allowed_targets=targets,
            allowed_actions=actions,
            allowed_ports=(allowed_ports or "").strip(),
            approval_required_risks=[
                str(r).strip().lower()
                for r in (approval_required_risks or [])
                if str(r).strip()
            ],
            expires_at=(expires_at or "").strip(),
            budget_json=(budget_json or "").strip() or "{}",
        )
        try:
            resp = self._client.call(
                self._client.task.CreateAuthorizationBaseline, req
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        note = f"已创建项目授权基线 v{resp.baseline.version}（生效中）"
        if resp.stopped_tasks:
            note += f"；已请求停止 {resp.stopped_tasks} 个旧基线下的运行中任务（等待执行器确认）"
        return CommandResult.success(
            note,
            baseline_id=resp.baseline.id,
            version=int(resp.baseline.version),
            stopped_tasks=int(resp.stopped_tasks),
        )

    def revoke_authorization_baseline(
        self, *, baseline_id: str, reason: str = ""
    ) -> CommandResult:
        """撤销当前有效授权基线；相关运行中任务只请求停止，不伪装成已停止。"""
        if not (baseline_id or "").strip():
            return CommandResult.failure("缺少授权基线编号")
        req = task_pb2.RevokeAuthorizationBaselineRequest(
            id=baseline_id.strip(),
            reason=(reason or "").strip(),
        )
        try:
            resp = self._client.call(
                self._client.task.RevokeAuthorizationBaseline, req
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        note = f"已撤销授权基线 v{resp.baseline.version}"
        if resp.stopped_tasks:
            note += f"；已请求停止 {resp.stopped_tasks} 个运行中任务（等待执行器确认）"
        return CommandResult.success(
            note,
            baseline_id=resp.baseline.id,
            stopped_tasks=int(resp.stopped_tasks),
        )

    # ------------------------------------------------------------------ 执行计划
    def create_execution_plan(
        self,
        *,
        title: str,
        steps: list[dict[str, Any]] | None = None,
        goal: str = "",
        description: str = "",
        plan_key: str = "",
        budget_json: str = "{}",
        expires_at: str = "",
    ) -> CommandResult:
        """创建执行计划草稿（不创建任务、不启动执行）。"""
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)
        clean_title = (title or "").strip()
        if not clean_title:
            return CommandResult.failure("请填写执行计划标题")
        rows = list(steps or [])
        if not rows:
            return CommandResult.failure("执行计划至少需要一个步骤")
        req = execution_plan_pb2.CreateExecutionPlanRequest(
            plan_key=(plan_key or "").strip(),
            title=clean_title,
            goal=(goal or "").strip(),
            description=(description or "").strip(),
            budget_json=(budget_json or "").strip() or "{}",
            expires_at=(expires_at or "").strip(),
        )
        for index, item in enumerate(rows):
            step = req.steps.add()
            step.step_key = str(item.get("step_key") or "").strip()
            step.step_no = int(item.get("step_no") or (index + 1))
            step.title = str(item.get("title") or "").strip()
            step.action = str(item.get("action") or "").strip()
            step.tool_id = str(item.get("tool_id") or item.get("tool") or "").strip()
            step.target = str(item.get("target") or "").strip()
            step.ports.extend(
                int(p) for p in (item.get("ports") or []) if str(p).strip()
            )
            step.params_json = str(item.get("params_json") or "{}").strip() or "{}"
            step.risk_level = str(item.get("risk_level") or "").strip()
            step.expected_outputs = str(item.get("expected_outputs") or "[]").strip() or "[]"
            step.depends_on = str(item.get("depends_on") or "[]").strip() or "[]"
            step.stop_condition = str(item.get("stop_condition") or "").strip()
        try:
            resp = self._client.call(
                self._client.execution_plan.CreateExecutionPlan, req
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        plan = resp.plan
        return CommandResult.success(
            f"已创建执行计划「{plan.title}」v{plan.version}（草稿）；"
            "提交并批准后才成为有效计划版本，仍不会自动创建或启动任务。",
            plan_id=plan.id,
            plan_key=plan.plan_key,
            version=int(plan.version),
        )

    def submit_execution_plan(self, *, plan_id: str) -> CommandResult:
        if not (plan_id or "").strip():
            return CommandResult.failure("缺少执行计划编号")
        try:
            resp = self._client.call(
                self._client.execution_plan.SubmitExecutionPlan,
                execution_plan_pb2.SubmitExecutionPlanRequest(id=plan_id.strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        plan = resp.plan
        return CommandResult.success(
            f"已提交执行计划「{plan.title}」v{plan.version} 审批；批准前不能用于任务授权。",
            plan_id=plan.id,
            status=plan.status,
        )

    def approve_execution_plan(self, *, plan_id: str, reason: str = "") -> CommandResult:
        if not (plan_id or "").strip():
            return CommandResult.failure("缺少执行计划编号")
        try:
            resp = self._client.call(
                self._client.execution_plan.ApproveExecutionPlan,
                execution_plan_pb2.ApproveExecutionPlanRequest(
                    id=plan_id.strip(), reason=(reason or "").strip()
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        plan = resp.plan
        note = (
            f"已批准执行计划「{plan.title}」v{plan.version}；计划版本生效不等于任务获准执行，"
            "实际步骤仍需创建任务并经 AuthorizationGuard 与单步审批。"
        )
        if resp.superseded_versions:
            note += f"；已替代旧版本 {resp.superseded_versions} 个"
        if resp.stopped_tasks:
            note += f"；已请求停止 {resp.stopped_tasks} 个旧版本运行中任务"
        return CommandResult.success(
            note,
            plan_id=plan.id,
            superseded_versions=int(resp.superseded_versions),
            stopped_tasks=int(resp.stopped_tasks),
        )

    def reject_execution_plan(self, *, plan_id: str, reason: str = "") -> CommandResult:
        if not (plan_id or "").strip():
            return CommandResult.failure("缺少执行计划编号")
        try:
            resp = self._client.call(
                self._client.execution_plan.RejectExecutionPlan,
                execution_plan_pb2.RejectExecutionPlanRequest(
                    id=plan_id.strip(), reason=(reason or "").strip()
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        return CommandResult.success(
            f"已拒绝执行计划「{resp.plan.title}」v{resp.plan.version}。",
            plan_id=resp.plan.id,
        )

    def revoke_execution_plan(self, *, plan_id: str, reason: str = "") -> CommandResult:
        if not (plan_id or "").strip():
            return CommandResult.failure("缺少执行计划编号")
        try:
            resp = self._client.call(
                self._client.execution_plan.RevokeExecutionPlan,
                execution_plan_pb2.RevokeExecutionPlanRequest(
                    id=plan_id.strip(), reason=(reason or "").strip()
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        note = f"已撤销执行计划「{resp.plan.title}」v{resp.plan.version}"
        if resp.stopped_tasks:
            note += f"；已请求停止 {resp.stopped_tasks} 个运行中任务（等待执行器确认）"
        return CommandResult.success(
            note,
            plan_id=resp.plan.id,
            stopped_tasks=int(resp.stopped_tasks),
        )

    def create_task_from_plan_step(
        self,
        *,
        plan_version_id: str,
        step: dict[str, Any],
    ) -> CommandResult:
        """从已批准计划的步骤创建一条等待中的任务；仍走唯一 CreateTask 入口。"""
        step_id = str(step.get("id") or "").strip()
        if not (plan_version_id or "").strip() or not step_id:
            return CommandResult.failure("缺少执行计划版本或步骤编号")
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)
        target = str(step.get("target") or "").strip()
        tool = str(step.get("tool_id") or "").strip()
        action = str(step.get("action") or "").strip()
        if not target or not tool or not action:
            return CommandResult.failure("执行计划步骤缺少 action / tool_id / target")
        ports = [int(p) for p in (step.get("ports") or [])]
        req = task_pb2.CreateTaskRequest(
            type=action,
            tool=tool,
            target=target,
            ports=ports,
            config=str(step.get("params_json_exact") or step.get("params_json") or "{}"),
            source="ui",
            request_id=uuid.uuid4().hex,
            origin=task_pb2.TaskOrigin(
                channel="ui",
                root_ref=plan_version_id.strip(),
                item_ref=step_id,
                label=f"执行计划步骤：{str(step.get('step_key') or '')}",
            ),
            start_policy="manual",
            plan_version_id=plan_version_id.strip(),
            plan_step_id=step_id,
        )
        try:
            resp = self._client.call(self._client.task.CreateTask, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        t = resp.task
        note = f"已按执行计划步骤创建任务「{t.target}」（当前状态：等待中）"
        if t.authorization_state == "approval_required":
            note += "；命中人工确认边界，需审批通过后再开始执行"
        return CommandResult.success(
            note,
            task_id=t.id,
            plan_version_id=t.plan_version_id,
            plan_step_id=t.plan_step_id,
        )

    # ------------------------------------------------------------------ 漏洞
    def create_vuln(
        self,
        *,
        title: str,
        severity: str,
        vuln_type: str = "",
        cve_id: str = "",
        affected_asset: str = "",
        description: str = "",
    ) -> CommandResult:
        """人工登记漏洞（漏洞中心「报告漏洞」走的就是这里）。

        `severity` 接收**界面显示值**（高危 / 中危…），这里换成代号再发 ——
        与取数的翻译共用同一张表（`mapping.BACKEND_VULN_SEVERITY`），翻译只此一份。
        严重程度等合法性最终由后台单点校验（`storage.ValidVulnSeverity`）。

        已知边界：**状态不接受传入** —— 后台创建一律落「新发现」（生命周期必须从起点
        开始，否则会造出"跳过发现直接已关闭"的无痕记录）。要往前走状态走
        `transition_vuln`（2026-09-20 起已落地，不再是待做项）。
        """
        clean_title = (title or "").strip()
        if not clean_title:
            return CommandResult.failure("请填写漏洞名称")

        severity_code = mapping.BACKEND_VULN_SEVERITY.get((severity or "").strip(), "")
        if not severity_code:
            return CommandResult.failure(f"未知的严重程度「{(severity or '').strip()}」")

        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)

        req = vuln_pb2.CreateVulnRequest(
            title=clean_title,
            vuln_type=(vuln_type or "").strip(),
            severity=severity_code,
            cve_id=(cve_id or "").strip(),
            affected_asset=(affected_asset or "").strip(),
            description=(description or "").strip(),
        )
        try:
            resp = self._client.call(self._client.vuln.CreateVuln, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 归档项目 / 项目不存在等都会在这里被拒 —— 原样显示后台原因
            return CommandResult.failure(f"登记漏洞失败：{message or code}", code)

        severity_display = mapping.vuln_severity(resp.vuln.severity)
        return CommandResult.success(
            f"已登记漏洞「{resp.vuln.title}」（{severity_display}）",
            vuln_id=resp.vuln.id,
            status_display=mapping.vuln_status(resp.vuln.status),
        )

    def update_vuln(
        self,
        *,
        vuln_id: str,
        title: str,
        severity: str,
        vuln_type: str = "",
        cve_id: str = "",
        affected_asset: str = "",
        description: str = "",
    ) -> CommandResult:
        """编辑漏洞的**基本信息**（漏洞详情页「编辑」走的就是这里）。

        ## ⚠️ 这里改不了状态

        不是"参数被忽略"，是**这个方法根本没有状态参数** —— 与核心侧的
        `UpdateVulnRequest` 同一意图（那边结构上就没有 status 字段）。
        状态只能走 `transition_vuln`（带流转表校验与证据门槛）。

        为什么连"留个参数再忽略"都不做：留了就会被下一个人"顺手接上"，
        而一接上，**证据门槛就废了** —— 先编辑成「已确认」再补证据即可绕过。

        ## 项目也不在可改范围

        漏洞不换项目：换项目会打断审计链上"这条漏洞属于哪个项目"的归属，
        而且没有这个使用场景（登记错了就归档重登）。

        `severity` 接收**界面显示值**（高危 / 中危…），这里换成代号再发 ——
        与取数的翻译共用 `mapping.BACKEND_VULN_SEVERITY`，翻译只此一份。
        合法性最终由后台单点校验。
        """
        if not (vuln_id or "").strip():
            return CommandResult.failure("缺少漏洞 id")

        clean_title = (title or "").strip()
        if not clean_title:
            return CommandResult.failure("请填写漏洞名称")

        severity_code = mapping.BACKEND_VULN_SEVERITY.get((severity or "").strip(), "")
        if not severity_code:
            return CommandResult.failure(f"未知的严重程度「{(severity or '').strip()}」")

        req = vuln_pb2.UpdateVulnRequest(
            id=vuln_id,
            title=clean_title,
            vuln_type=(vuln_type or "").strip(),
            severity=severity_code,
            cve_id=(cve_id or "").strip(),
            affected_asset=(affected_asset or "").strip(),
            description=(description or "").strip(),
        )
        try:
            resp = self._client.call(self._client.vuln.UpdateVuln, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 「归档项目 / 漏洞不存在 / 一个字段都没变」都在这里被拒 —— 原样显示后台原因
            return CommandResult.failure(f"保存漏洞失败：{message or code}", code)

        return CommandResult.success(
            f"已保存漏洞「{resp.vuln.title}」的修改",
            vuln_id=resp.vuln.id,
            status_display=mapping.vuln_status(resp.vuln.status),
        )

    def transition_vuln(
        self,
        *,
        vuln_id: str,
        to_status: str,
        note: str = "",
        raw_request: str = "",
        raw_response: str = "",
    ) -> CommandResult:
        """漏洞状态流转（漏洞中心「变更状态」/「标记为误报」走的就是这里）。

        `to_status` 接收**界面显示值**（待确认 / 已确认…），这里换成代号再发 ——
        与取数的翻译共用同一张表（`mapping.BACKEND_VULN_STATUS`），翻译只此一份。

        ## 证据只在填了的时候带上

        不填 = **沿用已存的证据**（proto 注释里定的语义）。所以"已经存过证据的
        漏洞"再走一次「待确认」不必重贴一遍；而没存过的、又不填的，会被核心
        以 `EVIDENCE_REQUIRED` 拒绝 —— 那道门槛在核心，不在这里。

        ## 这里不判断流转合不合法

        合法与否由核心单点判定（`vulnerability.Validate`）。界面只把选中的状态
        原样递过去，把结果原样带回来 —— 复制一份规则到界面，改规则时就会分叉。
        """
        code = mapping.BACKEND_VULN_STATUS.get((to_status or "").strip(), "")
        if not code:
            return CommandResult.failure(f"未知的漏洞状态「{(to_status or '').strip()}」")

        req = vuln_pb2.UpdateVulnStatusRequest(
            id=vuln_id, to_status=code, note=(note or "").strip()
        )
        if (raw_request or "").strip() or (raw_response or "").strip():
            req.evidence.raw_request = raw_request or ""
            req.evidence.raw_response = raw_response or ""
            req.evidence.notes = (note or "").strip()

        try:
            resp = self._client.call(self._client.vuln.UpdateVulnStatus, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        err_code, message = _status_of(resp)
        if err_code:
            # 证据不足 / 非法跳转 / 终态改判都会在这里被拒 —— 原样显示后台原因
            return CommandResult.failure(f"变更状态失败：{message or err_code}", err_code)

        display = mapping.vuln_status(resp.vuln.status)
        return CommandResult.success(
            f"漏洞状态已改为「{display}」",
            status_display=display,
            status_code=resp.vuln.status,
        )

    # ------------------------------------------------------------------ 发现结果
    def review_finding(self, *, finding_id: str, action: str) -> CommandResult:
        """人工复核发现结果（确认入库 / 忽略）。

        ## 复核结论一经给出不能在本入口改判

        后台只接受 待确认 → 已入库 / 已忽略 的**单向**改判 ——
        "确认错了想撤回"属后续批次，界面不假装能撤。

        ## 确认子域名 = 同时进资产台账

        子域名确认后，核心在**同一事务**里沉淀一条「子域名」资产——
        不存在"状态改了、资产没进"的中间态；忽略则不进资产。
        """
        fid = (finding_id or "").strip()
        if not fid:
            return CommandResult.failure("缺少发现编号，无法复核")
        state = mapping.FINDING_REVIEW_STATE.get((action or "").strip(), "")
        if not state:
            return CommandResult.failure(f"未知的复核操作「{(action or '').strip()}」")

        req = task_pb2.ReviewFindingRequest(id=fid, state=state)
        try:
            resp = self._client.call(self._client.task.ReviewFinding, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 已复核过 / 归档项目 / 编号不存在等 —— 原样显示后台原因
            return CommandResult.failure(f"复核失败：{message or code}", code)
        verb = "已确认入库" if state == "ingested" else "已忽略"
        return CommandResult.success(
            f"{verb}「{resp.finding.value}」",
            state_display=mapping.finding_ingest_state(resp.finding.ingest_state),
        )

    # ------------------------------------------------------------------ 外部工具
    def register_external_tool(
        self,
        *,
        tool_id: str = "",
        name: str,
        kind: str,
        command: str,
        note: str = "",
    ) -> CommandResult:
        """登记（新增 / 编辑）一个外部工具（外部工具批次 A）。

        `kind` 收**界面显示值**（与代号一致，无需翻译）。合法性的判定**只在后台单点**
        （白名单 / 非空 / 不重名 / 不重复路径）。

        ⚠️ 这里**原先有一份硬编码的白名单**（`kind not in ("subfinder","httpx","nmap")`），
        2026-09-20 加 nuclei 时它成了**唯一拦住登记的地方** —— 核心白名单改了、
        界面下拉加了，却因为这一行而"登记不了"，报的还是"第一批只支持…"。
        → **删掉它**：白名单的唯一出处是核心的 `tools.ExternalKinds`，
        本地再抄一份只会漂移（少一次本地往返不值得拿这个换）。
        """
        clean_name, clean_cmd = (name or "").strip(), (command or "").strip()
        clean_kind = (kind or "").strip()
        if not clean_name or not clean_cmd:
            return CommandResult.failure("请填写工具名称与命令路径")

        req = tools_pb2.RegisterExternalToolRequest(
            id=(tool_id or "").strip(),
            name=clean_name,
            kind=clean_kind,
            command=clean_cmd,
            note=(note or "").strip(),
        )
        try:
            resp = self._client.call(self._client.tools.RegisterExternalTool, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"登记外部工具失败：{message or code}", code)

        verb = "已更新" if req.id else "已添加"
        return CommandResult.success(
            f"{verb}外部工具「{resp.tool.name}」—— 点「测试」可检测它是否真的可用",
            tool_id=resp.tool.id,
        )

    def remove_external_tool(self, *, tool_id: str, name: str = "") -> CommandResult:
        """移除一个外部工具登记（走后台审计三段式，留痕）。"""
        if not (tool_id or "").strip():
            return CommandResult.failure("缺少工具编号")
        try:
            resp = self._client.call(
                self._client.tools.RemoveExternalTool,
                tools_pb2.RemoveExternalToolRequest(id=tool_id.strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"移除失败：{message or code}", code)
        label = f"「{name}」" if name else ""
        return CommandResult.success(f"已移除外部工具{label}")

    def set_external_tool_state(
        self, *, tool_id: str, enabled: bool, name: str = ""
    ) -> CommandResult:
        """启用 / 禁用一个外部工具（走后台审计三段式，留痕）。"""
        if not (tool_id or "").strip():
            return CommandResult.failure("缺少工具编号")
        try:
            resp = self._client.call(
                self._client.tools.SetExternalToolState,
                tools_pb2.SetExternalToolStateRequest(id=tool_id.strip(), enabled=enabled),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"操作失败：{message or code}", code)
        label = f"「{resp.tool.name}」" if resp.tool.name else (f"「{name}」" if name else "")
        return CommandResult.success(
            f"已{'启用' if enabled else '禁用'}外部工具{label}"
            + ("" if enabled else " —— 禁用期间相关任务不会被创建")
        )

    def detect_external_tool(self, *, tool_id: str, name: str = "") -> CommandResult:
        """现场检测一次（界面行内「测试」按钮走这里）。

        检测是只读动作（跑一次「读版本」进程），但结论会落库 ——
        版本号与状态由此变成列表里的真数据。「未安装 / 检测异常」
        是**检测结论**，不是操作失败：整体仍算成功（ok=True），
        结果里带 `detect_state` 供界面决定用什么语气显示。
        """
        if not (tool_id or "").strip():
            return CommandResult.failure("缺少工具编号")
        try:
            resp = self._client.call(
                self._client.tools.DetectExternalTool,
                tools_pb2.DetectExternalToolRequest(id=tool_id.strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"检测失败：{message or code}", code)

        t = resp.tool
        if t.detect_state == "ok":
            return CommandResult.success(
                f"「{t.name}」可用：版本 {t.version or '（未解析出）'}",
                detect_state="ok",
            )
        if t.detect_state == "not_installed":
            return CommandResult.success(
                f"「{t.name}」未安装：在登记的路径上找不到可执行文件",
                detect_state="not_installed",
            )
        return CommandResult.success(
            f"「{t.name}」检测异常：命令能运行，但输出里没找到版本号"
            "（登记的路径可能不是这个工具）",
            detect_state="detect_error",
        )

    # ------------------------------------------------------------------ 密钥台账
    #
    # ⚠️ **密钥值只在这一条路上往后台走一次**（新建 / 换密钥那一刻）。
    # 之后界面再也拿不到完整值 —— 列表回的是脱敏值，编辑弹窗回填的也是脱敏值，
    # 且"不填密钥"就表示"密钥值不动"。别在这里加"读回完整密钥"的接口。
    def save_api_key(
        self,
        *,
        key_id: str = "",
        name: str,
        purpose: str,
        secret: str = "",
        expires_at: str = "",
    ) -> CommandResult:
        """新建 / 编辑一条密钥台账（走后台审计三段式，留痕）。

        `purpose` 收**代号**（mcp_outbound / datasource / external_tool），
        合法性的判定**只在后台单点**（白名单 / 非空 / 不重名 / 过期时间格式）——
        本地再抄一份白名单只会漂移（外部工具那边踩过：加 nuclei 时本地那份
        成了唯一拦住登记的地方）。
        """
        clean_name = (name or "").strip()
        if not clean_name:
            return CommandResult.failure("请填写密钥名称")

        req = tools_pb2.UpsertApiKeyRequest(
            id=(key_id or "").strip(),
            name=clean_name,
            purpose=(purpose or "").strip(),
            secret=secret or "",
            expires_at=(expires_at or "").strip(),
        )
        try:
            resp = self._client.call(self._client.tools.UpsertApiKey, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"保存密钥失败：{message or code}", code)

        verb = "已更新" if req.id else "已新建"
        return CommandResult.success(f"{verb}密钥「{resp.key.name}」", key_id=resp.key.id)

    def delete_api_key(self, *, key_id: str, name: str = "") -> CommandResult:
        """删除一条密钥台账（连同本机保存的密钥本体一起清掉）。"""
        if not (key_id or "").strip():
            return CommandResult.failure("缺少密钥编号")
        try:
            resp = self._client.call(
                self._client.tools.DeleteApiKey,
                tools_pb2.DeleteApiKeyRequest(id=key_id.strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"删除密钥失败：{message or code}", code)
        label = f"「{name}」" if name else ""
        return CommandResult.success(f"已删除密钥{label}")

    def set_api_key_state(self, *, key_id: str, enabled: bool, name: str = "") -> CommandResult:
        """启用 / 停用一条密钥（停用不删密钥本体，可恢复）。"""
        if not (key_id or "").strip():
            return CommandResult.failure("缺少密钥编号")
        try:
            resp = self._client.call(
                self._client.tools.SetApiKeyState,
                tools_pb2.SetApiKeyStateRequest(id=key_id.strip(), enabled=enabled),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"操作失败：{message or code}", code)
        label = f"「{resp.key.name}」" if resp.key.name else (f"「{name}」" if name else "")
        return CommandResult.success(f"已{'启用' if enabled else '停用'}密钥{label}")

    # ------------------------------------------------------------------ 第三方数据源台账
    def save_data_source(
        self,
        *,
        source_id: str = "",
        name: str,
        type: str,
        vendor: str = "",
        frequency: str = "",
        coverage: str = "",
        key_id: str = "",
    ) -> CommandResult:
        """新建 / 编辑一条数据源台账（走后台审计三段式，留痕）。

        `type` 收**代号**（threat / ip / domain / vuln / asset），
        合法性（白名单 / 非空 / 不重名 / 关联的密钥必须存在）**只在后台单点**判。
        """
        clean_name = (name or "").strip()
        if not clean_name:
            return CommandResult.failure("请填写数据源名称")

        req = tools_pb2.UpsertDataSourceRequest(
            id=(source_id or "").strip(),
            name=clean_name,
            type=(type or "").strip(),
            vendor=(vendor or "").strip(),
            frequency=(frequency or "").strip(),
            coverage=(coverage or "").strip(),
            key_id=(key_id or "").strip(),
        )
        try:
            resp = self._client.call(self._client.tools.UpsertDataSource, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"保存数据源失败：{message or code}", code)

        verb = "已更新" if req.id else "已添加"
        return CommandResult.success(f"{verb}数据源「{resp.source.name}」", source_id=resp.source.id)

    def delete_data_source(self, *, source_id: str, name: str = "") -> CommandResult:
        """删除一条数据源台账。"""
        if not (source_id or "").strip():
            return CommandResult.failure("缺少数据源编号")
        try:
            resp = self._client.call(
                self._client.tools.DeleteDataSource,
                tools_pb2.DeleteDataSourceRequest(id=source_id.strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"删除数据源失败：{message or code}", code)
        label = f"「{name}」" if name else ""
        return CommandResult.success(f"已删除数据源{label}")

    def set_data_source_state(self, *, source_id: str, enabled: bool, name: str = "") -> CommandResult:
        """启用 / 停用一条数据源。"""
        if not (source_id or "").strip():
            return CommandResult.failure("缺少数据源编号")
        try:
            resp = self._client.call(
                self._client.tools.SetDataSourceState,
                tools_pb2.SetDataSourceStateRequest(id=source_id.strip(), enabled=enabled),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"操作失败：{message or code}", code)
        label = f"「{resp.source.name}」" if resp.source.name else (f"「{name}」" if name else "")
        return CommandResult.success(f"已{'启用' if enabled else '停用'}数据源{label}")

    def set_third_party_enabled(self, *, enabled: bool) -> CommandResult:
        """第三方数据源总开关（设计 §6.4.2 硬约束 2：一键禁用第三方 API）。

        ⚠️ 本批只落地开关本身 —— 平台还没有任何"调用第三方数据源"的代码路径，
        所以"拒绝调用"这一半要等后续批次有调用方时才真正生效。
        提示文案据此如实说"已记录"，**不谎称"已阻断"**。
        """
        try:
            resp = self._client.call(
                self._client.tools.SetThirdPartySwitch,
                tools_pb2.SetThirdPartySwitchRequest(enabled=enabled),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"操作失败：{message or code}", code)
        if enabled:
            return CommandResult.success("已允许使用第三方数据源")
        return CommandResult.success("已禁止使用第三方数据源")

    def install_poc(
        self,
        *,
        name: str,
        poc_type: str,
        definition: str = "",
        template_path: str = "",
        cve_id: str = "",
        severity: str = "",
        scope_ports: list[int] | None = None,
        tags: list[str] | None = None,
    ) -> CommandResult:
        """登记一条 POC（漏洞中心「POC 库」页签的「登记 POC」走的就是这里）。

        `poc_type` 接收**界面显示值**（如「Nuclei 模板」），这里换成代号再发 ——
        与取数的翻译共用同一张表（`mapping.BACKEND_POC_TYPE`），翻译只此一份。
        类型与"必须有内容"最终由后台单点校验（`storage.ValidPocType` / `PocHash`）。

        ⚠️ **哈希不接受传入**：后台自己算（请求消息里根本没有这个字段）。
        客户端自报哈希等于没校验 —— 所以这里连参数都不留。
        """
        clean_name = (name or "").strip()
        if not clean_name:
            return CommandResult.failure("请填写 POC 名称")

        type_code = mapping.BACKEND_POC_TYPE.get((poc_type or "").strip(), "")
        if not type_code:
            return CommandResult.failure(f"未知的 POC 类型「{(poc_type or '').strip()}」")

        severity_code = ""
        if (severity or "").strip():
            severity_code = mapping.BACKEND_VULN_SEVERITY.get(severity.strip(), "")
            if not severity_code:
                return CommandResult.failure(f"未知的严重程度「{severity.strip()}」")

        req = poc_pb2.InstallPocRequest(
            name=clean_name,
            type=type_code,
            definition=(definition or "").strip(),
            template_path=(template_path or "").strip(),
            cve=(cve_id or "").strip(),
            severity=severity_code,
            scope_ports=list(scope_ports or []),
            tags=[t.strip() for t in (tags or []) if t.strip()],
        )
        try:
            resp = self._client.call(self._client.poc.InstallPoc, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 类型不合法 / 没有内容 / 模板读不到 —— 原样显示后台原因
            return CommandResult.failure(f"登记 POC 失败：{message or code}", code)

        type_display = mapping.poc_type(resp.poc.type)
        return CommandResult.success(
            f"已登记 POC「{resp.poc.name}」（{type_display}）",
            poc_id=resp.poc.id,
            sha256=resp.poc.sha256,
        )

    def import_preset_pocs(self) -> CommandResult:
        """导入**随程序发布**的预置规则（POC 库空态 / 页头的入口）。

        幂等：已存在的算「跳过」—— 重复点不该报错，也不该让库里的条数变多
        （判重在核心的**唯一入库路径**里，与手工登记同一条路）。

        ⚠️ **失败条目逐条点名**（不合并成一句"有 K 条失败"）：一条坏规则要能被
        指名道姓地找出来 —— 与执行器"跳过的事必须写进日志"同一口径。
        """
        try:
            resp = self._client.call(
                self._client.poc.ImportPresetPocs, poc_pb2.ImportPresetPocsRequest()
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 预置规则读不出来 = **程序自带清单**的问题，不是使用者的输入问题。
            return CommandResult.failure(f"导入预置规则失败：{message or code}", code)

        failed = list(resp.failed)
        parts = [f"成功 {resp.installed} 条", f"跳过（已存在）{resp.skipped} 条"]
        if failed:
            parts.append(f"失败 {len(failed)} 条")
        text = f"预置规则导入完成：{' · '.join(parts)}（共 {resp.total} 条）"
        if failed:
            text += "。失败明细：" + "；".join(f"「{f.name}」{f.reason}" for f in failed)
        return CommandResult.success(
            text, installed=resp.installed, skipped=resp.skipped,
            failed=len(failed), total=resp.total,
        )

    def delete_poc(self, *, poc_id: str) -> CommandResult:
        """删除一条 POC（**不可逆**；预置与自建一视同仁 —— 需求 F4）。

        ⚠️ **界面上这个动作必须二次确认**（页面层负责弹）——
        与「导入预置规则库」正好相反：那个是纯增量（不弹确认），
        这个会让东西消失。判据不是"操作重不重要"，而是"**能不能撤销**"。

        ⚠️ 这里**没有**"只许删自建 / 预置要保护"这类参数：需求原文
        "预置规则与用户自建规则同等可删，不做任何保护性锁定"。
        """
        clean = (poc_id or "").strip()
        if not clean:
            return CommandResult.failure("请选择要删除的 POC")

        try:
            resp = self._client.call(
                self._client.poc.DeletePoc, poc_pb2.DeletePocRequest(id=clean)
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 不存在 / 已被删掉 —— 原样显示后台原因（不吞成"操作失败"）。
            return CommandResult.failure(f"删除 POC 失败：{message or code}", code)
        return CommandResult.success("已删除这条 POC")

    # ------------------------------------------------------------------ 工作流
    def create_workflow(self, *, name: str, description: str = "") -> CommandResult:
        """新建一个工作流（**空画布 + 草稿态**）。

        ⚠️ 建出来的是**全局模板**（不绑项目）：本批界面还没有项目选择器，
        核心传了 `project_id` 也会拒（不"忽略"，忽略会让人以为绑成功了）。
        """
        clean = (name or "").strip()
        if not clean:
            return CommandResult.failure("请填写工作流名称")

        try:
            resp = self._client.call(
                self._client.workflow.CreateWorkflow,
                workflow_pb2.CreateWorkflowRequest(name=clean,
                                                   description=(description or "").strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"新建工作流失败：{message or code}", code)
        w = resp.workflow
        return CommandResult.success(
            f"已新建工作流「{w.name}」——现在可以拖节点、改配置，改完点「保存」",
            id=w.id, name=w.name, version=int(w.version),
        )

    def duplicate_workflow(self, *, workflow_id: str, new_name: str) -> CommandResult:
        """复制一条工作流：读原定义 → 建副本 → 把定义原样存进去。

        ⚠️ 三步**不包成一个核心接口**：三件用的全是**已有**契约
        （Get / Create / Save），核心为零改动 —— 为一个界面编排动作加契约，
        会让"复制"从此有两个实现入口（将来改校验要记得改两处）。

        ⚠️ 复制的是**定义**（节点与连线）；名字由服务层解析成不冲突的
        （`copy_name`）—— 核心没有重名校验，两个同名在列表里说不清谁是谁。
        """
        clean = (workflow_id or "").strip()
        name = (new_name or "").strip()
        if not clean:
            return CommandResult.failure("没有要复制的工作流")
        if not name:
            return CommandResult.failure("副本的名字是空的 —— 无法创建")

        try:
            origin = self._client.call(
                self._client.workflow.GetWorkflow,
                workflow_pb2.GetWorkflowRequest(id=clean),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(origin)
        if code:
            return CommandResult.failure(f"没能读到原工作流：{message or code}", code)

        try:
            created = self._client.call(
                self._client.workflow.CreateWorkflow,
                workflow_pb2.CreateWorkflowRequest(name=name),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(created)
        if code:
            return CommandResult.failure(f"创建副本失败：{message or code}", code)
        replica = created.workflow

        try:
            saved = self._client.call(
                self._client.workflow.SaveWorkflow,
                workflow_pb2.SaveWorkflowRequest(
                    id=replica.id, definition=origin.workflow.definition,
                    version=int(replica.version),
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(saved)
        if code:
            # 副本已建但定义没存进去 —— 这句话必须说全，
            # 否则使用者看到的是"复制成功"，打开却是空画布。
            return CommandResult.failure(
                f"副本「{name}」已创建，但定义没能保存（{message or code}）—— 请删掉它重试", code)

        return CommandResult.success(
            f"已复制「{origin.workflow.name}」→「{name}」（定义原样带走）",
            id=replica.id, name=name,
        )

    def validate_workflow(self, *, definition: str) -> CommandResult:
        """保存前预检（**与保存内部用的是同一份校验本体**）。

        返回的 `data["issues"]` 是完整清单（含 warning）——界面可以据此
        把"哪些地方有问题"一次说全，而不是只报第一条。
        """
        try:
            resp = self._client.call(
                self._client.workflow.ValidateWorkflow,
                workflow_pb2.ValidateWorkflowRequest(definition=definition or ""),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"校验工作流失败：{message or code}", code)

        report = resp.report
        issues = [{"code": i.code, "level": i.level,
                   "node_id": i.node_id, "message": i.message} for i in report.issues]
        if not report.ok:
            first = next((i["message"] for i in issues if i["level"] == "error"), "")
            return CommandResult.failure(f"这张图还不能保存：{first}", "WORKFLOW_INVALID",
                                         ok=False, issues=issues)
        return CommandResult.success("这张图没问题，可以保存", ok=True, issues=issues,
                                     risk_level=report.risk_level,
                                     destructive_tools=list(report.destructive_tools))

    def save_workflow(self, *, workflow_id: str, definition: str,
                      version: int) -> CommandResult:
        """保存画布上的定义。

        ⚠️ **必须带 `version`**（客户端读到的版本号）：不带就无法判断
        "这张图在别处有没有被改过"，核心会拒绝。保存成功后把返回的
        `data["version"]` 记回界面，下一次保存要用新的。
        """
        clean = (workflow_id or "").strip()
        if not clean:
            return CommandResult.failure("没有正在编辑的工作流 —— 请先在列表里选一个（或新建）")
        if not definition:
            return CommandResult.failure("没有可保存的内容")

        try:
            resp = self._client.call(
                self._client.workflow.SaveWorkflow,
                workflow_pb2.SaveWorkflowRequest(
                    id=clean, definition=definition, version=int(version),
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        report = resp.report
        issues = [{"code": i.code, "level": i.level,
                   "node_id": i.node_id, "message": i.message} for i in report.issues]
        if code:
            # 校验没过 / 版本冲突 —— **原样显示后台那句话**（它已经说清了哪一处、
            # 为什么不行）。吞成"保存失败"会让使用者无从下手。
            return CommandResult.failure(f"保存失败：{message or code}", code,
                                         ok=False, issues=issues)
        w = resp.workflow
        warn = sum(1 for i in issues if i["level"] == "warning")
        tail = f"（有 {warn} 条提醒，见校验清单）" if warn else ""
        # 版本号不上提示（2026-10-07 所有者裁定）：它只是并发保护计数（核心靠
        # 它发现"这张图在别处被改过"），不是使用者能去看的版本历史 —— 提一句
        # 「版本 4」只会让人找"在哪看不同版本"（真机验收真就这么问了）。
        # 数据键里照旧带 version，画布靠它跟上下一次保存。
        return CommandResult.success(
            f"已保存「{w.name}」{tail}",
            id=w.id, name=w.name, version=int(w.version), issues=issues,
        )

    # ------------------------------------------------------------------ 运行
    def run_workflow(self, *, workflow_id: str,
                     target: str = "", ports_text: str = "",
                     loop_overrides: dict[str, list] | None = None,
                     inputs: dict[str, Any] | None = None) -> CommandResult:
        """跑一次工作流。

        ## 三件事都在核心判，界面只做"不许交空值"

        工作流是否存在、图能不能跑（工具还登记着吗）、项目是否归档 ——
        一律由核心判定并**原样回传原因**。界面这一侧只挡最基础的输入，
        否则就会出现"界面说可以、核心拒绝"的两份判据。

        ## project_id / loop_overrides（分批续跑专用，2026-10-26）

        · `project_id` —— 续跑时**本来就有**上一轮的项目编号（运行记录里带着），
          再走"名字 → 编号"的解析是绕路；给了它就不再要名字。
        · `loop_overrides` —— 节点编号 → 这次运行改用的清单（通常是上一轮
          被截断的剩余项，§5.6.4② 的「分批续跑」）。核心会校验"节点必须是
          这张图里的循环节点、清单必须是合法数组"，拒绝原样带回。

        ## 端口为什么在这里解析

        界面上是文本（"80,443"），协议里是整数列表 —— 解析只有一处（`parse_ports`，
        与探测任务同款），认不出来的**当场拒绝**而不是丢掉那几个值：
        丢掉会让"扫 3 个端口"变成"扫 1 个"，而且没人知道。
        """
        clean = (workflow_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要运行的工作流 —— 请先在列表里选一个")
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)

        ports, port_error = parse_ports(ports_text or "")
        if port_error:
            return CommandResult.failure(port_error)

        # 分批续跑的清单覆盖（§5.6.4②）：节点编号 → 剩余项清单。序列化只有
        # 这一处（界面是 dict、协议是 JSON 文本）；核心校验拒绝原样带回。
        overrides = [
            workflow_pb2.LoopOverride(
                node_id=str(nid), items_json=json.dumps(list(items)))
            for nid, items in (loop_overrides or {}).items()
        ]

        try:
            request_kwargs: dict[str, Any] = {
                "workflow_id": clean,
                "loop_overrides": overrides,
            }
            if inputs is not None:
                request_kwargs["input_json"] = json.dumps(inputs, ensure_ascii=False)
            else:
                request_kwargs["target"] = (target or "").strip()
                request_kwargs["ports"] = ports
            resp = self._client.call(
                self._client.workflow.RunWorkflow,
                workflow_pb2.RunWorkflowRequest(**request_kwargs),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 原样显示后台的原因（"工具已禁用"这类话只有核心说得准）。
            return CommandResult.failure(f"运行失败：{message or code}", code)

        run = resp.run
        return CommandResult.success(
            "已开始运行 —— 到「执行记录」看进度",
            run_id=run.id, workflow_id=run.workflow_id,
            status=mapping.workflow_run_status(run.status),
            input_raw=run.input,
        )

    # ------------------------------------------------------------------ 试运行
    def dry_run_workflow(self, *, workflow_id: str, target: str = "",
                         ports_text: str = "",
                         inputs: dict[str, Any] | None = None) -> CommandResult:
        """试运行一张图（**同步**、**零副作用**）。

        ## 与 run_workflow 的三个差别（都是产品事实，不是实现细节）

        · **不问项目** —— 试运行不建任务，就没有"任务挂哪个项目"的问题；
        · **同步返回** —— 核心当场把图模拟跑完，结果直接回给弹窗；
        · **"图会失败"不算命令失败** —— 表达式判错 / 数据流断掉正是试运行
          要提前暴露的东西，那是**结果**（`run_status=failed` + 人话原因），
          命令失败只留给"工作流不存在 / 连不上核心"这类拒收。

        ## 占位产出是什么（界面要照实说）

        工具节点没有真跑：产出是核心按工具登记字段表生成的**占位值**
        （每个节点带 `simulated` 标记，信封里带 `_dry_run` 声明）。
        这里的职责只是原样搬运，"占位"的诚实标注由结果弹窗完成。
        """
        clean = (workflow_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要试运行的工作流 —— 请先在列表里选一个")

        ports, port_error = parse_ports(ports_text or "")
        if port_error:
            return CommandResult.failure(port_error)

        try:
            resp = self._client.call(
                self._client.workflow.DryRunWorkflow,
                workflow_pb2.DryRunWorkflowRequest(
                    workflow_id=clean, target=(target or "").strip(), ports=ports,
                    input_json=(json.dumps(inputs, ensure_ascii=False)
                                if inputs is not None else ""),
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"试运行失败：{message or code}", code)

        nodes: list[dict[str, Any]] = []
        for n in resp.nodes:
            output: Any = None
            if n.output:
                try:
                    output = json.loads(n.output)
                except (TypeError, ValueError):
                    output = n.output  # 读不出来就原样带字符串，不编一个形状
            nodes.append({
                "node_id": n.node_id, "type": n.type, "title": n.title,
                "status": mapping.workflow_node_status(n.status),
                "simulated": bool(n.simulated),
                "reason": n.reason, "error": n.error, "error_code": n.error_code,
                "output": output,
            })
        return CommandResult.success(
            "试运行完成 —— 没有建任务、没有碰目标",
            nodes=nodes, output=resp.output,
            run_status=mapping.workflow_run_status(resp.run_status),
            # 原始代号单独给：结果弹窗要按"是不是失败"分流，而显示名是给
            # 人看的（"失败"两字判不了分流 —— 将来改文案就会静默翻车）
            run_status_code=resp.run_status,
            error=resp.error,
        )

    def cancel_workflow_run(self, *, run_id: str) -> CommandResult:
        """取消一次运行。

        ⚠️ 成功 ≠ "什么都没发生"：**已经交给执行器的任务仍会自己跑完**
        （它同时是任务中心里的一条任务，可以在那里单独取消）。所以这句话
        必须带上，否则使用者会以为"点了取消就停了"，而实际还有流量在出。
        """
        clean = (run_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要取消的运行")
        try:
            resp = self._client.call(
                self._client.workflow.CancelWorkflowRun,
                workflow_pb2.CancelWorkflowRunRequest(id=clean),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))

        code, message = _status_of(resp)
        if code:
            # 已经跑完的 / 核心重启过的 —— 原样说，**不假装取消成功**
            return CommandResult.failure(message or code, code)
        return CommandResult.success(
            "已请求停止并取消本轮任务；在任务中心确认全部结束前，运行会保持「正在取消」。",
            run_id=clean,
            status=mapping.workflow_run_status(resp.run.status),
        )

    def stop_workflow_run(self, *, run_id: str, cancel_tasks: bool = False) -> CommandResult:
        clean = (run_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要停止的运行")
        try:
            resp = self._client.call(
                self._client.workflow.StopWorkflowRun,
                workflow_pb2.StopWorkflowRunRequest(id=clean, cancel_tasks=bool(cancel_tasks)),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        status_text = mapping.workflow_run_status(resp.run.status)
        if resp.run.status == "cancelling":
            msg = "已停止派发后续步骤，正在等待任务中心确认本轮任务结束"
        elif resp.run.status == "cancelled":
            msg = "已停止本次运行，任务已确认取消"
        elif cancel_tasks:
            msg = "已停止派发后续步骤；存在无法确认停止的任务，请在任务中心处理"
        else:
            msg = "已停止派发后续步骤；已经启动的任务继续在任务中心运行"
        return CommandResult.success(
            msg, run_id=clean, status=status_text,
            active_task_count=int(resp.run.active_task_count),
        )

    def preview_workflow_resume(self, *, run_id: str, step_id: str) -> CommandResult:
        try:
            resp = self._client.call(
                self._client.workflow.PreviewWorkflowResume,
                workflow_pb2.PreviewWorkflowResumeRequest(
                    run_id=(run_id or "").strip(), step_id=(step_id or "").strip()),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        return CommandResult.success(
            resp.reason or ("可以继续，但需要确认可能的副作用" if resp.warnings else "可以从这一步继续"),
            allowed=bool(resp.allowed), warnings=list(resp.warnings), reason=resp.reason,
        )

    def resume_workflow_run(
        self, *, run_id: str, step_id: str, confirm: bool = False,
    ) -> CommandResult:
        try:
            resp = self._client.call(
                self._client.workflow.ResumeWorkflowRun,
                workflow_pb2.ResumeWorkflowRunRequest(
                    run_id=(run_id or "").strip(), step_id=(step_id or "").strip(),
                    confirm=bool(confirm),
                ),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        return CommandResult.success(
            "已创建续跑运行：沿用的步骤会显示原运行与时间",
            run_id=resp.run.id, workflow_id=resp.run.workflow_id,
            status=mapping.workflow_run_status(resp.run.status),
        )

    # ------------------------------------------------------------------
    # 管理（第三批）：改名启停 / 删除 / 清理记录
    # ------------------------------------------------------------------
    def rename_workflow(self, *, workflow_id: str, name: str) -> CommandResult:
        """给一条工作流改名。

        ⚠️ **空名字在这里挡住，不留到核心**：核心的约定是"空 = 不改"，
        若把空串发上去，改名会**静默不生效** —— 使用者以为改成功了，
        名字其实没动。那是"假装成功"，比报错糟。
        """
        clean = (workflow_id or "").strip()
        new_name = (name or "").strip()
        if not clean:
            return CommandResult.failure("没有要改名的工作流")
        if not new_name:
            return CommandResult.failure("名字不能为空 —— 请填一个名字，或点「取消」")
        try:
            resp = self._client.call(
                self._client.workflow.UpdateWorkflow,
                workflow_pb2.UpdateWorkflowRequest(id=clean, name=new_name),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(f"改名失败：{message or code}", code)
        return CommandResult.success(
            f"已改名为「{resp.workflow.name}」",
            id=resp.workflow.id, name=resp.workflow.name,
        )

    def set_workflow_status(self, *, workflow_id: str, action: str) -> CommandResult:
        """启用 / 停用一条工作流。

        `action` 收的是**菜单上的那个动作词**（启用 / 停用）。它既不是界面显示名
        （已启用 / 已停用），也不是落库代号（enabled / disabled）—— 三个词形各管
        一件事：菜单说**动作**、列表徽标显示**状态**、库里存**代号**。
        动作 → 代号的翻译就这一张表；认不得的**当场拒绝**，不当作"没选"
        （那会把一次误操作变成静默无效果）。

        ⚠️ 成功的提示必须带上「不会自动执行」：现在平台还没有定时 / 事件触发，
        "启用"只表示"这条是可用的"。不说这句话，使用者会以为启用了它就会自己跑。
        """
        clean = (workflow_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要启停的工作流")
        action_code = {"启用": "enabled", "停用": "disabled"}.get((action or "").strip())
        if not action_code:
            return CommandResult.failure(f"认不得的启停动作「{action or '（空）'}」")
        try:
            resp = self._client.call(
                self._client.workflow.UpdateWorkflow,
                workflow_pb2.UpdateWorkflowRequest(id=clean, status=action_code),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            # 空画布启用被拒这类话，只有核心说得准（"还没有任何节点"）。
            return CommandResult.failure(message or code, code)
        new_display = mapping.workflow_status(resp.workflow.status)
        tail = ""
        if action_code == "enabled":
            tail = "（启用不会自动执行 —— 现在还没有定时 / 事件触发）"
        return CommandResult.success(
            f"已{new_display}「{resp.workflow.name}」{tail}",
            id=resp.workflow.id, status=new_display,
        )

    def delete_workflow(self, *, workflow_id: str) -> CommandResult:
        """删掉一条工作流。

        ⚠️ **运行记录不跟着删**（裁定 ②B），而且**有运行在跑时会拒绝**。
        两句话都要原样带回去：前者让使用者知道历史还在（「执行记录」里看得到），
        后者让他知道该先去取消 —— 核心把这两件事说清楚，界面只管转述。
        """
        clean = (workflow_id or "").strip()
        if not clean:
            return CommandResult.failure("没有要删除的工作流")
        try:
            resp = self._client.call(
                self._client.workflow.DeleteWorkflow,
                workflow_pb2.DeleteWorkflowRequest(id=clean),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            # "还有 N 次运行正在进行"这类原因原样显示 —— 只有核心数得准。
            return CommandResult.failure(message or code, code)
        kept = int(resp.kept_runs)
        tail = f"它的 {kept} 条执行记录已保留，可在「执行记录」里查看或清理" if kept else ""
        return CommandResult.success(
            f"已删除「{resp.workflow.name}」{tail}",
            id=clean, name=resp.workflow.name, kept_runs=kept,
        )

    def purge_workflow_runs(self, *, workflow_id: str = "") -> CommandResult:
        """清理**已结束**的执行记录（在跑的一条都不动）。

        `workflow_id` 空 = 清全部工作流的 —— 这个范围**必须**在使用者确认时
        就说清（见界面侧的确认弹窗），这里只负责把核心回的两个数如实报出来：
        删了几条、跳过了几条。只报删除数的话，看着还剩几条记录的人会以为"没清干净"。
        """
        clean = (workflow_id or "").strip()
        try:
            resp = self._client.call(
                self._client.workflow.PurgeWorkflowRuns,
                workflow_pb2.PurgeWorkflowRunsRequest(workflow_id=clean),
            )
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        deleted, skipped = int(resp.deleted), int(resp.skipped_running)
        parts = [f"已清理 {deleted} 条执行记录"]
        if skipped:
            parts.append(f"{skipped} 条还在跑的没有动（可取消后再清）")
        elif not deleted:
            parts.append("本来就没有已结束的记录")
        scope = "" if clean else "（范围：全部工作流）"
        return CommandResult.success(
            "，".join(parts) + scope,
            deleted=deleted, skipped_running=skipped,
        )

    # ---------------- 计划任务（定时扫描，2026-10-26 计划任务批） ----------------

    def plan_upsert(self, **fields: Any) -> CommandResult:
        """新建或更新一条计划任务（核心侧走审计三段式；next_run 由核心算好）。

        期望字段：name / project_id / tool / target 必填；
        ports / schedule_kind / schedule_value / enabled / id（空=新建）可选。
        核心在保存时就拦"到期必然失败"的三件事（项目没了或归档 / 工具未登记 /
        外部 nmap 没给端口集），原话透传。
        """
        if not (fields.get("name") or "").strip():
            return CommandResult.failure("缺少计划名，无法保存")
        if project_error := self._require_open_project():
            return CommandResult.failure(project_error)
        req = plan_pb2.UpsertPlanRequest(
            id=str(fields.get("id") or ""),
            name=str(fields.get("name") or "").strip(),
            tool=str(fields.get("tool") or "").strip(),
            target=str(fields.get("target") or "").strip(),
            ports=[int(x) for x in (fields.get("ports") or [])],
            schedule_kind=str(fields.get("schedule_kind") or ""),
            schedule_value=str(fields.get("schedule_value") or ""),
            enabled=bool(fields.get("enabled", True)),
        )
        try:
            resp = self._client.call(self._client.plan.UpsertPlan, req)
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        verb = "新建" if resp.created else "更新"
        plan = resp.plan
        return CommandResult.success(
            f"已{verb}计划「{plan.name}」，下次运行：{mapping.format_time(plan.next_run_at) or '（核心未给时间）'}",
            plan_id=plan.id, created=bool(resp.created),
        )

    def plan_delete(self, *, plan_id: str) -> CommandResult:
        """删除一条计划（**历史任务一条不动** —— 删的是"以后不再自动发"）。"""
        if not (plan_id or "").strip():
            return CommandResult.failure("缺少计划编号，无法删除")
        try:
            resp = self._client.call(self._client.plan.DeletePlan,
                                     plan_pb2.DeletePlanRequest(id=plan_id))
        except CoreUnavailable as exc:
            return CommandResult.failure(str(exc))
        code, message = _status_of(resp)
        if code:
            return CommandResult.failure(message or code, code)
        return CommandResult.success(
            f"已删除计划「{resp.name}」（它发过的任务都还在任务中心）",
            name=resp.name,
        )


class OfflineCommands:
    """没连上核心时的命令实现：一律返回"连不上"的失败，并带上原因。

    **不静默、不伪造成功** —— 使用者点"创建项目"后必须知道到底成没成。
    """

    def __init__(self, reason: str = "") -> None:
        self._reason = reason or "后端未连接"

    def create_project(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法创建项目：{self._reason}")

    def update_project(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法保存项目：{self._reason}")

    def archive_project(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法归档项目：{self._reason}")

    def control_task(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法执行任务操作：{self._reason}")

    def create_task(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法创建任务：{self._reason}")

    def decide_approval(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法处理审批：{self._reason}")

    def create_authorization_baseline(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法配置授权基线：{self._reason}")

    def revoke_authorization_baseline(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法撤销授权基线：{self._reason}")

    def create_execution_plan(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法创建执行计划：{self._reason}")

    def submit_execution_plan(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法提交执行计划：{self._reason}")

    def approve_execution_plan(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法批准执行计划：{self._reason}")

    def reject_execution_plan(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法拒绝执行计划：{self._reason}")

    def revoke_execution_plan(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法撤销执行计划：{self._reason}")

    def create_task_from_plan_step(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法按计划步骤创建任务：{self._reason}")

    def create_vuln(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法登记漏洞：{self._reason}")

    def install_poc(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法登记 POC：{self._reason}")

    def import_preset_pocs(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法导入预置规则：{self._reason}")

    def delete_poc(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法删除 POC：{self._reason}")

    def create_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法新建工作流：{self._reason}")

    def save_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法保存工作流：{self._reason}")

    def validate_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法校验工作流：{self._reason}")

    def duplicate_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法复制工作流：{self._reason}")

    def run_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法运行工作流：{self._reason}")

    def cancel_workflow_run(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法取消运行：{self._reason}")

    def rename_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法改名：{self._reason}")

    def set_workflow_status(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法启用 / 停用：{self._reason}")

    def plan_upsert(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法保存计划任务：{self._reason}")

    def plan_delete(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法删除计划任务：{self._reason}")

    def delete_workflow(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法删除工作流：{self._reason}")

    def purge_workflow_runs(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法清理执行记录：{self._reason}")

    def transition_vuln(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法变更漏洞状态：{self._reason}")

    def review_finding(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法复核发现结果：{self._reason}")

    def register_external_tool(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法登记外部工具：{self._reason}")

    def remove_external_tool(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法移除外部工具：{self._reason}")

    def set_external_tool_state(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法操作外部工具：{self._reason}")

    def detect_external_tool(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法检测外部工具：{self._reason}")

    def save_api_key(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法保存密钥：{self._reason}")

    def delete_api_key(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法删除密钥：{self._reason}")

    def set_api_key_state(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法操作密钥：{self._reason}")

    def save_data_source(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法保存数据源：{self._reason}")

    def delete_data_source(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法删除数据源：{self._reason}")

    def set_data_source_state(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法操作数据源：{self._reason}")

    def set_third_party_enabled(self, **_kwargs: Any) -> CommandResult:
        return CommandResult.failure(f"无法修改第三方数据源总开关：{self._reason}")


# ---------------------------------------------------------------------------
# 取当前可用的命令实现
# ---------------------------------------------------------------------------
_override: Any | None = None


def current() -> Any:
    """返回当前可用的命令实现（真连上 / 离线）。

    实现从 `bootstrap` 现取，因此**不需要在这里缓存连接** ——
    核心断了又起来，这里拿到的就是新的那个。
    """
    if _override is not None:
        return _override
    from .runtime_context import current_runtime

    runtime = current_runtime()
    if runtime is not None and runtime.commands is not None:
        return runtime.commands
    from . import bootstrap

    client = bootstrap.active_client()
    if client is None:
        return OfflineCommands(bootstrap.backend_status().error)
    return Commands(client)


def set_override(commands: Any | None) -> None:
    """测试注入替身用；传 None 恢复自动获取。"""
    global _override
    _override = commands


__all__ = [
    "CommandResult",
    "Commands",
    "OfflineCommands",
    "current",
    "parse_ports",
    "set_override",
]
