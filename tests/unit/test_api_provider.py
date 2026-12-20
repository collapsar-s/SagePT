"""数据源单测：接了核心之后，哪些给真数据、哪些仍然"没做"、连不上时怎么表现。

跑法：

    .venv/bin/python -m unittest discover -s tests/unit -t .

这里用**假客户端**，不连真核心 —— 真机链路由 `scripts/dev/check_backend_ui.py` 验。
两者的分工是：这里验"逻辑对不对"，那边验"接起来真的能用"。
本批次就是靠后者抓出了一个"顺序接反、真实现被包成空实现"的 bug（单元测试全绿）。
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest import mock

from app.infrastructure.providers.api_provider import (
    ApiProvider,
    _draft_link_message,
    _task_title,
    _tool_display,
    set_external_tool_names,
)
from app.infrastructure.rpc import mapping as _mapping
from app.infrastructure.rpc.client import CoreUnavailable
from app.infrastructure.rpc.gen.core.v1 import (
    agent_pb2,
    ai_pb2,
    asset_pb2,
    audit_pb2,
    common_pb2,
    dashboard_pb2,
    event_pb2,
    plan_pb2,
    project_pb2,
    report_pb2,
    system_pb2,
    task_pb2,
    tools_pb2,
    vuln_pb2,
    workflow_pb2,
)
from app.infrastructure.runtime_context import current_runtime
from app.services import services
from app.services.chat import ChatService
from tests.unit._scope_fixture import scoped_project


def _scope_project_id() -> str:
    """当前窗口作用域绑定的项目 ID；未打开项目时为空（核心侧 fail-closed）。"""
    runtime = current_runtime()
    return str(getattr(runtime, "project_id", "") or "") if runtime is not None else ""


def _project(
    pid: str,
    name: str,
    status: str = "active",
    *,
    assets: int = 0,  # noqa: ARG001 - P5 后项目目录不再携带业务数量
    vulns: int = 0,  # noqa: ARG001
    high_risk_vulns: int = 0,  # noqa: ARG001
) -> Any:
    """一个项目目录条目（仅元数据，P5 起不再有业务数量字段）。"""
    return project_pb2.Project(
        id=pid, name=name, status=status,
        created_at="2026-09-18T12:00:00Z", updated_at="2026-09-18T12:00:00Z",
    )


def _task(
    tid: str,
    *,
    project_id: str = "p1",
    status: str = "pending",
    source: str = "ui",
    type_: str = "port_scan",
    target: str = "10.1.2.3",
    tool: str = "nmap",
    progress: int = 0,
    created: str = "",
    started: str = "",
    finished: str = "",
    attempt_group_id: str = "",
    attempt_no: int = 0,
    previous_task_id: str = "",
    trigger_kind: str = "",
    spec_hash: str = "",
    origin: dict | None = None,
    config: str = "",
) -> Any:
    task = task_pb2.Task(
        id=tid, project_id=project_id, status=status, source=source, type=type_,
        tool=tool, target=target, progress=progress,
        created_at=created, started_at=started, finished_at=finished,
        attempt_group_id=attempt_group_id, attempt_no=attempt_no,
        previous_task_id=previous_task_id, trigger_kind=trigger_kind,
        spec_hash=spec_hash, config=config,
    )
    if origin:
        task.origin.CopyFrom(task_pb2.TaskOrigin(**origin))
    return task


def _recent_iso(days_ago: int = 1) -> str:
    """相对"现在"的时间戳。

    防日期漂移（2026-09-26 实测翻车）：统计卡「新增（近 7 天）」按真实当前时间算，
    夹具日期写死的话，跑过 7 天这条用例就永久转红 —— 改成相对时间，跟"现在"走。
    """
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _asset(
    aid: str,
    *,
    project_id: str = "p1",
    host: str = "10.1.2.3",
    port: int = 443,
    state: str = "open",
    first_seen: str = "",
    type_: str = "端口",
    source_task_id: str = "t9",
) -> Any:
    if not first_seen:
        first_seen = _recent_iso(1)
    name = host if type_ == "子域名" else f"{host}:{port}"
    return asset_pb2.Asset(
        id=aid, project_id=project_id, host=host, port=port,
        type=type_, name=name, state=state,
        source_task_id=source_task_id, first_seen_at=first_seen,
        last_seen_at=first_seen,
    )


def _subdomain_asset(aid: str, host: str = "www.example.com") -> Any:
    """人工确认入库的子域名资产（ReviewFinding 批次起出现）。"""
    return asset_pb2.Asset(
        id=aid, project_id="p1", host=host, port=0,
        type="子域名", name=host, state="open",
        source_task_id="t9",
        first_seen_at=_recent_iso(1), last_seen_at=_recent_iso(1),
    )


def _audit_record(
    seq: int,
    *,
    event_type: str = "project_created_intent",
    project_id: str = "p1",
    target: str = "内网评估",
    status: str = "committed",
    ts: str = "2026-09-20T06:00:00Z",
) -> Any:
    """一条审计记录（AuditService.QueryAuditLog 的返回元素）。"""
    return audit_pb2.AuditRecord(
        seq=seq, event_type=event_type, actor="user", source="ui",
        project_id=project_id, target=target, detail="{}",
        ts_utc=ts, status=status, business_ref="",
    )


class FakeClient:
    """假的核心客户端。只实现被测代码真正会用到的那几个方法。"""

    def __init__(
        self,
        *,
        projects: tuple = (),
        tasks: tuple = (),
        assets: tuple = (),
        vulns: tuple = (),
        changes: tuple = (),
        findings: tuple = (),
        generic_findings: tuple = (),
        external_tools: tuple = (),
        events: tuple = (),
        audit: tuple = (),
        workflow_runs: tuple = (),
        ai_sessions: tuple = (),
        ai_messages: tuple = (),
        ai_capability_context: Any | None = None,
        chat_events: tuple = (),
        reports: tuple = (),
        vuln_evidence: dict | None = None,
        vuln_allowed_next: dict | None = None,
        stats: Any | None = None,
        fail: bool = False,
        audit_chain: str = "VALID",
        task_authorization: Any | None = None,
        authorization_baseline: Any | None = None,
    ) -> None:
        self._projects = list(projects)
        self._tasks = list(tasks)
        self._assets = list(assets)
        self._vulns = list(vulns)
        self._changes = list(changes)
        self._findings = list(findings)
        self._generic_findings = list(generic_findings)
        self._external_tools = list(external_tools)
        self._events = list(events)
        self._audit = list(audit)
        self._workflow_runs = list(workflow_runs)
        #: AI 对话账本（界面接入批）：会话 / 消息 / Chat 流事件
        self._ai_sessions = list(ai_sessions)
        self._ai_messages = list(ai_messages)
        self._ai_capability_context = ai_capability_context
        self._chat_events = list(chat_events)
        #: 报告台账（2026-10-01 报告批次）：项目详情「报告」页签的数据源
        self._reports = list(reports)
        #: 漏洞 id → `VulnEvidence` 的构造参数（生命周期批次起 `GetVuln` 会带回证据）
        self._vuln_evidence = dict(vuln_evidence or {})
        #: 漏洞 id → 允许的下一步状态代号（由核心算，界面照单展示）
        self._vuln_allowed_next = dict(vuln_allowed_next or {})
        self._stats = stats
        self._fail = fail
        #: 审计链状态。**默认取核心真实上报的大写形态**（`core/internal/audit/verify.go`
        #: 的三个常量是 VALID / KEY_MISMATCH / TAMPERED）—— 用大小写混合的假值会把
        #: "界面上明晃晃写着 审计链VALID" 那类缺陷盖住（2026-09-22 E-4）。
        self._audit_chain = audit_chain
        self._task_authorization = task_authorization
        self._authorization_baseline = authorization_baseline

        self.endpoint = SimpleNamespace(address="127.0.0.1:1")
        self.project = SimpleNamespace(ListProjects=self._list_projects)
        self.task = SimpleNamespace(
            ListTasks=self._list_tasks,
            ListTaskAttempts=self._list_task_attempts,
            GetTask=self._get_task,
            GetTaskLogs=self._get_task_logs,
            ListTaskTransitions=self._list_task_transitions,
            ListTaskResults=self._list_task_results,
            GetTaskAuthorization=self._get_task_authorization,
            GetAuthorizationBaseline=self._get_authorization_baseline,
            ListScanResults=self._list_findings,
            ListFindings=self._list_generic_findings,
        )
        self.asset = SimpleNamespace(
            ListAssets=self._list_assets, ListAssetChanges=self._list_changes
        )
        self.vuln = SimpleNamespace(ListVulns=self._list_vulns, GetVuln=self._get_vuln)
        self.tools = SimpleNamespace(ListExternalTools=self._list_external_tools)
        self.event = SimpleNamespace(GetRecentEvents=self._recent_events)
        self.audit = SimpleNamespace(QueryAuditLog=self._query_audit)
        self.workflow = SimpleNamespace(ListWorkflowRuns=self._list_workflow_runs)
        # 报告（2026-10-01 报告批次）：项目详情「报告」页签 + 生成 / 校验写路径
        self.report = SimpleNamespace(
            ListReports=self._list_reports,
            GenerateReport=self._generate_report,
            VerifyReport=self._verify_report,
        )
        self.dashboard = SimpleNamespace(
            GetProjectStats=self._project_stats,
        )
        self.ai = SimpleNamespace(
            ListAISessions=self._list_ai_sessions,
            ListAIMessages=self._list_ai_messages,
            GetAICapabilityContext=self._get_ai_capability_context,
            CreateAISession=self._create_ai_session,
            RenameAISession=self._rename_ai_session,
            DeleteAISession=self._delete_ai_session,
            # Chat 只需"存在"供 watch(method, req) 引用；流内容在 watch 里给
            Chat=lambda req: iter(self._chat_events),  # noqa: ARG005
        )
        # 智能体 / 计划任务（10-27 bug 审查 #6：离线形状两腿的桩）
        self.agent = SimpleNamespace(ListAgents=self._list_agents)
        self.plan = SimpleNamespace(ListPlans=self._list_plans)

    # --- 生命周期 ---
    def close(self) -> None:
        """与真客户端同名：`bootstrap.shutdown_backend()` 会调它。"""

    # --- 传输层 ---
    def call(self, method, request, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("调用核心失败：连不上")
        return method(request)

    def health(self, *, timeout=None):  # noqa: ARG002
        if self._fail:
            raise CoreUnavailable("调用核心失败：连不上")
        return system_pb2.HealthCheckResponse(
            healthy=True, version="0.1.0-test", audit_chain_state=self._audit_chain
        )

    def watch(self, method, request):  # noqa: ARG002
        """流式入口（与真客户端同名）：返回 Chat 事件迭代器。"""
        if self._fail:
            raise CoreUnavailable("调用核心失败：连不上")
        return iter(self._chat_events)

    # --- AI 对话账本 ---
    def _list_ai_sessions(self, req):  # noqa: ARG002
        return ai_pb2.ListAISessionsResponse(
            sessions=self._ai_sessions,
            page=common_pb2.PageResponse(total=len(self._ai_sessions)),
        )

    def _list_ai_messages(self, req):
        total = len(self._ai_messages)
        page = req.page if req.HasField("page") else None
        limit = int(page.page_size) if page is not None and page.page_size > 0 else 100
        offset = int(page.cursor) if page is not None and page.cursor else 0
        rows = self._ai_messages[offset:offset + limit]
        next_cursor = str(offset + len(rows)) if offset + len(rows) < total else ""
        return ai_pb2.ListAIMessagesResponse(
            messages=rows,
            page=common_pb2.PageResponse(next_cursor=next_cursor, total=total),
        )

    def _get_ai_capability_context(self, req):
        context = self._ai_capability_context or ai_pb2.AICapabilityContext(
            session_id=req.session_id)
        return ai_pb2.GetAICapabilityContextResponse(context=context)

    def _create_ai_session(self, req):
        created = ai_pb2.AISession(
            id="s-new", title=req.title or "未命名会话",
            project_id=_scope_project_id(), created_at=_NOW, updated_at=_NOW,
        )
        return ai_pb2.CreateAISessionResponse(session=created)

    def _rename_ai_session(self, req):
        return ai_pb2.RenameAISessionResponse(
            session=ai_pb2.AISession(id=req.id, title=req.title))

    def _delete_ai_session(self, req):  # noqa: ARG002
        return ai_pb2.DeleteAISessionResponse(deleted_messages=3)

    def _list_agents(self, req):  # noqa: ARG002
        return agent_pb2.ListAgentsResponse(
            agents=[agent_pb2.Agent(id="ag1", name="子域收集智能体")],
            page=common_pb2.PageResponse(total=1),
        )

    def _list_plans(self, req):  # noqa: ARG002
        return plan_pb2.ListPlansResponse(
            plans=[plan_pb2.ScheduledPlan(id="pl1", name="每日子网扫描", enabled=True)],
            page=common_pb2.PageResponse(total=1),
        )

    # --- 各服务 ---
    @staticmethod
    def _page(total: int) -> Any:
        # next_cursor 留空 = 没有下一页，被测代码的翻页循环随即结束
        return common_pb2.PageResponse(total=total)

    @staticmethod
    def _like(hay: str, needle: str) -> bool:
        """模拟 SQLite 的 LIKE '%x%'（ASCII 不区分大小写）。"""
        return needle.lower() in (hay or "").lower()

    def _list_workflow_runs(self, req):
        """与真后端同语义：project_id 是服务端条件（项目详情的「工作流」页签用它）。

        ⚠️ 空列表是**真实状态**（这个项目还没跑过工作流），不是"没接"——
        界面据此显示"还没跑过"，而不是"后台没有表"。
        """
        scope_project = _scope_project_id()
        rows = [
            r for r in self._workflow_runs
            if (not scope_project or r.project_id == scope_project)
            and (not req.status or r.status == req.status)
        ]
        return workflow_pb2.ListWorkflowRunsResponse(
            runs=rows, page=self._page(len(rows))
        )

    # --- 报告（2026-10-01 报告批次）---
    def _list_reports(self, req):  # noqa: ARG002
        scope_project = _scope_project_id()
        rows = [r for r in self._reports
                if not scope_project or r.project_id == scope_project]
        return report_pb2.ListReportsResponse(reports=rows, total=len(rows))

    def _generate_report(self, req):
        rec = report_pb2.ReportRecord(
            id="r-new", project_id=_scope_project_id(), title=req.title,
            format=req.format, file_path=req.file_path,
            file_sha256="a" * 64, file_hmac="b" * 64, chain_seq=7,
            created_at=_NOW,
        )
        return report_pb2.GenerateReportResponse(record=rec)

    def _verify_report(self, req):
        rec = next((r for r in self._reports if r.id == req.report_id), None)
        if rec is None:
            return report_pb2.VerifyReportResponse(
                status=common_pb2.Status(code="NOT_FOUND", message="报告台账不存在")
            )
        return report_pb2.VerifyReportResponse(record=rec, verify_status="ok")

    def _list_projects(self, req):
        rows = [
            p for p in self._projects
            if (not req.status or p.status == req.status)
            and (not req.keyword.strip()
                 or self._like(p.name, req.keyword)
                 or self._like(p.description, req.keyword))
        ]
        return project_pb2.ListProjectsResponse(
            projects=rows, page=self._page(len(rows))
        )

    def _list_tasks(self, req):
        """与真后端同语义（storage.ListTasks）：各筛选字段都是服务端条件。

        筛选下推批次起，数据层把条件写进请求 —— 假客户端必须照做，
        否则测的是"假客户端不筛"而不是"数据层筛得对"。
        """
        scope_project = _scope_project_id()
        rows = [
            t for t in self._tasks
            if (not scope_project or t.project_id == scope_project)
            and (
                (req.statuses and t.status in req.statuses)
                or (not req.statuses and (not req.status or t.status == req.status))
            )
            and (not req.source or t.source == req.source)
            and (not req.type or t.type == req.type)
            and (not req.keyword.strip()
                 or any(self._like(field, req.keyword)
                        for field in (t.type, t.tool, t.target, t.id)))
        ]
        page = req.page
        if page.page_size <= 0:
            return task_pb2.ListTasksResponse(tasks=rows, page=self._page(len(rows)))
        offset = int(page.cursor or "0")
        size = int(page.page_size)
        shown = rows[offset:offset + size]
        next_cursor = str(offset + size) if offset + size < len(rows) else ""
        return task_pb2.ListTasksResponse(
            tasks=shown,
            page=common_pb2.PageResponse(total=len(rows), next_cursor=next_cursor),
        )

    def _get_task(self, req):
        task = next((t for t in self._tasks if t.id == req.id), None)
        if task is None:
            return task_pb2.GetTaskResponse(
                status=common_pb2.Status(code="NOT_FOUND", message="任务不存在")
            )
        return task_pb2.GetTaskResponse(task=task)

    def _get_task_logs(self, req):  # noqa: ARG002
        return task_pb2.GetTaskLogsResponse()

    def _list_task_transitions(self, req):  # noqa: ARG002
        return task_pb2.ListTaskTransitionsResponse()

    def _list_task_attempts(self, req):
        group = req.attempt_group_id
        if not group and req.task_id:
            target = next((t for t in self._tasks if t.id == req.task_id), None)
            if target is not None:
                group = target.attempt_group_id or target.id
        rows = [
            t for t in self._tasks
            if group and (t.attempt_group_id or t.id) == group
        ]
        rows.sort(key=lambda t: (int(t.attempt_no) if int(t.attempt_no) > 0 else 1))
        return task_pb2.ListTaskAttemptsResponse(attempts=rows)

    def _get_task_authorization(self, req):
        if self._task_authorization is not None:
            return self._task_authorization
        task = next((t for t in self._tasks if t.id == req.id), None)
        if task is None:
            return task_pb2.GetTaskAuthorizationResponse(
                status=common_pb2.Status(code="NOT_FOUND", message="任务不存在")
            )
        return task_pb2.GetTaskAuthorizationResponse(
            authorization_state=task.authorization_state or "unrecorded",
            authorization_reason=task.authorization_reason,
            stop_state=getattr(task, "stop_state", ""),
            stop_reason=getattr(task, "stop_reason", ""),
        )

    def _get_authorization_baseline(self, req):  # noqa: ARG002
        if self._authorization_baseline is not None:
            return self._authorization_baseline
        return task_pb2.GetAuthorizationBaselineResponse()

    def _list_task_results(self, req):  # noqa: ARG002
        return task_pb2.ListTaskResultsResponse(page=common_pb2.PageResponse(total=0))

    def _list_assets(self, req):
        # 与真后端同语义：项目来自作用域；state / keyword 是服务端条件
        scope_project = _scope_project_id()
        rows = [
            a for a in self._assets
            if (not scope_project or a.project_id == scope_project)
            and (not req.state or a.state == req.state)
            and (not req.keyword.strip()
                 or any(self._like(field, req.keyword)
                        for field in (a.name, a.host, a.id)))
        ]
        return asset_pb2.ListAssetsResponse(
            assets=rows, page=self._page(len(rows))
        )

    def _list_external_tools(self, req):  # noqa: ARG002
        # 真后端没有筛选字段，全量返回；本地筛由被测的 ApiProvider 负责
        return tools_pb2.ListExternalToolsResponse(
            tools=self._external_tools, status=common_pb2.Status()
        )

    def _list_vulns(self, req):
        scope_project = _scope_project_id()
        rows = [
            v for v in self._vulns
            if (not scope_project or v.project_id == scope_project)
            and (not req.severity or v.severity == req.severity)
            and (not req.status or v.status == req.status)
            and (not req.keyword.strip()
                 or any(self._like(field, req.keyword)
                        for field in
                        (v.title, v.cve_id, v.affected_asset)))
        ]
        return vuln_pb2.ListVulnsResponse(
            vulns=rows, page=self._page(len(rows))
        )

    def _get_vuln(self, req):
        """单条漏洞（含证据与"允许的下一步"）。

        找不到时回 `NOT_FOUND` —— 这是**正常结果**（界面显示"未找到"），
        取数层据此返回 None，而不是当成后端故障。
        """
        v = next((x for x in self._vulns if x.id == req.id), None)
        if v is None:
            return vuln_pb2.GetVulnResponse(
                status=common_pb2.Status(code="NOT_FOUND", message="漏洞记录不存在"))
        ev = self._vuln_evidence.get(req.id)
        return vuln_pb2.GetVulnResponse(
            vuln=v,
            evidence=vuln_pb2.VulnEvidence(**ev) if ev else vuln_pb2.VulnEvidence(),
            allowed_next=list(self._vuln_allowed_next.get(req.id, ())),
        )

    def _list_changes(self, req):
        rows = [c for c in self._changes
                if not req.change_type or c.change_type == req.change_type]
        return asset_pb2.ListAssetChangesResponse(
            changes=rows, page=self._page(len(rows))
        )

    def _query_audit(self, req):  # noqa: ARG002
        """审计查询桩：项目来自当前作用域（与核心 QueryRecords 同一语义）。"""
        scope_project = _scope_project_id()
        rows = [r for r in self._audit
                if not scope_project or r.project_id == scope_project]
        return audit_pb2.QueryAuditLogResponse(
            records=rows, page=self._page(len(rows))
        )

    def _list_findings(self, req):  # noqa: ARG002
        """端口发现桩（ListScanResults）。"""
        return task_pb2.ListScanResultsResponse(
            results=self._findings, page=self._page(len(self._findings))
        )

    def _list_generic_findings(self, req):
        """通用发现桩（ListFindings）：finding_type 是服务端条件。"""
        rows = [f for f in self._generic_findings
                if not req.finding_type or f.finding_type == req.finding_type]
        return task_pb2.ListFindingsResponse(
            findings=rows, page=self._page(len(rows))
        )

    def _recent_events(self, req):  # noqa: ARG002
        """最近活动桩（GetRecentEvents）。"""
        return event_pb2.GetRecentEventsResponse(
            events=self._events, status=common_pb2.Status()
        )

    def _project_stats(self, req):  # noqa: ARG002
        security = (
            self._stats.security
            if self._stats is not None and hasattr(self._stats, "security")
            else dashboard_pb2.SecurityStats()
        )
        tasks = (
            self._stats.tasks
            if self._stats is not None and hasattr(self._stats, "tasks")
            else dashboard_pb2.TaskStats(total=1)
        )
        return dashboard_pb2.GetProjectStatsResponse(
            security=security,
            tasks=tasks,
            status=common_pb2.Status(),
        )

def _stats(tasks: int = 1,
           security: tuple[int, int, int, int] | None = None,
           **_ignored: Any) -> Any:
    """构造一份当前项目的 `GetProjectStats` 回复（P5：全局业务统计已移除）。

    `security` = (资产, 漏洞, 严重, 高危)；不给就是全 0（`SecurityStats` 的零值）。
    """
    assets, vulns, critics, high = security or (0, 0, 0, 0)
    return dashboard_pb2.GetProjectStatsResponse(
        security=dashboard_pb2.SecurityStats(
            assets=assets, vulns=vulns, critics=critics, high=high
        ),
        tasks=dashboard_pb2.TaskStats(
            total=tasks, running=0, pending=tasks, succeeded=0, failed=0
        ),
        status=common_pb2.Status(),
    )


class TestAuditChainStateText(unittest.TestCase):
    """状态行「核心 x.x · 审计链○○」在任何链状态下都得是人话（E-4，2026-09-22）。

    这张翻译表原先写的是 valid / degraded / broken，而核心只发
    VALID / KEY_MISMATCH / TAMPERED —— 于是**两个死选项没人看得见**，
    而**真出事的两种状态查不到词，界面上显示英文原文**。
    原先的测试只喂了 `valid`，异常态一条都没被守到，所以一直没被抓出来。
    按 proto 注释：三态必须分开翻，合并成一个"失败"用户就没法正确处置。
    """

    def _text(self, state: str) -> str:
        return ApiProvider(FakeClient(audit_chain=state)).health()["text"]

    def test_valid(self) -> None:
        self.assertIn("审计链正常", self._text("VALID"))

    def test_key_mismatch_is_translated(self) -> None:
        """密钥轮换 = 运维动作，必须与"被篡改"分得清。"""
        self.assertIn("审计链密钥不匹配", self._text("KEY_MISMATCH"))

    def test_tampered_is_translated(self) -> None:
        """疑似篡改 = 安全事故，必须与"密钥轮换"分得清。"""
        self.assertIn("审计链已遭篡改", self._text("TAMPERED"))

    def test_three_states_are_distinct(self) -> None:
        """三态的词互不相同 —— 合成一个"失败"就没法正确处置。"""
        words = [self._text(s) for s in ("VALID", "KEY_MISMATCH", "TAMPERED")]
        self.assertEqual(len(set(words)), 3, f"三态必须各说各的：{words}")

    def test_no_english_leaks(self) -> None:
        """一律不许把核心的英文代号原样透出给用户。"""
        for state in ("VALID", "KEY_MISMATCH", "TAMPERED"):
            text = self._text(state)
            self.assertNotIn(state, text, f"{state} 不该原样显示：{text}")


class TestUnreachable(unittest.TestCase):
    """连不上的时候，最要紧的是**不许假装有数据**。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(fail=True))

    def test_lists_are_empty(self) -> None:
        self.assertEqual(self.p.projects(), [])
        self.assertEqual(self.p.tasks(), [])
        self.assertEqual(self.p.vulns(), [])
        # 10-27 bug 审查 #6：agents/plans 此前裸抛 CoreUnavailable，断线
        # 窗口期的"操作后刷新"把异常炸出 Qt 槽外 = 整个应用闪退。
        self.assertEqual(self.p.agents(), [])
        self.assertEqual(self.p.plans(), [])

    def test_agent_detail_is_none_not_raise(self) -> None:
        """断线查详情回 None（详情页空态文案本来就写明"也可能核心没连上"）。

        保存后的重载走的就是这条路 —— 裸抛会在 Qt 槽外闪退。
        """
        self.assertIsNone(self.p.agent_detail("ag1"))
        self.assertTrue(self.p.last_error, "连不上时必须留下原因，不能静默")

    def test_reason_is_recorded(self) -> None:
        self.p.projects()
        self.assertTrue(self.p.last_error, "连不上时必须留下原因，不能静默")

    def test_dashboard_has_no_numbers(self) -> None:
        data = self.p.dashboard()
        self.assertEqual(data["overview"], {})
        self.assertFalse(data["runtime"]["healthy"])

    def test_stats_are_empty_not_zero(self) -> None:
        """统计卡在拿不到数时返回空列表（界面于是不显示卡片）。

        **不能返回一排 0** —— 那看起来像"查过了，都是 0"。
        """
        self.assertEqual(self.p.project_stats(), [])
        self.assertEqual(self.p.task_stats(), [])


class TestAgentsPlansShapes(unittest.TestCase):
    """智能体 / 计划列表的在线形状（10-27 bug 审查 #6 的在线腿）。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient())

    def test_agents_and_detail(self) -> None:
        rows = self.p.agents()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "ag1")
        self.assertEqual(rows[0]["name"], "子域收集智能体")
        detail = self.p.agent_detail("ag1")
        self.assertIsNotNone(detail)
        assert detail is not None
        self.assertEqual(detail["name"], "子域收集智能体")
        self.assertIsNone(self.p.agent_detail("不存在的"), "查无如实回 None")

    def test_plans(self) -> None:
        rows = self.p.plans()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "pl1")
        self.assertEqual(rows[0]["name"], "每日子网扫描")
        self.assertTrue(rows[0]["enabled"])


class TestProjectRows(unittest.TestCase):
    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(
                _project("p1", "内网评估", assets=3, vulns=2, high_risk_vulns=1),
                _project("p2", "外网评估", "archived", assets=0, vulns=5),
            )
        ))

    def test_row_shape_and_translation(self) -> None:
        rows = self.p.projects()
        self.assertEqual(len(rows), 2)
        row = rows[0]
        self.assertEqual(row["id"], "p1")
        self.assertEqual(row["name"], "内网评估")
        self.assertEqual(row["status"], "进行中")
        self.assertEqual(len(row["created"]), 16)

    def test_directory_metadata_has_no_business_counts(self) -> None:
        """P2 平台项目目录只给元数据，不带资产/漏洞/风险统计。"""

        by_id = {r["id"]: r for r in self.p.projects()}
        self.assertEqual(by_id["p1"]["name"], "内网评估")
        for key in ("assets", "vulns", "high_risk_vulns"):
            self.assertNotIn(key, by_id["p1"])

    def test_filter_by_display_status(self) -> None:
        self.assertEqual(len(self.p.projects(status="已归档")), 1)
        self.assertEqual(len(self.p.projects(status="全部状态")), 2)

    def test_unknown_status_filter_yields_nothing(self) -> None:
        """认不得的状态名 → 返回空。

        **不能当成"没有筛选"**：那会把"筛 X"变成"全部"，
        使用者看到的是"筛过了，就这些"。
        """
        self.assertEqual(self.p.projects(status="不存在的状态"), [])

    def test_business_risk_filter_is_removed(self) -> None:
        """平台项目目录协议不再接受业务风险筛选参数。"""

        with self.assertRaises(TypeError):
            self.p.projects(risk="高风险")

    def test_keyword_matches_name_and_description(self) -> None:
        self.assertEqual(len(self.p.projects(keyword="内网")), 1)
        self.assertEqual(self.p.projects(keyword="找不到"), [])


class TestProjectStatsCard(unittest.TestCase):
    """平台项目目录仅汇总元数据状态，不按业务风险统计。"""

    def test_metadata_status_summary(self) -> None:
        p = ApiProvider(FakeClient(projects=(
            _project("p1", "A", "active"),
            _project("p2", "B", "completed"),
            _project("p3", "C", "archived"),
        )))
        cards = {c["label"]: c["value"] for c in p.project_stats()}
        self.assertEqual(cards, {
            "项目总数": 3,
            "进行中": 1,
            "已完成": 1,
            "已归档": 1,
        })
        self.assertNotIn("高风险", cards)


class TestTaskRows(unittest.TestCase):
    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(
                _task("t1"),
                _task("t2", status="running", source="ai", progress=40,
                      started="2026-09-18T12:00:00Z"),
                _task("t3", status="succeeded", source="ai",
                      started="2026-09-18T12:00:00Z",
                      finished="2026-09-18T12:02:30Z"),
            ),
        ))

    def test_row_shape(self) -> None:
        rows = self.p.tasks()
        self.assertEqual(len(rows), 3)
        row = rows[0]
        self.assertEqual(row["status"], "等待中")
        self.assertEqual(row["source"], "人工")
        self.assertEqual(row["type"], "端口扫描")
        self.assertEqual(row["progress"], 0)
        self.assertEqual(row["cost"], "—")

    def test_project_id_becomes_name(self) -> None:
        """列表那一列是「所属项目」，显示名字而不是 id。"""
        with scoped_project("p1", "内网评估"):
            self.assertEqual(self.p.tasks()[0]["project"], "内网评估")

    def test_title_is_type_plus_target(self) -> None:
        """后台 `tasks` 表没有名称字段，标题按「类型 · 目标」拼。"""
        self.assertEqual(self.p.tasks()[0]["name"], "端口扫描 · 10.1.2.3")

    def test_cost_only_when_finished(self) -> None:
        rows = self.p.tasks()
        self.assertEqual(rows[0]["cost"], "—")   # 还没开始
        self.assertEqual(rows[1]["cost"], "—")   # 开始了但没结束
        self.assertEqual(rows[2]["cost"], "2 分 30 秒")

    def test_filter_by_display_status_covers_several_backend_states(self) -> None:
        """「等待中」在后台对应 pending / queued —— 按显示值筛才能全覆盖。"""
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(_task("t1", status="pending"), _task("t2", status="queued")),
        )
        rows = ApiProvider(fake).tasks(status="等待中")
        self.assertEqual([r["id"] for r in rows], ["t1", "t2"])

    def test_server_page_sends_multi_status_and_honors_total(self) -> None:
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(
                _task("t1", status="pending"),
                _task("t2", status="queued"),
                _task("t3", status="running"),
            ),
        )
        payload = ApiProvider(fake).tasks_page(
            status="等待中", page=1, page_size=1
        )
        self.assertEqual(payload["total"], 2)
        self.assertEqual([row["id"] for row in payload["items"]], ["t1"])

    def test_detail_splits_overview_and_parses_structured_error_result(self) -> None:
        tk = _task("t1", status="failed")
        tk.error = '{"code":"failed","message":"连接失败","details":"timeout"}'
        tk.result_json = '{"status_code":502,"method":"POST","body":"bad gateway"}'
        provider = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(tk,),
        ))
        detail = provider.task_detail("t1")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["error"]["code"], "failed")
        self.assertEqual(detail["error"]["detail"], "timeout")
        self.assertEqual(detail["result_json"], tk.result_json)
        self.assertFalse(detail["output_loaded"])
        self.assertEqual(detail["output"], [])

    def test_detail_still_opens_when_running_core_lacks_timeline_rpc(self) -> None:
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(_task("t1", status="succeeded"),),
        )

        def missing_timeline(_req):
            raise CoreUnavailable("UNIMPLEMENTED: ListTaskTransitions")

        fake.task.ListTaskTransitions = missing_timeline
        detail = ApiProvider(fake).task_detail("t1")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["task"]["id"], "t1")
        self.assertTrue(detail["timeline_unavailable"])
        self.assertEqual(detail["transitions"], [])

    def test_list_rows_carry_attempt_metadata(self) -> None:
        provider = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(
                _task(
                    "t2", attempt_group_id="g1", attempt_no=2,
                    previous_task_id="t1", trigger_kind="auto_retry",
                    spec_hash="a" * 64,
                ),
            ),
        ))
        row = provider.tasks_page(page_size=20)["items"][0]
        self.assertEqual(row["attempt_group_id"], "g1")
        self.assertEqual(row["attempt_no"], 2)
        self.assertEqual(row["previous_task_id"], "t1")
        self.assertEqual(row["trigger_kind"], "auto_retry")
        self.assertEqual(row["trigger_label"], "自动重试")
        self.assertEqual(row["spec_hash"], "a" * 64)

    def test_detail_exposes_origin_attempts_and_redacts_secrets(self) -> None:
        origin = {
            "channel": "workflow",
            "root_ref": "run-1",
            "parent_ref": "n2",
            "item_ref": "step-1",
            "label": "工作流节点 n2",
            "created_at": "2026-12-16T00:00:00Z",
        }
        first = _task(
            "t1", status="failed", attempt_group_id="g1", attempt_no=1,
            trigger_kind="initial", spec_hash="a" * 64, origin=origin,
            config='{"method":"POST","headers":{"Authorization":"Bearer super-secret",'
                   '"Cookie":"sid=topsecret"},"body":"hello","api_key":"k-123"}',
        )
        first.error = ('{"code":"failed","message":"Authorization: Bearer super-secret",'
                       '"details":"token=leak-me"}')
        second = _task(
            "t2", status="succeeded", attempt_group_id="g1", attempt_no=2,
            previous_task_id="t1", trigger_kind="manual_retry",
            spec_hash="b" * 64, origin=origin,
            config='{"method":"GET","headers":{"X-Token":"secret"},"body":""}',
        )
        detail = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(first, second),
        )).task_detail("t2")
        self.assertIsNotNone(detail)
        assert detail is not None
        self.assertEqual(detail["task"]["attempt_no"], 2)
        self.assertEqual(detail["task"]["attempt_group_id"], "g1")
        self.assertEqual(detail["task"]["trigger_label"], "人工重试")
        self.assertEqual(detail["task"]["target"], second.target)
        self.assertEqual(detail["task"]["ports"], list(second.ports))
        self.assertEqual(detail["origin"]["channel_label"], "Workflow")
        self.assertEqual(detail["origin"]["item_ref"], "step-1")
        self.assertEqual([a["attempt_no"] for a in detail["attempts"]], [1, 2])

        summary_map = {item["key"]: item["value"]
                       for item in detail["spec_summary"]}
        self.assertNotIn("super-secret", detail["spec_summary_text"])
        self.assertNotIn("sid=topsecret", detail["spec_summary_text"])
        self.assertNotIn("secret", summary_map["headers"])
        self.assertIn("已脱敏", detail["spec_summary_text"])
        self.assertEqual(summary_map["method"], "GET")

        first_detail = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(first, second),
        )).task_detail("t1")
        assert first_detail is not None
        self.assertNotIn("super-secret", first_detail["error"]["message"])
        self.assertNotIn("leak-me", first_detail["error"]["detail"])

    def test_historical_task_detail_has_unknown_origin(self) -> None:
        detail = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(_task("old"),),
        )).task_detail("old")
        assert detail is not None
        self.assertIsNone(detail["origin"])
        self.assertEqual(detail["task"]["spec_hash"], "")
        self.assertEqual(detail["task"]["attempt_no"], 1)
        self.assertEqual(detail["attempts"][0]["trigger_label"], "历史尝试")

    def test_filter_by_source_and_scope(self) -> None:
        self.assertEqual(len(self.p.tasks(source="AI 助手")), 2)
        self.assertEqual(len(self.p.tasks(source="全部来源")), 3)
        # P5：项目不再是请求筛选参数，只由当前窗口作用域决定。
        with scoped_project("p1", "内网评估"):
            self.assertEqual(len(self.p.tasks()), 3)

    def test_keyword_covers_id_and_tool(self) -> None:
        """搜索框写的是「搜索任务名称、编号、执行器」。"""
        self.assertEqual(len(self.p.tasks(keyword="t2")), 1)
        self.assertEqual(len(self.p.tasks(keyword="nmap")), 3)


class TestTaskAuthorizationViews(unittest.TestCase):
    def test_authorization_detail_maps_decision_approval_and_redacts_scope(self) -> None:
        task = _task("t1", status="pending")
        task.authorization_state = "approval_required"
        task.authorization_reason = "等待人工审批"
        task.authorization_decision_id = "d1"
        task.approval_request_id = "a1"
        task.stop_state = "stop_requested"
        auth_resp = task_pb2.GetTaskAuthorizationResponse(
            authorization_state="approval_required",
            authorization_reason="等待人工审批",
            decision=task_pb2.AuthorizationDecision(
                id="d1", baseline_id="b1", baseline_version=2, task_id="t1",
                attempt_group_id="g1", attempt_no=1, action="initial",
                tool_id="内置 vulnscan", risk_level="high", target="example.com",
                ports=[443], spec_hash="c" * 64, decision="approval_required",
                reason_code="risk_approval_required",
                reason_message="工具风险等级 high 需要人工审批",
                expires_at="2026-12-18T00:00:00Z",
            ),
            approval=task_pb2.ApprovalRequest(
                id="a1", decision_id="d1", task_id="t1", attempt_group_id="g1",
                attempt_no=1, spec_hash="c" * 64,
                scope_snapshot='{"target":"example.com","Authorization":"Bearer super-secret"}',
                status="pending", requested_by="user",
                requested_at="2026-12-17T00:00:00Z",
                expires_at="2026-12-18T00:00:00Z",
            ),
            baseline=task_pb2.AuthorizationBaseline(
                id="b1", project_id="p1", version=2, status="active",
                allowed_targets=["example.com"], allowed_ports="443",
                allowed_actions=["initial", "start"], approval_required_risks=["high"],
            ),
            current_baseline=task_pb2.AuthorizationBaseline(
                id="b1", project_id="p1", version=2, status="active",
                allowed_targets=["example.com"], allowed_ports="443",
                allowed_actions=["initial", "start"], approval_required_risks=["high"],
            ),
            stop_state="stop_requested",
            stop_requested_at="2026-12-17T00:01:00Z",
        )
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(task,),
            task_authorization=auth_resp,
        )
        detail = ApiProvider(fake).task_detail("t1")
        assert detail is not None
        auth = detail["authorization"]
        self.assertTrue(auth["supported"])
        self.assertEqual(auth["state_label"], "待审批")
        self.assertEqual(auth["decision"]["action_label"], "首次提交")
        self.assertEqual(auth["decision"]["decision_label"], "需要审批")
        self.assertEqual(auth["approval"]["status_label"], "待审批")
        self.assertEqual(auth["approval"]["requested_by"], "人工操作")
        self.assertNotIn("super-secret", auth["approval"]["scope_text"])
        self.assertNotIn("super-secret", auth["approval"]["scope_text"])
        self.assertIn("••••", auth["approval"]["scope_text"])
        self.assertEqual(auth["baseline"]["version"], 2)
        self.assertEqual(auth["stop_label"], "已请求停止，待确认")
        self.assertEqual(detail["task"]["auth_label"], "待审批")

    def test_old_core_missing_auth_rpc_is_explicitly_unsupported_not_allowed(self) -> None:
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(_task("t1"),),
        )
        delattr(fake.task, "GetTaskAuthorization")
        delattr(fake.task, "GetAuthorizationBaseline")
        detail = ApiProvider(fake).task_detail("t1")
        assert detail is not None
        auth = detail["authorization"]
        self.assertFalse(auth["supported"])
        self.assertEqual(auth["state_label"], "未记录授权依据")
        self.assertIn("不支持授权与审批能力", auth["reason"])
        self.assertNotEqual(detail["task"]["auth_label"], "已授权")
        baseline = ApiProvider(fake).authorization_baseline()
        assert baseline is not None
        self.assertFalse(baseline["supported"])

    def test_authorization_baseline_reads_active_and_history(self) -> None:
        resp = task_pb2.GetAuthorizationBaselineResponse(
            active=task_pb2.AuthorizationBaseline(
                id="b2", project_id="p1", version=2, status="active",
                allowed_targets=["example.com"], allowed_ports="443",
                budget_json='{"max_tasks":5}',
            ),
            history=[
                task_pb2.AuthorizationBaseline(
                    id="b2", project_id="p1", version=2, status="active",
                    allowed_targets=["example.com"],
                ),
                task_pb2.AuthorizationBaseline(
                    id="b1", project_id="p1", version=1, status="superseded",
                    allowed_targets=["example.com"],
                ),
            ],
        )
        data = ApiProvider(FakeClient(authorization_baseline=resp)).authorization_baseline()
        assert data is not None
        self.assertTrue(data["supported"])
        self.assertEqual(data["active"]["version"], 2)
        self.assertEqual(data["history"][1]["status_label"], "已被替代")

    def test_task_authorization_row_truncates_sensitive_reason(self) -> None:
        task = _task("t1")
        task.authorization_state = "denied"
        task.authorization_reason = "Authorization: Bearer super-secret"
        row = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),), tasks=(task,),
        )).tasks_page(page_size=20)["items"][0]
        self.assertEqual(row["auth_label"], "已阻断")
        self.assertEqual(row["auth_short_label"], "已阻断")
        self.assertIn("已脱敏", row["auth_reason"])
        self.assertNotIn("super-secret", row["authorization"]["reason"])
        self.assertIn("已脱敏", row["authorization"]["reason"])

    def test_task_stats_labels_distinguish_execution_attempts(self) -> None:
        cards = ApiProvider(FakeClient(stats=_stats(tasks=3))).task_stats()
        labels = [item["label"] for item in cards]
        self.assertEqual(
            labels,
            ["执行尝试", "运行中尝试", "等待中尝试", "已完成尝试", "失败尝试"],
        )

class TestReconTaskRows(unittest.TestCase):
    """探测任务列表（recon_tasks）：与任务中心同源，探测类型按能力叫。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"), _project("p2", "外网评估")),
            tasks=(
                _task("t1", target="example.com", type_="recon",
                      tool="内置 subdomain", created="2026-09-18T12:00:00Z"),
                _task("t2", status="running", type_="port_scan", tool="内置 portscan",
                      created="2026-09-18T12:01:00Z"),
                _task("t3", status="succeeded", type_="port_scan",
                      tool="port_scan_full",
                      created="2026-09-18T12:02:00Z",
                      started="2026-09-18T12:00:00Z",
                      finished="2026-09-18T12:01:00Z"),
                _task("t4", status="failed", type_="recon", tool="内置 subdomain",
                      created="2026-09-18T12:03:00Z"),
                _task("t5", status="running", type_="vuln_scan", tool="内置 vulnscan",
                      created="2026-09-18T12:04:00Z"),
            ),
        ))

    def test_type_by_tool(self) -> None:
        """探测类型按能力叫：子域名任务是「子域名枚举」，不是「信息探测」。"""
        rows = {r["id"]: r for r in self.p.recon_tasks()}
        self.assertEqual(rows["t1"]["type"], "子域名枚举")
        self.assertEqual(rows["t2"]["type"], "端口扫描")
        self.assertEqual(rows["t3"]["type"], "端口扫描")

    def test_title_uses_same_vocabulary(self) -> None:
        """标题与类型列同一个口径，不会一个任务两个叫法。"""
        rows = {r["id"]: r for r in self.p.recon_tasks()}
        self.assertEqual(rows["t1"]["name"], "子域名枚举 · example.com")
        self.assertEqual(_task_title(_task("t9", target="example.com",
                                           type_="recon", tool="内置 subdomain")),
                         "子域名枚举 · example.com")

    def test_non_probe_tasks_are_out_of_scope(self) -> None:
        """漏洞扫描等非探测任务不进探测页（列表与统计同一口径）。"""
        ids = {r["id"] for r in self.p.recon_tasks()}
        self.assertIn("t1", ids)
        self.assertNotIn("t5", ids)

    def test_filters_by_display_values(self) -> None:
        self.assertEqual(len(self.p.recon_tasks(status="运行中")), 1)
        self.assertEqual(len(self.p.recon_tasks(status="全部状态")), 4)
        self.assertEqual(len(self.p.recon_tasks(type="子域名枚举")), 2)
        self.assertEqual(len(self.p.recon_tasks(type="全部类型")), 4)
        with scoped_project("p1", "内网评估"):
            self.assertEqual(len(self.p.recon_tasks()), 4)

    def test_row_shape_has_page_columns(self) -> None:
        rows = self.p.recon_tasks()
        row = next(r for r in rows if r["id"] == "t1")
        for key in ("id", "name", "target", "type", "status", "started", "cost"):
            self.assertIn(key, row)
        self.assertEqual(row["status"], "等待中")
        self.assertEqual(row["cost"], "—")

    def test_merged_rows_are_newest_first(self) -> None:
        """「等待中」要拆成 pending + queued 两个代号分别请求 —— 合并后
        仍按创建时间倒序，不能变成按代号分组（否则界面顺序跳来跳去）。"""
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(
                _task("旧", status="queued", created="2026-09-18T08:00:00Z"),
                _task("新", status="pending", created="2026-09-18T12:00:00Z"),
            ),
        )
        rows = ApiProvider(fake).tasks(status="等待中")
        self.assertEqual([r["id"] for r in rows], ["新", "旧"])

    def test_unreachable_returns_empty(self) -> None:
        p = ApiProvider(FakeClient(fail=True))
        self.assertEqual(p.recon_tasks(), [])


class TestReconStats(unittest.TestCase):
    """探测页统计卡：口径 = 探测类任务（recon / port_scan）。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            tasks=(
                _task("t1", status="pending", type_="recon", tool="内置 subdomain"),
                _task("t2", status="running", type_="port_scan"),
                _task("t3", status="succeeded", type_="port_scan"),
                _task("t4", status="failed", type_="recon", tool="内置 subdomain"),
                _task("t5", status="running", type_="vuln_scan"),
            ),
        ))

    def test_counts_only_probe_tasks(self) -> None:
        stats = {s["label"]: s["value"] for s in self.p.recon_stats()}
        self.assertEqual(stats["任务总数"], 4)   # t5 是漏洞扫描，不进本页
        self.assertEqual(stats["运行中"], 1)
        self.assertEqual(stats["已完成"], 1)
        self.assertEqual(stats["失败"], 1)

    def test_card_shape(self) -> None:
        self.assertEqual([s["label"] for s in self.p.recon_stats()],
                         ["任务总数", "运行中", "已完成", "失败"])

    def test_unreachable_returns_empty_not_zero(self) -> None:
        """连不上时统计卡不显示，而不是显示一排 0。"""
        p = ApiProvider(FakeClient(fail=True))
        self.assertEqual(p.recon_stats(), [])


class TestAssetRows(unittest.TestCase):
    """资产入库第一批：台账第一次有真数据，筛选项的诚实语义在这里钉住。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            assets=(
                _asset("a1"),
                _asset("a2", host="10.1.2.4", port=80, state="closed"),
                _asset("a3", project_id="p2"),
            ),
        ))

    def test_row_shape(self) -> None:
        with scoped_project("p1", "内网评估"):
            rows = self.p.assets()
        self.assertEqual(len(rows), 2)
        row = rows[0]
        self.assertEqual(row["name"], "10.1.2.3:443")
        self.assertEqual(row["ip"], "10.1.2.3")
        self.assertEqual(row["type"], "端口")
        self.assertEqual(row["status"], "活跃")
        self.assertEqual(row["project"], "内网评估")
        self.assertEqual(len(row["last_seen"]), 16)

    def test_risk_and_tag_are_empty_not_fabricated(self) -> None:
        """第一批没有风险/标签来源：空串（界面显示「—」），不编值。"""
        for row in self.p.assets():
            self.assertEqual(row["risk"], "")
            self.assertEqual(row["tag"], "")

    def test_filter_by_status_display_value(self) -> None:
        self.assertEqual([r["id"] for r in self.p.assets(status="活跃")], ["a1", "a3"])
        self.assertEqual([r["id"] for r in self.p.assets(status="不活跃")], ["a2"])

    def test_unknown_status_filter_yields_nothing(self) -> None:
        self.assertEqual(self.p.assets(status="已下线"), [])

    def test_type_filter_only_port_exists(self) -> None:
        """类型筛选按显示值生效：端口 / 子域名是真实类型，其它如实返回空。"""
        self.assertEqual(len(self.p.assets(type="端口")), 3)
        self.assertEqual(self.p.assets(type="域名"), [])

    def test_subdomain_assets_are_first_class(self) -> None:
        """人工确认入库的「子域名」资产：能筛出来，端口显示不是 0。"""
        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            assets=(_asset("a1"), _subdomain_asset("a9")),
        )
        rows = ApiProvider(fake).assets(type="子域名")
        self.assertEqual([r["id"] for r in rows], ["a9"])
        self.assertEqual(rows[0]["name"], "www.example.com")
        self.assertEqual(rows[0]["type"], "子域名")

    def test_risk_filter_yields_nothing(self) -> None:
        """风险筛选没有数据来源 → 空，而不是"忽略筛选返回全部"。"""
        self.assertEqual(self.p.assets(risk="高"), [])
        self.assertEqual(len(self.p.assets(risk="全部风险")), 3)

    def test_filter_by_project_scope(self) -> None:
        with scoped_project("p1", "内网评估"):
            self.assertEqual(len(self.p.assets()), 2)
        with scoped_project("p2", "外网评估"):
            self.assertEqual(len(self.p.assets()), 1)

    def test_keyword_matches_host_and_name(self) -> None:
        self.assertEqual([r["id"] for r in self.p.assets(keyword="10.1.2.4")], ["a2"])
        self.assertEqual(self.p.assets(keyword="找不到"), [])

    def test_stats_cards(self) -> None:
        stats = self.p.asset_stats()
        self.assertEqual([s["label"] for s in stats],
                         ["资产总数", "活跃资产", "新增（近 7 天）", "高风险"])
        self.assertEqual(stats[0]["value"], 3)
        self.assertEqual(stats[1]["value"], 2)
        self.assertEqual(stats[2]["value"], 3)
        # 高风险没有评级来源 → 「—」而不是 0
        self.assertEqual(stats[3]["value"], "—")

    def test_project_detail_assets_block_is_real(self) -> None:
        """项目详情的「资产」页签第一次有真数据，并标记 assets_ready。"""
        with scoped_project("p1", "内网评估"):
            detail = self.p.project_detail("p1")
        self.assertIsNotNone(detail)
        self.assertTrue(detail["assets_ready"])
        self.assertEqual(detail["assets_total"], 2)
        self.assertEqual([a["id"] for a in detail["assets"]], ["a1", "a2"])

    def test_project_detail_vulns_block_is_real(self) -> None:
        """项目详情的「漏洞」页签第一次有真数据，并标记 vulns_ready。

        ⚠️ 这一块**原先写死空列表**、界面占位还写着"后台还没有对应的表与接口" ——
        漏洞域（CreateVuln / ListVulns / GetVuln / UpdateVulnStatus）**早已落地**，
        那句话属"说过期话"（2026-09-20 修正）。这条测试钉住它不许回退：
        有真数据要出得来、别的项目的不许混进来、概览那句两侧都是真数。
        """
        def _v(vid: str, project_id: str, severity: str = "critical") -> Any:
            return vuln_pb2.Vuln(
                id=vid, project_id=project_id, title=f"漏洞{vid}",
                vuln_type="注入", severity=severity, status="discovered",
                found_at="2026-09-19T08:00:00Z",
                created_at="2026-09-19T08:00:00Z",
                updated_at="2026-09-19T08:00:00Z",
            )

        fake = FakeClient(
            projects=(_project("p1", "内网评估"),),
            vulns=(_v("v1", "p1"), _v("v9", "p2", severity="low")),
        )
        with scoped_project("p1", "内网评估"):
            detail = ApiProvider(fake).project_detail("p1")
        self.assertIsNotNone(detail)
        self.assertTrue(detail["vulns_ready"])
        # 别的项目的漏洞不许混进来（服务端按 project_id 下推）
        self.assertEqual([v["id"] for v in detail["vulns"]], ["v1"])
        self.assertEqual(detail["vulns_total"], 1)
        # 严重程度给的是**人话**（界面直接渲染）
        self.assertEqual(detail["vulns"][0]["severity"], "严重")
        # 概览「资产 / 漏洞」两侧都是真数（原先漏洞侧写死「—」）
        self.assertEqual(detail["project"]["assets_vulns_text"], "0 / 1")


class TestProjectAuditRecords(unittest.TestCase):
    """审计查询批次：项目详情的「操作记录」第一次有真数据。

    这一批的核心承诺是**不再有"承诺了但永远空着"的块**，所以除了"有数据能显示"，
    还要钉住三件容易悄悄退化的事：认不得的类型不猜、中止的操作标红、
    空列表是"真的没有"而不是"没做"。
    """

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            audit=(
                _audit_record(7, event_type="project_created_intent", target="内网评估"),
                _audit_record(8, event_type="task_start_intent", target="10.1.2.3"),
                _audit_record(9, event_type="外部_未收录_intent", target="x.example"),
                _audit_record(10, event_type="task_failed_intent", target="10.1.2.3",
                              status="aborted"),
                _audit_record(11, target="另一个项目", project_id="p2"),
            ),
        ))

    def test_project_detail_audit_block_is_real(self) -> None:
        with scoped_project("p1", "内网评估"):
            detail = self.p.project_detail("p1")
        self.assertIsNotNone(detail)
        self.assertTrue(detail["audit_ready"])
        # 别的项目的记录不混进来（p2 那条不算）
        self.assertEqual(detail["audit_total"], 4)
        self.assertEqual([r["label"] for r in detail["audit"]][:2],
                         ["新建项目", "开始执行"])

    def test_unknown_event_type_falls_back_to_raw_code(self) -> None:
        """认不得的事件类型**原样透出** —— 不猜，也不编一个像样的词。"""
        labels = [r["label"] for r in self.p.project_detail("p1")["audit"]]
        self.assertIn("外部_未收录_intent", labels)

    def test_aborted_operation_is_flagged(self) -> None:
        """被中止的操作标红：那是"为什么没成"的答案，不是一条流水账。"""
        rows = {r["label"]: r for r in self.p.project_detail("p1")["audit"]}
        self.assertEqual(rows["任务失败"]["tone"], "danger")
        self.assertEqual(rows["新建项目"]["tone"], "primary")

    def test_row_shape_matches_activity_list(self) -> None:
        """行形状必须与首页「最近活动」一致 —— 两处用的是同一个 ActivityList 组件。"""
        row = self.p.project_detail("p1")["audit"][0]
        self.assertEqual(set(row), {"icon", "tone", "label", "text", "time"})
        self.assertEqual(row["text"], "内网评估")

    def test_empty_audit_is_ready_not_unimplemented(self) -> None:
        """空列表 + audit_ready：界面据此显示「还没有操作记录」而不是「功能未完成开发」。"""
        p = ApiProvider(FakeClient(projects=(_project("p1", "空项目"),)))
        detail = p.project_detail("p1")
        self.assertEqual(detail["audit"], [])
        self.assertEqual(detail["audit_total"], 0)
        self.assertTrue(detail["audit_ready"])

    def test_unreachable_returns_none(self) -> None:
        """连不上核心时整页返回 None，界面走"未接入"分支 —— 不给半个页面。"""
        self.assertIsNone(ApiProvider(FakeClient(fail=True)).project_detail("p1"))


# 「授权范围」模块已整体删除，TestScopeEditData（ApiProvider.scope_edit_data
# 及 FakeClient 的 scopes / _list_scopes 桩）随之移除。


class TestVulnRows(unittest.TestCase):
    """漏洞列表（手动录入批次起为真数据）：翻译、筛选、统计。"""

    def setUp(self) -> None:
        self.proj = project_pb2.Project(id="p1", name="漏洞项目", status="active")
        self.vuln_rows = (
            vuln_pb2.Vuln(
                id="v1", project_id="p1", title="登录接口布尔盲注", vuln_type="注入",
                severity="critical", status="discovered", cve_id="CVE-2026-0001",
                affected_asset="10.0.0.1", source="manual",
                found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                updated_at="2026-09-19T08:00:00Z",
            ),
            vuln_pb2.Vuln(
                id="v2", project_id="p1", title="后台弱口令", vuln_type="弱口令",
                severity="high", status="discovered",
                source="manual",
                found_at="2026-09-19T09:00:00Z", created_at="2026-09-19T09:00:00Z",
                updated_at="2026-09-19T09:00:00Z",
            ),
        )
        self.p = ApiProvider(FakeClient(
            projects=(self.proj,), vulns=self.vuln_rows, stats=_stats()
        ))

    def test_rows_translated(self) -> None:
        rows = self.p.vulns()
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first["name"], "登录接口布尔盲注")
        self.assertEqual(first["severity"], "严重")
        self.assertEqual(first["severity_key"], "critical")
        self.assertEqual(first["status"], "新发现")
        self.assertEqual(first["cve"], "CVE-2026-0001")
        # 没填资产的漏洞：如实显示「—」（没填），而不是空白或 0
        self.assertEqual(rows[1]["asset"], "—")

    def test_filters(self) -> None:
        self.assertEqual(len(self.p.vulns(severity="严重")), 1)
        self.assertEqual(self.p.vulns(severity="严重")[0]["id"], "v1")
        self.assertEqual(len(self.p.vulns(status="新发现")), 2)
        self.assertEqual(len(self.p.vulns(keyword="CVE-2026-0001")), 1)
        self.assertEqual(len(self.p.vulns(type="弱口令")), 1)
        self.assertEqual(len(self.p.vulns(type="全部类型")), 2)
        with scoped_project("p1", "漏洞项目"):
            self.assertEqual(len(self.p.vulns()), 2)

    def test_stats_counts(self) -> None:
        stats = {s["label"]: s["value"] for s in self.p.vuln_stats()}
        self.assertEqual(stats["漏洞总数"], 2)
        self.assertEqual(stats["严重"], 1)
        self.assertEqual(stats["高危"], 1)
        self.assertEqual(stats["中危"], 0)


class TestAssetChanges(unittest.TestCase):
    """资产变化流水（变化记录批次起为真数据）：翻译、筛选、来源任务。"""

    def setUp(self) -> None:
        self.task = task_pb2.Task(
            id="t1", type="port_scan", target="10.1.2.3", project_id="p1",
        )
        self.changes = (
            asset_pb2.AssetChange(
                id="c1", asset_id="a1", asset_name="10.1.2.3:80", project_id="p1",
                change_type="added", before_value="", after_value="open",
                source_task_id="t1", changed_at="2026-09-19T08:00:00Z",
            ),
            asset_pb2.AssetChange(
                id="c2", asset_id="a1", asset_name="10.1.2.3:80", project_id="p1",
                change_type="state_changed", before_value="open", after_value="closed",
                source_task_id="t1", changed_at="2026-09-19T09:00:00Z",
            ),
        )
        self.p = ApiProvider(FakeClient(
            tasks=(self.task,), changes=self.changes, stats=_stats()
        ))

    def test_rows_translated(self) -> None:
        rows = self.p.asset_changes()
        self.assertEqual(len(rows), 2)
        by_type = {r["type"]: r for r in rows}
        # 首次发现：没有"变化前"，如实显示「—」；变化后是活跃
        added = by_type["首次发现"]
        self.assertEqual(added["before"], "—")
        self.assertEqual(added["after"], "活跃")
        # 状态变化：活跃 → 不活跃；来源任务显示任务标识而不是原始编号
        changed = by_type["状态变化"]
        self.assertEqual(changed["before"], "活跃")
        self.assertEqual(changed["after"], "不活跃")
        self.assertEqual(changed["source"], _task_title(self.task))
        self.assertNotEqual(changed["source"], "")

    def test_filters(self) -> None:
        self.assertEqual(len(self.p.asset_changes(type="首次发现")), 1)
        self.assertEqual(len(self.p.asset_changes(type="全部类型")), 2)
        self.assertEqual(len(self.p.asset_changes(keyword="10.1.2.3")), 2)
        self.assertEqual(self.p.asset_changes(keyword="不存在"), [])


class TestReconResults(unittest.TestCase):
    """发现结果（结果入库批次起为真数据）：翻译、入库状态、诚实边界。"""

    def setUp(self) -> None:
        self.task = task_pb2.Task(
            id="t1", type="port_scan", target="10.1.2.3", project_id="p1",
        )
        self.findings = (
            task_pb2.ScanResult(
                id="f1", task_id="t1", project_id="p1", host="10.1.2.3", port=80,
                state="open", scanned_at="2026-09-19T08:00:00Z",
                target="10.1.2.3", asset_id="a1",
            ),
            task_pb2.ScanResult(
                id="f2", task_id="t1", project_id="p1", host="10.1.2.3", port=443,
                state="open", scanned_at="2026-09-19T08:00:00Z",
                target="10.1.2.3", asset_id="",
            ),
        )
        self.p = ApiProvider(FakeClient(
            tasks=(self.task,), findings=self.findings, stats=_stats()
        ))

    def test_rows_translated(self) -> None:
        rows = self.p.recon_results()
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first["value"], "10.1.2.3:80")
        self.assertEqual(first["type"], "端口")
        self.assertEqual(first["source"], "10.1.2.3")
        self.assertEqual(first["task"], _task_title(self.task))
        self.assertEqual(first["state"], "已入库")
        # 入库对不上（理论上不该出现）：如实显示「—」，不硬造"待确认"
        self.assertEqual(rows[1]["state"], "—")

    def test_honest_empty_for_unsourced_filters(self) -> None:
        """没有产生来源的筛选必须返回空，不能当成"没有筛选"倒出全部。"""
        self.assertEqual(self.p.recon_results(type="HTTP 端点"), [])
        self.assertEqual(self.p.recon_results(state="已忽略"), [])
        # 有来源的筛选正常生效
        self.assertEqual(len(self.p.recon_results(type="端口")), 2)
        self.assertEqual(len(self.p.recon_results(state="已入库")), 1)
        self.assertEqual(len(self.p.recon_results(keyword="443")), 1)


class TestSubdomainFindings(unittest.TestCase):
    """子域名发现合并进发现结果列表（子域名收集批次起为真数据）。"""

    def setUp(self) -> None:
        self.task = task_pb2.Task(id="t2", type="recon", target="example.com")
        self.generic = (
            task_pb2.Finding(
                id="g1", task_id="t2", project_id="p1", finding_type="subdomain",
                value="www.example.com", source_target="example.com",
                ingest_state="pending", found_at="2026-09-19T10:00:00Z",
            ),
        )
        self.p = ApiProvider(FakeClient(
            tasks=(self.task,), generic_findings=self.generic, stats=_stats()
        ))

    def test_merged_with_scan_results(self) -> None:
        rows = self.p.recon_results()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["value"], "www.example.com")
        self.assertEqual(row["type"], "子域名")
        self.assertEqual(row["state"], "待确认")
        self.assertEqual(row["source"], "example.com")
        self.assertEqual(row["task"], _task_title(self.task))

    def test_type_filter(self) -> None:
        self.assertEqual(len(self.p.recon_results(type="子域名")), 1)
        self.assertEqual(self.p.recon_results(type="端口"), [])
        self.assertEqual(len(self.p.recon_results(state="待确认")), 1)
        self.assertEqual(self.p.recon_results(state="已入库"), [])


class RecordingClient(FakeClient):
    """把数据层发出的请求截下来：下推批次用它证明"筛选真的进了请求"。"""

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self.task_requests: list[Any] = []
        self.asset_requests: list[Any] = []
        self.vuln_requests: list[Any] = []
        self.finding_requests: list[Any] = []
        self.scan_requests: list[Any] = []

    def _list_tasks(self, req):
        self.task_requests.append(req)
        return super()._list_tasks(req)

    def _list_assets(self, req):
        self.asset_requests.append(req)
        return super()._list_assets(req)

    def _list_vulns(self, req):
        self.vuln_requests.append(req)
        return super()._list_vulns(req)

    def _list_findings(self, req):
        self.scan_requests.append(req)
        return super()._list_findings(req)

    def _list_generic_findings(self, req):
        self.finding_requests.append(req)
        return super()._list_generic_findings(req)


class TestServerSidePushdown(unittest.TestCase):
    """筛选下推批次：筛选条件要真的写进请求，而不是取全量回来本地筛。

    一对多显示值（「等待中」）拆成多个代号请求；服务端表达不了的
    （任务关键词、探测类型）必须仍然留在本地。
    """

    def setUp(self) -> None:
        self.c = RecordingClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(
                _task("t1", status="pending", source="ai",
                      created="2026-09-18T12:00:00Z"),
                _task("t2", status="queued", source="ai",
                      created="2026-09-18T12:01:00Z"),
                _task("t3", status="running", source="ai",
                      created="2026-09-18T12:02:00Z"),
            ),
            assets=(_asset("a1"),),
            vulns=(_vuln := vuln_pb2.Vuln(
                id="v1", project_id="p1", title="注入", vuln_type="注入",
                severity="critical", status="discovered",
                found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                updated_at="2026-09-19T08:00:00Z",
            ),),
        )
        self.p = ApiProvider(self.c)

    def test_task_status_filter_splits_into_code_requests(self) -> None:
        with scoped_project("p1", "内网评估"):
            rows = self.p.tasks(status="等待中", type="端口扫描",
                                source="AI 助手")
        self.assertEqual(len(rows), 2)
        statuses = {req.status for req in self.c.task_requests}
        self.assertEqual(statuses, {"pending", "queued"},
                         "「等待中」必须两个代号各发一次，少一个就是漏数据")
        for req in self.c.task_requests:
            self.assertEqual(req.type, "port_scan")
            self.assertEqual(req.source, "ai")
            self.assertFalse(hasattr(req, "project_id"),
                             "P5：任务请求不再携带 project_id 选择器")

    def test_task_keyword_stays_local(self) -> None:
        """关键词两边口径不同（界面搜中文任务名），不许下推 —— 请求里必须为空。"""
        self.p.tasks(keyword="t1")
        for req in self.c.task_requests:
            self.assertEqual(req.keyword, "")
        self.assertEqual(len(self.p.tasks(keyword="t1")), 1)

    def test_recon_tasks_push_base_type_and_status(self) -> None:
        self.c.task_requests.clear()
        self.p.recon_tasks(status="运行中")
        types = {req.type for req in self.c.task_requests}
        self.assertEqual(types, {"recon", "port_scan"},
                         "探测页口径（只看探测类任务）也下推到服务端")
        self.assertEqual({req.status for req in self.c.task_requests}, {"running"})

    def test_recon_stats_count_via_server_total(self) -> None:
        """统计卡向服务端要计数（page_size=1 + total），不搬任务行。"""
        stats = {s["label"]: s["value"] for s in self.p.recon_stats()}
        self.assertEqual(stats["任务总数"], 3)
        self.assertEqual(stats["运行中"], 1)
        self.assertEqual(stats["已完成"], 0)
        for req in self.c.task_requests:
            self.assertEqual(req.page.page_size, 1,
                             "计数请求只要 1 行（拿 total），不该搬全量")
            self.assertIn(req.type, {"recon", "port_scan"})

    def test_assets_push_state_and_keyword(self) -> None:
        self.p.assets(status="活跃", keyword="10.1")
        req = self.c.asset_requests[-1]
        self.assertEqual(req.state, "open")
        self.assertEqual(req.keyword, "10.1")

    def test_vulns_push_severity_and_status(self) -> None:
        rows = self.p.vulns(severity="严重", status="新发现")
        self.assertEqual(len(rows), 1)
        req = self.c.vuln_requests[-1]
        self.assertEqual(req.severity, "critical")
        self.assertEqual(req.status, "discovered")

    def test_recon_results_push_finding_type_and_skip_sources(self) -> None:
        generic = task_pb2.Finding(
            id="g1", task_id="t1", project_id="p1", finding_type="subdomain",
            value="www.example.com", ingest_state="pending",
            found_at="2026-09-19T10:00:00Z",
        )
        self.c._generic_findings.append(generic)
        rows = self.p.recon_results(type="子域名")
        self.assertEqual([r["id"] for r in rows], ["g1"])
        self.assertEqual(self.c.finding_requests[-1].finding_type, "subdomain")
        self.assertEqual(self.c.scan_requests, [],
                         "筛「子域名」时端口来源（只会是「端口」）不该被取")
        # 反方向：筛「端口」时不取 findings
        self.c.finding_requests.clear()
        self.p.recon_results(type="端口")
        self.assertEqual(self.c.finding_requests, [])
        # 状态筛「待确认」：扫描结果只会是「已入库 / —」，端口源不用取
        self.c.scan_requests.clear()
        self.p.recon_results(state="待确认")
        self.assertEqual(self.c.scan_requests, [])

    def test_project_status_pushed(self) -> None:
        """项目列表的状态筛选也下推（一对一反查）。"""
        self.c2 = RecordingClient(
            projects=(_project("p1", "内网评估"), _project("p2", "旧项目", "archived")),
        )
        rows = ApiProvider(self.c2).projects(status="已归档")
        self.assertEqual([r["id"] for r in rows], ["p2"])
        self.assertEqual(self.c2.task_requests, [])


class TestFindingAssetLink(unittest.TestCase):
    """发现结果 ↔ 资产关联：已入库的结果要能指到台账里的那条资产。"""

    def setUp(self) -> None:
        self.task = task_pb2.Task(
            id="t1", type="port_scan", target="10.1.2.3", project_id="p1",
        )
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(self.task,),
            assets=(
                _asset("a1", host="10.1.2.3", port=80),
                _asset("a9", host="www.example.com", port=0, type_="子域名"),
            ),
            findings=(
                # 端口发现：后台自带 asset_id → 直接对上
                task_pb2.ScanResult(
                    id="f1", task_id="t1", project_id="p1", host="10.1.2.3",
                    port=80, state="open", scanned_at="2026-09-19T08:00:00Z",
                    target="10.1.2.3", asset_id="a1",
                ),
                # 入库对不上（老数据）：如实「—」，不猜
                task_pb2.ScanResult(
                    id="f2", task_id="t1", project_id="p1", host="10.1.2.3",
                    port=443, state="open", scanned_at="2026-09-19T08:00:00Z",
                    target="10.1.2.3", asset_id="",
                ),
            ),
            generic_findings=(
                # 已确认入库的子域名：按（项目, 值=主机名）对上台账
                task_pb2.Finding(
                    id="g1", task_id="t1", project_id="p1",
                    finding_type="subdomain", value="www.example.com",
                    ingest_state="ingested", found_at="2026-09-19T10:00:00Z",
                ),
                # 还没确认的子域名：没有资产，不猜
                task_pb2.Finding(
                    id="g2", task_id="t1", project_id="p1",
                    finding_type="subdomain", value="api.example.com",
                    ingest_state="pending", found_at="2026-09-19T10:01:00Z",
                ),
            ),
        ))

    def test_rows_carry_linked_asset(self) -> None:
        rows = {r["id"]: r for r in self.p.recon_results()}
        self.assertEqual(rows["f1"]["asset"], "10.1.2.3:80")
        self.assertEqual(rows["f1"]["asset_id"], "a1")
        self.assertEqual(rows["f2"]["asset"], "—")
        self.assertEqual(rows["f2"]["asset_id"], "")
        self.assertEqual(rows["g1"]["asset"], "www.example.com")
        self.assertEqual(rows["g1"]["asset_id"], "a9")
        self.assertEqual(rows["g2"]["asset"], "—")

    def test_asset_link_survives_ingest_state(self) -> None:
        """已入库但台账里找不到（被删等）：显示「—」，不编一个名字。"""
        fake = FakeClient(
            tasks=(self.task,),
            findings=(task_pb2.ScanResult(
                id="f1", task_id="t1", project_id="p1", host="10.1.2.3", port=80,
                state="open", scanned_at="2026-09-19T08:00:00Z",
                target="10.1.2.3", asset_id="幽灵资产",
            ),),
        )
        rows = ApiProvider(fake).recon_results()
        self.assertEqual(rows[0]["asset"], "—")
        self.assertEqual(rows[0]["asset_id"], "")


class TestAssetDetail(unittest.TestCase):
    """资产详情（关联批次起为真数据）：概览 / 端口 / 关联漏洞 / 变化记录。"""

    def setUp(self) -> None:
        self.task = task_pb2.Task(
            id="t1", type="port_scan", target="10.1.2.3", project_id="p1",
        )
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(self.task,),
            assets=(
                _asset("a1", host="10.1.2.3", port=80, source_task_id="t1"),
                _asset("a9", host="www.example.com", port=0, type_="子域名",
                       source_task_id="t1"),
            ),
            vulns=(
                vuln_pb2.Vuln(
                    id="v1", project_id="p1", title="弱口令", vuln_type="弱口令",
                    severity="high", status="discovered",
                    affected_asset="10.1.2.3:80",
                    found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                    updated_at="2026-09-19T08:00:00Z",
                ),
                # 受影响资产填的是别的写法：不算关联（不模糊猜）
                vuln_pb2.Vuln(
                    id="v2", project_id="p1", title="别的资产漏洞", vuln_type="注入",
                    severity="critical", status="discovered",
                    affected_asset="10.0.0.1",
                    found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                    updated_at="2026-09-19T08:00:00Z",
                ),
            ),
            changes=(
                asset_pb2.AssetChange(
                    id="c1", asset_id="a1", asset_name="10.1.2.3:80",
                    project_id="p1", change_type="added", before_value="",
                    after_value="open", source_task_id="t1",
                    changed_at="2026-09-19T08:00:00Z",
                ),
                asset_pb2.AssetChange(
                    id="c2", asset_id="a9", asset_name="www.example.com",
                    project_id="p1", change_type="added", before_value="",
                    after_value="open", source_task_id="t1",
                    changed_at="2026-09-19T09:00:00Z",
                ),
            ),
        ))

    def test_port_asset_detail(self) -> None:
        with scoped_project("p1", "内网评估"):
            detail = self.p.asset_detail("a1")
        self.assertIsNotNone(detail)
        a = detail["asset"]
        self.assertEqual(a["name"], "10.1.2.3:80")
        self.assertEqual(a["project"], "内网评估")
        self.assertEqual(a["source"], _task_title(self.task))
        self.assertEqual(a["source_task_id"], "t1")
        # 端口资产的"端口与服务" = 它自己；服务名后台没有字段 → 「—」
        self.assertEqual(len(detail["ports"]), 1)
        self.assertEqual(detail["ports"][0]["port"], "80")
        self.assertEqual(detail["ports"][0]["service"], "—")
        # 关联漏洞只认完全对得上的资产名
        self.assertEqual([v["id"] for v in detail["vulns"]], ["v1"])
        self.assertEqual(detail["vulns"][0]["severity"], "高危")
        # 变化记录按资产编号过滤
        self.assertEqual([c["type"] for c in detail["changes"]], ["首次发现"])

    def test_subdomain_asset_detail_has_no_ports(self) -> None:
        """子域名资产没有端口数据源：如实空，不是编一个 0 端口的假表。"""
        detail = self.p.asset_detail("a9")
        self.assertIsNotNone(detail)
        self.assertEqual(detail["ports"], [])
        self.assertEqual([c["asset"] if "asset" in c else c["type"]
                          for c in detail["changes"]], ["首次发现"])

    def test_missing_asset_returns_none(self) -> None:
        self.assertIsNone(self.p.asset_detail("不存在"))

    def test_unreachable_returns_none(self) -> None:
        p = ApiProvider(FakeClient(fail=True))
        self.assertIsNone(p.asset_detail("a1"))


class TestVulnDetail(unittest.TestCase):
    """漏洞详情（关联批次起为真数据）：此前走兜底会在详情页崩溃。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            assets=(
                _asset("a1", host="10.1.2.3", port=80),
                _asset("a9", host="www.example.com", port=0, type_="子域名"),
            ),
            vulns=(
                vuln_pb2.Vuln(
                    id="v1", project_id="p1", title="弱口令", vuln_type="弱口令",
                    severity="high", status="discovered",
                    affected_asset="10.1.2.3:80", description="改默认密码",
                    found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                    updated_at="2026-09-19T08:00:00Z",
                ),
                vuln_pb2.Vuln(
                    id="v2", project_id="p1", title="子域劫持", vuln_type="劫持",
                    severity="critical", status="discovered",
                    affected_asset="www.example.com",
                    found_at="2026-09-19T08:00:00Z", created_at="2026-09-19T08:00:00Z",
                    updated_at="2026-09-19T08:00:00Z",
                ),
            ),
        ))

    def test_detail_shape_and_translations(self) -> None:
        with scoped_project("p1", "内网评估"):
            detail = self.p.vuln_detail("v1")
        self.assertIsNotNone(detail)
        v = detail["vuln"]
        self.assertEqual(v["name"], "弱口令")
        self.assertEqual(v["severity"], "高危")
        self.assertEqual(v["status"], "新发现")
        self.assertEqual(v["project"], "内网评估")
        self.assertEqual(v["asset"], "10.1.2.3:80")
        # 登记时填的说明现在挂在 vuln 上（原「修复建议」页签随 C-35 删除，
        # 说明挪到「基本信息」的「漏洞描述」——**登记数据不能因此看不见**）
        self.assertEqual(v["description"], "改默认密码")

    def test_affected_assets_matched_by_exact_name(self) -> None:
        """「影响资产」只列完全对得上台账资产名的，不模糊猜。"""
        detail = self.p.vuln_detail("v2")
        self.assertEqual([a["id"] for a in detail["affected"]], ["a9"])
        # 子域名资产没有端口列值
        self.assertEqual(detail["affected"][0]["port"], "—")

    def test_unsourced_blocks_are_empty_not_fabricated(self) -> None:
        """证据空是"真的没有"（有 `evidence_ready` 作证），不是"功能没做"。

        证据自生命周期批次起是**真数据**（`GetVuln` 带回来）——
        所以这里同时断言 `evidence_ready`。
        （「复测记录」页签随 C-35 删除，不再有 `retest` 这一块；
        「验证记录」页签与它的 `verify` 取数于 2026-09-20 一并撤掉 ——
        那是"功能没做"，所以**这一块整个不返回**，而不是回一个空数组
        假装"真的没有"。）
        """
        detail = self.p.vuln_detail("v1")
        self.assertEqual(detail["evidence"], [])
        self.assertTrue(detail["evidence_ready"])
        self.assertNotIn("verify", detail)

    def test_evidence_and_allowed_next_are_real(self) -> None:
        """证据与"允许的下一步"都取自核心，翻成人话给界面照单展示。"""
        p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            vulns=(vuln_pb2.Vuln(
                id="v1", project_id="p1", title="布尔盲注", severity="high",
                status="evidence_ok"),),
            vuln_evidence={"v1": {
                "raw_request": "POST /api/v1/user/query HTTP/1.1",
                "raw_response": "HTTP/1.1 200 OK",
                "notes": "响应耗时 3.02s，与 SLEEP(3) 一致",
            }},
            vuln_allowed_next={"v1": ("confirmed", "false_pos")},
        ))
        detail = p.vuln_detail("v1")
        self.assertEqual([b["title"] for b in detail["evidence"]],
                         ["检测请求", "检测响应"])
        self.assertEqual(detail["evidence"][0]["text"], "POST /api/v1/user/query HTTP/1.1")
        self.assertEqual(detail["evidence_notes"], "响应耗时 3.02s，与 SLEEP(3) 一致")
        self.assertEqual(detail["vuln"]["status"], "待确认")
        # 代号也要带出去：界面提交流转时回传它，而界面不碰翻译表
        self.assertEqual(detail["vuln"]["status_code"], "evidence_ok")
        self.assertEqual(detail["allowed_next"], [
            {"code": "confirmed", "label": "已确认"},
            {"code": "false_pos", "label": "误报"},
        ])

    def test_evidence_blocks_skip_empty_halves(self) -> None:
        """只有一半证据时只列那一半 —— 空代码框比不显示更让人以为是取数坏了。"""
        p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            vulns=(vuln_pb2.Vuln(
                id="v1", project_id="p1", title="布尔盲注", severity="high",
                status="discovered"),),
            vuln_evidence={"v1": {"raw_request": "GET / HTTP/1.1"}},
        ))
        detail = p.vuln_detail("v1")
        self.assertEqual([b["title"] for b in detail["evidence"]], ["检测请求"])

    def test_missing_and_unreachable(self) -> None:
        self.assertIsNone(self.p.vuln_detail("不存在"))
        self.assertIsNone(ApiProvider(FakeClient(fail=True)).vuln_detail("v1"))


class TestCoverage(unittest.TestCase):
    """"覆盖 + 兜底"这个结构本身要成立：没接的仍然说"没做"。"""

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            stats=_stats(),
        ))

    def test_unimplemented_still_empty(self) -> None:
        # 通知的表还没建，必须仍然返回空 ——
        # 显示成"0 条通知"会让使用者以为查过了、真的没有
        self.assertEqual(self.p.notifications(), [])

    def test_vulns_now_covered(self) -> None:
        """漏洞手动录入批次起 vulns 已覆盖：不再走兜底（有真数据路径）。"""
        # FakeClient 没配漏洞时返回空列表；关键是它走的是 ListVulns 调用，
        # 配了漏洞就有行（见 TestVulnRows），而不是永远为空的兜底实现。
        self.assertEqual(self.p.vulns(), [])

    def test_assets_now_covered(self) -> None:
        """资产入库第一批起 assets 已覆盖：不再走兜底（有真数据路径）。"""
        # FakeClient 没配资产时返回空列表；关键是它走的是 ListAssets 调用，
        # 配了资产就有行（见 TestAssetRows），而不是永远为空的兜底实现。
        self.assertEqual(self.p.assets(), [])

    def test_specs_still_returned(self) -> None:
        """规格是产品定义，不是后端数据，接了核心也照常返回。

        漏了这条，界面上的下拉选项会凭空少一半。

        ⚠️ 数字是**故意的钉子**：2026-10-12 起 Agent / 通知两类按裁定从节点库删掉，
        **10 → 8**（此前 10 = 设计里定义的 10 类）。以后增删节点类型要一起改这里；
        "两张表互相对得上"那条不变量在 `tests/unit/test_workflow.py` 里。
        """
        self.assertEqual(len(self.p.node_types()), 8)
        # 「授权范围 / RoE 门禁」模块已整体删除（含 roe_pipeline /
        # audit_actions 规格），故不再断言 audit_actions()。

    def test_dashboard_reports_only_backed_blocks(self) -> None:
        """首页只返回**后台确实有数据来源**的块。

        ⚠️ 断言**表达意图、不写等值**：原来写的是
        `sorted(data["overview"]) == ["projects", "tasks"]` —— 每接一块
        （安全数据 / 趋势…）都得来改这里，而改的人多半直接把数字改掉、
        不去想"这块到底有没有来源"。改成"该有的必须在、没来源的必须不在"。
        """
        with scoped_project("p1", "内网评估"):
            data = self.p.dashboard()
        backed = sorted(data["overview"])
        # 有来源的三块必须在（「安全数据」于 2026-09-21 P0-A 批次接真）
        for key in ("projects", "security", "tasks"):
            self.assertIn(key, backed)
        # P2 removes cross-project trends from the normal workspace path.
        self.assertNotIn("trend", data)
        self.assertTrue(data["runtime"]["healthy"])
        # 最近活动（GetRecentEvents 批次起为真数据）
        self.assertEqual(data["recent_activities"], [])

    def test_dashboard_security_block_maps_four_fields(self) -> None:
        """首页「安全数据概览」四格与协议 `SecurityStats` 的四个字段**逐一对上**。

        回归背景（2026-09-21 P0-A）：这四格此前一直是「功能未完成开发」占位，
        而核心那四个字段早就定义好了、数据也在库里 —— 核心返回的是**空结构体（全 0）**，
        只是界面恰好不读它，所以**没有任何测试抓到过**。
        这条钉住"字段名 → 标签"的映射：错一个（比如严重与高危对调）在界面上
        看起来仍然"有四个数"，只是数不对。
        """
        p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            stats=_stats(security=(12, 5, 1, 3)),
        ))
        with scoped_project("p1", "内网评估"):
            cards = {
                c["label"]: c["value"]
                for c in p.dashboard()["overview"]["security"]
            }
        self.assertEqual(cards, {"资产总数": 12, "漏洞总数": 5, "严重": 1, "高危": 3})


class TestRecentActivities(unittest.TestCase):
    """首页「最近活动」：事件翻译成人话，最新在上。"""

    @staticmethod
    def _event(etype: str, *, task_id: str = "", payload: str = "",
               ts: str = "2026-09-19T12:00:00Z") -> Any:
        return event_pb2.Event(
            event_id=f"e-{etype}", type=etype, source="core", actor="user",
            task_id=task_id, timestamp_utc=ts, payload=payload,
        )

    def setUp(self) -> None:
        self.p = ApiProvider(FakeClient(
            projects=(_project("p1", "内网评估"),),
            tasks=(_task("t1", target="10.1.2.3"),),
            events=(
                self._event("task_status_changed", task_id="t1",
                            payload='{"status":"succeeded"}',
                            ts="2026-09-19T12:00:00Z"),
                self._event("project_created",
                            payload='{"name":"内网评估"}',
                            ts="2026-09-19T12:01:00Z"),
                self._event("vuln_created",
                            payload='{"title":"弱口令","severity":"high"}',
                            ts="2026-09-19T12:02:00Z"),
            ),
        ))

    def test_items_are_plain_language_newest_first(self) -> None:
        items = self.p.recent_activities()
        self.assertEqual([i["label"] for i in items],
                         ["登记漏洞", "新建项目", "任务状态变化"])
        self.assertIn("弱口令", items[0]["text"])
        self.assertIn("内网评估", items[1]["text"])
        # 任务事件带人话标题（类型 · 目标）与状态
        self.assertIn("端口扫描 · 10.1.2.3", items[2]["text"])
        self.assertIn("已完成", items[2]["text"])

    def test_unknown_event_type_passes_through(self) -> None:
        """认不得的事件类型原样显示代号，不猜、不吞。"""
        p = ApiProvider(FakeClient(events=(
            self._event("mystery_event", ts="2026-09-19T12:00:00Z"),
        )))
        items = p.recent_activities()
        self.assertEqual(items[0]["label"], "mystery_event")

    def test_unreachable_returns_empty(self) -> None:
        p = ApiProvider(FakeClient(fail=True))
        self.assertEqual(p.dashboard()["recent_activities"], [])


class TestExternalToolRows(unittest.TestCase):
    """外部工具台账（批次 A 起为真数据）：翻译、状态口径、本地筛选、掉线为空。"""

    @staticmethod
    def _tool(tid: str, name: str, kind: str = "nmap", command: str = "/usr/bin/nmap",
              enabled: bool = True, version: str = "7.94", detect_state: str = "ok",
              note: str = "") -> Any:
        return tools_pb2.ExternalTool(
            id=tid, name=name, kind=kind, command=command, enabled=enabled,
            version=version, detect_state=detect_state, note=note,
            updated_at="2026-09-19T08:00:00Z",
        )

    def test_rows_translate_and_disabled_overrides_detect(self) -> None:
        p = ApiProvider(FakeClient(external_tools=(
            self._tool("t1", "nmap"),
            self._tool("t2", "subfinder", kind="subfinder",
                       command="/opt/subfinder", version="", detect_state=""),
            self._tool("t3", "httpx", kind="httpx", command="/opt/httpx",
                       enabled=False, detect_state="ok"),
        )))
        rows = p.external_tools()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["status"], "正常")
        self.assertEqual(rows[0]["version"], "7.94")
        self.assertEqual(rows[0]["command"], "/usr/bin/nmap")
        # 从未检测过：状态「未检测」，版本如实「—」
        self.assertEqual(rows[1]["status"], "未检测")
        self.assertEqual(rows[1]["version"], "—")
        # 已禁用盖过检测状态：即使检测过是正常，也显示「已禁用」
        self.assertEqual(rows[2]["status"], "已禁用")

    def test_keyword_searches_name_and_command(self) -> None:
        p = ApiProvider(FakeClient(external_tools=(
            self._tool("t1", "nmap", command="/usr/bin/nmap"),
            self._tool("t2", "subfinder", kind="subfinder", command="/opt/sf"),
        )))
        self.assertEqual(len(p.external_tools(keyword="/opt")), 1)
        self.assertEqual(len(p.external_tools(keyword="NM")), 1, "关键词不区分大小写")
        self.assertEqual(len(p.external_tools(keyword="不存在")), 0)

    def test_status_filter_local(self) -> None:
        p = ApiProvider(FakeClient(external_tools=(
            self._tool("t1", "a", detect_state="ok"),
            self._tool("t2", "b", detect_state="not_installed", version=""),
        )))
        rows = p.external_tools(status="未安装")
        self.assertEqual([r["name"] for r in rows], ["b"])

    def test_unreachable_returns_empty_not_fake(self) -> None:
        p = ApiProvider(FakeClient(fail=True))
        self.assertEqual(p.external_tools(), [])
        self.assertIn("连不上", p.last_error)


class TestExternalToolCapabilities(unittest.TestCase):
    """外部工具进「新建探测任务」的能力清单（批次 B）：已登记且启用才出现。"""

    def _tool(self, tid, name, kind, enabled=True, detect_state="ok"):
        return tools_pb2.ExternalTool(
            id=tid, name=name, kind=kind, command=f"/opt/{name}",
            enabled=enabled, version="1.0", detect_state=detect_state,
        )

    def test_enabled_external_tools_appear_with_ports_rules(self) -> None:
        p = ApiProvider(FakeClient(external_tools=(
            self._tool("t1", "nmap", "nmap"),
            self._tool("t2", "subfinder", "subfinder"),
            self._tool("t3", "httpx", "httpx"),
        )))
        caps = {c["name"]: c for c in p.recon_capabilities()}
        # 内置能力照旧在
        self.assertIn("端口", caps)
        # 外部工具按「外部 <名字>」出现，tool 是登记 id
        self.assertIn("外部 nmap", caps)
        self.assertEqual(caps["外部 nmap"]["tool"], "t1")
        self.assertEqual(caps["外部 nmap"]["type_code"], "port_scan")
        self.assertEqual(caps["外部 nmap"]["ports_mode"], "required")
        self.assertEqual(caps["外部 subfinder"]["ports_mode"], "none")
        self.assertEqual(caps["外部 httpx"]["ports_mode"], "optional")
        self.assertEqual(caps["外部 subfinder"]["type_code"], "recon")
        for name in ("外部 nmap", "外部 subfinder", "外部 httpx"):
            self.assertTrue(caps[name]["enabled"])

    def test_disabled_external_tool_hidden(self) -> None:
        p = ApiProvider(FakeClient(external_tools=(
            self._tool("t1", "nmap", "nmap", enabled=False, detect_state="ok"),
        )))
        names = [c["name"] for c in p.recon_capabilities()]
        self.assertNotIn("外部 nmap", names, "已禁用的工具不该出现在表单里")
        self.assertIn("端口", names)

    def test_offline_shows_builtin_only(self) -> None:
        p = ApiProvider(FakeClient(fail=True))
        names = [c["name"] for c in p.recon_capabilities()]
        self.assertIn("端口", names)
        self.assertFalse([n for n in names if n.startswith("外部 ")])


class TestExternalToolTaskRowNaming(unittest.TestCase):
    """外部工具任务的类型列要显示人话，不能把内部编号（t-xxxx）露给使用者。"""

    def test_task_row_uses_external_display_name(self) -> None:
        p = ApiProvider(FakeClient(
            projects=(_project("p1", "外网评估"),),
            tasks=(_task("k1", type_="recon", tool="t-abc12345",
                         target="example.com"),),
            external_tools=(tools_pb2.ExternalTool(
                id="t-abc12345", name="subfinder", kind="subfinder",
                command="/opt/subfinder", enabled=True,
            ),),
        ))
        rows = p.tasks()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "外部 subfinder")
        self.assertEqual(rows[0]["name"], "外部 subfinder · example.com")


class TestExternalToolDisplayAfterRemoval(unittest.TestCase):
    """登记被移除之后：显示名表里查不到那个 id，但**绝不能把 t-xxxx 露出来**。

    场景是真的会发生：任务建完之后使用者把外部工具移除了（验收脚本自己就这么干），
    任务行上的 `tool` 仍指向那条已不存在的登记。
    """

    def tearDown(self) -> None:
        set_external_tool_names({})

    def test_removed_tool_degrades_to_human_text(self) -> None:
        set_external_tool_names({})  # 表里没有 = 已移除 / 这次没刷新成功
        self.assertEqual(_tool_display("t-abc12345"), "外部工具（登记信息不可用）")
        self.assertEqual(
            _tool_display("t-abc12345", static_table=True),
            "外部工具（登记信息不可用）",
        )

    def test_registered_tool_still_translates(self) -> None:
        set_external_tool_names({"t-abc12345": "外部 subfinder"})
        self.assertEqual(_tool_display("t-abc12345"), "外部 subfinder")

    def test_builtin_codes_unchanged(self) -> None:
        """内置工具的显示必须一字未变 —— 否则就是无谓改界面（会破坏截图基线）。"""
        set_external_tool_names({})
        self.assertEqual(_tool_display("内置 portscan"), "内置 portscan")
        self.assertEqual(
            _tool_display("内置 portscan", static_table=True), "端口扫描（内置）"
        )
        self.assertEqual(_tool_display(""), "")

    def test_task_list_falls_back_to_type_name(self) -> None:
        """任务列表：登记没了 → 退回任务类型名。

        与详情页「执行工具」的口径一致：**认不得的代号一律退成人话，不露编号**。
        """
        p = ApiProvider(FakeClient(
            projects=(_project("p1", "外网评估"),),
            tasks=(_task("k1", type_="recon", tool="t-abc12345",
                         target="example.com"),),
            external_tools=(),  # 登记已被移除
        ))
        rows = p.tasks()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["type"], "信息探测")
        self.assertNotIn("t-abc12345", rows[0]["name"])


# ---------------------------------------------------------------------------
# AI 助手（对话账本 + 流式对话）—— 界面接入批，2026-09-27
# ---------------------------------------------------------------------------

#: 相对"现在"生成时间戳 —— 与 Go 侧测试同一纪律：**绝不硬编码未来日期**
#:（同一类日期漂移缺陷不再犯第二遍）。
_NOW = datetime.now(timezone.utc).isoformat()
_OLD = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()


def _ai_session(sid: str, *, title: str = "", updated: str = _NOW,
                tokens: int = 0, model: str = "", project_id: str = "") -> Any:
    return ai_pb2.AISession(
        id=sid, title=title, model=model, token_used=tokens, project_id=project_id,
        created_at=updated, updated_at=updated,
    )


def _ai_message(role: str, text: str, *, tool_calls: str = "",
                content_ref: str = "", created: str = _NOW) -> Any:
    return ai_pb2.AIMessage(
        id=f"m-{role}-{abs(hash(text)) % 10000}", session_id="s1", role=role,
        content=text, content_ref=content_ref, tool_calls=tool_calls,
        created_at=created,
    )


class TestAIChatSessions(unittest.TestCase):
    def test_sessions_map_fields_and_day_group(self) -> None:
        """会话列表：核心字段照搬；时间分组按 updated_at 现算（今天/更早）。"""
        p = ApiProvider(FakeClient(ai_sessions=(
            _ai_session("s1", title="真对话", tokens=35, project_id="p1"),
            _ai_session("s2", updated=_OLD),  # 无标题 → 未命名会话
        )))
        rows = p.chat_sessions()
        self.assertEqual(len(rows), 2)
        first = rows[0]
        self.assertEqual(first["id"], "s1")
        self.assertEqual(first["title"], "真对话")
        self.assertEqual(first["tokens"], 35)
        self.assertEqual(first["project_id"], "p1")
        self.assertEqual(first["group"], "今天")
        self.assertEqual(rows[1]["title"], "未命名会话")
        self.assertEqual(rows[1]["group"], "更早")
        # 分组过滤：侧栏点"今天"只该看到今天那场
        self.assertEqual([r["id"] for r in p.chat_sessions(group="今天")], ["s1"])

    def test_chat_session_finds_by_id(self) -> None:
        p = ApiProvider(FakeClient(ai_sessions=(_ai_session("s1", title="真对话"),)))
        self.assertEqual(p.chat_session("s1")["title"], "真对话")
        self.assertIsNone(p.chat_session("s-none"))
        self.assertIsNone(p.chat_session(""))

    def test_capability_context_maps_real_permissions(self) -> None:
        context = ai_pb2.AICapabilityContext(
            session_id="s1", project_id="p1", project_name="内网评估",
            project_status="archived", project_found=True,
            project_archived=True, ai_available=False, ai_state="stopped",
            capabilities=[
                ai_pb2.AICapability(
                    capability_id="project.data.read", tool_name="project_data_read",
                    display_name="读取项目数据", kind="read", requires_project=True,
                ),
                ai_pb2.AICapability(
                    capability_id="knowledge.search", tool_name="knowledge_search",
                    display_name="检索知识库", kind="read",
                ),
            ],
            agent_total=3, agent_direct_runnable=1,
            agent_requires_confirmation=1, agent_unavailable=1,
            notes=["项目已归档：只开放只读能力"],
        )
        row = ApiProvider(FakeClient(ai_capability_context=context)) \
            .chat_capability_context("s1")
        self.assertEqual(row["project_name"], "内网评估")
        self.assertEqual(row["project_status"], "已归档")
        self.assertTrue(row["project_archived"])
        self.assertFalse(row["ai_available"])
        self.assertEqual(
            [cap["capability_id"] for cap in row["capabilities"]],
            ["project.data.read", "knowledge.search"],
        )
        self.assertEqual(
            (row["agent_total"], row["agent_direct_runnable"],
             row["agent_requires_confirmation"], row["agent_unavailable"]),
            (3, 1, 1, 1),
        )
        self.assertEqual(row["notes"], ["项目已归档：只开放只读能力"])


class TestAIChatMessages(unittest.TestCase):
    def test_messages_map_roles_tool_calls_and_ref(self) -> None:
        """消息映射：角色照搬、tool_calls JSON 拆开、正文外置如实标注。"""
        tool_calls = json.dumps([
            {"id": "c1", "name": "portscan", "arguments": "{}",
             "task_id": "t-1", "status": "已完成", "summary": "开放 80/443"},
        ], ensure_ascii=False)
        p = ApiProvider(FakeClient(ai_messages=(
            _ai_message("user", "扫一下 10.1.2.3"),
            _ai_message("assistant", "扫完了。", tool_calls=tool_calls),
            _ai_message("assistant", "", content_ref="ai_attachments/x.txt"),
            _ai_message("tool", "工具结果回填"),
        )))
        rows = p.chat_messages("s1")
        self.assertEqual(rows[0]["role"], "user")
        self.assertEqual(rows[1]["tool_calls"][0]["name"], "portscan")
        self.assertEqual(rows[1]["tool_calls"][0]["task_id"], "t-1")
        self.assertIn("外置", rows[2]["text"])
        # tool 角色不是 AI 的话 —— 按系统提示行呈现，不冒充对话气泡
        self.assertEqual(rows[3]["role"], "system")

    def test_bad_tool_calls_json_is_honestly_empty(self) -> None:
        p = ApiProvider(FakeClient(ai_messages=(
            _ai_message("assistant", "好", tool_calls="不是json"),
        )))
        self.assertEqual(p.chat_messages("s1")[0]["tool_calls"], [])

    def test_legacy_huge_tool_summary_is_capped_for_display(self) -> None:
        """旧会话落库的大工具摘要不能原样进界面 / 导出，否则重开会话会卡。"""
        huge = "x" * 50000
        tool_calls = json.dumps([
            {"id": "c1", "name": "portscan", "arguments": huge,
             "task_id": "t-1", "status": "已完成", "summary": huge},
        ])
        p = ApiProvider(FakeClient(ai_messages=(
            _ai_message("assistant", "扫完了。", tool_calls=tool_calls),
        )))
        call = p.chat_messages("s1")[0]["tool_calls"][0]
        self.assertEqual(call["task_id"], "t-1")
        self.assertLess(len(call["summary"]), 2100)
        self.assertLess(len(call["arguments"]), 2100)
        self.assertIn("已截断", call["summary"])
        self.assertIn("任务中心", call["summary"])

    def test_long_conversation_loads_latest_page(self) -> None:
        """超过一页时重开会话应看到最近消息，而不是最早 200 条。"""
        messages = tuple(
            _ai_message("user", f"m{i}") for i in range(250))
        p = ApiProvider(FakeClient(ai_messages=messages))
        rows = p.chat_messages("s1")
        self.assertEqual(len(rows), 200)
        self.assertEqual(rows[0]["text"], "m50")
        self.assertEqual(rows[-1]["text"], "m249")


class TestAIChatSend(unittest.TestCase):
    def _send(self, client: FakeClient) -> tuple[list, list, dict]:
        chunks: list[str] = []
        notes: list[dict] = []
        outcome = ApiProvider(client).chat_send(
            "s1", "你好", on_chunk=chunks.append, on_note=notes.append)
        return chunks, notes, outcome

    def test_send_folds_stream_events(self) -> None:
        """增量 → on_chunk；工具过程 → on_note；done 汇总成终态。"""
        events = (
            ai_pb2.ChatEvent(message_id="m2", delta="你"),
            ai_pb2.ChatEvent(message_id="m2", delta="好"),
            ai_pb2.ChatEvent(message_id="m2", tool_call=ai_pb2.ChatToolCall(
                id="c1", name="portscan", arguments="{}")),
            ai_pb2.ChatEvent(message_id="m2", tool_result=ai_pb2.ChatToolCall(
                id="c1", name="portscan", task_id="t-1", status="已完成",
                summary="开放 80/443", capability_id="workflow.draft.create",
                data_json='{"workflow_id": "wf-1", "status": "draft"}')),
            ai_pb2.ChatEvent(message_id="m2", done=ai_pb2.ChatDone(
                finish_reason="stop", prompt_tokens=232,
                completion_tokens=35, estimated=False)),
        )
        chunks, notes, outcome = self._send(FakeClient(chat_events=events))
        self.assertEqual(chunks, ["你", "好"])
        self.assertEqual([n["kind"] for n in notes], ["tool_call", "tool_result"])
        self.assertEqual(outcome["finish_reason"], "stop")
        self.assertEqual((outcome["prompt_tokens"], outcome["completion_tokens"]), (232, 35))
        self.assertFalse(outcome["estimated"])
        self.assertEqual(outcome["tool_calls"][0]["task_id"], "t-1")
        self.assertEqual(notes[1]["capability_id"], "workflow.draft.create")
        self.assertEqual(notes[1]["data"]["workflow_id"], "wf-1")

    def test_send_error_event_returns_error_dict(self) -> None:
        """业务失败走带"想做什么"的错误事件，不抛异常 —— 界面照单全显。"""
        events = (
            ai_pb2.ChatEvent(message_id="m2", delta="这轮"),
            ai_pb2.ChatEvent(message_id="m2", error=ai_pb2.ChatError(
                code="AI_CHAT_FAILED", message="连接模型服务超时",
                what_i_was_doing="调用模型回答这轮问题")),
        )
        chunks, _notes, outcome = self._send(FakeClient(chat_events=events))
        self.assertEqual(chunks, ["这轮"])
        self.assertEqual(outcome["error"]["code"], "AI_CHAT_FAILED")
        self.assertEqual(outcome["error"]["what_i_was_doing"], "调用模型回答这轮问题")

    def test_send_midstream_break_raises_core_unavailable(self) -> None:
        """流中途断了必须抛 CoreUnavailable —— 界面要能如实说"中断"，不能装正常结束。"""
        import grpc

        class _Broken:
            def __init__(self) -> None:
                self._n = 0

            def __iter__(self):
                return self

            def __next__(self) -> Any:
                self._n += 1
                if self._n > 1:
                    raise grpc.RpcError("stream broken")
                return ai_pb2.ChatEvent(message_id="m2", delta=" partial")

        client = FakeClient()
        client._chat_events = []
        provider = ApiProvider(client)

        def _watch(method, request):  # noqa: ARG001
            return _Broken()

        client.watch = _watch
        with self.assertRaises(CoreUnavailable):
            provider.chat_send("s1", "你好", on_chunk=lambda _d: None,
                               on_note=lambda _n: None)

    def test_send_stream_without_done_is_protocol_failure(self) -> None:
        """没有终态就收线 = 协议故障，如实报错 —— 不当成"回复完了"。"""
        events = (ai_pb2.ChatEvent(message_id="m2", delta="半截"),)
        client = FakeClient()
        client._chat_events = list(events)
        with self.assertRaises(CoreUnavailable):
            ApiProvider(client).chat_send("s1", "你好",
                                          on_chunk=lambda _d: None,
                                          on_note=lambda _n: None)


class TestAIChatWritePaths(unittest.TestCase):
    def test_create_rename_delete_roundtrip(self) -> None:
        p = ApiProvider(FakeClient())
        with scoped_project("p1", "内网评估"):
            created = p.chat_create_session("第一场真对话")
        self.assertEqual(created["id"], "s-new")
        self.assertEqual(created["title"], "第一场真对话")
        self.assertEqual(created["project_id"], "p1")
        self.assertEqual(p.chat_rename_session("s1", "新名")["title"], "新名")
        self.assertEqual(p.chat_delete_session("s1")["deleted_messages"], 3)

    def test_chat_service_does_not_select_project_in_request(self) -> None:
        """P5：服务层不再向请求里塞 project_id —— 项目只由核心作用域决定。"""
        class _Provider:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def chat_create_session(self, title: str = "") -> dict[str, Any]:
                self.calls.append((title, ""))
                return {"id": "s1", "title": title, "project_id": "p-current"}

        provider = _Provider()
        with scoped_project("p-current", "当前项目"):
            ChatService(provider).create_session("新对话")
        self.assertEqual(provider.calls, [("新对话", "")])


class TestReports(unittest.TestCase):
    """报告（2026-10-01 报告批次）：台账 / 生成 / 校验三条取数路。

    ⚠️ 真落盘与签名在核心，这里只验**形状与翻译**（时间翻本地、格式与
    校验结论翻人话、认不得的原样透出）—— 真文件链路由 Go 竖切与端到端覆盖。
    """

    @staticmethod
    def _record(rid: str = "r1", fmt: str = "pdf", origin: str = "ui") -> Any:
        return report_pb2.ReportRecord(
            id=rid, project_id="p1", title="渗透测试报告", format=fmt,
            file_path="/tmp/报告.pdf", file_sha256="a" * 64, file_hmac="b" * 64,
            chain_seq=42, created_at="2026-10-01T02:00:00Z", origin=origin,
        )

    def test_reports_are_scoped_to_current_project(self) -> None:
        client = FakeClient(reports=(self._record(),))
        p = ApiProvider(client)
        with scoped_project("p1", "内网评估"):
            self.assertEqual(len(p.reports()), 1)
        with scoped_project("p2", "外网评估"):
            self.assertEqual(p.reports(), [])

    def test_report_view_translates_format_and_time(self) -> None:
        p = ApiProvider(FakeClient(reports=(self._record(),)))
        row = p.reports()[0]
        self.assertEqual(row["format"], "PDF")           # 代号 → 显示名
        self.assertEqual(row["format_code"], "pdf")      # 代号原样留着（写路径要用）
        self.assertEqual(row["chain_seq"], 42)
        self.assertNotEqual(row["created"], "2026-10-01T02:00:00Z")  # 翻成本地时间
        # 台账里不存校验结论 → 列表里如实是「尚未校验」，不是"通过"
        self.assertEqual(row["verify_status"], "")
        self.assertEqual(row["verify_text"], "尚未校验")
        self.assertEqual(row["origin"], "ui")
        self.assertEqual(row["origin_text"], "界面导出")

    def test_ai_origin_is_visible_and_not_guessed(self) -> None:
        p = ApiProvider(FakeClient(reports=(self._record(origin="ai"),)))
        row = p.reports()[0]
        self.assertEqual(row["origin"], "ai")
        self.assertEqual(row["origin_text"], "AI 生成")

    def test_unknown_format_is_passed_through_not_guessed(self) -> None:
        """认不得的代号**原样透出** —— 猜错比显示代号更糟（与其它映射同一原则）。"""
        p = ApiProvider(FakeClient(reports=(self._record(fmt="rtf"),)))
        self.assertEqual(p.reports()[0]["format"], "rtf")

    def test_project_detail_exposes_reports_with_ready_flag(self) -> None:
        """项目详情带 `reports` 与 `reports_ready` —— 界面据此把"空"说成
        「这个项目还没出过报告」，而不是「功能未完成开发」。"""
        client = FakeClient(
            projects=(_project("p1", "报告项目"),), stats=_stats(),
            reports=(self._record(),),
        )
        detail = ApiProvider(client).project_detail("p1")
        self.assertIsNotNone(detail)
        self.assertEqual(len(detail["reports"]), 1)
        self.assertTrue(detail["reports_ready"])

    def test_generate_returns_the_stored_record(self) -> None:
        p = ApiProvider(FakeClient())
        with scoped_project("p1", "内网评估"):
            rec = p.report_generate(
                title="渗透测试报告", fmt="pdf",
                file_path="/tmp/报告.pdf", content={"blocks": [{"kind": "para", "text": "x"}]},
            )
        self.assertEqual(rec["format"], "PDF")
        self.assertEqual(rec["chain_seq"], 7)

    def test_verify_translates_four_states(self) -> None:
        client = FakeClient(reports=(self._record(),))
        result = ApiProvider(client).report_verify("r1")
        self.assertEqual(result["verify_status"], "ok")
        self.assertEqual(result["verify_text"], "完整（未被改动）")
        # 四态都要有人话 —— 缺哪个都会在界面上露出英文代号
        self.assertEqual(
            {_mapping.REPORT_VERIFY_STATUS[k]
             for k in ("ok", "file_missing", "hash_mismatch", "hmac_mismatch")},
            {"完整（未被改动）", "文件不存在", "内容已被改动",
             "签名不符（不是本平台签发的原版）"},
        )

    def test_verify_unknown_report_raises(self) -> None:
        with self.assertRaises(CoreUnavailable):
            ApiProvider(FakeClient()).report_verify("no-such-id")


class TestAssetTypeOptions(unittest.TestCase):
    """资产类型的两处声明必须相容（2026-10-02 资产类型扩采集第一批）。"""

    def test_every_producible_type_is_selectable(self) -> None:
        """能产出的类型必须都能在筛选里选到 —— 否则筛了必然是一张空表。

        两处声明各有分工：`_REAL_ASSET_TYPES` 决定"哪些类型真的会出现"（放行判据），
        `specs.assets.ASSET_TYPES` 决定"筛选里给哪些选项"。两者分家就会造出一个
        **看起来能筛、筛了必然为空**的假选项 —— 正是本项目最防的那种形态。
        """
        from app.infrastructure.providers.api_provider import _REAL_ASSET_TYPES
        from app.infrastructure.providers.specs.assets import ASSET_TYPES

        missing = sorted(_REAL_ASSET_TYPES - set(ASSET_TYPES))
        self.assertFalse(missing, f"这些类型能产出、却不在筛选选项里：{missing}")

    def test_core_asset_type_constants_are_all_selectable(self) -> None:
        """核心声明的资产类型常量，一个都不能漏在界面筛选之外（2026-10-08 证书批）。

        ⚠️ 为什么必须跨语言：`_REAL_ASSET_TYPES` 是界面侧的**镜像**，核心才是
        产出的那一端。核心加了新类型、界面忘了同步 → 那个类型**筛不出来**
        （选了返回空），而列表里其实有它 —— 正是本项目最防的"假选项 / 假空表"。
        加「证书」时就是这个场景（批② 加「服务」还会再来一次）。
        """
        import re
        from pathlib import Path

        from app.infrastructure.providers.api_provider import _REAL_ASSET_TYPES

        root = Path(__file__).resolve().parents[2]  # tests/unit/x.py → 仓库根
        values: set[str] = set()
        for path in (root / "core/internal/storage").glob("*.go"):
            if path.name.endswith("_test.go"):
                continue
            values |= set(re.findall(
                r'AssetType[A-Za-z]+\s*=\s*"([^"]+)"', path.read_text(encoding="utf-8")))
        # 正则没抓到 = 核心的写法变了（改这条断言，别让它变成空转）
        self.assertTrue(values, "没能从核心解析出任何 AssetType 常量 —— 扫法要跟着改")
        missing = sorted(values - _REAL_ASSET_TYPES)
        self.assertFalse(missing, f"核心能产出的类型、界面却筛不了：{missing}")

        # ⚠️ 如实划界：只查**常量**声明的类型。「端口」在核心是 SQL 字面量
        #    （`assets.go` 的 `VALUES (?, ?, ?, ?, '端口', ...)`），扫不到 ——
        #    它由 `_REAL_ASSET_TYPES` 与端到端里的端口资产腿覆盖。这处不一致
        #    已登记在 `待办与未接入.md`，**别在这里顺手改核心**。


class TestWorkflowDraftLink(unittest.TestCase):
    """AI 生成草稿的链路失败翻译（2026-10-11 真机缺陷钉子）。

    真机实况：核心连着、AI 也配了，弹窗却报"核心没连上"—— 病根是调用没带
    长超时（默认 2 秒 < 模型生成几十秒），超时又被守卫吞成统一兜底话。
    这里钉两件事：**超时必须带上**，失败必须**点名原因**（超时 / 旧核心 /
    真没连上是三件事，不许混成一句）。
    """

    @staticmethod
    def _provider(call: Any) -> ApiProvider:
        client = SimpleNamespace(
            workflow=SimpleNamespace(DraftWorkflow=object()),
            call=call,
        )
        return ApiProvider(client)

    @staticmethod
    def _ok_response() -> Any:
        return workflow_pb2.DraftWorkflowResponse(
            definition='{"nodes": []}', name="端口扫描", notes="假设目标是内网",
            attempts=1, report=workflow_pb2.ValidationReport(ok=True),
        )

    def test_draft_call_carries_long_timeout(self) -> None:
        """生成调用必须带 DRAFT_TIMEOUT_SECONDS：界面要比核心（最坏两轮≈180s）
        **更晚**超时，才拿得到核心自己的人话错误。"""
        seen: dict[str, Any] = {}

        def call(method: Any, request: Any, *, timeout: float | None = None) -> Any:
            seen["timeout"] = timeout
            return self._ok_response()

        out = self._provider(call).workflow_draft("对目标做端口扫描")
        self.assertTrue(out["ok"])
        self.assertEqual(seen["timeout"], ApiProvider.DRAFT_TIMEOUT_SECONDS)
        self.assertGreaterEqual(
            ApiProvider.DRAFT_TIMEOUT_SECONDS, 200,
            "核心侧 draftAskTimeout=90s、没过校验还会重试一轮（≈180s）——"
            "界面超时必须大于它，否则又是界面先掐、报不出原因")

    def test_deadline_is_reported_as_model_slow_not_core_down(self) -> None:
        """超时 ≠ 没连上：对着一台连得好好的核心说"核心没连上"，
        使用者会去查连接，越查越糊涂（真机实证）。"""
        def call(method: Any, request: Any, *, timeout: float | None = None) -> Any:
            raise CoreUnavailable("调用核心失败：Deadline Exceeded")

        out = self._provider(call).workflow_draft("对目标做端口扫描")
        self.assertFalse(out["ok"])
        self.assertIn("超时", out["message"])
        self.assertNotIn("核心没连上", out["message"])

    def test_old_core_unknown_method_asks_restart(self) -> None:
        """旧核心不认识新接口（unknown method）→ 说清"重启应用"，
        不是"没连上"也不是"超时"。"""
        def call(method: Any, request: Any, *, timeout: float | None = None) -> Any:
            raise CoreUnavailable(
                "调用核心失败：unknown method DraftWorkflow for service sagept.core.v1.Workflow")

        out = self._provider(call).workflow_draft("对目标做端口扫描")
        self.assertFalse(out["ok"])
        self.assertIn("重启应用", out["message"])
        self.assertNotIn("核心没连上", out["message"])

    def test_connect_failure_still_says_core_down(self) -> None:
        """真连不上时保留"核心没连上"口径（这句本身没错，错在以偏概全）。"""
        def call(method: Any, request: Any, *, timeout: float | None = None) -> Any:
            raise CoreUnavailable(
                "调用核心失败：failed to connect to all addresses; "
                "last error: connection refused")

        out = self._provider(call).workflow_draft("对目标做端口扫描")
        self.assertFalse(out["ok"])
        self.assertIn("核心没连上", out["message"])

    def test_unknown_link_failure_carries_the_reason(self) -> None:
        """认不得的链路错误原样带回原因 —— 不许吞成一句假话。"""
        msg = _draft_link_message(CoreUnavailable("调用核心失败：某怪错误 xyz"))
        self.assertIn("某怪错误 xyz", msg)

    def test_channel_not_built_maps_to_core_down(self) -> None:
        self.assertIn("核心没连上", _draft_link_message(CoreUnavailable("通道尚未建立")))


class TestWorkflowNodeView(unittest.TestCase):
    """节点视图（画布数据源）的宽度往返（2026-10-12 拖宽持久化批）。"""

    def test_width_rides_through_and_unset_is_none(self) -> None:
        from app.infrastructure.providers.api_provider import _workflow_node_view

        with_w = _workflow_node_view(workflow_pb2.WorkflowNode(
            id="n1", type="tool", title="工具", width=320))
        self.assertEqual(with_w["width"], 320, "拖过的宽度原样带给画布")
        without = _workflow_node_view(workflow_pb2.WorkflowNode(
            id="n2", type="tool", title="工具"))
        self.assertIsNone(without["width"], "没拖过 = None（界面按内容自适应宽）")
        zero = _workflow_node_view(workflow_pb2.WorkflowNode(
            id="n3", type="tool", title="工具", width=0))
        self.assertIsNone(zero["width"], "0 是'没设过'不是'宽为 0'")


if __name__ == "__main__":
    unittest.main()
