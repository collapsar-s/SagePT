"""接了 Go 核心之后的数据源。

## 它只做"有把握"的那部分，其余照旧说"没做"

本批次（P0-2 定案）只接**三样**：首页统计数字、项目列表、任务列表。
其余一律继续沿用"未连接"的空值语义 —— **不是偷懒，是后台真的还没有那张表**。
这一点很关键：把"没做"显示成"没有数据"，使用者会去做无用的排查。

因此本类的结构是「**覆盖 + 兜底**」：

    自己实现 = 后台确实能提供的那几个方法
    其余全部 = 原样转给 NotConnectedProvider（规格照常返回、业务数据返回空）

## 与后台的"翻译边界"

后台给的是英文枚举、UTC 时间、以及各种 id；界面要的是中文状态、本地时间、项目名。
所有转换集中在 `app/infrastructure/rpc/mapping.py`，本文件只负责"搬"。

## 取全量 + 服务端筛选下推（本批次的取舍）

界面是**一次取全、自己翻页**的结构（`components/table_page.py` 内部切片），
所以这里按游标把结果翻完再返回，而不是只取第一页。

筛选则分两类，**判据是"服务端能不能精确表达界面那个筛选项"**：

    能表达 → 下推（把条件写进请求，服务端 SQL 只返回匹配行）
    不能  → 留在本地（取回后按显示值筛，不能让服务端猜）

能下推的：项目（名→id）、资产状态、漏洞严重级/状态、任务类型/来源
（一对一反查表 `mapping.BACKEND_*`）、任务状态（一对多，按代号逐个
请求再合并 `mapping.TASK_STATUS_CODES`）、发现类型、资产变化类型。

必须留本地的：

    · 任务关键词 —— 界面搜索框搜的是"任务名称（含中文类型名）、编号、
      工具、目标"，服务端只认 type 代号 / tool / target / id，
      两边口径不同，下推会**悄悄少给结果**；
    · 探测页的「探测类型」筛选 —— 按工具名映射显示（RECON_TYPE_BY_TOOL），
      服务端没有按 tool 筛的字段；
    · 资产 / 漏洞 / 发现结果的「类型」和资产台账的「风险」——
      服务端请求里没有这些字段，选了后端没有的类型要如实返回空；
    · 发现结果的「入库状态」—— 服务端无此筛选字段。

另外两个纯省流量的语义优化（不改变结果）：筛选「待确认 / 已忽略」时
端口来源（永远「已入库」）根本不用取；筛选某个非端口类型时
端口来源同理，反之筛「端口」时 findings 源不用取。
"""

from __future__ import annotations

import json
import logging as py_logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import grpc

from .. import logging as app_logging
from ..runtime_context import current_runtime
from ..rpc import mapping
from ..rpc.client import CoreClient, CoreUnavailable
from ..rpc.core_process import find_core_binary, stale_core_note
from ..rpc.gen.core.v1 import (
    agent_pb2,
    ai_pb2,
    asset_pb2,
    audit_pb2,
    common_pb2,
    dashboard_pb2,
    event_pb2,
    execution_plan_pb2,
    knowledge_pb2,
    mcp_pb2,
    plan_pb2,
    poc_pb2,
    project_pb2,
    report_pb2,
    skill_pb2,
    system_pb2,
    task_pb2,
    tools_pb2,
    vuln_pb2,
    workflow_pb2,
)
from .not_connected import NotConnectedProvider
from .specs import recon as recon_spec
from .specs import settings as settings_spec
from .specs import skills as skill_spec
from .specs import tools as tools_spec
from .specs import workflows as workflow_spec
from .specs.pocs import PRESET_TAG
from .specs.vulns import SEVERITIES, SEVERITY_KEY

#: 每次向后台要多少条（游标翻页的步长）
PAGE_SIZE = 200

#: 单次取数的上限。超过后不再继续翻页，避免一次取数把界面卡住。
#: 真实数据量到这个量级时，应当改为服务端分页（已登记待办）。
MAX_ROWS = 5000

#: 一次向后台要多少条审计记录。取服务端的上限（`audit.maxQueryLimit`），
#: 再多也要不到 —— 界面据返回的总数说明"共 N 条"，不做静默截断。
AUDIT_PAGE_SIZE = 200

#: 日志页「审计记录」一页取多少条（**服务端分页**）。
#: 取 10 而不是 200：审计页的一条记录有 6 个字段，
#: 一页 20 行会把卡片拉到近一屏高。10 条/页与其它列表页的默认值一致。
AUDIT_SEARCH_PAGE_SIZE = 10

#: 界面筛选框里"未选择"的显示值前缀（例如「全部状态」「全部类型」）
ANY_PREFIX = "全部"

#: 后台有、但界面这一批还没有数据来源的列，统一显示这个符号。
#:
#: **为什么不用 0**：`0 个资产` 是一个**结论**（"查过了，一个都没有"），
#: 而实际是"资产表还没建，无从查起"。显示 0 会让使用者以为项目真的是空的。
NOT_AVAILABLE = "—"

#: 探测页口径的"探测类任务"类型代号（信息探测页的统计与列表只算这两类；
#: 与 commands.create_task 实际写入的类型一致，接入新执行器时同步扩充）。
RECON_TASK_TYPES = frozenset({"recon", "port_scan"})

#: 审计里"外部 MCP 客户端"的操作者代号 —— 与 Go 侧 `audit.ActorMCPClient` **必须一致**。
#:
#: 为什么要在这里再写一遍：核心是按这个字符串写审计的，界面按它查。两边任何一个
#: 改了、另一个没改，结果不是报错，而是**"一直显示没人调用过"** —— 静默错。
#: 跨语言守卫在验收脚本里（直读 Go 常量比对），漏改会红。
MCP_CLIENT_ACTOR = "mcp-client"

#: 资产台账真正会出现的类型。2026-10-02 资产类型扩采集前只有「端口」（扫描自动入库）
#: 与「子域名」（人工确认入库）两种；此后新增「域名 / IP / URL / 技术指纹」四类
#: （探测发现自动沉淀，见核心 `storage/asset_ingest.go` 的文件头）；
#: **2026-10-08 再加「证书」**（HTTP 探测的 TLS 握手副产品，同一份文件头）
#: 与「服务」（端口扫描那条已打开的连接上多读一次 Banner，见
#: `executor/service_probe.go`）。
#: 类型筛选只放行这里有的值，其余如实返回空 —— 不当成"没有筛选"。
_REAL_ASSET_TYPES = frozenset(
    {"端口", "子域名", "域名", "IP", "URL", "技术指纹", "证书", "服务"})

#: 漏洞严重程度的五档 —— `(英文代号, 中文名)`，**顺序即环形图的排列顺序**
#: （严重 → 高危 → 中危 → 低危 → 信息）。
#:
#: ⚠️ 这里**不另立一份表**：代号与中文名的唯一出处是 `specs/vulns.py` 的
#: `SEVERITY_KEY` / `SEVERITIES`（界面侧的筛选下拉、漏洞列表、详情页都读它），
#: 本行只是把方向倒过来读（那边是"中文名 → 代号"，这边要按顺序同时拿两样）。
#:
#: ⚠️ 与 `app/ui/theme/tokens.py` 的 `SEVERITY`（严重程度 → 颜色）**不是一回事**：
#: 那个是颜色的唯一出处、属界面层，本表**不含任何颜色** —— 数据层不碰视觉。
_SEVERITY_ORDER: list[tuple[str, str]] = [
    (SEVERITY_KEY[name], name) for name in SEVERITIES
]


def _status_error(resp: Any) -> str:
    """取出响应里的 `Status` 错误说明；成功返回空串。

    后台的业务失败（工具未登记 / 项目已归档 / 参数不合法…）**不用异常表达**，
    而是放在响应的 `status` 字段里（见 `proto/core/v1/common.proto`）。
    """
    st = getattr(resp, "status", None)
    if st is None or not st.code:
        return ""
    return f"{st.code}: {st.message}".strip(": ")


def _draft_link_message(exc: CoreUnavailable) -> str:
    """把草稿链路的失败翻成**点名原因**的人话（AI 生成草稿专用）。

    `call()` 把一切 gRPC 错误都包成 `CoreUnavailable`，从外面看长得一样，
    但对使用者来说是三件完全不同的事：超时（模型慢，重试就行）、旧核心
    （重启应用）、真没连上（查核心进程）。统一说成"核心没连上"会把人
    引去查连接（2026-10-11 真机实证：核心连着，却报"核心没连上"）。
    """
    detail = str(exc)
    low = detail.lower()
    if "deadline" in low or "timeout" in low or "超时" in detail:
        return ("等 AI 回话超时了（超过 240 秒被掐断）—— 模型服务慢或描述太长"
                "都可能；稍等片刻再点一次「生成草稿」。")
    if "unimplemented" in low or "unknown method" in low:
        return ("这台核心的版本太旧，还不认识「AI 生成草稿」—— "
                "重启应用（会自动换上新核心）再试。")
    if ("unavailable" in low or "failed to connect" in low
            or "refused" in low or "通道尚未建立" in detail):
        return "核心没连上，生成不了草稿。"
    return f"生成请求没走通：{detail}"


def _evidence_blocks(ev: Any) -> list[dict[str, str]]:
    """把漏洞证据拆成界面上要显示的两块代码框（原始请求 / 原始响应）。

    只列**非空**的那些 —— 界面上摆一个空的代码框比不摆更让人困惑
    （会以为是"取数坏了"而不是"本来就没有")。

    备注**不在这里**：它是给人看的一句话，塞进等宽代码框里不对，
    界面单独放在「判定依据」里显示（`vuln_detail` 的 `evidence_notes`）。
    """
    items: list[dict[str, str]] = []
    if (ev.raw_request or "").strip():
        items.append({"title": "检测请求", "text": ev.raw_request})
    if (ev.raw_response or "").strip():
        items.append({"title": "检测响应", "text": ev.raw_response})
    return items


class ApiProvider:
    """接了 Go 核心的数据源（覆盖 + 兜底）。"""

    def __init__(self, client: CoreClient, inner: Any | None = None) -> None:
        self._client = client
        #: 兜底：没被覆盖的方法沿用"未连接"的行为（规格照常、业务数据为空）
        self._inner = inner if inner is not None else NotConnectedProvider()
        #: 最近一次取数失败的原因（空串 = 最近一次是成功的）。
        #: 供系统状态显示 —— "连不上了"必须让使用者看得见，不能只在日志里。
        self.last_error: str = ""

    # ------------------------------------------------------------------ 兜底
    def __getattr__(self, name: str) -> Any:
        # 下划线开头的属性不兜底，否则 `self._inner` 还没赋值时会无限递归
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)

    # ------------------------------------------------------------------ 连通性
    def health(self) -> dict[str, Any]:
        """探一次核心，返回给界面用的运行状态。

        顺带做**构建指纹比对**（`core_process.stale_core_note`）：跑着的核心
        进程与磁盘上的核心程序不是同一次编译时，把人话直接拼进 `text` ——
        侧栏状态行立刻看得见，不用等哪次调用撞上 unknown method 才发现。
        比对要读一遍核心二进制（约 50MB，一次性 ~0.1s），只在 health() 时做。
        """
        try:
            resp = self._client.health()
        except CoreUnavailable as exc:
            self.last_error = str(exc)
            return {"healthy": False, "text": "核心未连接", "hint": str(exc),
                    "version": ""}

        self.last_error = ""
        version = resp.version or "未知版本"
        stale_note = stale_core_note(
            str(getattr(resp, "build_fingerprint", "") or ""),
            find_core_binary(),
        )
        text = f"核心 {version} · 审计链{mapping.audit_chain_state(resp.audit_chain_state)}"
        if stale_note:
            text += f" · ⚠️ {stale_note}"
        return {
            "healthy": bool(resp.healthy),
            "text": text,
            "hint": f"已连接本机核心（{self._client.endpoint.address}）",
            "stale_note": stale_note,
            # ★ 2026-10-15：**干净的版本号**单给一份。
            #   原先 bootstrap 只能从 `text` 里按 "核心 " 前缀把版本号抠出来
            #   （`_version_from_text`）—— 那是"从给人看的句子里反向解析数据"，
            #   句子一改措辞就静默取空。「关于」页现在要显示它，不能靠这种拼法。
            #   空串 = 核心没答（**不是**"版本为空"）。
            "version": str(resp.version or ""),
        }

    # ------------------------------------------------------------------ 取数底层
    def _list_all_projects(
        self,
        *,
        keyword: str = "",
        status: str = "",
        sort: str = "",
    ) -> list[project_pb2.Project]:
        """按游标翻完所有项目；关键词 / 状态 / 排序下推给服务端。"""
        out: list[project_pb2.Project] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = project_pb2.ListProjectsRequest(
                keyword=keyword.strip(),
                status=status,
                sort=sort,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.project.ListProjects, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取项目列表失败：{err}")
            out.extend(resp.projects)
            cursor = resp.page.next_cursor
            if not cursor or not resp.projects:
                break
        return out[:MAX_ROWS]

    def _list_all_tasks(self) -> list[task_pb2.Task]:
        """按游标翻完所有任务。"""
        self._sync_external_names()
        out: list[task_pb2.Task] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = task_pb2.ListTasksRequest(
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor)
            )
            resp = self._client.call(self._client.task.ListTasks, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取任务列表失败：{err}")
            out.extend(resp.tasks)
            cursor = resp.page.next_cursor
            if not cursor or not resp.tasks:
                break
        return out[:MAX_ROWS]

    def _list_tasks_where(
        self,
        *,
        status_codes: tuple[str, ...] = ("",),
        type_codes: tuple[str, ...] = ("",),
        source_code: str = "",
    ) -> list[task_pb2.Task]:
        """按**后台筛选条件**取任务列表（筛选下推，服务端 SQL 只回匹配行）。

        后台的每个筛选字段只收**单个**代号；界面的一格筛选可能对应多个
        代号（「等待中」= pending + queued），所以按（状态 × 类型）组合
        拆成多次请求再拼起来 —— 组合之间条件互斥，不会重复计行。
        空代号 = 该维度不筛。项目与来源永远是单值，直接透传。
        """
        self._sync_external_names()
        out: list[task_pb2.Task] = []
        for status_code in status_codes or ("",):
            for type_code in type_codes or ("",):
                cursor = ""
                while len(out) < MAX_ROWS:
                    req = task_pb2.ListTasksRequest(
                        status=status_code,
                        type=type_code,
                        source=source_code,
                        page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
                    )
                    resp = self._client.call(self._client.task.ListTasks, req)
                    err = _status_error(resp)
                    if err:
                        raise CoreUnavailable(f"读取任务列表失败：{err}")
                    out.extend(resp.tasks)
                    cursor = resp.page.next_cursor
                    if not cursor or not resp.tasks:
                        break
        # 每个组合内部服务端按 created_at DESC 返回，但组合之间是拼接的 ——
        # 合并后再统一排一次，界面看到的顺序与不筛选时一致（最新在前）
        out.sort(key=lambda t: t.created_at, reverse=True)
        return out[:MAX_ROWS]

    def _task_count(
        self,
        *,
        status_code: str = "",
        type_code: str = "",
    ) -> int:
        """向后台要一个**计数**而不是行列表（统计卡专用）。

        `ListTasksResponse.page.total` 就是服务端 COUNT 的结果 ——
        用 page_size=1 的请求只搬回这个数字，一行数据都不用过网络。
        """
        req = task_pb2.ListTasksRequest(
            status=status_code,
            type=type_code,
            page=common_pb2.PageRequest(page_size=1),
        )
        resp = self._client.call(self._client.task.ListTasks, req)
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"统计任务数失败：{err}")
        return int(resp.page.total)

    def _project_display_names(self) -> dict[str, str]:
        """Names for rows of the *current* project only."""

        runtime = current_runtime()
        if runtime is None or not runtime.project_id:
            return {}
        return {runtime.project_id: runtime.project_name or runtime.project_id}

    def _list_all_assets(
        self,
        *,
        state: str = "",
        keyword: str = "",
    ) -> list[asset_pb2.Asset]:
        """按游标翻完所有资产；项目 / 状态 / 关键词下推给服务端筛。

        关键词能下推是因为两边口径完全一致：界面搜"名称 / 主机 / 编号"，
        服务端 WHERE 也是 name / host / id（见 storage.ListAssets）。
        """
        out: list[asset_pb2.Asset] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = asset_pb2.ListAssetsRequest(
                state=state,
                keyword=keyword.strip(),
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.asset.ListAssets, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取资产列表失败：{err}")
            out.extend(resp.assets)
            cursor = resp.page.next_cursor
            if not cursor or not resp.assets:
                break
        return out[:MAX_ROWS]

    def _query_audit(self) -> tuple[list[dict[str, Any]], int]:
        """取一个项目的操作记录（最新在前）+ 符合条件的总数。

        一次取到服务端上限，界面据总数说「共 N 条」，**不做静默截断**：
        截断了却不说明，使用者会以为"这个项目只发生过这么多事"。
        翻页留给"系统设置 → 日志"的全局检索批次（那里才有翻页控件）。
        """
        resp = self._client.call(
            self._client.audit.QueryAuditLog,
            audit_pb2.QueryAuditLogRequest(
                page=common_pb2.PageRequest(page_size=AUDIT_PAGE_SIZE),
            ),
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"读取操作记录失败：{err}")
        return [_audit_item(r) for r in resp.records], int(resp.page.total)

    def _guard(self, default: Any, work) -> Any:
        """执行取数；连不上时返回 `default` 并记下原因。

        **绝不返回"看起来正常"的假数据**：连不上就是空列表，
        同时把原因记在 `last_error` 上，让界面能如实说明。
        """
        try:
            return work()
        except CoreUnavailable as exc:
            self.last_error = str(exc)
            return default

    # ------------------------------------------------------------------ 项目目录
    def project_stats(self) -> list[dict[str, Any]]:
        """Project-directory metadata summary only (no business metrics)."""

        projects = self._guard(None, self._list_all_projects)
        if projects is None:
            return []
        by_status: dict[str, int] = {}
        for project in projects:
            by_status[project.status] = by_status.get(project.status, 0) + 1
        return [
            {"label": "项目总数", "value": len(projects), "icon": "folder",
             "tone": "primary"},
            {"label": "进行中", "value": by_status.get("active", 0)
             + by_status.get("preparing", 0), "icon": "play",
             "tone": "primary"},
            {"label": "已完成", "value": by_status.get("completed", 0),
             "icon": "check-circle",
             "tone": "success"},
            {"label": "已归档", "value": by_status.get("archived", 0),
             "icon": "archive", "tone": "neutral"},
        ]

    def projects(
        self,
        *,
        keyword: str = "",
        status: str = "",
        sort: str = "",
    ) -> list[dict[str, Any]]:
        """Project directory rows: metadata/status only.

        Business counts and risk classification deliberately do not exist on
        this platform-management path.
        """

        def work() -> list[dict[str, Any]]:
            wanted_status = ""
            if status and not status.startswith(ANY_PREFIX):
                wanted_status = mapping.BACKEND_PROJECT_STATUS.get(status, "")
                if not wanted_status:
                    # 界面给了一个后台不认识的状态名：如实返回空。
                    # **不能当成"没有筛选"** —— 那会把"筛 X"变成"全部"，
                    # 使用者看到的是"筛过了、就这些"，而实际压根没筛。
                    return []
            rows = self._list_all_projects(
                keyword=keyword, status=wanted_status, sort=sort)
            out: list[dict[str, Any]] = []
            for p in rows:
                out.append({
                    "id": p.id,
                    "name": p.name,
                    "description": p.description,
                    "status": mapping.project_status(p.status),
                    "roe_level": p.roe_level,
                    "created": mapping.format_time(p.created_at),
                    "updated": mapping.format_time(p.updated_at),
                })
            return out

        return self._guard([], work)

    def project(self, project_id: str) -> dict[str, Any] | None:
        """单个项目的摘要（编辑弹窗预填用）。

        后台没有"取单个项目"的接口（契约里只有列表），这里用**列表翻页取全
        再按 id 挑**。项目量级在百级以内，代价可以忽略；后台加了 GetProject
        后此处换成一次调用即可，方法签名不变。
        """
        def work() -> dict[str, Any] | None:
            for p in self._list_all_projects():
                if p.id == project_id:
                    return {
                        "id": p.id,
                        "name": p.name,
                        "description": p.description,
                        "status": mapping.project_status(p.status),
                        "created": mapping.format_time(p.created_at),
                    }
            return None

        return self._guard(None, work)

    def project_detail(self, project_id: str) -> dict[str, Any] | None:
        """项目详情：后台有数据的块给真数据，没有的如实为空。

        ## 诚实边界

        - 资产（资产入库第一批起）：真数据；空列表是真实状态，界面显示
          「还没有资产」；
        - **操作记录（审计查询批次起）：真数据**（`AuditService.QueryAuditLog`）；
          空列表同样是真实状态，界面显示「还没有操作记录」。带 `audit_ready` 标记，
          界面据此区分"真的没有"与"功能未完成开发"；
        - 漏洞（漏洞域建成后）：**真数据**（`ListVulns` 按 project_id 下推）；
          空列表是真实状态，界面显示「该项目还没有漏洞」，带 `vulns_ready` 标记；
        - 报告（2026-10-01 报告批次）：**真数据**（`ReportService.ListReports`）；
          空列表是真实状态，界面显示「这个项目还没出过报告」，带 `reports_ready` 标记；
        - 工作流：**执行记录是真数据**（"在这个项目上跑过什么"）。⚠️ 工作流本身是
          **全局模板、不绑项目**，所以这一页列不出"属于这个项目的流程"——那个概念
          本平台没有（见 `CreateWorkflow` 的拒绝）。带 `workflows_ready` 标记。
          （此处原写「仍无对应的表与读取接口」是**过期话**：运行记录早已落地，
          代码里就在返回真数据 —— 2026-10-01 报告批次顺手改准。）
        - 项目周期 / 资产标签：后台没有这两个字段 → 「—」/ 空列表；
        - 项目统计里只有任务侧数字是真的，资产漏洞侧无从查起 → 「—」；
        """
        def work() -> dict[str, Any] | None:
            proj = next(
                (p for p in self._list_all_projects() if p.id == project_id), None
            )
            if proj is None:
                return None

            # 项目统计（安全数据 + 任务状态）：与首页的项目口径**同一处取数**，
            # 见 `_project_stats()`（两处各写一遍必然分叉）。
            ts = self._project_stats().tasks

            tasks_resp = self._client.call(
                self._client.task.ListTasks,
                task_pb2.ListTasksRequest(
                    page=common_pb2.PageRequest(page_size=200),
                ),
            )
            terr = _status_error(tasks_resp)
            if terr:
                raise CoreUnavailable(f"读取项目任务失败：{terr}")

            # 资产入库第一批（P2-1）：项目详情的「资产」页签从占位变真数据。
            # 空列表是真实状态（这个项目还没扫出资产），界面据此显示"还没有资产"。
            asset_rows = self._list_all_assets()

            # 漏洞（漏洞域建成后补上）：项目详情的「漏洞」页签从占位变真数据。
            # 空列表是真实状态（这个项目还没登记漏洞），界面据此显示"还没有漏洞"。
            # ⚠️ 这里原先写死 `vulns: []`、注释写着"漏洞表仍未建" —— 漏洞域
            #    （CreateVuln / ListVulns / GetVuln / UpdateVulnStatus）**早已落地**，
            #    那句注释与界面上的占位文案（"后台还没有对应的表与接口"）都是
            #    **说过期话**（2026-09-20 实测发现并修正；当时验收里还有一条断言
            #    把"漏洞显示「—」"锁成了正确，一并改准）。
            vuln_rows = self._list_all_vulns()

            # 审计链读取（AuditService.QueryAuditLog）：项目详情的「操作记录」页签
            # 与概览的「最近操作」从占位变真数据。
            # 空列表是真实状态（这个项目还没发生过任何被记录的操作）——
            # 界面据此显示"还没有操作记录"，而不是"功能未完成开发"。
            audit_rows, audit_total = self._query_audit()

            return {
                "project": {
                    "id": proj.id,
                    "name": proj.name,
                    "status": mapping.project_status(proj.status),
                    "created": mapping.format_time(proj.created_at),
                    "period": NOT_AVAILABLE,
                    "tags": [],
                    "description": proj.description,
                    # 「资产 / 漏洞」合并展示：两侧现在都是真数
                    # （漏洞域建成后不再是「—」）。
                    "assets_vulns_text": f"{len(asset_rows)} / {len(vuln_rows)}",
                },
                "stats": [
                    {"label": "任务总数", "value": int(ts.total), "icon": "tasks",
                     "tone": "primary"},
                    {"label": "运行中", "value": int(ts.running), "icon": "play",
                     "tone": "primary"},
                    {"label": "已完成", "value": int(ts.succeeded),
                     "icon": "check-circle", "tone": "success"},
                    {"label": "失败", "value": int(ts.failed), "icon": "x-circle",
                     "tone": "danger"},
                ],
                "tasks": [
                    {
                        "id": t.id,
                        "name": _task_title(t),
                        "type": mapping.task_type(t.type),
                        "status": mapping.task_status(t.status),
                        "started": mapping.format_time(t.started_at)
                            or NOT_AVAILABLE,
                        "cost": mapping.format_duration(t.started_at, t.finished_at)
                            or NOT_AVAILABLE,
                    }
                    for t in tasks_resp.tasks
                ],
                "assets": [_asset_view(a) for a in asset_rows],
                "assets_total": len(asset_rows),
                # 资产表已建（资产入库第一批）：界面据此把"空"显示成
                # 「还没有资产」而不是「功能未完成开发」
                "assets_ready": True,
                "vulns": [
                    {
                        "id": v.id,
                        "name": v.title,
                        "cve": v.cve_id or NOT_AVAILABLE,
                        "asset": v.affected_asset or NOT_AVAILABLE,
                        "severity": mapping.vuln_severity(v.severity),
                        "status": mapping.vuln_status(v.status),
                        "found": mapping.format_time(v.found_at) or NOT_AVAILABLE,
                    }
                    for v in vuln_rows
                ],
                "vulns_total": len(vuln_rows),
                # 漏洞表已建：界面据此把"空"显示成「还没有漏洞」
                # 而不是「功能未完成开发」
                "vulns_ready": True,
                # 工作流的**执行记录**（第二批引擎落地后）：项目详情的
                # 「工作流」页签从占位变真数据。
                # ⚠️ 工作流本身**不绑项目**（是全局模板，见 CreateWorkflow 的拒绝），
                #    所以这一页能列的事实是"**在这个项目上跑过什么**"，
                #    而不是"属于这个项目的工作流"（那个概念本平台没有）。
                "workflows": [
                    {
                        "id": r["id"],
                        "name": r["workflow"],
                        "status": r["status"],
                        "last": r["started"],
                        "runs": r["progress"],
                        "error": r["error"],
                    }
                    for r in self.workflow_runs()
                ],
                # 运行记录已落地：界面据此把"空"显示成「这个项目还没跑过工作流」，
                # 而不是「后台还没有对应的表与接口」（那句话现在是假的）
                "workflows_ready": True,
                "audit": audit_rows,
                # 符合条件的总数（可能大于 audit 的长度 = 服务端单次上限）——
                # 界面据它说"共 N 条"，不做静默截断
                "audit_total": audit_total,
                # 审计读取接口已接入：界面据此把"空"显示成「还没有操作记录」
                # 而不是「功能未完成开发」
                "audit_ready": True,
                # 报告台账（2026-10-01 报告批次）：项目详情的「报告」页签数据源。
                # 空列表是真实状态（这个项目还没出过报告）—— 界面据此显示
                # 「这个项目还没出过报告」，而不是「功能未完成开发」。
                "reports": self.reports(),
                "reports_ready": True,
            }

        return self._guard(None, work)

    # ------------------------------------------------------------------ 报告
    #
    # 报告完整形态（2026-10-01 报告批次）：生成 / 台账 / 校验三条路都在核心
    # （`ReportService`，第 16 个服务）。
    #
    # ⚠️ 红线「报告在界面侧生成」的精确口径：**内容组装仍在界面侧**
    # （md / html 由界面拼好整段文本传下去；pdf 传结构化块，核心只负责排版落盘）。
    # 核心侧新增的只有"渲染 PDF / 写文件 / 签名 / 记台账"这四件**必须单点**的事。
    # ⚠️ 防伪签名与台账只在核心发生：界面永远见不到审计密钥，也不自己算 HMAC。

    #: 报告生成要等核心渲染 + 落盘 + 签名，默认 2 秒不够（PDF 尤其）。
    REPORT_TIMEOUT_SECONDS = 60.0

    #: 一句话生成草稿要等模型（几十秒级），且核心侧最坏两轮 ≈180s
    #:（见 `workflow_draft` 的注释）。取 240s = 核心最坏 + 余量。
    DRAFT_TIMEOUT_SECONDS = 240.0

    def reports(self) -> list[dict[str, Any]]:
        """项目内报告台账（项目详情「报告」页签的数据源）。

        空列表是**真实状态**（这个项目还没出过报告）—— 不是「功能未完成开发」。
        """
        resp = self._client.call(
            self._client.report.ListReports,
            report_pb2.ListReportsRequest(),
            timeout=self.REPORT_TIMEOUT_SECONDS,
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"读取报告台账失败：{err}")
        return [_report_view(r) for r in resp.reports]

    def report_generate(
        self,
        *,
        title: str,
        fmt: str,
        file_path: str,
        text_payload: str = "",
        content: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """生成一份报告（写路径：核心写文件 + `.sha256` 侧车 + HMAC + 台账 + 审计三段式）。

        `fmt` 取 `md` / `html` / `pdf`。md / html 传 `text_payload`（界面已拼好的
        整段文本）；pdf 传 `content`（结构化块，核心渲染）。

        失败一律抛 `CoreUnavailable` 并带核心的原话 —— 界面据此如实报告，
        **不伪装成取消，也不伪装成成功**。
        """
        req = report_pb2.GenerateReportRequest(
            title=title,
            format=fmt,
            file_path=file_path,
            text_payload=text_payload,
        )
        if content is not None:
            req.content.CopyFrom(_report_content(content))
        resp = self._client.call(
            self._client.report.GenerateReport, req, timeout=self.REPORT_TIMEOUT_SECONDS,
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return _report_view(resp.record)

    def report_verify(self, report_id: str) -> dict[str, Any]:
        """当场校验一份报告：文件在不在、摘要对不对、签名对不对。

        结论**四态如实**（ok / file_missing / hash_mismatch / hmac_mismatch），
        不给"大概没变"这种话 —— 这是报告作为交付物的防伪底线。
        """
        resp = self._client.call(
            self._client.report.VerifyReport,
            report_pb2.VerifyReportRequest(report_id=report_id),
            timeout=self.REPORT_TIMEOUT_SECONDS,
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        view = _report_view(resp.record)
        view["verify_status"] = resp.verify_status
        view["verify_text"] = mapping.report_verify_status(resp.verify_status)
        return view

    # ------------------------------------------------------------------ 审计
    def audit_log(self, *, actor: str = "",
                  event_type: str = "", page: int = 1,
                  page_size: int = AUDIT_SEARCH_PAGE_SIZE) -> dict[str, Any]:
        """全局审计检索（系统设置 → 日志，设计方案 D-23 / C-14）。

        三个条件都是"空串 = 不过滤"；核心仍按项目作用域限制实际可读记录。
        分页是**服务端**的（游标 = 偏移量）：审计记录只增不减，一次拉全量迟早出事。

        ⚠️ 传的是**后端取值**（project_id / 操作者代号 / 事件类型代号），不是下拉里的
        显示名 —— 显示名与取值的对应由 `audit_actor_options()` / `audit_event_options()`
        给出，视图层据此建下拉。（其它列表页的筛选传显示名，是因为那些筛选在**本地**做；
        这里是服务端过滤，靠显示名反查代号会在"两个代号共用一个显示名"时悄悄筛错。）

        返回 `{"rows": [...], "total": N, "page_size": M, "ready": True}`；
        后端未接入时返回 `{}`，界面据此显示「功能未完成开发」——
        **空字典与"查到了 0 条"必须分得开**。

        `page_size` 一并回给界面，是为了让分页条按**实际**每页条数算页数 ——
        视图层因此不必 import 取数层的常量，也不会出现"分页条按 10 算、
        实际每页 20 条"的错位。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.audit.QueryAuditLog,
                audit_pb2.QueryAuditLogRequest(
                    actor=actor,
                    event_type=event_type,
                    page=common_pb2.PageRequest(
                        page_size=page_size,
                        # 游标就是偏移量（核心 `cursorOffset`）。页号由界面给，
                        # 偏移量在这里算 —— 省得每个调用方各算一遍、各错一遍。
                        cursor=str(max(0, page - 1) * page_size),
                    ),
                ),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"检索操作记录失败：{err}")
            names = self._project_display_names()
            return {
                "rows": [_audit_row(r, names) for r in resp.records],
                "total": int(resp.page.total),
                "page_size": page_size,
                "ready": True,
            }

        return self._guard({}, work)

    def audit_actor_options(self) -> list[dict[str, str]]:
        """「操作者」下拉的选项：`{"value": 落库代号, "label": 显示名}`。"""
        return [{"value": code, "label": label}
                for code, label in mapping.AUDIT_ACTOR_NAME.items()]

    def audit_event_options(self) -> list[dict[str, str]]:
        """「事件类型」下拉的选项：`{"value": 落库代号, "label": 显示名}`。

        取值是**核心写进审计库的原样字符串**（带 `_intent` 后缀）。
        认不得的取值不在这个表里，但记录本身照样会显示（原样透出代号）——
        下拉只是"能筛的已知项"，不是"存在的全部"。
        """
        return [{"value": code, "label": label}
                for code, label in mapping.AUDIT_EVENT_NAME.items()]

    # ------------------------------------------------------------------ 任务
    def task_stats(self) -> list[dict[str, Any]]:
        """当前项目任务列表页顶部的统计条（核心按当前作用域聚合）。"""
        def work() -> list[dict[str, Any]]:
            scope = self._project_stats()
            t = scope.tasks
            return [
                {"label": "执行尝试", "value": int(t.total), "icon": "tasks",
                 "tone": "primary"},
                {"label": "运行中尝试", "value": int(t.running), "icon": "play",
                 "tone": "primary"},
                {"label": "等待中尝试", "value": int(t.pending), "icon": "clock",
                 "tone": "warning"},
                {"label": "已完成尝试", "value": int(t.succeeded), "icon": "check-circle",
                 "tone": "success"},
                {"label": "失败尝试", "value": int(t.failed), "icon": "x-circle",
                 "tone": "danger"},
            ]

        return self._guard([], work)

    def tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        source: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """任务列表。

        筛选分两层（判据见文件头）：状态 / 来源 / 类型**下推**给
        服务端 —— 状态是"一格筛选对多个代号"（「等待中」= pending + queued），
        用 `mapping.TASK_STATUS_CODES` 拆开逐个请求再合并，一个代号都不能少；
        关键词**留在本地** —— 界面搜的是中文任务名等显示值，服务端只认
        代号，两边口径不同，下推会悄悄少给结果。
        """
        def work() -> list[dict[str, Any]]:
            names = self._project_display_names()

            # ---- 显示值 → 后台代号（认不得的显示值：如实返回空）----
            status_codes: tuple[str, ...] = ("",)
            if status and not status.startswith(ANY_PREFIX):
                codes = tuple(mapping.TASK_STATUS_CODES.get(status, ()))
                if not codes:
                    return []
                status_codes = codes
            type_codes: tuple[str, ...] = ("",)
            if type and not type.startswith(ANY_PREFIX):
                code = mapping.BACKEND_TASK_TYPE.get(type, "")
                if not code:
                    return []
                type_codes = (code,)
            source_code = ""
            if source and not source.startswith(ANY_PREFIX):
                source_code = mapping.BACKEND_TASK_SOURCE.get(source, "")
                if not source_code:
                    return []

            rows = self._list_tasks_where(
                status_codes=status_codes,
                type_codes=type_codes,
                source_code=source_code,
            )

            out = []
            for t in rows:
                if keyword and keyword.lower() not in _search_text(t).lower():
                    continue
                authorization = _task_authorization_view(t)
                out.append({
                    "id": t.id,
                    "name": _task_title(t),
                    "source": mapping.task_source(t.source),
                    "type": _task_type_of(t),
                    "project": names.get(t.project_id, ""),
                    "status": mapping.task_status(t.status),
                    "progress": int(t.progress),
                    "started": mapping.format_time(t.started_at) or NOT_AVAILABLE,
                    "cost": mapping.format_duration(t.started_at, t.finished_at)
                            or NOT_AVAILABLE,
                    "attempt_group_id": t.attempt_group_id or t.id,
                    "attempt_no": int(t.attempt_no) if int(t.attempt_no) > 0 else 1,
                    "trigger_kind": t.trigger_kind or "initial",
                    "trigger_label": _task_trigger_label(t),
                    "previous_task_id": t.previous_task_id,
                    "spec_hash": t.spec_hash,
                    "authorization": authorization,
                    "auth_state": authorization["state"],
                    "auth_label": authorization["label"],
                    "auth_short_label": authorization["short_label"],
                    "auth_reason": authorization["reason"],
                    "auth_tone": authorization["tone"],
                    "stop_state": authorization["stop_state"],
                    "stop_label": authorization["stop_label"],
                    "plan": _task_plan_view(t),
                })
            return out

        return self._guard([], work)

    def tasks_page(
        self,
        *,
        keyword: str = "",
        status: str = "",
        source: str = "",
        type: str = "",
        page: int = 1,
        page_size: int = 20,
        cursor: str = "",
    ) -> dict[str, Any]:
        """任务列表的一页真实结果。

        与旧 ``tasks()`` 的兼容路径不同，这里不再把前 5000 条搬回客户端后
        假装翻页。筛选、总数和排序都由核心完成；界面只保存当前页。
        """
        def work() -> dict[str, Any]:
            names = self._project_display_names()

            status_codes: list[str] = []
            if status and not status.startswith(ANY_PREFIX):
                codes = mapping.TASK_STATUS_CODES.get(status, ())
                if not codes:
                    return {"items": [], "total": 0, "page": 1}
                status_codes = list(codes)
            type_code = ""
            if type and not type.startswith(ANY_PREFIX):
                type_code = mapping.BACKEND_TASK_TYPE.get(type, "")
                if not type_code:
                    return {"items": [], "total": 0, "page": 1}
            source_code = ""
            if source and not source.startswith(ANY_PREFIX):
                source_code = mapping.BACKEND_TASK_SOURCE.get(source, "")
                if not source_code:
                    return {"items": [], "total": 0, "page": 1}

            page_no = max(1, int(page))
            size = max(1, min(int(page_size), 200))
            req = task_pb2.ListTasksRequest(
                statuses=status_codes,
                type=type_code,
                source=source_code,
                keyword=keyword.strip(),
                page=common_pb2.PageRequest(
                    page_size=size,
                    # 新界面传回核心给的不透明 keyset 游标；显式 page>1 仍保留
                    # 旧调用方式（数字偏移），但分页不再由界面对结果二次切片。
                    cursor=cursor or (str((page_no - 1) * size) if page_no > 1 else ""),
                ),
            )
            resp = self._client.call(self._client.task.ListTasks, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取任务列表失败：{err}")
            items = []
            for t in resp.tasks:
                authorization = _task_authorization_view(t)
                items.append({
                    "id": t.id,
                    "name": _task_title(t),
                    "source": mapping.task_source(t.source),
                    "type": _task_type_of(t),
                    "project": names.get(t.project_id, ""),
                    "status": mapping.task_status(t.status),
                    "progress": int(t.progress),
                    "started": mapping.format_time(t.started_at) or NOT_AVAILABLE,
                    "cost": mapping.format_duration(t.started_at, t.finished_at)
                    or NOT_AVAILABLE,
                    "attempt_group_id": t.attempt_group_id or t.id,
                    "attempt_no": int(t.attempt_no) if int(t.attempt_no) > 0 else 1,
                    "trigger_kind": t.trigger_kind or "initial",
                    "trigger_label": _task_trigger_label(t),
                    "previous_task_id": t.previous_task_id,
                    "spec_hash": t.spec_hash,
                    "authorization": authorization,
                    "auth_state": authorization["state"],
                    "auth_label": authorization["label"],
                    "auth_short_label": authorization["short_label"],
                    "auth_reason": authorization["reason"],
                    "auth_tone": authorization["tone"],
                    "stop_state": authorization["stop_state"],
                    "stop_label": authorization["stop_label"],
                    "plan": _task_plan_view(t),
                })
            return {
                "items": items,
                "total": int(resp.page.total),
                "next_cursor": resp.page.next_cursor,
                "page": page_no,
            }

        return self._guard({"items": [], "total": 0, "page": 1}, work)

    def task_transitions(self, task_id: str, *, after_seq: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        """任务业务状态时间线；只含状态变化，不混入进度百分比刷新。"""
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.task.ListTaskTransitions,
                task_pb2.ListTaskTransitionsRequest(
                    id=task_id, after_seq=after_seq, limit=limit
                ),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取任务时间线失败：{err}")
            return [
                {
                    "seq": int(item.seq),
                    "from": mapping.task_status(item.from_status) if item.from_status else "",
                    "to": mapping.task_status(item.to_status),
                    "event": item.event,
                    "time": mapping.format_time(item.occurred_at),
                }
                for item in resp.transitions
            ]

        return self._guard([], work)

    def task_attempts(self, task_id: str) -> list[dict[str, Any]] | None:
        """同一逻辑任务组内的执行尝试（按序号升序）。"""
        def work() -> list[dict[str, Any]]:
            rpc = getattr(self._client.task, "ListTaskAttempts", None)
            if rpc is None:
                raise CoreUnavailable("当前核心版本不支持同组尝试查询")
            resp = self._client.call(
                rpc,
                task_pb2.ListTaskAttemptsRequest(task_id=task_id),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取同组任务尝试失败：{err}")
            return [_task_attempt_view(item) for item in resp.attempts]

        return self._guard(None, work)

    def authorization_baseline(self) -> dict[str, Any] | None:
        """项目授权基线的当前有效版本与历史（旧核心返回 supported=False）。"""
        fallback = {
            "supported": False,
            "active": None,
            "history": [],
            "message": "当前核心版本不支持授权基线能力",
        }

        def work() -> dict[str, Any]:
            rpc = getattr(self._client.task, "GetAuthorizationBaseline", None)
            if rpc is None:
                return fallback
            resp = self._client.call(
                rpc,
                task_pb2.GetAuthorizationBaselineRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取授权基线失败：{err}")
            return {
                "supported": True,
                "active": (
                    _authorization_baseline_view(resp.active)
                    if resp.HasField("active") else None
                ),
                "history": [
                    _authorization_baseline_view(item) for item in resp.history
                ],
                "message": "",
            }

        return self._guard(fallback, work)

    def execution_plans(
        self,
        *,
        status: str = "",
        plan_key: str = "",
        keyword: str = "",
    ) -> dict[str, Any]:
        """执行计划版本列表；旧核心缺少新服务时明确返回 supported=False。"""
        fallback = {
            "supported": False,
            "plans": [],
            "message": "当前核心版本不支持执行计划能力",
        }

        def work() -> dict[str, Any]:
            stub = getattr(self._client, "execution_plan", None)
            method = getattr(stub, "ListExecutionPlans", None) if stub else None
            if method is None:
                return fallback
            try:
                resp = self._client.call(
                    method,
                    execution_plan_pb2.ListExecutionPlansRequest(
                        plan_key=plan_key,
                        status=status,
                        keyword=keyword,
                    ),
                )
            except CoreUnavailable:
                return fallback
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取执行计划失败：{err}")
            self._sync_external_names()
            return {
                "supported": True,
                "plans": [_execution_plan_view(plan) for plan in resp.plans],
                "message": "",
            }

        return self._guard(fallback, work)

    def execution_plan(self, plan_id: str) -> dict[str, Any]:
        """执行计划版本详情（含步骤与审批记录）；旧核心明确降级。"""
        fallback = {
            "supported": False,
            "plan": None,
            "steps": [],
            "reviews": [],
            "message": "当前核心版本不支持执行计划能力",
        }

        def work() -> dict[str, Any]:
            stub = getattr(self._client, "execution_plan", None)
            method = getattr(stub, "GetExecutionPlan", None) if stub else None
            if method is None:
                return fallback
            try:
                resp = self._client.call(
                    method,
                    execution_plan_pb2.GetExecutionPlanRequest(id=plan_id),
                )
            except CoreUnavailable:
                return fallback
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取执行计划详情失败：{err}")
            self._sync_external_names()
            steps = [_execution_plan_step_view(step) for step in resp.steps]
            reviews = [_execution_plan_review_view(row) for row in resp.reviews]
            return {
                "supported": True,
                "plan": _execution_plan_view(resp.plan, steps=steps, reviews=reviews),
                "steps": steps,
                "reviews": reviews,
                "message": "",
            }

        return self._guard(fallback, work)

    def task_results(
        self, task_id: str, *, page: int = 1, page_size: int = 200
    ) -> dict[str, Any] | None:
        """按页读取任务探测结果。页面只展示这一页，不把所有 closed 端口搬进内存。"""
        def work() -> dict[str, Any]:
            page_no = max(1, int(page))
            size = max(1, min(int(page_size), 500))
            resp = self._client.call(
                self._client.task.ListTaskResults,
                task_pb2.ListTaskResultsRequest(
                    id=task_id,
                    page=common_pb2.PageRequest(
                        page_size=size, cursor=str((page_no - 1) * size)
                    ),
                ),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取任务结果失败：{err}")
            groups: dict[str, list[str]] = {"open": [], "closed": [], "filtered": []}
            for row in resp.results:
                groups.setdefault(row.state, []).append(str(row.port))
            lines: list[str] = []
            if groups["open"]:
                lines.append("开放端口：" + "、".join(groups["open"]))
            if groups["closed"]:
                lines.append("关闭端口：" + "、".join(groups["closed"]))
            if groups["filtered"]:
                lines.append("无响应（过滤）：" + "、".join(groups["filtered"]))
            return {
                "lines": lines,
                "total": int(resp.page.total),
                "shown": len(resp.results),
                "has_more": bool(resp.page.next_cursor),
                "page": page_no,
            }

        return self._guard(None, work)

    def task_detail(self, task_id: str) -> dict[str, Any] | None:
        """任务详情：概览参数来自任务行真数据。

        ## 诚实边界

        - 概览只取任务行、首批日志和状态时间线；扫描结果在用户打开
          「输出结果」页签时按页读取，不再随每次进度刷新整份下载；
        - 「错误信息」读任务行上真实的 `error` 字段 —— 没有就是没有；
        - 「执行器」后台任务行没有这个字段，界面显示「—」，不猜一个填上。
        """
        def work() -> dict[str, Any] | None:
            resp = self._client.call(
                self._client.task.GetTask, task_pb2.GetTaskRequest(id=task_id)
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取任务详情失败：{err}")
            t = resp.task
            spec_summary, spec_summary_text = _task_config_summary(t.config)
            attempts: list[dict[str, Any]] = []
            attempts_unavailable = False
            list_attempts_rpc = getattr(
                self._client.task, "ListTaskAttempts", None)
            try:
                if list_attempts_rpc is None:
                    attempts_unavailable = True
                else:
                    attempt_resp = self._client.call(
                        list_attempts_rpc,
                        task_pb2.ListTaskAttemptsRequest(task_id=task_id),
                    )
                    attempt_err = _status_error(attempt_resp)
                    if attempt_err:
                        attempts_unavailable = True
                    else:
                        attempts = [_task_attempt_view(item)
                                    for item in attempt_resp.attempts]
            except CoreUnavailable:
                attempts_unavailable = True

            # 授权与审批：旧核心可能没有这些 RPC / 字段；失败时不能把任务判为“已授权”。
            authorization_supported = True
            authorization_detail: dict[str, Any] | None = None
            get_auth_rpc = getattr(self._client.task, "GetTaskAuthorization", None)
            if get_auth_rpc is None:
                authorization_supported = False
            else:
                try:
                    auth_resp = self._client.call(
                        get_auth_rpc,
                        task_pb2.GetTaskAuthorizationRequest(id=task_id),
                    )
                    auth_err = _status_error(auth_resp)
                    if auth_err:
                        authorization_supported = False
                    else:
                        decision_view = (
                            _authorization_decision_view(auth_resp.decision)
                            if auth_resp.HasField("decision") else None
                        )
                        approval_view = (
                            _approval_request_view(auth_resp.approval)
                            if auth_resp.HasField("approval") else None
                        )
                        baseline_view = (
                            _authorization_baseline_view(auth_resp.baseline)
                            if auth_resp.HasField("baseline") else None
                        )
                        current_baseline_view = (
                            _authorization_baseline_view(auth_resp.current_baseline)
                            if auth_resp.HasField("current_baseline") else None
                        )
                        plan_view = (
                            _execution_plan_view(
                                auth_resp.plan,
                                steps=(
                                    [_execution_plan_step_view(auth_resp.plan_step)]
                                    if auth_resp.HasField("plan_step") else []
                                ),
                            )
                            if auth_resp.HasField("plan") else None
                        )
                        plan_step_view = (
                            _execution_plan_step_view(auth_resp.plan_step)
                            if auth_resp.HasField("plan_step") else None
                        )
                        stop_state = auth_resp.stop_state or t.stop_state or ""
                        authorization_detail = {
                            "supported": True,
                            "state": auth_resp.authorization_state or "unrecorded",
                            "state_label": mapping.task_authorization_state(
                                auth_resp.authorization_state or "unrecorded"),
                            "reason": _redact_text(
                                auth_resp.authorization_reason or t.authorization_reason or ""),
                            "decision": decision_view,
                            "approval": approval_view,
                            "baseline": baseline_view,
                            "current_baseline": current_baseline_view,
                            "plan": plan_view,
                            "plan_step": plan_step_view,
                            "plan_status": auth_resp.plan_status or "",
                            "plan_supported": bool(
                                getattr(auth_resp, "plan_supported", False)
                            ),
                            "stop_state": stop_state,
                            "stop_label": mapping.task_stop_state(stop_state) if stop_state else "",
                            "stop_reason": _redact_text(auth_resp.stop_reason or t.stop_reason or ""),
                            "stop_requested_at": mapping.format_time(auth_resp.stop_requested_at or ""),
                            "stop_confirmed_at": mapping.format_time(auth_resp.stop_confirmed_at or ""),
                            "stop_unconfirmed_at": mapping.format_time(auth_resp.stop_unconfirmed_at or ""),
                        }
                except CoreUnavailable:
                    authorization_supported = False
            if not authorization_supported:
                authorization_detail = {
                    "supported": False,
                    "state": "unrecorded",
                    "state_label": "未记录授权依据",
                    "reason": "当前核心版本不支持授权与审批能力，无法确认该任务是否已授权",
                    "decision": None,
                    "approval": None,
                    "baseline": None,
                    "current_baseline": None,
                    "plan": None,
                    "plan_step": None,
                    "plan_status": "",
                    "plan_supported": False,
                    "stop_state": "",
                    "stop_label": "",
                    "stop_reason": "",
                    "stop_requested_at": "",
                    "stop_confirmed_at": "",
                    "stop_unconfirmed_at": "",
                }

            log_resp = self._client.call(
                self._client.task.GetTaskLogs,
                task_pb2.GetTaskLogsRequest(
                    id=task_id, after_seq=0, limit=500 if t.status == "running" else 0
                ),
            )
            lerr = _status_error(log_resp)
            if lerr:
                raise CoreUnavailable(f"读取执行日志失败：{lerr}")
            # 时间线是增强信息，不是打开任务的前提。正在运行的旧核心可能还没有
            # ListTaskTransitions（UNIMPLEMENTED）；不能因此把一条存在的任务
            # 整页显示成“未找到”，其余概览、日志和错误仍应可用。
            transitions: list[dict[str, Any]] = []
            timeline_unavailable = False
            try:
                tr_resp = self._client.call(
                    self._client.task.ListTaskTransitions,
                    task_pb2.ListTaskTransitionsRequest(
                        id=task_id, after_seq=0, limit=200
                    ),
                )
                trerr = _status_error(tr_resp)
                if trerr:
                    timeline_unavailable = True
                else:
                    transitions = [
                        {
                            "seq": int(item.seq),
                            "from": mapping.task_status(item.from_status)
                            if item.from_status else "",
                            "to": mapping.task_status(item.to_status),
                            "event": item.event,
                            "time": mapping.format_time(item.occurred_at),
                        }
                        for item in tr_resp.transitions
                    ]
            except CoreUnavailable:
                timeline_unavailable = True

            names = self._project_display_names()
            duration = mapping.format_duration(t.started_at, t.finished_at)
            error = None
            if t.error:
                try:
                    parsed_error = json.loads(t.error)
                except (TypeError, ValueError):
                    parsed_error = None
                if isinstance(parsed_error, dict):
                    error = {
                        "code": str(parsed_error.get("code") or NOT_AVAILABLE),
                        "message": _redact_text(
                            str(parsed_error.get("message") or t.error)),
                        "detail": _redact_text(
                            str(parsed_error.get("details") or NOT_AVAILABLE)),
                    }
                else:
                    error = {"code": NOT_AVAILABLE, "message": _redact_text(t.error),
                             "detail": NOT_AVAILABLE}
            elif t.status in ("failed", "interrupted") and t.result_summary:
                error = {
                    "code": t.status,
                    "message": t.result_summary,
                    "detail": "历史任务未保存独立的结构化错误详情。",
                }

            return {
                "task": {
                    "id": t.id,
                    "project_id": t.project_id,
                    "name": _task_title(t),
                    "type": mapping.task_type(t.type),
                    "project": names.get(t.project_id, ""),
                    "source": mapping.task_source(t.source),
                    # 「执行器」= 这个任务用哪个工具跑的，取值与下面参数表的
                    # 「执行工具」**同一份函数**（`_tool_display`）。
                    # ⚠️ 这里原先是写死的 `NOT_AVAILABLE`（永远显示「—」）——
                    #    它与 `SecurityStats` 那种"假值 + 恰好没人读"是同一个形态：
                    #    三层测试都抓不到，将来谁把它接上界面就会以为"没有数据源"，
                    #    而其实 `t.tool` 就在手边（T-13，2026-09-21 填真值）。
                    "executor": _tool_display(t.tool) or NOT_AVAILABLE,
                    "target": t.target,
                    "ports": [int(p) for p in t.ports],
                    "status": mapping.task_status(t.status),
                    "progress": int(t.progress),
                    "cost": duration or NOT_AVAILABLE,
                    "attempt_group_id": t.attempt_group_id or t.id,
                    "attempt_no": int(t.attempt_no) if int(t.attempt_no) > 0 else 1,
                    "previous_task_id": t.previous_task_id,
                    "trigger_kind": t.trigger_kind or "initial",
                    "trigger_label": _task_trigger_label(t),
                    "spec_hash": t.spec_hash,
                    "authorization": _task_authorization_view(t),
                    "plan": _task_plan_view(t),
                    "auth_state": _task_authorization_view(t)["state"],
                    "auth_label": _task_authorization_view(t)["label"],
                    "approval_request_id": t.approval_request_id,
                },
                "params": [
                    {"label": "任务编号", "value": t.id},
                    {"label": "任务类型", "value": mapping.task_type(t.type)},
                    {"label": "任务来源", "value": mapping.task_source(t.source)},
                    {"label": "所属项目", "value": names.get(t.project_id, "")},
                    {"label": "当前状态", "value": mapping.task_status(t.status)},
                    {"label": "执行进度", "value": f"{int(t.progress)}%"},
                    {"label": "创建时间", "value": mapping.format_time(t.created_at)
                        or NOT_AVAILABLE},
                    {"label": "开始时间", "value": mapping.format_time(t.started_at)
                        or NOT_AVAILABLE},
                    {"label": "结束时间", "value": mapping.format_time(t.finished_at)
                        or NOT_AVAILABLE},
                    {"label": "累计耗时", "value": duration or NOT_AVAILABLE},
                    {"label": "探测目标", "value": t.target},
                    {"label": "探测端口", "value": "、".join(str(p) for p in t.ports)
                        or NOT_AVAILABLE},
                    {"label": "执行工具", "value": _tool_display(t.tool) or NOT_AVAILABLE},
                    {"label": "参数指纹", "value": t.spec_hash[:12] if t.spec_hash
                        else "历史任务未记录"},
                ],
                "logs": [
                    {
                        "seq": l.seq,
                        "line": l.line,
                        # 时间在这里翻成本地时刻（界面不做解析）：
                        # 核心给的是 RFC 3339 UTC，直接显示会让人以为任务在凌晨跑。
                        "time": mapping.format_clock(l.logged_at),
                    }
                    for l in log_resp.logs
                ],
                "logs_truncated": t.status == "running" and len(log_resp.logs) == 500,
                "output": [],
                "output_loaded": False,
                "result_summary": _redact_text(t.result_summary),
                "result_json": t.result_json,
                "transitions": transitions,
                "timeline_unavailable": timeline_unavailable,
                "error": error,
                "origin": _task_origin_view(t),
                "authorization": authorization_detail,
                "attempts": attempts,
                "attempts_unavailable": attempts_unavailable,
                "spec_summary": spec_summary,
                "spec_summary_text": spec_summary_text,
            }

        return self._guard(None, work)

    def task_logs(
        self, task_id: str, *, after_seq: int = 0, limit: int = 0
    ) -> list[dict[str, Any]] | None:
        """执行日志**增量读**（★ 2026-10-26「实时输出」批）。

        任务详情在运行期间跟着核心的"日志追加"事件调它：每次只要
        `seq > after_seq` 的那几行，追加到日志框里。

        ## 返回值三态（界面据此如实说话，别混成一种）

        | 返回 | 含义 | 界面该做的 |
        |---|---|---|
        | 非空列表 | 有新行 | 追加 |
        | `[]` | 连得上、但**没有新行** | 什么都不做（不是故障） |
        | `None` | **连不上核心** | 停止跟随并说"已断开" |

        ⚠️ 所以这里**不能**用 `_guard([], work)` 把失败折成空列表 ——
        那样"核心断了"会显示成"没有新日志"，界面会安静地停在半截日志上，
        看起来像任务卡住了（正是本项目最忌的那种"看起来正常"）。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.task.GetTaskLogs,
                task_pb2.GetTaskLogsRequest(id=task_id, after_seq=after_seq, limit=limit),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取执行日志失败：{err}")
            return [
                {
                    "seq": int(l.seq),
                    "line": l.line,
                    # 与 task_detail 同一口径：核心给 UTC，界面显示本地时刻
                    "time": mapping.format_clock(l.logged_at),
                }
                for l in resp.logs
            ]

        return self._guard(None, work)

    # ------------------------------------------------------------------ 资产
    def asset_stats(self) -> list[dict[str, Any]]:
        """资产台账顶部的统计卡（资产入库第一批起为真数据）。

        统计与列表同源：都从 `_list_all_assets()` 按当前项目作用域现算。

        「新增」按首次发现时间在近 7 天内计。高风险资产没有数据来源
        （第一批扫描器不做风险评级）→ 显示「—」而不是 0。
        """
        def work() -> list[dict[str, Any]]:
            rows = self._list_all_assets()
            now = datetime.now(timezone.utc)
            week_ago = now - timedelta(days=7)
            fresh = 0
            for a in rows:
                seen = mapping.parse_time(a.first_seen_at)
                if seen is not None and week_ago <= seen <= now:
                    fresh += 1
            active = sum(1 for a in rows if a.state == "open")
            return [
                {"label": "资产总数", "value": len(rows), "icon": "server",
                 "tone": "primary"},
                {"label": "活跃资产", "value": active, "icon": "plug",
                 "tone": "success"},
                {"label": "新增（近 7 天）", "value": fresh, "icon": "sparkles",
                 "tone": "warning"},
                # 风险评级第一批没有来源（P0-4 定案）——「—」而不是 0
                {"label": "高风险", "value": NOT_AVAILABLE, "icon": "alert-triangle",
                 "tone": "danger"},
            ]

        return self._guard([], work)

    def assets(
        self,
        *,
        keyword: str = "",
        type: str = "",
        status: str = "",
        risk: str = "",
    ) -> list[dict[str, Any]]:
        """资产台账列表（资产入库第一批起为真数据）。

        ## 诚实边界

        - 风险 / 标签第一批没有数据来源：列显示「—」/ 留空；选了任何
          风险筛选 → 返回空（后台判不了，**不能当成"没有筛选"**）；
        - 类型筛选：会产出「端口 / 子域名 / 域名 / IP / URL / 技术指纹 / 证书」七种资产
          （清单见 `_REAL_ASSET_TYPES`），选其它类型 → 返回空；类型在本地按显示值
          筛（服务端请求没有类型字段）；
        - 状态按显示值（活跃 / 不活跃）映射回 open / closed **下推**给
          服务端；关键词两边口径一致（名称 / 主机 / 编号），同样下推。
        """
        if _is_unsupported(risk):
            return []
        if _is_unsupported(type) and type not in _REAL_ASSET_TYPES:
            return []

        def work() -> list[dict[str, Any]]:
            names = self._project_display_names()
            wanted_state = ""
            if status and not status.startswith(ANY_PREFIX):
                wanted_state = _ASSET_STATE_FILTER.get(status, "")
                if not wanted_state:
                    return []

            rows = self._list_all_assets(
                state=wanted_state,
                keyword=keyword,
            )

            out = []
            for a in rows:
                view = _asset_view(a)
                if _is_unsupported(type) and view["type"] != type:
                    # 类型筛选在本地按显示值做 —— 与其它列表同一纪律，
                    # 显示什么就按什么筛
                    continue
                view["project"] = names.get(a.project_id, "")
                out.append(view)
            return out

        return self._guard([], work)

    def asset_detail(self, asset_id: str) -> dict[str, Any] | None:
        """资产详情（发现结果 ↔ 资产关联批次起为真数据）。

        ## 取数方式

        资产服务没有"按编号取单条"的接口 —— 与台账同一取数翻全量后找
        （台账本来就要全量，量级在 `MAX_ROWS` 预算内；将来加 GetAsset
        RPC 时换过去，形状不变）。

        ## 诚实边界

        - 「端口与服务」：**端口资产**列出"这个端口上认出了什么服务"
          （2026-10-08 服务识别批起有真数据；认不出就是「—」）；
          **服务资产**显示它自己那一行；域名 / 子域名等没有端口数据源，
          如实为空 —— 不是"扫过没有端口"；
        - 「服务 / 识别产品」：2026-10-08 服务识别批起有真数据（服务名 / 服务自己
          说的原话）；**认不出时显示「—」，绝不按端口号猜服务名**；
        - 「关联漏洞」：漏洞的「受影响资产」是登记时手工填的自由文本，
          只有**完全对得上资产名**的才算关联 —— 模糊猜"大概相关"会误导处置；
        - 「变化记录」：变化流水按资产编号对上才显示（服务端没有按资产
          筛的请求字段，本地筛）；
        - 「发现来源」：来源任务的人话标题；找不到时透出原始编号。
        """
        def work() -> dict[str, Any] | None:
            # 全量资产**只取一次**：下面「端口与服务」的关联也用同一份
            # （再取一次 = 多一次往返，而且两份可能不一致）。
            all_assets = self._list_all_assets()
            target = next((a for a in all_assets if a.id == asset_id), None)
            if target is None:
                return None
            names = self._project_display_names()
            task_titles = {t.id: _task_title(t) for t in self._list_all_tasks()}
            view = _asset_view(target)
            view["project"] = names.get(target.project_id, "")
            view["found"] = view["first_seen"]  # 详情页「发现于」沿用旧键名
            view["source"] = task_titles.get(
                target.source_task_id, target.source_task_id) or NOT_AVAILABLE
            view["source_task_id"] = target.source_task_id or ""

            changes = [{
                "type": mapping.asset_change_type(c.change_type),
                "before": mapping.asset_state(c.before_value)
                          if c.before_value else NOT_AVAILABLE,
                "after": mapping.asset_state(c.after_value),
                "time": mapping.format_time(c.changed_at) or NOT_AVAILABLE,
            } for c in self._list_all_changes() if c.asset_id == asset_id]

            vulns = [{
                "id": v.id,
                "name": v.title,
                "cve": v.cve_id or NOT_AVAILABLE,
                "severity": mapping.VULN_SEVERITY.get(v.severity, v.severity),
                "status": mapping.vuln_status(v.status),
            } for v in self._list_all_vulns()
                if (v.affected_asset or "") == target.name]

            # 「端口与服务」表：端口资产看**它这个端口上认出了什么服务**；
            # 服务资产看它自己；其余类型没有端口语义，如实为空。
            #
            # ⚠️ 关联靠 **host + port 完全相等**（服务识别批把端口落在了服务资产行上）——
            #    与"漏洞关联靠资产名完全相等"同一条纪律：**不模糊猜**。
            # ⚠️ 一个端口认不出服务时如实显示「—」，**绝不按端口号猜服务名**
            #    （80 就是 http 这种推断看着无害，但它是猜 —— 与指纹识别的
            #    "宁可不认出不乱猜"同一条口径）。
            if target.type in ("端口", "服务"):
                matched = [a for a in all_assets
                           if a.type == "服务"
                           and a.host == target.host and a.port == target.port]
                ports = [{
                    "port": str(a.port),
                    "service": a.name or NOT_AVAILABLE,
                    "product": a.value or NOT_AVAILABLE,
                    "state": mapping.asset_state(a.state),
                } for a in matched]
                if not ports:
                    # 没有服务资产时：服务资产自己显示自己那一行，端口资产如实「—」
                    is_service = target.type == "服务"
                    ports = [{
                        "port": str(target.port),
                        "service": (target.name or NOT_AVAILABLE) if is_service
                                   else NOT_AVAILABLE,
                        "product": (target.value or NOT_AVAILABLE) if is_service
                                   else NOT_AVAILABLE,
                        "state": mapping.asset_state(target.state),
                    }]
            else:
                ports = []

            return {
                "asset": view,
                "ports": ports,
                "vulns": vulns,
                "changes": changes,
            }

        return self._guard(None, work)

    # ------------------------------------------------------------------ 漏洞
    def _list_all_vulns(
        self,
        *,
        severity: str = "",
        status: str = "",
        keyword: str = "",
    ) -> list[vuln_pb2.Vuln]:
        """按游标翻完所有漏洞；项目 / 严重级 / 状态 / 关键词下推给服务端筛。

        关键词两边口径一致（标题 / CVE / 受影响资产，见 storage.ListVulns）。
        """
        out: list[vuln_pb2.Vuln] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = vuln_pb2.ListVulnsRequest(
                severity=severity,
                status=status,
                keyword=keyword.strip(),
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.vuln.ListVulns, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取漏洞列表失败：{err}")
            out.extend(resp.vulns)
            cursor = resp.page.next_cursor
            if not cursor or not resp.vulns:
                break
        return out[:MAX_ROWS]

    def _count_vulns(self, *, severity: str = "") -> int:
        """数符合条件的漏洞条数 —— **只问后台要总数，不把行搬回来**。

        后台 `ListVulnsResponse.page.total` 是精确的 `SELECT COUNT(*)`
        （核心 `storage/vuln.go::ListVulns`，条件与列表查询是同一份），
        所以带 `page_size=1` 请求一次就能拿到那个数，只多带回一行。

        ⚠️ **为什么不用 `_list_all_vulns()` 现算**（首页这里尤其要留意）：

        - 首页是**每 5 秒兜底重取一次**的页面（`dashboard.py::FALLBACK_POLL_MS`），
          每一档都拉全量行 = 每 5 秒搬一遍整张漏洞表；
        - 全量那条路受 `MAX_ROWS` 截断，超过之后数出来的**不是真数** ——
          而这里要显示的是"占比"，数错了比不显示更糟。

        口径永远是当前项目作用域（与 `GetProjectStats.security` 同口径）。
        """
        req = vuln_pb2.ListVulnsRequest(
            severity=severity,
            page=common_pb2.PageRequest(page_size=1),
        )
        resp = self._client.call(self._client.vuln.ListVulns, req)
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"统计漏洞数量失败：{err}")
        return int(resp.page.total)

    def vuln_detail(self, vuln_id: str) -> dict[str, Any] | None:
        """漏洞详情（生命周期批次起：状态流转与检测证据为真数据）。

        ## 诚实边界

        - 「影响资产」：受影响资产是登记时手工填的自由文本 —— 只有
          **完全对得上台账资产名**的才列出（状态如实标「受影响」）；
        - 「检测证据」：真数据（`GetVuln` 带回来）。空就是真的还没有证据 ——
          转「待确认」时核心强制要求原始请求 + 响应（证据门槛，§6.2.5）；
        - 「漏洞描述」：登记时填的那段说明原样显示，没填就如实说未填写；
        - 资产服务没有按编号取单条的接口，资产名对账用台账全量（同
          `asset_detail` 的取舍）。

        ## 为什么没有「修复建议 / 复测记录 / 验证记录」三块

        「修复建议」「复测记录」：2026-09-20 所有者裁定 **C-35** —— 漏洞生命周期
        去掉「修复」「复测」两个环节（平台不跟踪"修没修、复测通没通过"），
        这两个页签与它们的取数一并删除。

        「验证记录」：同日所有者裁定**撤掉，而不是接真** —— 后台从来没有这张表，
        原先这里回的是硬编码空数组，界面**分不清"真的没有"与"功能没做"**。
        不新增数据表与接口。
        """
        def work() -> dict[str, Any] | None:
            resp = self._client.call(self._client.vuln.GetVuln,
                                     vuln_pb2.GetVulnRequest(id=vuln_id))
            err = _status_error(resp)
            if err:
                # 「记录不存在」是**正常结果**（界面显示"未找到"），不是后端故障。
                if resp.status.code == "NOT_FOUND":
                    return None
                raise CoreUnavailable(f"读取漏洞详情失败：{err}")

            v = resp.vuln
            names = self._project_display_names()

            matched: list[asset_pb2.Asset] = []
            if v.affected_asset:
                matched = [a for a in self._list_all_assets()
                           if a.name == v.affected_asset]

            return {
                "vuln": {
                    "id": v.id,
                    "name": v.title,
                    "cve": v.cve_id or NOT_AVAILABLE,
                    "type": v.vuln_type or NOT_AVAILABLE,
                    "severity": mapping.VULN_SEVERITY.get(v.severity, v.severity),
                    "status": mapping.vuln_status(v.status),
                    # 代号也带出去：界面提交状态流转时要回传它，
                    # 而界面**不碰 mapping**（翻译只此一份）。
                    "status_code": v.status,
                    "asset": v.affected_asset or NOT_AVAILABLE,
                    "project": names.get(v.project_id, ""),
                    "found": mapping.format_time(v.found_at) or NOT_AVAILABLE,
                    # 登记时填的说明。原先只显示在「修复建议」页签里，
                    # 那个页签随 C-35 删除 → 挪到基本信息，**避免登记数据看不见**。
                    "description": v.description or NOT_AVAILABLE,
                    # 来源（T-07-B）：人工登记还是扫描扫出来的。
                    # 这个区别对使用者有意义 —— 扫出来的证据是机器留的。
                    "source": mapping.vuln_source(v.source) if v.source else NOT_AVAILABLE,
                    "source_code": v.source,
                    # 扫描来源才有的两样：哪条规则打的、在这台目标上命中了什么。
                    # 人工登记的漏洞没有规则来源 → 「—」。
                    "poc_id": v.poc_id or NOT_AVAILABLE,
                    "poc_result": v.poc_result or NOT_AVAILABLE,
                },
                "affected": [{
                    "id": a.id,
                    "name": a.name,
                    "type": a.type or "端口",
                    "ip": a.host,
                    "port": str(a.port) if (a.type or "端口") == "端口" else "—",
                    "status": "受影响",
                } for a in matched],
                "evidence": _evidence_blocks(resp.evidence),
                "evidence_notes": resp.evidence.notes,
                "evidence_ready": True,
                # ---------------- 编辑表单用的**原始值**（2026-09-20 新增） ----------------
                # ⚠️ 上面 `vuln` 那份是**展示用**的：未填的字段显示「—」（NOT_AVAILABLE）。
                # 编辑表单**不能**拿那份去回填 —— 「—」不是"没填"，但把它当用户填的
                # 内容存回去，就会**真的把「—」写进库**，而且看起来"有内容"。
                # 所以这里再给一份**未填 = 空串**的原始值，让这种错**结构上发生不了**：
                # 表单只认这一份，不需要"把展示值还原成空串"这种靠自觉的转换。
                "edit": {
                    "id": v.id,
                    "title": v.title,
                    "severity": mapping.VULN_SEVERITY.get(v.severity, v.severity),
                    "vuln_type": v.vuln_type,
                    "cve_id": v.cve_id,
                    "affected_asset": v.affected_asset,
                    "description": v.description,
                    # 项目是**只读**的（漏洞不换项目），带上只为在表单里显示清楚。
                    "project": names.get(v.project_id, ""),
                },
                # 允许的下一步由**核心**算好（流转规则只有一份）——
                # 界面照单展示，不自己按规则推。
                "allowed_next": [
                    {"code": code, "label": mapping.vuln_status(code)}
                    for code in resp.allowed_next
                ],
                # ⚠️ 这里原有一个恒为 `[]` 的 `"verify"`（喂「验证记录」页签）。
                # 页签已撤（2026-09-20 所有者裁定）→ 取数一并删掉。
            }

        return self._guard(None, work)

    def vuln_stats(self) -> list[dict[str, Any]]:
        """漏洞中心顶部的统计卡（漏洞总数 / 严重 / 高危 / 中危）。

        统计与列表同源：都从 `_list_all_vulns()` 按当前项目作用域现算。

        直接从全量列表现算，而不是加一条统计接口：第一批量级小，
        与 `asset_stats()` 同一取舍；量级上来后随"服务端分页"待办一起改。
        """
        def work() -> list[dict[str, Any]]:
            rows = self._list_all_vulns()
            by_severity = {"critical": 0, "high": 0, "medium": 0}
            for v in rows:
                if v.severity in by_severity:
                    by_severity[v.severity] += 1
            return [
                {"label": "漏洞总数", "value": len(rows), "icon": "bug",
                 "tone": "primary"},
                {"label": "严重", "value": by_severity["critical"], "icon": "bug",
                 "tone": "danger"},
                {"label": "高危", "value": by_severity["high"], "icon": "bug",
                 "tone": "warning"},
                {"label": "中危", "value": by_severity["medium"], "icon": "bug",
                 "tone": "primary"},
            ]

        return self._guard([], work)

    def vulns(
        self,
        *,
        keyword: str = "",
        severity: str = "",
        status: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """漏洞列表（漏洞手动录入批次起为真数据）。

        项目 / 严重级 / 状态 / 关键词**下推**给服务端（严重级与状态一对一
        反查，关键词两边口径一致：标题 / CVE / 受影响资产）；类型是显示名
        直存字段、服务端请求没有这个字段，留在本地按原文比对。
        """
        def work() -> list[dict[str, Any]]:
            names = self._project_display_names()
            wanted_severity = ""
            if severity and not severity.startswith(ANY_PREFIX):
                wanted_severity = mapping.BACKEND_VULN_SEVERITY.get(severity, "")
                if not wanted_severity:
                    return []
            wanted_status = ""
            if status and not status.startswith(ANY_PREFIX):
                wanted_status = mapping.BACKEND_VULN_STATUS.get(status, "")
                if not wanted_status:
                    return []

            rows = self._list_all_vulns(
                severity=wanted_severity,
                status=wanted_status,
                keyword=keyword,
            )

            out = []
            for v in rows:
                if type and not type.startswith(ANY_PREFIX) and v.vuln_type != type:
                    continue
                key = v.severity
                out.append({
                    "id": v.id,
                    "name": v.title,
                    "type": v.vuln_type or "",
                    "cve": v.cve_id or "—",
                    "asset": v.affected_asset or "—",
                    "severity": mapping.vuln_severity(v.severity),
                    "severity_key": key if key in mapping.VULN_SEVERITY else "info",
                    "status": mapping.vuln_status(v.status),
                    "found": mapping.format_time(v.found_at) or NOT_AVAILABLE,
                    "source": v.source,
                    # 来源的**人话**（T-07-B）：人工登记 / 扫描发现。
                    # 列表列用显示名，`source` 那个代号留给"按来源筛"之类的用途。
                    "source_display": mapping.vuln_source(v.source) if v.source else "",
                    "poc_id": v.poc_id,
                    "description": v.description or "",
                    # 所属项目：原先只带 id、界面也没这一列。导出报告要用到人话项目名，
                    # 而 `names` 上面已经查好了 —— 补上是零成本的（列表视图忽略未知键）。
                    "project": names.get(v.project_id, ""),
                })
            return out

        return self._guard([], work)

    # ------------------------------------------------------------------ POC 库
    def _list_all_pocs(
        self,
        *,
        poc_type: str = "",
        severity: str = "",
        keyword: str = "",
    ) -> list[poc_pb2.Poc]:
        """按游标翻完所有 POC；类型 / 严重级 / 关键词下推给服务端筛。

        POC 的量级在百～千条，一次翻完是可接受的（与漏洞列表同一做法）。
        """
        out: list[poc_pb2.Poc] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = poc_pb2.ListPocsRequest(
                keyword=keyword.strip(),
                type=poc_type,
                severity=severity,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.poc.ListPocs, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取 POC 列表失败：{err}")
            out.extend(resp.pocs)
            cursor = resp.page.next_cursor
            if not cursor or not resp.pocs:
                break
        return out[:MAX_ROWS]

    def pocs(
        self,
        *,
        keyword: str = "",
        type: str = "",
        severity: str = "",
    ) -> list[dict[str, Any]]:
        """POC 库列表（POC 登记批次起为真数据）。

        类型与严重程度**下推**给服务端；两者界面给的都是显示名，这里翻回落库代号
        再发（与漏洞列表同一做法）。认不得的显示名 → 如实返回空，
        **不当作"没有筛选"** —— 那会把"筛 X"变成"全部"。
        """
        def work() -> list[dict[str, Any]]:
            wanted_type = ""
            if type and not type.startswith(ANY_PREFIX):
                wanted_type = mapping.BACKEND_POC_TYPE.get(type, "")
                if not wanted_type:
                    return []
            wanted_severity = ""
            if severity and not severity.startswith(ANY_PREFIX):
                wanted_severity = mapping.BACKEND_VULN_SEVERITY.get(severity, "")
                if not wanted_severity:
                    return []

            rows = self._list_all_pocs(
                poc_type=wanted_type, severity=wanted_severity, keyword=keyword,
            )
            return [
                {
                    "id": p.id,
                    "name": p.title if hasattr(p, "title") else p.name,
                    "cve": p.cve or NOT_AVAILABLE,
                    "type": mapping.poc_type(p.type),
                    "type_key": p.type,
                    "severity": mapping.vuln_severity(p.severity) if p.severity else NOT_AVAILABLE,
                    "severity_key": p.severity or "info",
                    "tags": list(p.tags),
                    # 来源：预置（随程序发布、由「导入预置规则库」带进来）还是自建。
                    # 判据 = tags 里有没有预置标记（唯一出处见 specs/pocs.py 的 PRESET_TAG）。
                    "preset": PRESET_TAG in p.tags,
                    # 声明端口：空 = 这条 POC 没声明端口限制（**不是"不限端口"**，
                    # 是"没写"—— 界面照实说「未声明」）。
                    "scope_ports": list(p.scope_ports),
                    # 模板哈希：给界面看前 12 位就够（它是"内容变没变"的指纹，
                    # 不是给人读的）；完整值仍带在 detail 里。
                    "sha256": p.sha256,
                    "sha256_short": p.sha256[:12] if p.sha256 else NOT_AVAILABLE,
                    "definition": p.definition or "",
                    "template_path": p.template_path or NOT_AVAILABLE,
                    "created": mapping.format_time(p.created_at) or NOT_AVAILABLE,
                    "updated": mapping.format_time(p.updated_at) or NOT_AVAILABLE,
                }
                for p in rows
            ]

        return self._guard([], work)

    # -------------------------------------------------------------- 技能中心
    def _list_all_skills(
        self, *, keyword: str = "", category: str = "", status: str = ""
    ) -> list[skill_pb2.Skill]:
        """按游标翻完技能；分类 / 状态 / 关键词**下推**给服务端（它认代号）。

        技能是一份**能力清单**（量级在个位数到几十条），一次翻完毫无压力 ——
        与 POC 列表同一取舍；量级真的上来时随"服务端分页"待办一起改。
        """
        out: list[skill_pb2.Skill] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = skill_pb2.ListSkillsRequest(
                keyword=keyword.strip(),
                category=category,
                status=status,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.skill.ListSkills, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取技能列表失败：{err}")
            out.extend(resp.skills)
            cursor = resp.page.next_cursor
            if not cursor or not resp.skills:
                break
        return out[:MAX_ROWS]

    @staticmethod
    def _skill_view(s: skill_pb2.Skill) -> dict[str, Any]:
        """技能 → 界面行形状（**核心给得出什么就显示什么**）。

        ⚠️ 风险级别 / 工具显示名 / 工具可用性 / 产出结构**都是核心算好的派生值**，
        这里只做"代号 → 中文"翻译，**不自己按风险级别过滤、也不补默认值** ——
        界面要是自己再判一次，就是同一条语义的第二份实现。
        """
        return {
            "id": s.id,
            "name": s.name,
            "category": mapping.skill_category(s.category),
            "category_key": s.category,
            "description": s.description,
            "version": s.version,
            "status": mapping.skill_status(s.status),
            "status_key": s.status,
            # 绑定工具：显示名由核心算；工具没登记时它为空，那时退回落库代号 ——
            # 让使用者至少看得出"它绑的是哪一个"。
            "tool": s.tool,
            "tool_display": s.tool_display_name or s.tool or NOT_AVAILABLE,
            # false = 绑定的工具当前不可用（没登记 / 外部工具被停用）。
            # 界面据此如实提示，而不是让它看起来能跑。
            "tool_resolved": bool(s.tool_resolved),
            "risk_level": mapping.skill_risk(s.risk_level) or NOT_AVAILABLE,
            "risk_level_key": s.risk_level,
            "input_schema": _skill_params(s.input_schema),
            "input_schema_raw": s.input_schema,
            "output_schema": [
                {
                    "field": f.field,
                    "type": f.type,
                    "desc": f.desc,
                    "optional": bool(f.optional),
                }
                for f in s.output_schema
            ],
            "timeout": int(s.timeout_seconds),
            "timeout_text": f"{s.timeout_seconds} 秒" if s.timeout_seconds else "用工具默认值",
            "max_concurrency": int(s.max_concurrency),
            "created": mapping.format_time(s.created_at) or NOT_AVAILABLE,
            "updated": mapping.format_time(s.updated_at) or NOT_AVAILABLE,
        }

    def skill_stats(self) -> list[dict[str, Any]]:
        """技能中心顶部的统计卡（技能总数 / 已启用 / 已停用）。

        ⚠️ **0 是真的 0 条** —— 数来自核心真查的清单，不是"没接上"。
        """
        def work() -> list[dict[str, Any]]:
            rows = self._list_all_skills()
            enabled = sum(1 for r in rows if r.status == "enabled")
            return [
                {"label": "技能总数", "value": len(rows), "icon": "zap", "tone": "primary"},
                {"label": "已启用", "value": enabled, "icon": "check", "tone": "success"},
                {"label": "已停用", "value": len(rows) - enabled, "icon": "ban", "tone": "neutral"},
            ]

        return self._guard([], work)

    def skills(
        self, *, keyword: str = "", category: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """技能列表（技能中心第一批起为真数据）。

        分类 / 状态下推给服务端；界面给的是显示名，这里翻回落库代号再发。
        认不得的显示名 → **如实返回空**，不当作"没有筛选"
        （那会把"筛 X"静默变成"全部"）。
        """
        def work() -> list[dict[str, Any]]:
            wanted_category = ""
            if category and not category.startswith(ANY_PREFIX):
                wanted_category = mapping.BACKEND_SKILL_CATEGORY.get(category, "")
                if not wanted_category:
                    return []
            wanted_status = ""
            if status and not status.startswith(ANY_PREFIX):
                wanted_status = mapping.BACKEND_SKILL_STATUS.get(status, "")
                if not wanted_status:
                    return []
            rows = self._list_all_skills(
                keyword=keyword, category=wanted_category, status=wanted_status,
            )
            return [self._skill_view(r) for r in rows]

        return self._guard([], work)

    def _enabled_skill_options(self) -> tuple[list[str], dict[str, str]]:
        """已启用技能的"显示名清单 + 名字→id 对照"（技能节点的下拉数据）。

        ⚠️ 这是数据层内的收口：`services.skill.enabled_options` 是给**界面**的
        同一份数据；画布的内存路径（加节点 / 导入定义）走服务层，数据层读回
        节点走这里 —— 两处都按「已启用」筛，判据同源不共享实现（各调各的 RPC）。
        """
        choices = self._enabled_skill_choices()
        pairs = sorted((c["label"], c["value"]) for c in choices)
        return ([n for n, _ in pairs if n],
                {n: sid for n, sid in pairs if n and sid})

    def _enabled_skill_choices(self) -> list[dict[str, Any]]:
        """已启用技能的可搜索选择器选项（名字 / 绑定能力 / 简短说明 / 可用性）。"""
        try:
            rows = self.skills(status="已启用")
        except Exception:  # noqa: BLE001 — 读不到就空着，别让画布打不开
            return []
        choices: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda r: str(r.get("name", "") or "")):
            name = str(row.get("name", "") or "")
            skill_id = str(row.get("id", "") or "")
            if not name or not skill_id:
                continue
            tool_display = str(row.get("tool_display", "") or "")
            description = str(row.get("description", "") or "")
            available = bool(row.get("tool_resolved", True))
            parts: list[str] = []
            if tool_display and tool_display != "—":
                parts.append(f"绑定能力：{tool_display}")
            if not available:
                parts.append("绑定工具当前不可用")
            choices.append({
                "value": skill_id,
                "label": name,
                "description": " · ".join(parts) or description or "已启用技能",
                "detail": description,
                "group": str(row.get("category", "") or "已启用技能"),
                "available": available,
                "unavailable": not available,
            })
        return choices

    def skill_categories(self) -> list[str]:
        """技能分类 —— 产品规格（显示名清单，与 `mapping.SKILL_CATEGORY_NAME` 同一份）。"""
        return list(skill_spec.SKILL_CATEGORIES)

    def skill(self, skill_id: str) -> dict[str, Any] | None:
        """单个技能（技能管理页载入编辑用）。"""
        def work() -> dict[str, Any] | None:
            resp = self._client.call(self._client.skill.ListSkills,
                                     skill_pb2.ListSkillsRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取技能失败：{err}")
            for s in resp.skills:
                if s.id == skill_id:
                    return self._skill_view(s)
            return None

        return self._guard(None, work)

    def skill_detail(self, skill_id: str) -> dict[str, Any] | None:
        """技能详情（与 `skill()` 同源 —— 详情就是这条技能的全部派生字段）。

        详情**不再单独取一次**：核心的 `Skill` 消息已经带齐了详情页要显示的东西
        （含派生出来的风险级别与产出结构）。分两次取只会多一处不一致的可能。
        """
        return self.skill(skill_id)

    # -------------------------------------------------------------- 技能写路径
    def skill_upsert(
        self,
        *,
        skill_id: str = "",
        name: str,
        category: str,
        description: str = "",
        tool: str,
        input_schema: str,
        timeout_seconds: int = 0,
        max_concurrency: int = 1,
    ) -> dict[str, Any]:
        """新建或编辑一个技能（写路径：核心侧走审计三段式）。

        分类给的是**显示名**，这里翻回代号；翻不出来直接报错 ——
        发一个空分类过去会被核心拒（那边也校验），但错误信息不如这里说得清楚。
        """
        category_code = mapping.BACKEND_SKILL_CATEGORY.get(category, "")
        if not category_code:
            raise CoreUnavailable(f"技能分类「{category}」不认识，无法保存")
        resp = self._client.call(self._client.skill.UpsertSkill, skill_pb2.UpsertSkillRequest(
            id=skill_id,
            name=name,
            category=category_code,
            description=description,
            tool=tool,
            input_schema=input_schema,
            timeout_seconds=int(timeout_seconds),
            max_concurrency=int(max_concurrency),
        ))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {
            "created": bool(resp.created),
            "skill": self._skill_view(resp.skill),
        }

    def skill_set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        """启用 / 停用（写路径）。返回**回读过的**那条技能。"""
        resp = self._client.call(self._client.skill.SetSkillEnabled,
                                 skill_pb2.SetSkillEnabledRequest(id=skill_id, enabled=enabled))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return self._skill_view(resp.skill)

    def skill_delete(self, skill_id: str) -> dict[str, Any]:
        """删除技能（**硬删行**）。返回删掉的那条名字 —— 界面要如实报告"删了哪个"。"""
        resp = self._client.call(self._client.skill.DeleteSkill,
                                 skill_pb2.DeleteSkillRequest(id=skill_id))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"name": resp.name}

    def skill_import_presets(self) -> dict[str, Any]:
        """导入**随程序发布**的预置技能（技能库空态 / 页头的入口）。

        幂等：同名已存在的算「跳过」—— 重复点不该报错，也不该覆盖使用者改过的那条
        （判重在核心的**唯一入库路径**里，与手工新建同一条路）。

        ⚠️ **失败条目逐条点名**（不合并成一句"有 K 条失败"）：一条坏预置要能被
        指名道姓地找出来 —— 与 POC 预置导入同一口径。
        """
        resp = self._client.call(self._client.skill.ImportPresetSkills,
                                 skill_pb2.ImportPresetSkillsRequest())
        err = _status_error(resp)
        if err:
            # 预置清单读不出来 = **程序自带清单**的问题，不是使用者的输入问题。
            raise CoreUnavailable(err)
        return {
            "total": int(resp.total),
            "installed": int(resp.installed),
            "skipped": int(resp.skipped),
            "failed": [{"name": f.name, "reason": f.reason} for f in resp.failed],
        }

    # -------------------------------------------------------------- 资产关系链
    def asset_relations(self) -> dict[str, Any]:
        """资产关系链（2026-10-08 关系链批起为真数据）。

        ## 诚实边界

        - 服务端**最多返回 500 条**（`maxRelationsPerQuery`），但 `total` 是**真实总数**
          —— 界面据此写「共 N 条，本页显示 M 条」，**不静默截断**；
        - 「来源任务」用任务的人话标题；查不到时**透出原始编号**（不编）；
        - 关系代号翻中文走 `mapping.asset_relation_type`（认不得的**原样透出**）。

        ⚠️ 这个方法是**连实现一起加回来**的 —— 它的声明曾在 2026-09-21 被删
        （当时没有任何实现，界面挂着永远空白的页签）。别只把声明加回来。
        """
        def work() -> dict[str, Any]:
            req = asset_pb2.ListAssetRelationsRequest()
            resp = self._client.call(self._client.asset.ListAssetRelations, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取资产关系失败：{err}")

            task_titles = {t.id: _task_title(t) for t in self._list_all_tasks()}
            rows = [{
                "id": r.id,
                "relation": mapping.asset_relation_type(r.relation_type),
                "relation_code": r.relation_type,
                # 原始编号与 RFC 3339 原值：关系图（2026-10-26 拍板 A 方案）
                # 按 id 认邻居、按 last_seen 原值算"最近确认过没有"——
                # 显示值（名字 / 已格式化时间）干不了这两件事。
                "from_id": r.from_asset_id,
                "to_id": r.to_asset_id,
                "from": r.from_asset_name,
                "from_type": r.from_asset_type,
                "to": r.to_asset_name,
                "to_type": r.to_asset_type,
                "source": task_titles.get(r.source_task_id, r.source_task_id)
                          or NOT_AVAILABLE,
                "first_seen": mapping.format_time(r.first_seen_at) or NOT_AVAILABLE,
                "last_seen": mapping.format_time(r.last_seen_at) or NOT_AVAILABLE,
                "last_seen_at": r.last_seen_at or "",
            } for r in resp.relations]
            return {"relations": rows, "total": int(resp.total)}

        return self._guard({"relations": [], "total": 0}, work)

    # -------------------------------------------------------------- 资产变化
    def _list_all_changes(self, *, change_type: str = "") -> list[asset_pb2.AssetChange]:
        """按游标翻完所有资产变化（变化类型可下推给服务端筛）。"""
        out: list[asset_pb2.AssetChange] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = asset_pb2.ListAssetChangesRequest(
                change_type=change_type,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.asset.ListAssetChanges, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取资产变化失败：{err}")
            out.extend(resp.changes)
            cursor = resp.page.next_cursor
            if not cursor or not resp.changes:
                break
        return out[:MAX_ROWS]

    def asset_changes(
        self,
        *,
        keyword: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """资产变化流水（变化记录批次起为真数据）。

        「变化前 / 变化后」是后台状态代号（open / closed）翻成中文显示；
        首次发现没有"变化前"，如实显示「—」。来源任务显示任务标识
        （与任务列表同一构造器），找不到时原样透出编号 —— 不装看不见。

        「变化类型」一对一反查后**下推**给服务端；关键词搜的是资产显示名、
        服务端没有这个筛选字段，留在本地。
        """
        def work() -> list[dict[str, Any]]:
            wanted_type = ""
            if type and not type.startswith(ANY_PREFIX):
                wanted_type = mapping.BACKEND_ASSET_CHANGE_TYPE.get(type, "")
                if not wanted_type:
                    return []  # 认不得的变化类型：如实空

            out = self._list_all_changes(change_type=wanted_type)

            task_titles = {t.id: _task_title(t) for t in self._list_all_tasks()}

            rows = []
            for c in out:
                view = {
                    "id": c.id,
                    "asset": c.asset_name,
                    "type": mapping.asset_change_type(c.change_type),
                    "before": mapping.asset_state(c.before_value) if c.before_value else NOT_AVAILABLE,
                    "after": mapping.asset_state(c.after_value),
                    "source": task_titles.get(c.source_task_id, c.source_task_id),
                    "time": mapping.format_time(c.changed_at) or NOT_AVAILABLE,
                }
                if keyword and keyword.lower() not in c.asset_name.lower():
                    continue
                rows.append(view)
            return rows

        return self._guard([], work)

    # ------------------------------------------------------------------ 探测任务
    def recon_stats(self) -> list[dict[str, Any]]:
        """探测任务页顶部的统计卡：任务总数 / 运行中 / 已完成 / 失败。

        口径与探测任务列表一致：只统计探测类任务（recon / port_scan）——
        将来接入漏洞扫描等其它任务类型后，它们只进任务中心，不进本页数字。
        计数**下推**给服务端：`page.total` 就是后台 COUNT 的结果，
        每个计数一次 page_size=1 的请求，只搬数字不搬行 ——
        「失败」对应三个后台代号，逐代号相加，一个都不能少。
        """
        def work() -> list[dict[str, Any]]:
            type_codes = sorted(RECON_TASK_TYPES)
            total = sum(
                self._task_count(type_code=c) for c in type_codes)
            count = {display: 0 for display in ("运行中", "已完成", "失败")}
            for display in count:
                for code in mapping.TASK_STATUS_CODES.get(display, ()):
                    count[display] += sum(
                        self._task_count(status_code=code, type_code=c)
                        for c in type_codes)
            return [
                {"label": "任务总数", "value": total, "icon": "radar",
                 "tone": "primary"},
                {"label": "运行中", "value": count["运行中"], "icon": "play",
                 "tone": "primary"},
                {"label": "已完成", "value": count["已完成"], "icon": "check-circle",
                 "tone": "success"},
                {"label": "失败", "value": count["失败"], "icon": "x-circle",
                 "tone": "danger"},
            ]

        return self._guard([], work)

    def recon_tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """探测任务列表（与任务中心同源，本页换「探测类型」列的叫法）。

        类型按**能力**显示：工具对得上能力名的（如「内置 subdomain」→
        「子域名枚举」）用能力名，对不上的退回任务类型中文名。

        筛选分层：项目 / 状态下推（同 tasks()，状态按代号拆请求合并），
        「只看探测类任务」的口径限制也下推（recon + port_scan 两个类型
        代号）；「探测类型」筛选按工具显示名映射、服务端没有按 tool 筛的
        字段，留在本地 —— 关键词同理（同 tasks()）。
        """
        def work() -> list[dict[str, Any]]:
            status_codes: tuple[str, ...] = ("",)
            if status and not status.startswith(ANY_PREFIX):
                codes = tuple(mapping.TASK_STATUS_CODES.get(status, ()))
                if not codes:
                    return []
                status_codes = codes

            rows = self._list_tasks_where(
                status_codes=status_codes,
                type_codes=tuple(sorted(RECON_TASK_TYPES)),
            )

            out = []
            for t in rows:
                view = {
                    "id": t.id,
                    "name": _task_title(t),
                    "target": (t.target or "").strip() or NOT_AVAILABLE,
                    "type": _recon_type_of(t),
                    "status": mapping.task_status(t.status),
                    "started": mapping.format_time(t.started_at) or NOT_AVAILABLE,
                    "cost": mapping.format_duration(t.started_at, t.finished_at)
                            or NOT_AVAILABLE,
                }
                if keyword and keyword.lower() not in _search_text(t).lower():
                    continue
                if type and not type.startswith(ANY_PREFIX) and view["type"] != type:
                    continue
                out.append(view)
            return out

        return self._guard([], work)

    # ------------------------------------------------------------------ 发现结果
    def recon_results(
        self,
        *,
        keyword: str = "",
        type: str = "",
        state: str = "",
    ) -> list[dict[str, Any]]:
        """发现结果（结果入库 / 子域名收集批次起为真数据）。

        ## 两个来源，一个列表

        - 端口发现 = scan_results 的 open 行（ListScanResults），入库状态由
          资产联动推导（自动入库 → 「已入库」）；
        - 子域名等非端口发现 = findings 表（ListFindings），入库状态是
          存在行里的（pending → 「待确认」，复核走 ReviewFinding）。

        ## 关联资产（发现 ↔ 资产打通批次）

        每行带 `asset`（关联资产的显示名，没对上显示「—」）与 `asset_id`：
        端口行按后台自带的 asset_id 对上；人工确认入库的子域名按
        （项目, 值=主机名）对上台账里的「子域名」资产。对不上不猜。

        ## 诚实边界

        - 类型：筛一个后端没有的类型 → 返回空（没有来源）；
        - 「已忽略」只有人工复核过才有（ReviewFinding 批次起为真数据）。

        ## 筛选怎么下推

        - 类型能对上发现代号的一律下推（`mapping.BACKEND_FINDING_TYPE`），
          只查 findings 这一个来源；筛「端口」则只查扫描结果来源；
        - 入库状态是语义推导：扫描结果只会是「已入库 / —」，所以筛
          「待确认 / 已忽略」时端口来源根本不用取 —— 不改结果，省一趟取数；
        - 入库状态本身服务端没有筛选字段，仍按显示值在本地筛；
        - 关键词同上（服务端无字段），本地筛。
        """
        def work() -> list[dict[str, Any]]:
            selected_type = type if (type and not type.startswith(ANY_PREFIX)) else ""
            selected_state = state if (state and not state.startswith(ANY_PREFIX)) else ""

            # 先判定两个来源各要不要取（判定依据是语义，不是猜）：
            #   扫描结果只产「端口」、状态只会是「已入库 / —」；
            #   findings 表没有「端口」类型。
            want_ports = True
            want_findings = True
            find_type_code = ""  # 空 = findings 不按类型筛
            if selected_type == "端口":
                want_findings = False
                if selected_state in ("待确认", "已忽略"):
                    return []  # 两个条件互相矛盾，如实空
            elif selected_type:
                find_type_code = mapping.BACKEND_FINDING_TYPE.get(
                    selected_type, "")
                if not find_type_code:
                    return []  # 后端没有这个类型，如实空（不当成"没有筛选"）
                want_ports = False
            if selected_state in ("待确认", "已忽略"):
                want_ports = False

            # ---- 来源一：端口发现（open 扫描结果 + 资产联动）----
            ports: list[task_pb2.ScanResult] = []
            if want_ports:
                cursor = ""
                while len(ports) < MAX_ROWS:
                    req = task_pb2.ListScanResultsRequest(
                        page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor)
                    )
                    resp = self._client.call(self._client.task.ListScanResults, req)
                    err = _status_error(resp)
                    if err:
                        raise CoreUnavailable(f"读取发现结果失败：{err}")
                    ports.extend(resp.results)
                    cursor = resp.page.next_cursor
                    if not cursor or not resp.results:
                        break

            # ---- 来源二：子域名等通用发现（findings 表）----
            generic: list[task_pb2.Finding] = []
            if want_findings:
                cursor = ""
                while len(generic) < MAX_ROWS:
                    req = task_pb2.ListFindingsRequest(
                        finding_type=find_type_code,
                        page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
                    )
                    resp = self._client.call(self._client.task.ListFindings, req)
                    err = _status_error(resp)
                    if err:
                        raise CoreUnavailable(f"读取发现结果失败：{err}")
                    generic.extend(resp.findings)
                    cursor = resp.page.next_cursor
                    if not cursor or not resp.findings:
                        break

            task_titles = {t.id: _task_title(t) for t in self._list_all_tasks()}

            # 关联资产（发现 ↔ 资产打通批次）：端口行自带 asset_id；
            # 人工确认入库的子域名按（项目, 值=主机名）对上台账里的「子域名」资产。
            # 对不上就是「—」—— 不猜"大概是哪条"。
            assets_by_id: dict[str, asset_pb2.Asset] = {}
            subdomain_by_key: dict[tuple[str, str], asset_pb2.Asset] = {}
            for a in self._list_all_assets():
                assets_by_id[a.id] = a
                if a.type == "子域名":
                    subdomain_by_key.setdefault((a.project_id, a.name), a)

            def _linked_asset(row_type: str, asset_id: str, project_id: str,
                              value: str) -> tuple[str, str]:
                """（显示名, 资产编号）。没对上返回（「—」, ""）。"""
                a = assets_by_id.get(asset_id)
                if a is None and row_type == "子域名":
                    a = subdomain_by_key.get((project_id, value))
                if a is None:
                    return NOT_AVAILABLE, ""
                return a.name, a.id

            # 统一形状，带原始时间戳用于排序（格式化后的字符串不能作排序依据）
            merged: list[tuple[str, dict[str, Any]]] = []
            for r in ports:
                asset_name, asset_id = _linked_asset(
                    "端口", r.asset_id, r.project_id, f"{r.host}:{r.port}")
                merged.append((r.scanned_at, {
                    "id": r.id,
                    "value": f"{r.host}:{r.port}",
                    "type": "端口",  # scan_results 第一批只承载端口结果
                    "source": r.target or NOT_AVAILABLE,
                    "task": task_titles.get(r.task_id, r.task_id),
                    "task_id": r.task_id,
                    "state": "已入库" if r.asset_id else NOT_AVAILABLE,
                    "asset": asset_name,
                    "asset_id": asset_id,
                    "found_at": r.scanned_at,
                }))
            for f in generic:
                asset_name, asset_id = _linked_asset(
                    mapping.finding_type(f.finding_type), "", f.project_id, f.value)
                merged.append((f.found_at, {
                    "id": f.id,
                    "value": f.value,
                    "type": mapping.finding_type(f.finding_type),
                    "source": f.source_target or NOT_AVAILABLE,
                    "task": task_titles.get(f.task_id, f.task_id),
                    "task_id": f.task_id,
                    "state": mapping.finding_ingest_state(f.ingest_state),
                    "asset": asset_name,
                    "asset_id": asset_id,
                    "found_at": f.found_at,
                }))
            merged.sort(key=lambda pair: pair[0], reverse=True)  # 最新发现在前

            rows = []
            for found_at, view in merged:
                view["found"] = mapping.format_time(found_at) or NOT_AVAILABLE
                if type and not type.startswith(ANY_PREFIX) and view["type"] != type:
                    continue
                if state and not state.startswith(ANY_PREFIX) and view["state"] != state:
                    continue
                if keyword:
                    hay = f"{view['value']} {view['source']}".lower()
                    if keyword.lower() not in hay:
                        continue
                rows.append(view)
            return rows

        return self._guard([], work)

    # ------------------------------------------------------------------ 首页
    def _project_stats(self) -> dashboard_pb2.GetProjectStatsResponse:
        """单项目聚合（核心 `GetProjectStats`）：安全数据 + 任务状态。

        ⚠️ 与项目详情（`project_detail()`）**共用这一处** —— 两处各调一次
        "取项目统计"就多出一份口径，将来字段一改必漏一处。

        失败**抛 `CoreUnavailable`**（与 `_list_all_assets` 等底层取数同一纪律），
        由调用方按自己的语义决定是"保持原样"还是"如实为空"。
        """
        resp = self._client.call(
            self._client.dashboard.GetProjectStats,
            dashboard_pb2.GetProjectStatsRequest(),
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"读取项目统计失败：{err}")
        return resp

    def dashboard(self) -> dict[str, Any]:
        """Workspace dashboard: current project + platform runtime only.

        Cross-project business aggregates and trends are intentionally absent.
        """

        scope = self._guard(None, self._project_stats)
        runtime = self.health()

        overview: dict[str, Any] = {}
        project_meta: project_pb2.Project | None = None
        current = current_runtime()
        pid = str(getattr(current, "project_id", "") or "") if current is not None else ""
        if pid:
            project_meta = next(
                (p for p in self._guard([], self._list_all_projects)
                 if p.id == pid),
                None,
            )
        if project_meta is not None:
            overview["projects"] = [
                {"label": "项目状态",
                 "value": mapping.project_status(project_meta.status),
                 "icon": "check-circle", "tone": "primary"},
                {"label": "RoE 档位",
                 "value": project_meta.roe_level or NOT_AVAILABLE,
                 "icon": "shield-check", "tone": "primary"},
                {"label": "创建日期",
                 "value": (mapping.format_time(project_meta.created_at) or
                           NOT_AVAILABLE)[:10],
                 "icon": "calendar", "tone": "neutral"},
                {"label": "最近更新",
                 "value": (mapping.format_time(project_meta.updated_at) or
                           NOT_AVAILABLE)[:10],
                 "icon": "clock", "tone": "neutral"},
            ]
        if scope is not None:
            # 安全数据概览：四个格子与协议 `SecurityStats` 的四个字段**逐一对上**。
            # ⚠️ 「严重」「高危」是**分开**的两个数，不合并成"高风险漏洞" ——
            #    合并会丢掉信息（严重 1 / 高危 12 比"高风险 13"有用得多）；
            #    需要合并口径的地方（项目列表的「风险」筛选）用的是核心那份判据。
            sec = scope.security
            overview["security"] = [
                {"label": "资产总数", "value": int(sec.assets), "icon": "database",
                 "tone": "primary"},
                {"label": "漏洞总数", "value": int(sec.vulns), "icon": "bug",
                 "tone": "primary"},
                {"label": "严重", "value": int(sec.critics), "icon": "alert-circle",
                 "tone": "danger"},
                {"label": "高危", "value": int(sec.high), "icon": "alert-triangle",
                 "tone": "warning"},
            ]
            # 标签取自首页自身的定义（`_SKELETON_BLOCKS` 的「任务概览」一行）
            t = scope.tasks
            overview["tasks"] = [
                {"label": "运行中", "value": int(t.running), "icon": "play",
                 "tone": "primary"},
                {"label": "等待中", "value": int(t.pending), "icon": "clock",
                 "tone": "warning"},
                {"label": "已完成", "value": int(t.succeeded), "icon": "check-circle",
                 "tone": "success"},
                {"label": "失败", "value": int(t.failed), "icon": "x-circle",
                 "tone": "danger"},
            ]

        def recent_projects() -> list[dict[str, Any]]:
            if project_meta is None:
                return []
            return [{
                "name": project_meta.name,
                "status": mapping.project_status(project_meta.status),
                "updated": mapping.format_time(project_meta.updated_at)
                or NOT_AVAILABLE,
            }]

        # 系统状态：健康检查逐组件上报（P0-2 定案：只显示后台真实上报的组件，
        # 不按设计稿补"工具集 / MCP"这类后台还没有的行）。
        _COMPONENT_ICONS = {
            "core": "server", "database": "database", "audit": "shield-lock",
            "ai": "sparkles", "rag": "book-open", "outbound": "shield-check",
        }
        # 右侧「补充信息」列的**短版措辞**（2026-10-02 所有者红框裁定，方案 2）。
        # ⚠️ 这里给的只是核心那句说明的短版，**完整原文仍随 note 走行悬停**，
        #    一个字都不丢。措辞集中在这一张表里 —— 要改说法只改这里，
        #    别散到界面代码里（散开就必然分叉）。
        _COMPONENT_META_SHORT = {
            # 核心原文：「任务出站出口（任务授权集）已接入执行链；给外挂工具子进程用的
            # 代理转发尚未实现」（2026-10-15 改准）。
            # 短版**只留没做的那半**：状态列这一格是「未就绪」，
            # 旁边配一句"已接入"会自相矛盾（原文随行悬停，一个字不丢）。
            "outbound": "代理转发未实现",
            # 核心原文：「未启用（未配置 Python 解释器，用 -ai-python 或
            # SAGEPT_AI_PYTHON 指定）」
            "ai": "未配置解释器",
        }

        def system_status() -> list[dict[str, Any]]:
            resp = self._client.health()
            rows = []
            for comp in resp.components:
                healthy = bool(comp.healthy)
                # 状态列只放**短词**（正常 / 未就绪 / 异常）——把核心的长说明
                # 整句塞进状态列会把整列的节奏打乱（所有者红框裁定
                # 2026-10-02），说明原文随 note 字段走行悬停提示，不静默丢失。
                # 色彩语义：有解释的不健康（如出站代理骨架，不是故障）=
                # 「未就绪」警示橙；无解释的不健康才是「异常」红。
                note = str(comp.note or "").strip()
                # 补充信息列：**核心给得出才有**（没有的行界面整格不建，
                # 不预留空位 —— 原先那格恒占 84 点、每行右侧空一片）。
                # 核心程序那行放核心自己上报的版本号：它是协议里的独立字段，
                # 直接取即可，**不去拆**核心那句 `go … / …/…` 的说明
                # （拆字符串会因核心改格式而静默失效）。
                if comp.name == "core":
                    meta = str(resp.version or "").strip()
                else:
                    meta = _COMPONENT_META_SHORT.get(comp.name, "")
                rows.append({
                    "icon": _COMPONENT_ICONS.get(comp.name, "server"),
                    "name": mapping.component_name(comp.name),
                    "status": "正常" if healthy else ("未就绪" if note else "异常"),
                    "tone": "success" if healthy else ("warning" if note else "danger"),
                    "note": note,
                    "meta": meta,
                })
            return rows

        # 漏洞风险分布：按五个严重程度分档（严重 / 高危 / 中危 / 低危 / 信息）。
        #
        # ⚠️ 只出"哪一档、几条"，**不出颜色** —— 颜色由界面侧按
        #    `tokens.SEVERITY` 取（视觉真相源唯一在 `app/ui/theme/`，
        #    数据层引界面层的调色板会把两个方向绑死）。
        #
        # ⚠️ 口径与上面「安全数据概览 · 漏洞总数」**必须同一个**（窗口作用域 `pid`
        #    带下去）：那张卡显示的是"当前项目有几条漏洞"，环形图却是全平台的话，
        #    同一屏就会出现"上面 3 条、下面五档加起来 40 条"的自相矛盾。
        def risk_distribution() -> dict[str, Any]:
            counts = {
                code: self._count_vulns(severity=code)
                for code, _name in _SEVERITY_ORDER
            }
            known = sum(counts.values())
            # 防御：万一库里存了五档之外的严重程度（写入侧 `ValidVulnSeverity` 有校验，
            # 正常不会发生），把差额并入「信息」档 —— 保证"五档之和 == 中间显示的总数"，
            # 环形图不会出现"几块加起来对不上总数"的自相矛盾。
            total = max(self._count_vulns(), known)
            counts["info"] += total - known
            return {
                "total": total,
                "segments": [
                    {"name": name, "severity": code, "value": counts[code]}
                    for code, name in _SEVERITY_ORDER
                ],
            }

        # 快速操作：六个常用入口，每一项都落在**真实存在**的页面上。
        # ⚠️ `page` 里的 key 必须能在 `navigation/structure.py::NAV_GROUPS` 里找到；
        #    写一个不存在的 key，跳转是**静默不动**的（越界静默 return）——
        #    那就成了一个"点了没反应的假按钮"。`check_backend_ui.py` 有断言钉住。
        quick_actions = [
            {"label": "创建项目", "icon": "folder", "tone": "primary",
             "page": "project_management"},
            {"label": "启动扫描", "icon": "radar", "tone": "primary",
             "page": "recon"},
            {"label": "AI 助手", "icon": "message", "tone": "primary",
             "page": "ai_assistant"},
            {"label": "创建任务", "icon": "tasks", "tone": "primary",
             "page": "task_center"},
            {"label": "管理资产", "icon": "database", "tone": "primary",
             "page": "asset_center"},
            {"label": "查看漏洞", "icon": "bug", "tone": "primary",
             "page": "vuln_center"},
        ]

        data: dict[str, Any] = {
            "overview": overview,
            "runtime": runtime,
            "recent_projects": self._guard([], recent_projects),
            "system_status": self._guard([], system_status),
            "recent_activities": self._guard([], self.recent_activities),
            "quick_actions": quick_actions,
        }
        # ⚠️ 取不到时**不放 `risk` 这个键**（放一个空 dict 更糟）：页面按"数据层
        #    有没有给这一块"决定用真卡还是占位卡（`dashboard.py::_real_card`），
        #    给个空 dict 会建出一张读不到 `segments` 的坏卡。
        risk = self._guard(None, risk_distribution) if scope is not None else None
        if risk is not None:
            data["risk"] = risk
        return data

    def recent_activities(self) -> list[dict[str, Any]]:
        """首页「最近活动」——核心本次运行以来发布的事件（GetRecentEvents）。

        ## 诚实边界

        事件是**通知**、不落库（核心设计定案）：这里只能看到核心进程本次
        启动以来的活动；重启后从零开始 —— 不是"没发生过"，是"没在内存里"。
        界面卡片在列表为空时如实说明这一点。
        """
        resp = self._client.call(
            self._client.event.GetRecentEvents,
            event_pb2.GetRecentEventsRequest(limit=100),
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"读取最近活动失败：{err}")

        titles = {t.id: _task_title(t) for t in self._list_all_tasks()}
        # Recent 按发生顺序返回，界面要"最新在上"
        return [_activity_item(e, titles) for e in reversed(resp.events)]

    # ------------------------------------------------------------------ 探测能力
    def recon_capabilities(self) -> list[dict[str, Any]]:
        """探测能力清单 = 内置规格 + **已登记且启用**的外部工具（批次 B）。

        外部工具条目是**动态**的（来自登记表），不能写进规格常量，所以在这
        一层拼上。字段口径与内置条目一致（key / name / icon / description /
        tool / enabled），另加两个界面要用的字段：

            type_code  —— 后台任务类型（外部 nmap 是端口扫描，其余按探测走 recon）
            ports_mode —— 端口框语义：none 不收 / required 必填 / optional 可留空
            ports_hint —— 端口框的说明文字（禁用时给使用者看原因）

        已禁用 / 未登记的工具**不出现**在表单里：建出来的任务只会被核心拒绝。
        """
        base = [dict(item) for item in self._inner.recon_capabilities()]
        ports_rule = {
            "subfinder": ("none", "子域名枚举不需要端口（DNS 查询）"),
            "httpx": ("optional",
                      "留空 = 由工具默认探测 80 / 443（可填端口，多个用逗号分隔）"),
            "nmap": ("required", "外部 nmap 必须填端口集（不填会被当成全端口扫描，范围不可控）"),
        }
        icons = {"subfinder": "network", "httpx": "monitor", "nmap": "scan"}
        for row in self.external_tools():
            if row["status"] == "已禁用":
                continue
            # ⚠️ **nuclei 不出现在探测任务的能力里**（2026-09-20 T-07-C）：
            # 它要带"跑哪些模板"这个参数，而模板来自 POC 库 —— 那是
            # 「漏洞中心 → 发起扫描」的事。放进来等于给一个**能建但跑不了**的入口
            # （核心那边也会拒，见 `executor/external.go` 的 nuclei 分支）。
            # 两边都拦是**有意的**：界面拦是为了不让人白点一次，核心拦是单点强制。
            if row["kind"] == "nuclei":
                continue
            mode, hint = ports_rule.get(row["kind"], ("none", "该外部工具不接受端口"))
            base.append({
                "key": f"ext_{row['id']}",
                "name": f"外部 {row['name']}",
                "icon": icons.get(row["kind"], "wrench"),
                "description": f"外部工具（{row['kind']}）："
                               "产出与内置工具同一口径进发现结果待人工复核",
                "tool": row["id"],
                "enabled": True,
                "type_code": "port_scan" if row["kind"] == "nmap" else "recon",
                "ports_mode": mode,
                "ports_hint": hint,
            })
        return base

    # ------------------------------------------------------------------ 外部工具
    def _sync_external_names(self) -> None:
        """把外部工具的 id → 显示名刷进翻译表（任务行的 `tool` 是那个 id）。

        失败一律静默跳过（连不上、旧核心没有这个接口、后台报错）：
        任务照样按内置口径显示类型名，不因为"翻译不上"让整页取数崩掉 ——
        「显示得糙一点」比「页面打不开」代价小得多。
        """
        try:
            resp = self._client.call(
                self._client.tools.ListExternalTools,
                tools_pb2.ListExternalToolsRequest(),
            )
        except (CoreUnavailable, AttributeError, TypeError):
            return
        if _status_error(resp):
            return
        set_external_tool_names({t.id: f"外部 {t.name}" for t in resp.tools})

    def builtin_tools(
        self, *, keyword: str = "", kind: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """内置工具登记（**核心编译进去的能力**，只读）。

        ⚠️ 与外部工具的**根本区别**（别把两者当成同一类东西）：内置工具是核心里的
        静态表，不落库、不可增删、不可改路径，因此它**根本没有**版本 / 安装路径 /
        启用状态 / 调用次数 / 最近调用这些属性 —— 那些是"装在你机器上的东西"才有的。
        给不出来就填 `NOT_AVAILABLE`（「—」），**绝不用 0 或默认值凑一行看起来完整的
        数据**：`0 次调用` 是个**结论**，而事实是"核心不统计这个"。

        后台的 ListBuiltinTools 没有筛选字段（登记量级是个位数），所以关键词与类别
        全部留在本地筛 —— 不假装下推。`status` 没有对应的真数据口径（内置工具不存在
        "未安装 / 版本过旧"），选了非「全部」的值就如实返回空，不猜。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.tools.ListBuiltinTools,
                tools_pb2.ListBuiltinToolsRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取内置工具失败：{err}")

            rows = [_builtin_tool_view(t) for t in resp.tools]

            kw = (keyword or "").strip().lower()
            if kw:
                rows = [r for r in rows
                        if kw in r["name"].lower()
                        or kw in r["kind"].lower()
                        or kw in r["usage"].lower()]
            if _is_unsupported(kind):
                rows = [r for r in rows if r["kind"] == kind]
            if _is_unsupported(status):
                # 内置工具没有"状态"这个概念 —— 选具体状态 = 筛一个不存在的口径。
                # 如实返回空，不把"没有这个概念"当成"全部"。
                return []
            return rows

        return self._guard([], work)

    def external_tools(
        self, *, keyword: str = "", mode: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """外部工具台账（外部工具批次 A 起为真数据）。

        后台的 ListExternalTools 没有任何筛选字段（登记量级是个位数），
        所以关键词 / 状态全部留在本地筛 —— 不假装下推。
        `mode`（接入方式）是旧设计图的筛选项：P0 定案后外部工具只有
        「本地可执行文件」一种接入方式，该筛选已没有对应的真数据口径，
        选了非「全部」的值就如实返回空，不猜。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.tools.ListExternalTools,
                tools_pb2.ListExternalToolsRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取外部工具失败：{err}")

            rows = [_external_tool_view(t) for t in resp.tools]

            if _is_unsupported(mode):
                # 接入方式只剩「本地可执行文件」一种；选具体值等于筛这一种
                if mode != "本地可执行文件":
                    return []
            kw = (keyword or "").strip().lower()
            if kw:
                rows = [r for r in rows
                        if kw in r["name"].lower() or kw in r["command"].lower()]
            if _is_unsupported(status):
                rows = [r for r in rows if r["status"] == status]
            return rows

        return self._guard([], work)

    # ------------------------------------------------------------------ 三库一目录
    def data_resources(self) -> list[dict[str, Any]]:
        """「三库一目录」的实测占用与可用性（★ C-45，2026-10-13 起为真数据）。

        **核心给事实**（字节数 / 量没量到 / 健不健康 / 量的是哪里），
        **界面给产品定义**（中文名 / 技术形态 / 职责说明 / 上限策略），
        按 `key` 合并 —— 见 `_storage_usage_rows`。

        ⚠️ 返回里的 `quota_bytes` 是**上限策略**，不是实测值：设计 §7.7.2
        只写了"监控 data/ 目录大小"而**没定阈值**，这组数字由所有者拍板
        （★ C-45）。界面必须标明它是策略，别让它看起来像量出来的。

        连不上核心时返回空列表（`_guard`），界面据此显示「核心未连接」——
        **不是**显示四块 0。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.system.GetStorageUsage,
                system_pb2.GetStorageUsageRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取存储占用失败：{err}")
            return _storage_usage_rows(resp.items)

        return self._guard([], work)

    # ------------------------------------------------------------------ 备份与恢复（★ 2026-10-25 接真）
    #: 恢复要**先自动备份当前数据**再验包暂存（两段式的第一段），业务库 +
    #: 审计链整拷一遍 —— 默认 2 秒的通道超时肯定不够，必须给足。
    RESTORE_TIMEOUT_SECONDS = 120.0
    #: 备份是有界动作流（不是事件订阅），同样给足整条流的期限。
    BACKUP_TIMEOUT_SECONDS = 120.0

    def backup_info(self) -> dict[str, Any]:
        """备份目录实况（备份卡一次取数）。

        返回 `{target, kept, count, last_time, last_size, items, note}`；
        核心没连时是**空字典**（`_guard`）—— 与「一个备份都没有」是两回事，
        界面必须分开：前者整卡「核心未连接」，后者显示"还没有备份"。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.system.ListBackups,
                system_pb2.ListBackupsRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取备份信息失败：{err}")
            items = [
                {"name": it.name, "bytes": int(it.bytes or 0), "created_at": it.created_at}
                for it in resp.items
            ]
            last = items[0] if items else None
            return {
                "target": resp.target or "backups/",
                "kept": int(resp.kept or 0),
                "count": len(items),
                "last_time": last["created_at"] if last else "",
                "last_size": last["bytes"] if last else 0,
                "items": items,
                "note": settings_spec.BACKUP_CONTENT_NOTE,
            }

        return self._guard({}, work)

    def backup_now(self) -> dict[str, Any]:
        """「立即备份」。返回 `{name, path}`；失败原因**原话**在 `last_error`。

        核心失败也回一帧带错误码的收尾帧（不中断流不装死），所以失败原因能
        原话带回；流提前断掉（连收尾帧都没有）按核心不可用处理 —— 两种失败
        对使用者是一回事：备份没成，看原因。
        """
        def work() -> dict[str, Any]:
            stream = self._client.watch(
                self._client.system.BackupData,
                system_pb2.BackupDataRequest(),
                timeout=self.BACKUP_TIMEOUT_SECONDS,
            )
            done_frame = None
            while True:
                try:
                    frame = next(stream)
                except StopIteration:
                    break
                except grpc.RpcError as exc:
                    detail = exc.details() if hasattr(exc, "details") else str(exc)
                    raise CoreUnavailable(f"备份中断：{detail}") from exc
                if frame.done:
                    done_frame = frame
                    break
            if done_frame is None:
                raise CoreUnavailable("备份流提前结束（核心没给收尾帧）")
            err = _status_error(done_frame)
            if err:
                raise CoreUnavailable(f"备份失败：{err}")
            path = done_frame.path or ""
            return {"name": path.rsplit("/", 1)[-1], "path": path}

        return self._guard({}, work)

    def restore_backup(self, name: str) -> dict[str, Any]:
        """「从备份恢复」—— 两段式的第一段：验包 + 暂存，**重启应用后生效**。

        返回 `{staged, restart_required, message, pre_backup}`；核心拒了
        （坏包 / 已有暂存 / 备份不存在）时 raise，原话带回 —— 恢复被拒的
        每一个字都是人话，界面原样展示，不翻译成"失败"两个字完事。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.system.RestoreData,
                system_pb2.RestoreDataRequest(backup_path=(name or "").strip()),
                timeout=self.RESTORE_TIMEOUT_SECONDS,
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"恢复被拒绝：{err}")
            return {
                "staged": bool(resp.staged),
                "restart_required": bool(resp.restart_required),
                "message": resp.message,
                "pre_backup": resp.pre_backup,
            }

        return self._guard({}, work)

    def delete_backup(self, name: str) -> bool:
        """删除一个备份文件；False = 没删成（原因在 `last_error`）。"""
        def work() -> bool:
            resp = self._client.call(
                self._client.system.DeleteBackup,
                system_pb2.DeleteBackupRequest(name=(name or "").strip()),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"删除备份失败：{err}")
            return True

        return self._guard(False, work)

    # ------------------------------------------------------------------ 日志文件
    def log_files(self) -> list[dict[str, Any]]:
        """日志文件清单（★ 2026-10-23 接真：这一页此前永远是空表 + 「功能未完成开发」）。

        **核心给事实**（文件名 / 组件代号 / 字节数 / 最后写入 / 能不能写 / 当前级别），
        **界面做翻译**（中文组件名、大小与时间的显示格式、正常/告警的判定）。

        ⚠️ **空列表有两种含义，调用方必须靠 `backend` 状态分开**：
          · 核心连上了、返回 0 个文件 = **真的还没有日志**（刚装好 / 日志功能刚开）；
          · `_guard` 兜底的空列表 = **核心没连上**。
        两者处置完全不同（一个"等它自己长出来"，一个"去把核心跑起来"），
        所以页面不能只凭"空"就写一句"暂无数据"。

        ⚠️ **不在这里读文件内容** —— 本批只列清单。内容检索是独立能力（服务端分页）。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.system.ListLogFiles,
                system_pb2.ListLogFilesRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取日志文件清单失败：{err}")
            return [_log_file_row(f) for f in resp.files]

        return self._guard([], work)

    def log_lines(
        self, *, component: str = "", level: str = "", keyword: str = "",
        limit: int = 200, since: str = "",
    ) -> dict[str, Any]:
        """日志**内容**（★ 2026-10-24，T4 第一步）。

        返回 `{"lines": [...], "scanned": N, "truncated": bool, "note": str}`；
        **核心没连时是空字典**（不是"0 条"）—— 与 `audit_log` 同一条口径：
        「读不到」与「没有符合条件的记录」处置完全不同。

        ⚠️ **没有"共 N 条 / 第几页"**：日志是文件不是库，给一个精确总数要把
        三个目录全扫一遍（最坏几十万行）。所以是"从最新往回读，读满就停"，
        并如实回 `scanned` / `truncated` —— 界面必须把这两个数**显示出来**，
        否则使用者会以为"日志就这么点"。

        ★ `since`（实时跟随用）：只回**严格晚于**它的行；空串 = 全量。
        界面拿"上一次最后一条的原始时间"当下次起点（`lines[-1]["raw_time"]`）——
        所以行字典里**必须**带上 `raw_time`（格式化后的 `time` 不能拿来比较）。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.system.QueryLogs,
                system_pb2.QueryLogsRequest(
                    component=component, level=level, keyword=keyword,
                    limit=limit, since=since,
                ),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取日志内容失败：{err}")
            return {
                "lines": [_log_line_row(i, line) for i, line in enumerate(resp.lines)],
                "scanned": int(resp.scanned),
                "truncated": bool(resp.truncated),
                "note": resp.note,
            }

        return self._guard({}, work)

    # ------------------------------------------------------------------ 核心配置项
    # ★ 2026-10-13「默认 User-Agent」第一批：系统设置里那类**存在核心 `settings` 表**
    #   的配置（扫描默认参数），键名与出厂默认的唯一出处 = `app/core/core_settings.py`。
    def core_setting(self, key: str) -> str | None:
        """读一个核心配置项的**当前值**（★ 2026-10-13）。

        返回：
          · 字符串 —— 库里**设过**，这就是当前值（空串也是"设过"）；
          · `None`  —— **没设过**（跟随出厂默认）**或**读不到（核心没连 / 核心报错）。

        ⚠️ 这里**故意把"没设过"与"读不到"合并成 `None`** —— 与别处"两份含义相反的
        东西绝不合并"看似相反，但这里成立的原因：调用方（设置页）在两种情形下**动作
        完全一样**（都显示"跟随出厂默认"并允许写入），而且从 `GetConfig` 的返回里
        **本来就分不出来**（核心没连时压根没有响应）。
        ⚠️ 但界面**不许**把 `None` 说成"当前值就是出厂默认"：核心没连时必须如实说
        "读不到当前值" —— 三态见 `settings/common.py::_refresh_core_controls`。
        """
        def work() -> str | None:
            resp = self._client.call(
                self._client.system.GetConfig,
                system_pb2.GetConfigRequest(keys=[key]),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取配置项失败：{err}")
            # 不在 `settings` 里 = 没设过 → None（**不回默认值**：默认值是调用方的事）
            return dict(resp.settings).get(key)

        return self._guard(None, work)

    def save_core_setting(self, key: str, value: str) -> bool:
        """写一个核心配置项（★ 2026-10-13）。

        ⚠️ **写进去 ≠ 生效** —— 扫描参数是"重启核心才生效"
        （读方在核心启动装配处，见 `executor.Deps.UserAgent`）。
        返回是否**真的存进去了**；核心没连 / 被拒 → `False`，界面如实提示，不假装成功。
        """
        def work() -> bool:
            resp = self._client.call(
                self._client.system.UpdateConfig,
                system_pb2.UpdateConfigRequest(entries={key: value}, expected_version=0),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"写入配置项失败：{err}")
            return True

        return self._guard(False, work)

    def reset_core_settings(self, keys: list[str]) -> tuple[bool, list[str]]:
        """删一组核心配置项 = 「恢复出厂默认」（★ 2026-10-26）。

        返回 `(是否成功, 实际删掉的键)`。核心没连 / 被拒 → `(False, [])`，
        界面如实说失败，不假装恢复过。

        ⚠️ 与 `save_core_setting` 同一条口径：**删掉 ≠ 生效** ——
        扫描 / 日志参数要「重启核心」才回到出厂默认（读方在启动装配处）。
        ⚠️ 核心侧按白名单拒绝界面配置项以外的键；这里传的键全部来自
        `core_settings.DEFAULTS`（唯一出处），正常不会触发那条拒绝 ——
        真触发了说明两边键名漂了，如实报失败正好把漂移暴露出来。
        """
        def work() -> tuple[bool, list[str]]:
            resp = self._client.call(
                self._client.system.DeleteConfig,
                system_pb2.DeleteConfigRequest(keys=list(keys)),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"删除配置项失败：{err}")
            return True, list(resp.deleted)

        return self._guard((False, []), work)

    def reset_business_data(self, *, factory: bool = False) -> dict[str, Any]:
        """重置业务库 / 恢复出厂（★ 2026-10-25「危险操作」卡接真；同日二批加出厂档）。

        返回 `{"deleted": {表: 行数}, "total": N, "vector_swept": bool}`；
        核心没连 / 被拒 → `{}`，界面如实说失败（**绝不**假装重置过 ——
        这个动作假装成功的代价最贵）。

        ⚠️ `factory=True` = **恢复出厂**：业务库全部用户表清空（含工作流 /
        技能 / POC / AI 会话 / 知识库 / 配置与密钥）+ 尽力清向量库孤儿；
        `factory=False` = 只清项目 / 资产 / 漏洞 / 任务及派生。
        两种档核心都不碰审计链与磁盘文件目录（后者不在备份包里）。
        `vector_swept=False` 不算失败 —— AI 不在时向量残留，等「对账」清理。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.system.ResetBusinessData,
                system_pb2.ResetBusinessDataRequest(factory=bool(factory)),
                timeout=60.0,
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"重置业务库失败：{err}")
            return {"deleted": dict(resp.deleted), "total": int(resp.total),
                    "vector_swept": bool(resp.vector_swept)}

        return self._guard({}, work)

    # ------------------------------------------------------------------ API Key
    def api_keys(
        self, *, keyword: str = "", scope: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """密钥台账（2026-10-12 起为真数据）。

        ⚠️ 返回的 `masked` 是**核心给的脱敏值** —— 完整密钥在核心侧，
        这条路上根本拿不到（proto 里也没有承载它的字段）。
        后台的 ListApiKeys 没有筛选字段（量级个位数），关键词 / 用途 / 状态
        全部留在本地筛 —— 不假装下推。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.tools.ListApiKeys,
                tools_pb2.ListApiKeysRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取密钥台账失败：{err}")

            rows = [_api_key_view(k) for k in resp.keys]

            kw = (keyword or "").strip().lower()
            if kw:
                rows = [r for r in rows
                        if kw in r["name"].lower() or kw in r["purpose"].lower()]
            if _is_unsupported(scope):
                rows = [r for r in rows if r["purpose"] == scope]
            if _is_unsupported(status):
                rows = [r for r in rows if r["status"] == status]
            return rows

        return self._guard([], work)

    # ------------------------------------------------------------------ 第三方数据源
    def data_sources(
        self, *, keyword: str = "", type: str = "", status: str = ""
    ) -> list[dict[str, Any]]:
        """第三方数据源台账（2026-10-12 起为真数据）。

        ⚠️ 本批**没有同步**：`last_sync` 恒为空 → 显示「从未同步」。
        这是"确实没发生过"，不是"核心给不出"（后者才显示「—」）——
        两者的区别就是使用者该不该去点一下"同步"。
        后台的 ListDataSources 没有筛选字段（量级个位数），关键词 / 类型 / 状态
        全部留在本地筛 —— 不假装下推。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.tools.ListDataSources,
                tools_pb2.ListDataSourcesRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取第三方数据源失败：{err}")

            rows = [_data_source_view(s) for s in resp.sources]

            kw = (keyword or "").strip().lower()
            if kw:
                rows = [r for r in rows
                        if kw in r["name"].lower() or kw in r["vendor"].lower()]
            if _is_unsupported(type):
                rows = [r for r in rows if r["type"] == type]
            if _is_unsupported(status):
                rows = [r for r in rows if r["status"] == status]
            return rows

        return self._guard([], work)

    def third_party_enabled(self) -> bool:
        """第三方数据源总开关（设计 §6.4.2 硬约束 2）。

        ⚠️ 取数失败时返回 `True`（= 不假装关着）—— 这个开关的语义是
        "禁止使用第三方 API"，拿不到状态就说"禁止了"，使用者会以为数据源坏了。
        界面另有断连提示，不会把这件事藏起来。
        """
        def work() -> bool:
            resp = self._client.call(
                self._client.tools.GetThirdPartySwitch,
                tools_pb2.GetThirdPartySwitchRequest(),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取第三方数据源总开关失败：{err}")
            return bool(resp.enabled)

        return self._guard(True, work)

    # ------------------------------------------------------------------ 对外 MCP
    def mcp_status(self) -> dict[str, Any]:
        """对外 MCP 服务的当前状态（2026-10-17 B4 起为真数据）。

        空字典 = 核心没连上（界面据此显示「核心未连接」，不说"未启用"——
        两件事相反：前者是环境问题，后者是使用者没开开关）。
        """

        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.mcp.GetMcpStatus, mcp_pb2.GetMcpStatusRequest()
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取 MCP 状态失败：{err}")
            return _mcp_view(resp.mcp)

        return self._guard({}, work)

    def _mcp_write(self, rpc, req: Any, default_error: str) -> dict[str, Any]:
        """写操作共用的一段：失败**原话**带回（含"已退回旧端口"这种半成功）。"""

        def work() -> dict[str, Any]:
            resp = self._client.call(rpc, req)
            err = _status_error(resp)
            return {
                "ok": not err,
                "error": err,
                "mcp": _mcp_view(resp.mcp) if err == "" else None,
            }

        return self._guard({"ok": False, "error": default_error, "mcp": None}, work)

    def mcp_set_enabled(self, enabled: bool) -> dict[str, Any]:
        return self._mcp_write(
            self._client.mcp.SetMcpEnabled,
            mcp_pb2.SetMcpEnabledRequest(enabled=enabled),
            "MCP 服务开关操作失败：核心未连接",
        )

    def mcp_set_port(self, port: int) -> dict[str, Any]:
        return self._mcp_write(
            self._client.mcp.SetMcpPort,
            mcp_pb2.SetMcpPortRequest(port=port),
            "MCP 端口修改失败：核心未连接",
        )

    def mcp_set_high_risk(self, allowed: bool) -> dict[str, Any]:
        return self._mcp_write(
            self._client.mcp.SetMcpHighRiskAllowed,
            mcp_pb2.SetMcpHighRiskAllowedRequest(allowed=allowed),
            "MCP 高危档操作失败：核心未连接",
        )

    def mcp_regenerate_token(self) -> dict[str, Any]:
        return self._mcp_write(
            self._client.mcp.RegenerateMcpToken,
            mcp_pb2.RegenerateMcpTokenRequest(),
            "MCP 令牌重生成失败：核心未连接",
        )

    def mcp_doc(self) -> dict[str, Any]:
        """取"给外部 agent 看的说明书"全文（核心生成，界面只落盘）。

        ⚠️ 文档**不含令牌全文**（文件会流传）—— 令牌只出现在
        "到 SagePT 界面复制"这句话里（断言 A-12）。
        """

        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.mcp.GetMcpDoc, mcp_pb2.GetMcpDocRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"生成 MCP 接入说明失败：{err}")
            return {"ok": True, "error": "", "doc": resp.doc,
                    "suggested_name": resp.suggested_name}

        return self._guard({"ok": False, "error": "核心未连接", "doc": "",
                            "suggested_name": ""}, work)

    def mcp_recent(self) -> dict[str, Any]:
        """外部客户端通过 MCP 干过什么（界面「外部接入」那一块）。

        **数据源是审计里 `actor = mcp-client` 的最新一条** —— 核心建任务时写的就是
        这个操作者（`audit.ActorMCPClient`）。为什么不新加一个核心接口：这条事实
        本来就在库里，再开一扇门就是"同一份事实两处各说一遍"，迟早分叉。

        形状：
          ok    —— 取数是否成功。**False 时界面必须说"读不到"，不许说"没人调用过"**
                   （前者是环境问题、后者是事实结论，混一起会让人去重启核心）
          total —— 外部一共**建成过多少个任务**。措辞不用"调用次数"：同一个
                   `idem_key` 重发不会新增记录，说成"次数"会比实际少。
          last  —— 最新一条；None = 确实一次都没有。
        """

        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.audit.QueryAuditLog,
                audit_pb2.QueryAuditLogRequest(
                    actor=MCP_CLIENT_ACTOR,
                    # ⚠️ 必须同时按事件类型收窄到「建任务」那一条。
                    #
                    # 2026-10-18 之前只按 actor 过滤就够（那时只有建任务记 mcp-client）。
                    # R-12 修好后「开始执行」也记 mcp-client 了 —— 同一个任务会产生
                    # **两条**记录，于是：① 累计数翻倍（1 个任务显示成 2 个）；
                    # ② "最新一条"取到的是 start 记录，而它不含 `tool` 字段
                    #    → 界面那一行工具名变成空。
                    # 外部调用 = "建了一条任务"，所以以 task_created_intent 为准。
                    event_type="task_created_intent",
                    page=common_pb2.PageRequest(page_size=1),
                ),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取外部接入记录失败：{err}")

            last = None
            if resp.records:
                r = resp.records[0]
                task_id = _detail_field(r.detail, "task_id")
                last = {
                    "seq": int(r.seq),
                    "time": mapping.format_time(r.ts_utc) or NOT_AVAILABLE,
                    # 原始时间戳（RFC3339 UTC）：界面判"被拒之后有没有成功过"要用它。
                    # 显示用的 `time` 只到分钟，而现实里"被拒 → 重试成功"常常在
                    # 同一分钟（真机实测撞上过），分钟精度判不出先后。
                    "ts_utc": r.ts_utc,
                    "project_id": r.project_id,
                    "target": r.target,
                    "tool": _detail_field(r.detail, "tool"),
                    "ports": _detail_ports(r.detail),
                    # 「这次跑成没跑成」：只多查一次任务表。
                    # 取不到就给空串 —— 少一句结果，不能让整块变成"读不到"。
                    "result": self._mcp_task_result(task_id),
                }
            return {
                "ok": True,
                "error": "",
                "total": int(resp.page.total),
                "last": last,
            }

        return self._guard(
            {"ok": False, "error": "核心未连接", "total": 0, "last": None}, work
        )

    def mcp_bind_project(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.mcp.BindMcpToCurrentProject,
                mcp_pb2.BindMcpToCurrentProjectRequest(),
            )
            err = _status_error(resp)
            return {
                "ok": not err,
                "error": err,
                "binding": {
                    "binding_id": resp.binding.binding_id,
                    "project_id": resp.binding.project_id,
                    "scope_id": resp.binding.scope_id,
                    "window_id": resp.binding.window_id,
                    "service": resp.binding.service,
                    "created_at": resp.binding.created_at,
                } if not err else None,
                "mcp": _mcp_view(resp.mcp) if not err else None,
            }

        return self._guard(
            {"ok": False, "error": "核心未连接，无法绑定 MCP 项目",
             "binding": None, "mcp": None},
            work,
        )

    def mcp_unbind_project(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.mcp.UnbindMcpFromCurrentProject,
                mcp_pb2.UnbindMcpFromCurrentProjectRequest(),
            )
            err = _status_error(resp)
            return {
                "ok": not err,
                "error": err,
                "mcp": _mcp_view(resp.mcp) if not err else None,
            }

        return self._guard(
            {"ok": False, "error": "核心未连接，无法解绑 MCP 项目", "mcp": None},
            work,
        )

    def _mcp_task_result(self, task_id: str) -> str:
        """外部调用建出来的那条任务，现在跑到哪一步了（中文）。

        ⚠️ **取不到就给空串**，不许把它抛成"读数失败"：主行（时间 / 工具 / 目标）
        已经拿到了，一次补充查询失败不该让整块变成"读不到" —— 那会让人以为
        连记录都没有。少一句结果，比整块骗人轻得多。
        """
        if not task_id:
            return ""
        try:
            resp = self._client.call(
                self._client.task.GetTask, task_pb2.GetTaskRequest(id=task_id)
            )
        except Exception:  # noqa: BLE001 - 补充信息：任何失败都只是"这一句没有"
            return ""
        if _status_error(resp):
            return ""
        task = getattr(resp, "task", None)
        code = str(getattr(task, "status", "") or "")
        return mapping.TASK_STATUS.get(code, code)

    # ------------------------------------------------------------------ 工作流
    def _list_all_workflows(
        self, *, status_code: str = "", keyword: str = "",
    ) -> list[workflow_pb2.Workflow]:
        """按游标翻完所有工作流；关键词 / 状态下推给服务端筛。

        ⚠️ 状态下推的是**落库代号**（draft 等），不是界面上的中文显示名 ——
        两层之间的翻译在 `mapping.BACKEND_WORKFLOW_STATUS`，只有那一处。
        """
        out: list[workflow_pb2.Workflow] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = workflow_pb2.ListWorkflowsRequest(
                keyword=keyword.strip(),
                status=status_code,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.workflow.ListWorkflows, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取工作流列表失败：{err}")
            out.extend(resp.workflows)
            cursor = resp.page.next_cursor
            if not cursor or not resp.workflows:
                break
        return out[:MAX_ROWS]

    def _workflow_count(self, *, status_code: str = "") -> int:
        """向后台要一个**工作流计数**（统计卡专用，与 `_task_count` 同款）。

        `ListWorkflowsResponse.page.total` 就是服务端 COUNT 的结果 ——
        page_size=1 的请求只搬回这个数字，一行数据都不过网络。
        """
        resp = self._client.call(
            self._client.workflow.ListWorkflows,
            workflow_pb2.ListWorkflowsRequest(
                status=status_code,
                page=common_pb2.PageRequest(page_size=1),
            ),
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"统计工作流数失败：{err}")
        return int(resp.page.total)

    def _run_count(self, *, status_code: str = "") -> int:
        """执行记录的总条数（统计卡专用，可按状态过滤）。

        ⚠️ 刻意**不走"取回全部运行记录再数"**：那会把所有行搬过网络只为数一个数，
        而且记录会越攒越多 —— 这里只要 `page.total`，十年后还是一次请求。
        """
        resp = self._client.call(
            self._client.workflow.ListWorkflowRuns,
            workflow_pb2.ListWorkflowRunsRequest(
                status=status_code,
                page=common_pb2.PageRequest(page_size=1),
            ),
        )
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"统计执行记录数失败：{err}")
        return int(resp.page.total)

    def workflow_stats(self) -> list[dict[str, Any]]:
        """工作流列表页顶部的统计卡。

        ⚠️ **计数下推给服务端**（与探测任务页同款），**不能**拿当前筛选后的列表
        求和 —— 那会让"先筛一下再看"的数字跟着筛选变，而统计卡要回答的是
        "现在一共有多少"。此前这张卡写死过 78、后来写死「—」，根因都是
        "统计和取数搅在一起"：现在四个数字各自问服务端，谁也不抄谁的。
        """
        def work() -> list[dict[str, Any]]:
            return [
                {"label": "工作流总数", "value": self._workflow_count(),
                 "icon": "workflow", "tone": "primary"},
                {"label": "已启用", "value": self._workflow_count(status_code="enabled"),
                 "icon": "check-circle", "tone": "success"},
                {"label": "已停用", "value": self._workflow_count(status_code="disabled"),
                 "icon": "pause", "tone": "neutral"},
                {"label": "累计执行", "value": self._run_count(),
                 "icon": "play-circle", "tone": "info"},
            ]

        return self._guard([], work)

    def workflow_run_stats(self) -> list[dict[str, Any]]:
        """执行记录页顶部的统计卡（总数 / 运行中 / 已完成 / 失败取消）。

        与 `workflow_stats` 同一个道理：**计数下推**，不拿列表求和。
        这页尤其要每次刷新重算 —— 运行是异步的，进度靠事件驱动才会动，
        统计卡若停在打开那一刻，"跑完了总数还停在 3"会让人怀疑数据是假的。
        """
        def work() -> list[dict[str, Any]]:
            total = self._run_count()
            running = self._run_count(status_code="running")
            succeeded = self._run_count(status_code="succeeded")
            failed = (self._run_count(status_code="failed")
                      + self._run_count(status_code="cancelled"))
            return [
                {"label": "执行总数", "value": total, "icon": "play-circle",
                 "tone": "primary"},
                {"label": "运行中", "value": running, "icon": "refresh", "tone": "info"},
                {"label": "已完成", "value": succeeded, "icon": "check-circle",
                 "tone": "success"},
                {"label": "失败 / 取消", "value": failed, "icon": "x-circle",
                 "tone": "danger"},
            ]

        return self._guard([], work)

    def workflow_list(
        self, *, keyword: str = "", status: str = "",
    ) -> list[dict[str, Any]]:
        """工作流列表（工作流第一批起为真数据）。

        状态是**显示名 → 落库代号**反查后下推；认不得的显示名如实返回空，
        不当作"没有筛选"（那会把"筛 X"变成"全部"）。
        """
        def work() -> list[dict[str, Any]]:
            status_code = ""
            if status and not status.startswith(ANY_PREFIX):
                status_code = mapping.BACKEND_WORKFLOW_STATUS.get(status, "")
                if not status_code:
                    return []
            return [_workflow_view(w)
                    for w in self._list_all_workflows(status_code=status_code,
                                                      keyword=keyword)]

        return self._guard([], work)

    def workflow(self, workflow_id: str) -> dict[str, Any] | None:
        """单个工作流的定义（画布标题与状态徽标读它）。"""
        def work() -> dict[str, Any] | None:
            resp = self._client.call(
                self._client.workflow.GetWorkflow,
                workflow_pb2.GetWorkflowRequest(id=workflow_id),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取工作流失败：{err}")
            return _workflow_view(resp.workflow)

        return self._guard(None, work)

    def workflow_nodes(self, workflow_id: str) -> list[dict[str, Any]]:
        """画布节点（含右栏属性表单要的 props）。

        ⚠️ 每个节点同时带 **`config`**（落库形状）与 **`props`**（界面形状）：
        界面只读 `props`，而保存时按 `config` 回写 —— 少了 `config`，
        "打开一张图什么都不改、直接保存"就会把节点配置**抹掉**。
        """
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.workflow.ListWorkflowNodes,
                workflow_pb2.ListWorkflowNodesRequest(workflow_id=workflow_id),
            )
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取工作流节点失败：{err}")
            # 技能下拉的数据**一次取齐**（技能批，2026-10-11）：逐节点取就是
            # N 次重复查询；调用失败如实给空（下拉空着，不给假选项）。
            skill_choices = self._enabled_skill_choices()
            return [_workflow_node_view(n, skill_choices=skill_choices)
                    for n in resp.nodes]

        return self._guard([], work)

    def workflow_run_detail(self, run_id: str) -> dict[str, Any] | None:
        """一次运行的逐节点明细（执行记录点「详情」）。

        返回 `None` = 读不到（记录不存在 / 核心没连上）——界面如实说打不开。

        ⚠️ 节点状态**必须经 `mapping.workflow_node_status` 翻中文**再给界面：
        详情里的徽标是按中文查 `NODE_STATUS_TONE` 的，透出代号会整列变灰底。
        """
        if not run_id:
            return None

        def work() -> dict[str, Any] | None:
            resp = self._client.call(
                self._client.workflow.GetWorkflowRun,
                workflow_pb2.GetWorkflowRunRequest(id=run_id),
            )
            err = _status_error(resp)
            if err:
                return None
            detail = resp.detail
            run = _workflow_run_view(resp.run)
            run["nodes"] = [
                _workflow_run_node_view(n, mapping.workflow_node_status(n.status))
                for n in detail.nodes
            ]
            run["output"] = detail.output
            run["detail_error"] = detail.error
            run["allowed_actions"] = list(detail.allowed_actions)
            run["active_task_count"] = int(detail.active_task_count)
            run["steps"] = [
                {
                    "id": step.id,
                    "node_id": step.node_id,
                    "parent_step_id": step.parent_step_id,
                    "iteration_index": int(step.iteration_index),
                    "title": step.title or workflow_spec.node_type_name(step.type),
                    "type": step.type,
                    "type_name": workflow_spec.node_type_name(step.type),
                    "status": mapping.workflow_node_status(step.status),
                    "status_code": step.status,
                    "reason": step.reason,
                    "error_code": step.error_code,
                    "error": step.error,
                    "input_sources": step.input_sources,
                    "result_summary": step.result_summary,
                    "output": _parse_json_dict(step.output),
                    "decision": _parse_json_dict(step.decision),
                    "result_origin": step.result_origin or "current",
                    "origin_run_id": step.origin_run_id,
                    "origin_step_id": step.origin_step_id,
                    "origin_time": mapping.format_time(step.origin_time),
                    "started": mapping.format_time(step.started_at) or NOT_AVAILABLE,
                    "finished": mapping.format_time(step.finished_at) or NOT_AVAILABLE,
                    "duration_ms": int(step.duration_ms),
                    "tasks": [
                        {
                            "task_id": link.task_id,
                            "relation": link.relation,
                            "cancel_requested_at": link.cancel_requested_at,
                            "cancel_result": link.cancel_result,
                        }
                        for link in step.tasks
                    ],
                }
                for step in detail.steps
            ]
            return run

        return self._guard(None, work)

    def workflow_draft(self, description: str) -> dict[str, Any]:
        """一句话生成流程草稿（P2-⑥）。

        返回 `{"ok": 链路通不通, "message": 失败原因, "definition", "name",
        "notes", "attempts", "report": {"ok", "issues"}}`。

        ⚠️ **链路 ok ≠ 图合法**（与试运行同口径）：图过没过核心校验看
        `report` —— 没过时 issues 是完整问题清单，界面如实展示。

        ⚠️ **必须带长超时**（2026-10-11 真机缺陷）：核心等 AI 一轮是 90s
        （`core/internal/server/workflow_draft.go` 的 `draftAskTimeout`），
        没过校验还会带问题清单重试一次 —— 最坏两轮 ≈180s。此前没传 timeout
        走了默认 2 秒：真机上必超时，而超时被 `_guard` 吞成"核心没连上"
        （假话 —— 核心明明连着）。这里放宽到 240s：界面比核心**后**超时，
        才拿得到核心自己的人话错误。沙箱 e2e 当年没抓到，是因为无密钥腿
        凭证失败在 2 秒内就返回了。
        """
        return self._guard(
            {"ok": False, "message": "核心没连上，生成不了草稿"},
            lambda: self._draft_work(description))

    def _draft_work(self, description: str) -> dict[str, Any]:
        """草稿生成的一次真调用；链路级失败翻成**点名原因**的人话。

        `_guard` 的兜底只会说"核心没连上"，但这条链路的失败多半**不是**
        没连上：超时（模型慢）与旧核心（不认识新接口）长得一模一样，
        必须分开说 —— 使用者对着"核心没连上"会去查连接，越查越糊涂。
        """
        try:
            resp = self._client.call(
                self._client.workflow.DraftWorkflow,
                workflow_pb2.DraftWorkflowRequest(description=description),
                timeout=self.DRAFT_TIMEOUT_SECONDS,
            )
        except CoreUnavailable as exc:
            self.last_error = str(exc)
            return {"ok": False, "message": _draft_link_message(exc)}
        err = _status_error(resp)
        if err:
            return {"ok": False, "message": err}
        return {
            "ok": True,
            "definition": resp.definition,
            "name": resp.name,
            "notes": resp.notes,
            "attempts": int(resp.attempts),
            "report": {
                "ok": bool(resp.report.ok),
                "issues": [
                    {"code": i.code, "level": i.level,
                     "node_id": i.node_id, "message": i.message}
                    for i in resp.report.issues
                ],
            },
        }

    def workflow_runs(
        self, *, keyword: str = "", status: str = "", trigger: str = "",
        workflow_id: str = "",
    ) -> list[dict[str, Any]]:
        """执行记录。

        ⚠️ 第二批（引擎落地）之前这里**恒为空**，注释里写着"引擎属第二批" ——
        那句话已经过期了：现在每跑一次就有一条真记录。

        返回当前项目作用域内的运行记录。
        """
        def work() -> list[dict[str, Any]]:
            rows: list[workflow_pb2.WorkflowRun] = []
            status_code = ""
            if status and not status.startswith(ANY_PREFIX):
                status_code = mapping.BACKEND_WORKFLOW_RUN_STATUS.get(status, "")
                if not status_code:
                    return []
            trigger_code = ""
            if trigger and not trigger.startswith(ANY_PREFIX):
                trigger_code = mapping.BACKEND_WORKFLOW_TRIGGER.get(trigger, "")
                if not trigger_code:
                    return []

            cursor = ""
            while len(rows) < MAX_ROWS:
                req = workflow_pb2.ListWorkflowRunsRequest(
                    keyword=keyword.strip(),
                    status=status_code,
                    trigger=trigger_code,
                    workflow_id=workflow_id,
                    page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
                )
                resp = self._client.call(self._client.workflow.ListWorkflowRuns, req)
                err = _status_error(resp)
                if err:
                    raise CoreUnavailable(f"读取执行记录失败：{err}")
                rows.extend(resp.runs)
                cursor = resp.page.next_cursor
                if not cursor or not resp.runs:
                    break
            return [_workflow_run_view(r) for r in rows[:MAX_ROWS]]

        return self._guard([], work)

    # ------------------------------------------------------------------ AI 助手（对话账本 + 流式对话）
    #
    # 会话与消息是**核心侧业务库**的数据（proto/core/v1/ai.proto）；
    # Chat 是**服务端流**（照 WatchEvents 先例走 client.watch）。
    # 取数方法沿用 _guard 惯例（连不上 → 空 + 记原因）；**写路径与对话不兜底**：
    # 发消息失败必须把原因原样抛给界面显示，吞成"发送了但没反应"就是假入口。

    def chat_sessions(self, group: str = "") -> list[dict[str, Any]]:
        """会话列表（侧栏用）：按最后活动倒序，取最近 100 场。

        `group` 是界面侧的时间分组（今天 / 昨天 / 更早 —— 产品规格，
        由本方法按 `updated_at` 现算），给了就只返回该组。
        """

        def work() -> list[dict[str, Any]]:
            req = ai_pb2.ListAISessionsRequest(
                page=common_pb2.PageRequest(page_size=100))
            resp = self._client.call(self._client.ai.ListAISessions, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取会话列表失败：{err}")
            out = []
            for s in resp.sessions:
                row = {
                    "id": s.id,
                    "title": s.title or "未命名会话",
                    "project_id": s.project_id or "",
                    "time": _ai_clock(s.updated_at),
                    "group": _ai_day_group(s.updated_at),
                    # 需求⑤的统计口径：会话累计 token（核心把各条消息之和算好带来）
                    "tokens": int(s.token_used),
                    # 产生本场对话的模型；刚建的会话为空是实话（proto 原文）
                    "model": s.model,
                    "active": False,
                }
                if group and row["group"] != group:
                    continue
                out.append(row)
            return out

        return self._guard([], work)

    def chat_session(self, session_id: str) -> dict[str, Any] | None:
        """按 id 找一场会话（侧栏量级下扫一遍列表足够；核心没有单查 RPC）。"""
        if not session_id:
            return None
        for row in self.chat_sessions():
            if row["id"] == session_id:
                return row
        return None

    def chat_capability_context(self, session_id: str) -> dict[str, Any]:
        """右栏权限快照：项目、AI 就绪与实际可见能力都由核心算好。"""
        resp = self._client.call(
            self._client.ai.GetAICapabilityContext,
            ai_pb2.GetAICapabilityContextRequest(session_id=session_id))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"读取会话能力上下文失败：{err}")
        c = resp.context
        return {
            "session_id": c.session_id,
            "project_id": c.project_id,
            "project_name": c.project_name,
            "project_status": mapping.project_status(c.project_status),
            "project_status_code": c.project_status,
            "project_found": bool(c.project_found),
            "project_archived": bool(c.project_archived),
            "ai_available": bool(c.ai_available),
            "ai_state": c.ai_state,
            "capabilities": [
                {
                    "capability_id": cap.capability_id,
                    "tool_name": cap.tool_name,
                    "display_name": cap.display_name,
                    "description": cap.description,
                    "kind": cap.kind,
                    "requires_project": bool(cap.requires_project),
                    "requires_ai": bool(cap.requires_ai),
                }
                for cap in c.capabilities
            ],
            "agent_total": int(c.agent_total),
            "agent_direct_runnable": int(c.agent_direct_runnable),
            "agent_requires_confirmation": int(c.agent_requires_confirmation),
            "agent_unavailable": int(c.agent_unavailable),
            "notes": list(c.notes),
        }

    def chat_messages(self, session_id: str) -> list[dict[str, Any]]:
        """一场会话的全部消息，按发生顺序。"""

        def work() -> list[dict[str, Any]]:
            page_size = 200
            req = ai_pb2.ListAIMessagesRequest(
                session_id=session_id,
                page=common_pb2.PageRequest(page_size=page_size))
            resp = self._client.call(self._client.ai.ListAIMessages, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取对话消息失败：{err}")
            # 长会话默认只展示最近一页：先探总数，再从尾部偏移重取。
            # 直接取第一页会让超过 200 条的会话重开时只看到最早的历史，
            # 最新问答反而“消失”。分页语义仍是升序，界面拿到后直接渲染。
            total = int(resp.page.total) if resp.HasField("page") else 0
            if total > page_size:
                req = ai_pb2.ListAIMessagesRequest(
                    session_id=session_id,
                    page=common_pb2.PageRequest(
                        page_size=page_size, cursor=str(total - page_size)),
                )
                resp = self._client.call(self._client.ai.ListAIMessages, req)
                err = _status_error(resp)
                if err:
                    raise CoreUnavailable(f"读取最近对话消息失败：{err}")
            out = []
            for m in resp.messages:
                role = m.role
                text = m.content
                if not text and m.content_ref:
                    # proto 口径：content 为空且 content_ref 非空 = 正文在外置文件里
                    text = f"（正文过长已外置，摘要见下：{m.content_ref}）"
                if role == "tool":
                    # tool 角色是"工具执行结果的回填"，不是 AI 说的某句话 ——
                    # 界面用系统提示行呈现，不冒充对话气泡
                    role = "system"
                    text = text or "工具执行结果"
                out.append({
                    "role": role,
                    "text": text,
                    "time": _ai_clock(m.created_at),
                    "tool_calls": _ai_tool_calls(m.tool_calls),
                    "untrusted": bool(m.untrusted),
                    # 这条回复是谁答的（迁移 0020）：只有 assistant 行非空，
                    # 界面的逐条标签跟着账本走，不猜
                    "model": m.model,
                    # 这条回复的思考过程（迁移 0021）：没吐思考就是空 ——
                    # 界面"不吐思考不显示"，不造假思考块
                    "thinking": m.thinking,
                    # 本条输入 token（迁移 0022）：会话级总花费按条折算的
                    # 另一半依据；旧消息为 0（当时没记），花费如实算不出
                    "prompt_tokens": int(m.prompt_tokens),
                    # 本条输出 token（账本 token_used，0019 起就有）
                    "completion_tokens": int(m.token_used),
                    # P4：生成时记录的引用；失效来源只保留标识并标不可用
                    "citations": [self._citation_view(c) for c in getattr(m, "citations", [])],
                    "legacy_history": bool(getattr(m, "legacy_history", False)),
                })
            return out

        return self._guard([], work)

    def chat_create_session(
        self, title: str = "",
    ) -> dict[str, Any]:
        resp = self._client.call(self._client.ai.CreateAISession,
                                 ai_pb2.CreateAISessionRequest(
                                     title=title))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"新建会话失败：{err}")
        s = resp.session
        return {
            "id": s.id,
            "title": s.title or "未命名会话",
            "model": s.model,
            "project_id": s.project_id or "",
        }

    def chat_rename_session(self, session_id: str, title: str) -> dict[str, Any]:
        resp = self._client.call(self._client.ai.RenameAISession,
                                 ai_pb2.RenameAISessionRequest(id=session_id, title=title))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"改名失败：{err}")
        return {"title": resp.session.title}

    def chat_delete_session(self, session_id: str) -> dict[str, Any]:
        """删除是**硬删**（消息级联删除）；返回连带删掉的消息条数，界面要如实说出口。"""
        resp = self._client.call(self._client.ai.DeleteAISession,
                                 ai_pb2.DeleteAISessionRequest(id=session_id))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(f"删除会话失败：{err}")
        return {"deleted_messages": int(resp.deleted_messages)}

    def chat_send(
        self,
        session_id: str,
        content: str,
        *,
        on_chunk: Any,
        on_note: Any,
        on_thinking: Any = lambda _delta: None,
        channel_id: str = "",
    ) -> dict[str, Any]:
        """发一轮对话，**阻塞到终态**（调用方放后台线程）。

        增量与过程经回调送回界面（回调里 emit Qt 信号 → 主线程渲染）：
          · on_chunk(delta)    —— 打字机文本增量；
          · on_thinking(delta) —— 思考增量（答前先想的那段话；没有就不回调，
                                    界面"不吐思考不显示"）；
          · on_note(note)      —— 工具调用过程（tool_call / tool_result）。
        `channel_id` 指定本轮用哪个模型服务通道（空 = 默认通道）——
        对话内换模型就是换这个参数，选了立刻对下一轮生效。
        返回终态 dict：正常 = done 事件内容 + tool_calls 汇总；
        业务失败 = {"error": {...}}（错误文本带"想做什么"）。
        通道问题抛 CoreUnavailable —— 同样由界面如实显示。
        """
        stream = self._client.watch(
            self._client.ai.Chat,
            ai_pb2.ChatRequest(session_id=session_id, content=content,
                               channel_id=channel_id),
        )
        tool_calls: list[dict[str, Any]] = []
        try:
            for ev in stream:
                payload = ev.WhichOneof("payload")
                if payload == "delta":
                    on_chunk(ev.delta)
                elif payload == "thinking_delta":
                    on_thinking(ev.thinking_delta)
                elif payload == "tool_call":
                    on_note({"kind": "tool_call", "name": ev.tool_call.name,
                             "arguments": ev.tool_call.arguments})
                elif payload == "tool_result":
                    note = {"kind": "tool_result", "name": ev.tool_result.name,
                            "id": ev.tool_result.id,
                            "task_id": ev.tool_result.task_id,
                            "status": ev.tool_result.status,
                            "summary": ev.tool_result.summary,
                            "error": getattr(ev.tool_result, "error", ""),
                            "capability_id": ev.tool_result.capability_id,
                            "data": _tool_result_data(ev.tool_result.data_json)}
                    on_note(note)
                    tool_calls.append(note)
                elif payload == "error":
                    return {"error": {"code": ev.error.code,
                                      "message": ev.error.message,
                                      "what_i_was_doing": ev.error.what_i_was_doing}}
                elif payload == "done":
                    return {
                        "finish_reason": ev.done.finish_reason,
                        "prompt_tokens": int(ev.done.prompt_tokens),
                        "completion_tokens": int(ev.done.completion_tokens),
                        "estimated": bool(ev.done.estimated),
                        # 本轮真答话的模型名（与账本回复行同值）——
                        # 界面核对头部标签、折算花费都以它为准
                        "model": ev.done.model,
                        # 本轮墙钟用时（毫秒，核心实测）；0 = 没量到，界面如实不显
                        "elapsed_ms": int(ev.done.elapsed_ms),
                        "tool_calls": tool_calls,
                        "citations": [self._citation_view(c) for c in ev.done.citations],
                    }
        except grpc.RpcError as exc:
            detail = exc.details() if hasattr(exc, "details") else str(exc)
            raise CoreUnavailable(f"对话流中断：{detail}") from exc
        raise CoreUnavailable("对话流在没有终态的情况下结束了（协议故障）")


    # ------------------------------------------------------------------
    # 智能体（AgentService，2026-09-28 智能体批，裁定 C-41）
    # ------------------------------------------------------------------

    @staticmethod
    def _agent_binding_view(b) -> dict[str, Any]:
        """一条技能绑定 → 界面行。状态翻中文（照 `_agent_run_view` 同一套）。

        ⚠️ `missing` 表示**绑定的技能已被删除**（`agent_skills` 里的残留绑定）——
        它**必须翻成人话**：原先这里刻意放行裸代号，界面徽标就直接显示英文
        `missing`（2026-10-02 实测：`StatusBadge` 是 `QLabel`，原样显示）。
        """
        return {
            "skill_id": b.skill_id,
            "skill_name": b.skill_name,
            "tool": b.tool,
            "tool_display_name": b.tool_display_name or NOT_AVAILABLE,
            # 原代号照常带出去：界面用它判色调（不拿显示值当判据 —— 措辞一改就静默失效）
            "status_code": b.status,
            "status": mapping.agent_skill_binding_status(b.status),
            "tool_resolved": bool(b.tool_resolved),
        }

    def _agent_view(self, a) -> dict[str, Any]:
        """一个智能体 → 界面行（绑定关系带派生事实，界面不算）。"""
        return {
            "id": a.id,
            "name": a.name,
            "description": a.description or "",
            "system_prompt": a.system_prompt,
            "channel_id": a.channel_id or "",
            "max_iterations": int(a.max_iterations),
            "tool_call_limit": int(a.tool_call_limit),
            "step_timeout_seconds": int(a.step_timeout_seconds),
            "run_timeout_seconds": int(a.run_timeout_seconds),
            "max_retries": int(a.max_retries),
            "use_knowledge": bool(a.use_knowledge),
            "created_at": a.created_at,
            "updated_at": a.updated_at,
            "skills": [self._agent_binding_view(b) for b in a.skills],
            "skill_count": len(a.skills),
        }

    def agents(self, keyword: str = "") -> list[dict[str, Any]]:
        """智能体列表（keyword 匹配名称与描述，下推给核心筛）。

        离线空列表兜底（`_guard`，与 tasks 同纪律）—— 此前裸抛 CoreUnavailable：
        断线窗口期的"操作后刷新"把异常一路炸出 Qt 槽外 = 整个应用闪退
        （PyQt6 槽内未处理异常 = qFatal；10-27 bug 审查 #6）。
        """
        def work() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            cursor = ""
            while True:
                req = agent_pb2.ListAgentsRequest(keyword=keyword, page=common_pb2.PageRequest(
                    page_size=PAGE_SIZE, cursor=cursor))
                resp = self._client.call(self._client.agent.ListAgents, req)
                if resp.status.code:
                    raise CoreUnavailable(resp.status.message)
                out.extend(self._agent_view(a) for a in resp.agents)
                cursor = resp.page.next_cursor
                if not cursor or not resp.agents:
                    break
            return out
        return self._guard([], work)

    def agent_detail(self, agent_id: str) -> dict[str, Any] | None:
        """单个智能体（含绑定与派生可用性）。核心说没有就如实没有。

        离线回 None（不抛）—— 详情页空态文案本来就写明"也可能核心没连上"，
        且保存后的重载走的就是这条路，裸抛同样会炸出 Qt 槽外闪退
        （10-27 bug 审查 #6）。
        """
        def work() -> dict[str, Any] | None:
            resp = self._client.call(self._client.agent.ListAgents, agent_pb2.ListAgentsRequest(
                page=common_pb2.PageRequest(page_size=PAGE_SIZE)))
            if resp.status.code:
                raise CoreUnavailable(resp.status.message)
            for a in resp.agents:
                if a.id == agent_id:
                    return self._agent_view(a)
            return None
        return self._guard(None, work)

    def agent_upsert(self, **fields: Any) -> dict[str, Any]:
        """新建或编辑一个智能体（核心侧走审计三段式；绑定整组替换）。

        期望字段：name / system_prompt 必填，description / channel_id / 
        max_iterations / skill_ids / tool_call_limit / step_timeout_seconds /
        run_timeout_seconds 可选（三格 0 = 用核心默认）。
        """
        req = agent_pb2.UpsertAgentRequest(
            id=fields.get("id", ""),
            name=fields.get("name", ""),
            description=fields.get("description", ""),
            system_prompt=fields.get("system_prompt", ""),
            channel_id=fields.get("channel_id", ""),
            max_iterations=int(fields.get("max_iterations") or 0),
            tool_call_limit=int(fields.get("tool_call_limit") or 0),
            step_timeout_seconds=int(fields.get("step_timeout_seconds") or 0),
            run_timeout_seconds=int(fields.get("run_timeout_seconds") or 0),
            max_retries=int(fields.get("max_retries", -1)),
            use_knowledge=bool(fields.get("use_knowledge")),
            skill_ids=list(fields.get("skill_ids") or []),
        )
        resp = self._client.call(self._client.agent.UpsertAgent, req)
        if resp.status.code:
            raise CoreUnavailable(resp.status.message)
        return {"created": bool(resp.created), "agent": self._agent_view(resp.agent)}

    # ---------------- 计划任务（定时扫描） ----------------

    def _plan_view(self, p) -> dict[str, Any]:
        """一条计划 → 界面行。派生列（项目名 / 上次任务状态）核心已现查，直接搬运。"""
        return {
            "id": p.id,
            "name": p.name,
            "project_id": p.project_id,
            "project_name": p.project_name or "",
            "tool": p.tool,
            "target": p.target,
            "ports": [int(x) for x in p.ports],
            "schedule_kind": p.schedule_kind,
            "schedule_value": p.schedule_value,
            "enabled": bool(p.enabled),
            "next_run_at": p.next_run_at,
            "last_run_at": p.last_run_at or "",
            "last_task_id": p.last_task_id or "",
            "last_task_status": p.last_task_status or "",
            "last_skip_reason": p.last_skip_reason or "",
            "run_count": int(p.run_count),
            "created_at": p.created_at,
            "updated_at": p.updated_at,
        }

    def plans(self, keyword: str = "") -> list[dict[str, Any]]:
        """计划任务列表（keyword 匹配名称与目标，下推给核心筛）。

        离线空列表兜底（`_guard`，与 tasks 同纪律）—— services/plans.py 的
        分工文档写的就是"离线空形状兜底"，实现此前却裸抛，断线窗口期的
        操作后刷新会炸出 Qt 槽外 = 整个应用闪退（10-27 bug 审查 #6）。
        """
        def work() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            cursor = ""
            while True:
                req = plan_pb2.ListPlansRequest(keyword=keyword, page=common_pb2.PageRequest(
                    page_size=PAGE_SIZE, cursor=cursor))
                resp = self._client.call(self._client.plan.ListPlans, req)
                if resp.status.code:
                    raise CoreUnavailable(resp.status.message)
                out.extend(self._plan_view(p) for p in resp.plans)
                cursor = resp.page.next_cursor
                if not cursor or not resp.plans:
                    break
            return out
        return self._guard([], work)

    def agent_delete(self, agent_id: str) -> dict[str, Any]:
        """删除一个智能体（**硬删行**）。返回删掉的那条名字 —— 界面要如实报告"删了哪个"。

        ⚠️ 核心侧的口径（写在 `server/agent.go::DeleteAgent`）：**运行记录保留**、
        还有没跑完的运行就拒绝（报 CONFLICT，文案里直说"先中止"）。
        界面不做这份判断的第二份 —— 照抄一份就是两处判据，迟早不一致。
        """
        resp = self._client.call(self._client.agent.DeleteAgent,
                                 agent_pb2.DeleteAgentRequest(id=agent_id))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"name": resp.name}

    @staticmethod
    def _agent_run_view(r) -> dict[str, Any]:
        """一次运行 → 界面行。状态翻中文（透出代号会让徽标整列变灰底，不报错）。"""
        return {
            "id": r.id,
            "agent_id": r.agent_id,
            "agent_name": r.agent_name,
            "goal": r.goal,
            "project_id": r.project_id,
            "status_code": r.status,
            "status": mapping.agent_run_status(r.status),
            "finish_reason": r.finish_reason or "",
            "iterations": int(r.iterations),
            "max_iterations": int(r.max_iterations),
            "max_tool_calls": int(r.max_tool_calls),
            "model": r.model or "",
            "text": r.text or "",
            "thinking": r.thinking or "",
            "tool_calls": _ai_tool_calls(r.tool_calls),
            "untrusted": bool(r.untrusted),
            "prompt_tokens": int(r.prompt_tokens),
            "token_used": int(r.token_used),
            "error": r.error or "",
            "elapsed_ms": int(r.elapsed_ms),
            "created_at": r.created_at,
            "created_hhmm": _ai_clock(r.created_at),
            "updated_at": r.updated_at,
        }

    def agent_runs(self, agent_id: str = "") -> list[dict[str, Any]]:
        """运行列表（按开始时间倒序；agent_id 空 = 全部智能体）。"""
        out: list[dict[str, Any]] = []
        cursor = ""
        while True:
            req = agent_pb2.ListAgentRunsRequest(agent_id=agent_id, page=common_pb2.PageRequest(
                page_size=PAGE_SIZE, cursor=cursor))
            resp = self._client.call(self._client.agent.ListAgentRuns, req)
            if resp.status.code:
                raise CoreUnavailable(resp.status.message)
            out.extend(self._agent_run_view(r) for r in resp.runs)
            cursor = resp.page.next_cursor
            if not cursor or not resp.runs:
                break
        return out

    def agent_trace(self, run_id: str) -> dict[str, Any] | None:
        """一次运行的完整轨迹（详情视图）。核心说没有就如实没有。"""
        resp = self._client.call(self._client.agent.GetAgentTrace,
                                 agent_pb2.GetAgentTraceRequest(run_id=run_id))
        if resp.status.code:
            raise CoreUnavailable(resp.status.message)
        if not resp.run.id:
            return None
        return self._agent_run_view(resp.run)

    @staticmethod
    def _agent_run_stream(method, request, *, on_chunk, on_note, on_thinking,
                          meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """AgentService 两条流式 RPC（RunAgent / ResumeAgentRun）共用的消费循环。

        事件形状照 chat_send：增量与过程经回调送回界面（回调里 emit Qt 信号）；
        返回终态 dict；业务失败 = {"error": {...}}（错误文本带"想做什么"）。
        `meta` 若给了，首个事件一到就把 run_id 写进去 —— 界面的「中止」按钮
        在流还没到终态时就要知道停哪一条。
        """
        stream = method(request)
        try:
            for ev in stream:
                if meta is not None and ev.run_id and not meta.get("run_id"):
                    meta["run_id"] = ev.run_id
                payload = ev.WhichOneof("payload")
                if payload == "delta":
                    on_chunk(ev.delta)
                elif payload == "thinking_delta":
                    on_thinking(ev.thinking_delta)
                elif payload == "tool_call":
                    on_note({"kind": "tool_call", "name": ev.tool_call.name,
                             "arguments": ev.tool_call.arguments})
                elif payload == "tool_result":
                    note = {"kind": "tool_result", "name": ev.tool_result.name,
                            "task_id": ev.tool_result.task_id,
                            "status": ev.tool_result.status,
                            "summary": ev.tool_result.summary}
                    on_note(note)
                elif payload == "retry":
                    # 单步重试心跳（二批 P0-1）：界面把"正在自动重试"如实摆出来，
                    # 不让"悄悄重试三次然后失败"成为排障假象。
                    on_note({"kind": "retry", "step": int(ev.retry.step),
                             "attempt": int(ev.retry.attempt),
                             "max": int(ev.retry.max_attempts),
                             "reason": ev.retry.reason})
                elif payload == "error":
                    return {"error": {"code": ev.error.code, "message": ev.error.message,
                                      "what_i_was_doing": ev.error.what_i_was_doing}}
                elif payload == "done":
                    return {
                        "run_id": ev.run_id,
                        # done.status：waiting_confirmation = 触顶等确认（界面出
                        # 「继续跑 / 就地结束」）；其余为终态
                        "status_code": ev.done.status,
                        "status": mapping.agent_run_status(ev.done.status),
                        "finish_reason": ev.done.finish_reason,
                        "iterations": int(ev.done.iterations),
                        "max_iterations": int(ev.done.max_iterations),
                        "tool_calls": int(ev.done.tool_calls),
                        "max_tool_calls": int(ev.done.max_tool_calls),
                        "model": ev.done.model,
                        "text": ev.done.text,
                        "prompt_tokens": int(ev.done.prompt_tokens),
                        "completion_tokens": int(ev.done.completion_tokens),
                        "estimated": bool(ev.done.estimated),
                        "elapsed_ms": int(ev.done.elapsed_ms),
                    }
        except grpc.RpcError as exc:
            detail = exc.details() if hasattr(exc, "details") else str(exc)
            raise CoreUnavailable(f"运行流中断：{detail}") from exc
        raise CoreUnavailable("运行流在没有终态的情况下结束了（协议故障）")

    def agent_run(self, agent_id: str, goal: str, *, channel_id: str = "",
                  on_chunk: Any, on_note: Any, on_thinking: Any = lambda _d: None,
                  meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """新开一次智能体运行，**阻塞到终态**（调用方必须放后台线程）。"""
        return self._agent_run_stream(
            self._client.agent.RunAgent,
            agent_pb2.RunAgentRequest(agent_id=agent_id, goal=goal,
                                      channel_id=channel_id),
            on_chunk=on_chunk, on_note=on_note, on_thinking=on_thinking, meta=meta)

    def agent_resume(self, run_id: str, *, on_chunk: Any, on_note: Any,
                     on_thinking: Any = lambda _d: None,
                     meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """「继续跑」（P0-2）：只接「等待确认」的运行，阻塞到下一轮终态。"""
        return self._agent_run_stream(
            self._client.agent.ResumeAgentRun,
            agent_pb2.ResumeAgentRunRequest(run_id=run_id),
            on_chunk=on_chunk, on_note=on_note, on_thinking=on_thinking, meta=meta)

    def agent_abort(self, run_id: str) -> dict[str, Any]:
        """中止一次运行。返回**回读过的**那条运行（状态必须是「已中止」）。"""
        resp = self._client.call(self._client.agent.AbortAgent,
                                 agent_pb2.AbortAgentRequest(run_id=run_id))
        if resp.status.code:
            raise CoreUnavailable(resp.status.message)
        return {"run": self._agent_run_view(resp.run)}

    # -------------------------------------------------------------- 知识库
    # 第一批（2026-09-29）：文档（MD/TXT/HTML）入库 + 关键字检索 + 溯源 + 删除。
    # 向量路（语义检索）第二批；切片 / 索引在核心同事务完成，界面没有"重试某一步"。
    def _knowledge_view(self, d: knowledge_pb2.KnowledgeDoc) -> dict[str, Any]:
        """文档 → 界面行形状（核心给得出什么就显示什么，不补默认值）。"""
        fmt = ""
        if d.meta:
            try:
                parsed = json.loads(d.meta)
                if isinstance(parsed, dict):
                    fmt = str(parsed.get("format", ""))
            except ValueError:
                fmt = ""  # 元数据坏了就如实空着，不猜
        return {
            "id": d.id,
            "title": d.title,
            "collection": d.collection,
            "collection_display": mapping.knowledge_collection(d.collection),
            "source_type": d.source_type,
            # 投影文档指向的主表条目 id（人工上传为空）；B3 验收与溯源用。
            "source_id": d.source_id,
            "format": fmt,
            "format_display": mapping.knowledge_format(fmt) or NOT_AVAILABLE,
            "chunk_count": int(d.chunk_count),
            "vector_status": d.vector_status,
            "content_hash": d.content_hash,
            "updated": mapping.format_time(d.updated_at) or NOT_AVAILABLE,
            "owner_kind": getattr(d, "owner_kind", ""),
            "logical_id": getattr(d, "logical_id", ""),
            "version_no": int(getattr(d, "version_no", 0) or 0),
            "system_version": getattr(d, "system_version", ""),
            "origin_kind": getattr(d, "origin_kind", ""),
            "origin_logical_id": getattr(d, "origin_logical_id", ""),
            "origin_version_no": int(getattr(d, "origin_version_no", 0) or 0),
            "origin_title": getattr(d, "origin_title", ""),
        }

    def _list_all_knowledge_docs(
        self, keyword: str = "", file_type: str = ""
    ) -> list[knowledge_pb2.KnowledgeDoc]:
        """按游标翻完所有文档。"""
        out: list[knowledge_pb2.KnowledgeDoc] = []
        cursor = ""
        while len(out) < MAX_ROWS:
            req = knowledge_pb2.ListKnowledgeDocsRequest(
                keyword=keyword.strip(),
                file_type=file_type,
                page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor),
            )
            resp = self._client.call(self._client.knowledge.ListKnowledgeDocs, req)
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取知识文档列表失败：{err}")
            out.extend(resp.docs)
            cursor = resp.page.next_cursor
            if not cursor or not resp.docs:
                break
        return out[:MAX_ROWS]

    def knowledge_stats(self) -> list[dict[str, Any]]:
        """知识库页顶部统计卡（文档总数 / 切片总数 / 向量索引）。

        ⚠️ **0 是真的 0 条**。向量索引恒为「未启用」—— 那是第一批的如实状态
        （向量第二批），不是"没接上"。
        """
        def work() -> list[dict[str, Any]]:
            docs = self._list_all_knowledge_docs()
            chunks = sum(int(d.chunk_count) for d in docs)
            done = sum(1 for d in docs if getattr(d, "vector_status", "") == "done")
            return [
                {"label": "文档总数", "value": len(docs), "icon": "file-text",
                 "tone": "primary"},
                {"label": "切片总数", "value": chunks, "icon": "layers",
                 "tone": "success"},
                {"label": "已索引文档", "value": done, "icon": "cpu",
                 "tone": "success" if done else "neutral"},
            ]

        return self._guard([], work)

    def knowledge_docs(
        self, *, keyword: str = "", file_type: str = ""
    ) -> list[dict[str, Any]]:
        """文档台账（知识管理第一批起为真数据）。"""
        def work() -> list[dict[str, Any]]:
            rows = self._list_all_knowledge_docs(
                keyword=keyword, file_type=file_type,
            )
            return [self._knowledge_view(d) for d in rows]

        return self._guard([], work)

    def knowledge_doc_detail(self, doc_id: str) -> dict[str, Any] | None:
        """文档详情：文档行 + 全部切片原文（按序）—— 溯源"点开看原文"的取数。

        不存在返回 None（界面如实说找不到），核心报 NOT_FOUND 不装作空列表。
        """
        def work() -> dict[str, Any] | None:
            resp = self._client.call(self._client.knowledge.GetKnowledgeDoc,
                                     knowledge_pb2.GetKnowledgeDocRequest(id=doc_id))
            err = _status_error(resp)
            if err:
                if "NOT_FOUND" in err:
                    return None
                raise CoreUnavailable(f"读取文档详情失败：{err}")
            view = self._knowledge_view(resp.doc)
            view["chunks"] = [{
                "index": int(c.chunk_index),
                "text": c.text,
                "tokens": int(c.token_count),
            } for c in resp.chunks]
            return view

        return self._guard(None, work)

    def knowledge_doc_upload(
        self, *, title: str, file_type: str, content: str,
    ) -> dict[str, Any]:
        """上传文档入库（写路径：核心侧审计三段式 + 文档/切片/索引同事务）。

        ⚠️ 界面**必须**用 `backend_state.BACKEND_READY` 守卫后再调 ——
        核心没连上时这里抛的是"连不上"，不是"上传成功"。
        file_type 用**代号**（md/txt/html），代号表唯一出处是核心（服务端校验）。
        """
        resp = self._client.call(self._client.knowledge.UpsertKnowledgeDoc,
                                 knowledge_pb2.UpsertKnowledgeDocRequest(
                                     title=title,
                                     file_type=file_type,
                                     content=content,
                                 ))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"doc": self._knowledge_view(resp.doc)}

    def knowledge_doc_delete(self, doc_id: str) -> dict[str, Any]:
        """删除文档（**连带切片同事务**，G-5）。返回删除前快照 ——
        界面要能如实报告"删的是哪篇、带走了几片"。"""
        resp = self._client.call(self._client.knowledge.DeleteKnowledgeDoc,
                                 knowledge_pb2.DeleteKnowledgeDocRequest(id=doc_id))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"title": resp.title, "chunk_count": int(resp.chunk_count)}

    def knowledge_search(self, *, keyword: str = "", top_k: int = 5) -> list[dict[str, Any]]:
        """关键字检索（第一批唯一检索路；每条命中带出处，§5.9）。

        ≥3 字符走 trigram，<3 字符核心走 LIKE 兜底 —— 调用方不用感知这条分岔。
        rank 是 bm25 排序依据（越小越相关），**不是 0~1 的相似度**，界面不当分数展示。
        """
        def work() -> list[dict[str, Any]]:
            if not keyword.strip():
                return []
            resp = self._client.call(self._client.knowledge.SearchKnowledge,
                                     knowledge_pb2.SearchKnowledgeRequest(
                                         keyword=keyword.strip(), top_k=int(top_k)))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"知识检索失败：{err}")
            return [{
                "chunk_id": h.chunk_id,
                "doc_id": h.doc_id,
                "doc_title": h.doc_title or NOT_AVAILABLE,
                "collection": h.collection,
                "collection_display": mapping.knowledge_collection(h.collection),
                "chunk_index": h.chunk_index,
                "text": h.text,
                # B3 投影溯源面：source_id 供「跳到速查台」深链（I-9），
                # meta 是 R-3 出处元数据（source/license/upstream_url 等）。
                "source_type": h.source_type,
                "source_id": h.source_id,
                "meta": _parse_json_dict(h.meta),
                "owner_kind": getattr(h, "owner_kind", ""),
                "logical_id": getattr(h, "logical_id", ""),
                "version_no": int(getattr(h, "version_no", 0) or 0),
                "system_version": getattr(h, "system_version", ""),
                "content_hash": getattr(h, "content_hash", ""),
            } for h in resp.hits]

        return self._guard([], work)

    def knowledge_hybrid_search(self, *, query: str = "", top_k: int = 5,
                                offset: int = 0) -> dict[str, Any]:
        """混合检索（2026-10-03 向量批批次④，默认融合）：关键词 + 语义 RRF。

        返回 {hits, semantic_used, semantic_note, total_hits}：语义路不可用时
        `hits` 就是纯关键词结果，`semantic_note` 带人话原因 —— 界面据此提示，
        **不静默**。2026-10-04 分页批：`top_k`=每页条数、`offset`=页偏移
        （=（页码-1)×每页条数），`total_hits`=命中总数（算页数用）。
        旧核心没有这条 RPC（真机上残留旧进程的运维坑）→ 退回关键词路并如实注明；
        旧核心没有分页参数，total 以取回条数为准（只有第一页可看，如实划界）。
        """
        def work() -> dict[str, Any]:
            if not query.strip():
                return {"hits": [], "semantic_used": False, "semantic_note": "查询为空",
                        "total_hits": 0}
            try:
                resp = self._client.call(self._client.knowledge.HybridSearchKnowledge,
                                         knowledge_pb2.HybridSearchRequest(
                                             query=query.strip(), top_k=int(top_k),
                                             offset=int(offset)))
            except CoreUnavailable as exc:
                if "Unimplemented" in str(exc):
                    hits = self.knowledge_search(keyword=query, top_k=top_k)
                    return {"hits": hits,
                            "semantic_used": False,
                            "semantic_note": "核心版本较旧（未含混合检索），当前仅关键词检索",
                            "total_hits": len(hits)}
                raise
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"混合检索失败：{err}")
            hits = [{
                "chunk_id": h.chunk_id,
                "doc_id": h.doc_id,
                "doc_title": h.doc_title or NOT_AVAILABLE,
                "collection": h.collection,
                "collection_display": mapping.knowledge_collection(h.collection),
                "chunk_index": h.chunk_index,
                "text": h.text,
                "source_type": h.source_type,
                "source_id": h.source_id,
                "meta": _parse_json_dict(h.meta),
                "owner_kind": getattr(h, "owner_kind", ""),
                "logical_id": getattr(h, "logical_id", ""),
                "version_no": int(getattr(h, "version_no", 0) or 0),
                "system_version": getattr(h, "system_version", ""),
                "content_hash": getattr(h, "content_hash", ""),
            } for h in resp.hits]
            return {"hits": hits,
                    "semantic_used": bool(resp.semantic_used),
                    "semantic_note": str(resp.semantic_note or ""),
                    # 旧核心（未含分页批）不回 total_hits → 按取回数兜底：
                    # 只有第一页可看、不显示假 0；新核心的 total 恒 ≥ 本页条数，
                    # 0 只会出现在真没命中时，这个兜底不会伪造页码。
                    "total_hits": int(resp.total_hits) or len(hits)}

        return self._guard({"hits": [], "semantic_used": False,
                            "semantic_note": "核心未连接", "total_hits": 0}, work)

    # ---------------------------------------------------- 索引管理（向量批批次⑤）
    # 设置页的「重建索引 / 强制重建 / 对账 / 健康度 / 手动放模型」。
    # ⚠️ 前三条是**触发型写路径**：界面必须用 backend_state.BACKEND_READY 守卫后
    #    再调 —— 核心没连上时这里给的是"没做成"，绝不冒充成功。
    def knowledge_index_status(self, *, deep: bool = False) -> dict[str, Any]:
        """索引健康度：登记面（索引是用哪个模型建的）+ 本地面（本机模型能不能用）
        + 文档向量状态分布。

        `consistent`（D-27 第④道判据）由核心算好 —— 界面只做"显示值 → 颜色"的
        翻译，不自己重新判断（判据唯一出处 = 核心）。
        `deep=True` 让 AI 侧做完整 sha256（手动放置模型后的即时体检）。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.GetVectorIndexStatus,
                                     knowledge_pb2.GetVectorIndexStatusRequest(deep=deep))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取索引状态失败：{err}")
            return {
                "registered": bool(resp.registered),
                "registered_model": resp.registered_model,
                "registered_dim": int(resp.registered_dim),
                "registered_docs": int(resp.registered_docs),
                "registered_chunks": int(resp.registered_chunks),
                "registered_at": resp.registered_at,
                "model_available": bool(resp.model_available),
                "model_state": resp.model_state,
                "local_model": resp.local_model,
                "local_dim": int(resp.local_dim),
                "model_note": resp.model_note,
                "download_failed": bool(resp.download_failed),
                "downloading": bool(resp.model_downloading),
                # 下载进度（2026-10-04 所有者裁定「要进度条」）：AI 报的字节事实，
                # 界面据此画进度条。**核心与这里都不算比例** —— 比例是显示层的事。
                # 旧核心 / AI 不在时是 0 → 界面退回"只显示正在下载"，不编百分比。
                "download_done_bytes": int(resp.model_download_done_bytes),
                "download_total_bytes": int(resp.model_download_total_bytes),
                # 已经多久没有新字节（秒）。界面据此在长时间没进展时直说
                # "没有新进展" —— 进度条停住时人分不清是慢还是卡死。
                "download_stalled_seconds": int(resp.model_download_stalled_seconds),
                # 模型"从哪下/装在哪"两个客观事实（下载告知窗展示；AI 不在/旧核心
                # 时为空串，弹窗据此退回模糊说法）。
                "model_repo_url": resp.model_repo_url,
                "model_dir": resp.model_dir,
                "consistent": bool(resp.consistent),
                "docs_total": int(resp.docs_total),
                "docs_pending": int(resp.docs_pending),
                "docs_in_progress": int(resp.docs_in_progress),
                "docs_done": int(resp.docs_done),
                "docs_failed": int(resp.docs_failed),
                # 建索引进度（2026-10-05 所有者裁定「重建索引也要进度条」）：AI 报的
                # **事实**（这一轮在不在算 / 共几篇 / 已算几篇 / 静默多久 / 正在处理
                # 哪一篇），界面据此画进度条。**核心与这里都不算比例** —— 比例是
                # 显示层的事，两处各算一份"多少算 100%"就是两个真相源。
                # ⚠️ 「本轮」不是「全库」：docs_done/docs_total 是**全库**分布，
                #    增量重建用它会一上来就快满（42 篇里 39 篇早就好了）。
                # 旧核心 / AI 不在时全为 0 / 空 → 界面整块不显示，绝不编百分比。
                "index_running": bool(resp.index_running),
                "index_run_total": int(resp.index_run_total),
                "index_run_done": int(resp.index_run_done),
                "index_stalled_seconds": int(resp.index_stalled_seconds),
                "index_current_title": resp.index_current_title,
            }

        return self._guard({}, work)

    def knowledge_rebuild_index(self, *, fresh: bool = False) -> dict[str, Any]:
        """触发一轮建索引（fresh=True = 换模型后的强制全量重建）。

        **异步**：立即回执，真实进度看 `knowledge_index_status`。
        """
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.RebuildVectorIndex,
                                     knowledge_pb2.RebuildVectorIndexRequest(fresh=fresh))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"触发建索引失败：{err}")
            return {"started": bool(resp.started), "detail": str(resp.detail or "")}

        return self._guard({"started": False, "detail": "核心未连接，未触发建索引"}, work)

    def knowledge_reconcile_index(self) -> dict[str, Any]:
        """手动对账（清孤儿向量，未完成项受保护）。"""
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.ReconcileVectorIndex,
                                     knowledge_pb2.ReconcileVectorIndexRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"对账失败：{err}")
            return {"removed": int(resp.removed), "detail": str(resp.detail or "")}

        return self._guard({"removed": 0, "detail": "核心未连接，未对账"}, work)

    def knowledge_place_model(self, source_dir: str) -> dict[str, Any]:
        """离线手动放置模型：源目录交给核心转发给 AI（模型目录由 AI 进程独占），
        走同一套 sha256 安检。返回 {ok, problems, detail}。"""
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.PlaceVectorModel,
                                     knowledge_pb2.PlaceVectorModelRequest(
                                         source_dir=source_dir))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"放置模型失败：{err}")
            return {"ok": bool(resp.ok), "problems": list(resp.problems),
                    "detail": str(resp.detail or "")}

        return self._guard({"ok": False, "problems": [], "detail": "核心未连接，未放置模型"}, work)

    def knowledge_download_model(self) -> dict[str, Any]:
        """手动下载语义模型（2026-10-04 改自动为手动）。

        **异步**：立即回执；下载在 AI 进程后台跑，真实进度/结论看
        `knowledge_index_status`（downloading / model_note）。"""
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.DownloadVectorModel,
                                     knowledge_pb2.DownloadVectorModelRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"触发模型下载失败：{err}")
            return {"started": bool(resp.started), "detail": str(resp.detail or "")}

        return self._guard({"started": False, "detail": "核心未连接，未开始下载"}, work)

    def knowledge_delete_model(self) -> dict[str, Any]:
        """删除本机语义模型（2026-10-04「能进也能出」，破坏性）。

        二次确认在界面层；这里如实回执 {deleted, detail} —— 拒绝（在飞 /
        AI 不在）与失败都是 deleted=false + 人话原因，绝不冒充删干净。"""
        def work() -> dict[str, Any]:
            resp = self._client.call(self._client.knowledge.DeleteVectorModel,
                                     knowledge_pb2.DeleteVectorModelRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"删除模型失败：{err}")
            return {"deleted": bool(resp.deleted), "detail": str(resp.detail or "")}

        return self._guard({"deleted": False, "detail": "核心未连接，未删除"}, work)

    # -------------------------------------------------------- Payload 速查（B2）
    # 速查台是"主"（payload_items / tool_commands），知识库是它的"投影"（P-1）。
    # ⚠️ L-1：这里只有"读 + 导入"，没有"执行"——将来也不加。
    # ⚠️ L-3：命令文本里只有 {{目标}} 占位符与样例值；用户填的目标值只在界面内存，
    #    本文件不接收、不传递、不记录它。
    def _payload_item_view(self, it) -> dict[str, Any]:
        """列表行 → 界面形状（核心给得出什么就显示什么）。"""
        return {
            "id": it.id,
            "external_id": it.external_id,
            "title": it.title,
            "category": it.category,
            "subcategory": it.subcategory,
            "tags": _parse_json_list(it.tags),
            "platform": it.platform,
            "platform_display": mapping.quickref_platform(it.platform),
            "difficulty": it.difficulty,
            "difficulty_display": mapping.quickref_difficulty(it.difficulty),
            "waf_count": int(it.waf_count),
            "cmd_count": int(it.cmd_count),
            "sync_status": it.sync_status,
            "sync_display": mapping.quickref_sync_status(it.sync_status),
            "updated": mapping.format_time(it.updated_at) or NOT_AVAILABLE,
        }

    def payload_categories(self, kind: str) -> list[dict[str, Any]]:
        """分类树带条数（I-3）。kind：payload / tool。"""
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(self._client.knowledge.ListPayloadCategories,
                                     knowledge_pb2.ListPayloadCategoriesRequest(kind=kind))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取速查台分类失败：{err}")
            return [{"category": c.category, "subcategory": c.subcategory,
                     "count": int(c.count)} for c in resp.categories]

        return self._guard([], work)

    def payload_items(
        self, *, kind: str, category: str = "", subcategory: str = "",
        keyword: str = "", limit: int = 0,
    ) -> list[dict[str, Any]]:
        """列表 + 关键字过滤（I-2 / I-3 同一条取数路径；列表不背正文）。"""
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(self._client.knowledge.ListPayloadItems,
                                     knowledge_pb2.ListPayloadItemsRequest(
                                         kind=kind, category=category,
                                         subcategory=subcategory,
                                         keyword=keyword.strip(), limit=int(limit)))
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取速查台条目失败：{err}")
            return [self._payload_item_view(it) for it in resp.items]

        return self._guard([], work)

    def payload_detail(self, kind: str, item_id: str) -> dict[str, Any] | None:
        """详情（按 kind 二选一）：正文 / WAF 变体 / extra JSON 全量展开。

        不存在返回 None（界面如实说找不到）。extra 里的出处字段
        （source / license / upstream_url，R-3）随详情上屏。
        """
        def work() -> dict[str, Any] | None:
            resp = self._client.call(self._client.knowledge.GetPayloadDetail,
                                     knowledge_pb2.GetPayloadDetailRequest(
                                         kind=kind, id=item_id))
            err = _status_error(resp)
            if err:
                if "NOT_FOUND" in err:
                    return None
                raise CoreUnavailable(f"读取速查台详情失败：{err}")
            if resp.HasField("tool"):
                t = resp.tool
                extra = _parse_json_dict(t.extra)
                return {
                    "kind": "tool",
                    "id": t.id,
                    "external_id": t.external_id,
                    "title": t.tool_name,
                    "category": t.category,
                    "platform": t.platform,
                    "platform_display": mapping.quickref_platform(t.platform),
                    "install": t.install,
                    "commands": _parse_json_list(t.commands),
                    "refs": _parse_json_list(t.refs),
                    "extra": extra,
                    "source": str(extra.get("source", "")),
                    "license": str(extra.get("license", "")),
                    "upstream_url": str(extra.get("upstream_url", "")),
                    "origin": t.origin,
                    "sync_status": t.sync_status,
                    "sync_display": mapping.quickref_sync_status(t.sync_status),
                    "kb_doc_id": t.kb_doc_id,
                    "updated": mapping.format_time(t.updated_at) or NOT_AVAILABLE,
                }
            p = resp.payload
            extra = _parse_json_dict(p.extra)
            return {
                "kind": "payload",
                "id": p.id,
                "external_id": p.external_id,
                "title": p.title,
                "category": p.category,
                "subcategory": p.subcategory,
                "tags": _parse_json_list(p.tags),
                "platform": p.platform,
                "platform_display": mapping.quickref_platform(p.platform),
                "difficulty": p.difficulty,
                "difficulty_display": mapping.quickref_difficulty(p.difficulty),
                "content": p.content,
                "waf_variants": [{
                    "title": v.title, "command": v.command,
                    "description": v.description, "platform": v.platform,
                } for v in p.waf_variants],
                "extra": extra,
                "execution": _parse_json_list(extra.get("execution", [])),
                "default_target": str(extra.get("default_target", "")),
                "source": str(extra.get("source", "")),
                "license": str(extra.get("license", "")),
                "upstream_url": str(extra.get("upstream_url", "")),
                "origin": p.origin,
                "sync_status": p.sync_status,
                "sync_display": mapping.quickref_sync_status(p.sync_status),
                "kb_doc_id": p.kb_doc_id,
                "updated": mapping.format_time(p.updated_at) or NOT_AVAILABLE,
            }

        return self._guard(None, work)

    def payload_import(
        self, data: bytes, *, mode: str = "merge", dry_run: bool = False,
    ) -> dict[str, Any]:
        """导入速查台数据（**写路径**：核心侧审计三段式；预览 dry_run 只数不写）。

        ⚠️ 界面**必须**用 `backend_state.BACKEND_READY` 守卫后再调 ——
        与上传文档同一条纪律。mode：merge（已存在跳过）/ overwrite（整条替换）。
        """
        resp = self._client.call(self._client.knowledge.ImportPayloadData,
                                 knowledge_pb2.ImportPayloadDataRequest(
                                     dry_run=dry_run, mode=mode, data=data))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {
            "dry_run": resp.dry_run,
            "payloads_total": int(resp.payloads_total),
            "tools_total": int(resp.tools_total),
            "payloads_written": int(resp.payloads_written),
            "tools_written": int(resp.tools_written),
            "payloads_skipped": int(resp.payloads_skipped),
            "tools_skipped": int(resp.tools_skipped),
            # ⑧ 导入预检：坏条目（kind/name/reason）不进库，与 written/skipped 三者互斥口径。
            "bad_payloads": int(resp.bad_payloads),
            "bad_tools": int(resp.bad_tools),
            "bad_items": [
                {"kind": it.kind, "name": it.name, "reason": it.reason}
                for it in resp.bad_items
            ],
        }



    # ------------------------------------------------------ P4 知识域（平台/选择/复制/发布）
    @staticmethod
    def _citation_view(c: Any) -> dict[str, Any]:
        return {
            "owner_kind": c.kind, "kind": c.kind, "doc_id": c.doc_id,
            "chunk_id": c.chunk_id, "chunk_index": c.chunk_index,
            "doc_title": c.title, "title": c.title, "logical_id": c.logical_id,
            "version_no": int(c.version_no), "system_version": c.system_version,
            "content_hash": c.content_hash, "availability": c.availability or "available",
            "source_note": c.source_note, "collection": "user_notes",
        }

    @staticmethod
    def _platform_version_view(v: Any) -> dict[str, Any]:
        return {
            "logical_id": v.logical_id, "version_no": int(v.version_no),
            "doc_id": v.doc_id, "title": v.title, "collection": v.collection,
            "collection_display": mapping.knowledge_collection(v.collection),
            "content_hash": v.content_hash, "meta": _parse_json_dict(v.meta),
            "source_kind": v.source_kind, "source_ref": v.source_ref,
            "created_at": v.created_at, "created": mapping.format_time(v.created_at) or NOT_AVAILABLE,
            "withdrawn_at": v.withdrawn_at, "withdrawn_reason": v.withdrawn_reason,
            "withdrawn": bool(v.withdrawn_at), "in_use": bool(v.in_use),
            "selectable": bool(v.selectable),
        }

    def knowledge_selectable_platform(self) -> list[dict[str, Any]]:
        def work() -> list[dict[str, Any]]:
            out: list[dict[str, Any]] = []
            cursor = ""
            while len(out) < MAX_ROWS:
                resp = self._client.call(
                    self._client.knowledge.ListSelectablePlatformKnowledge,
                    knowledge_pb2.ListSelectablePlatformKnowledgeRequest(
                        page=common_pb2.PageRequest(page_size=PAGE_SIZE, cursor=cursor)))
                err = _status_error(resp)
                if err:
                    raise CoreUnavailable(f"读取平台共享知识目录失败：{err}")
                out.extend(self._platform_version_view(v) for v in resp.versions)
                cursor = resp.page.next_cursor
                if not cursor or not resp.versions:
                    break
            return out[:MAX_ROWS]
        return self._guard([], work)

    def knowledge_selections(self) -> list[dict[str, Any]]:
        def work() -> list[dict[str, Any]]:
            resp = self._client.call(
                self._client.knowledge.ListKnowledgeSelections,
                knowledge_pb2.ListKnowledgeSelectionsRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取知识选择失败：{err}")
            return [{
                "logical_id": s.logical_id, "version_no": int(s.version_no),
                "title": s.title, "collection": s.collection,
                "collection_display": mapping.knowledge_collection(s.collection),
                "content_hash": s.content_hash, "selected_at": s.selected_at,
                "withdrawn": bool(s.withdrawn),
                "upgrade_available": bool(s.upgrade_available),
                "latest_version_no": int(s.latest_version_no),
            } for s in resp.selections]
        return self._guard([], work)

    def knowledge_set_selection(self, logical_id: str, version_no: int, action: str) -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.SetKnowledgeSelection,
            knowledge_pb2.SetKnowledgeSelectionRequest(
                logical_id=logical_id, version_no=int(version_no), action=action))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        sel = resp.selection
        return {"logical_id": sel.logical_id, "version_no": int(sel.version_no), "title": sel.title}

    def knowledge_copy_platform(self, logical_id: str, version_no: int, *,
                                title: str = "", idem_key: str = "") -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.CopyPlatformKnowledge,
            knowledge_pb2.CopyPlatformKnowledgeRequest(
                logical_id=logical_id, version_no=int(version_no),
                title=title, idem_key=idem_key))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"doc": self._knowledge_view(resp.doc)}

    def knowledge_publish_project(self, doc_id: str, *, preview: bool = True,
                                  title: str = "", collection: str = "",
                                  idem_key: str = "") -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.PublishProjectKnowledge,
            knowledge_pb2.PublishProjectKnowledgeRequest(
                doc_id=doc_id, preview=preview, title=title,
                collection=collection, idem_key=idem_key))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {
            "preview": bool(resp.preview), "sanitized_title": resp.sanitized_title,
            "sanitized_content": resp.sanitized_content,
            "sanitized_meta": _parse_json_dict(resp.sanitized_meta),
            "redacted_fields": list(resp.redacted_fields),
            "logical_id": resp.logical_id, "version_no": int(resp.version_no),
            "version": self._platform_version_view(resp.version) if resp.HasField("version") else None,
        }

    def knowledge_scope(self) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            resp = self._client.call(
                self._client.knowledge.GetKnowledgeScope,
                knowledge_pb2.GetKnowledgeScopeRequest())
            err = _status_error(resp)
            if err:
                raise CoreUnavailable(f"读取知识范围失败：{err}")
            s = resp.scope
            return {
                "system_release": s.system_release, "system_manifest_hash": s.system_manifest_hash,
                "system_docs": int(s.system_docs), "selected_platform_docs": int(s.selected_platform_docs),
                "project_docs": int(s.project_docs),
                "selected_versions": [self._platform_version_view(v) for v in s.selected_versions],
            }
        return self._guard({}, work)

    # ------------------------------------------------------ P4 平台知识管理与待归类（平台入口）
    def platform_knowledge_entries(self, *, keyword: str = "") -> dict[str, Any]:
        def work() -> dict[str, Any]:
            out: list[dict[str, Any]] = []
            total = 0
            catalog = 0
            offset = 0
            while len(out) < MAX_ROWS:
                resp = self._client.call(
                    self._client.knowledge.ListPlatformKnowledge,
                    knowledge_pb2.ListPlatformKnowledgeRequest(
                        keyword=keyword.strip(), limit=200, offset=offset))
                err = _status_error(resp)
                if err:
                    raise CoreUnavailable(f"读取平台知识失败：{err}")
                total = int(resp.total)
                catalog = int(resp.catalog_projection_docs)
                for e in resp.entries:
                    draft = e.draft
                    out.append({
                        "logical_id": e.logical_id, "collection": e.collection,
                        "collection_display": mapping.knowledge_collection(e.collection),
                        "title": e.title, "created_at": e.created_at, "updated_at": e.updated_at,
                        "draft": ({
                            "title": draft.title, "content": draft.content,
                            "meta": draft.meta, "updated_at": draft.updated_at,
                        } if e.HasField("draft") else None),
                        "versions": [self._platform_version_view(v) for v in e.versions],
                    })
                if not resp.entries or len(resp.entries) < 200:
                    break
                offset += len(resp.entries)
            return {"entries": out[:MAX_ROWS], "total": total,
                    "catalog_projection_docs": catalog}
        return self._guard({"entries": [], "total": 0, "catalog_projection_docs": 0}, work)

    def save_platform_knowledge_draft(self, *, logical_id: str = "", collection: str = "",
                                      title: str = "", content: str = "",
                                      meta: str = "") -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.SavePlatformKnowledgeDraft,
            knowledge_pb2.SavePlatformKnowledgeDraftRequest(
                logical_id=logical_id, collection=collection, title=title,
                content=content, meta=meta))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        d = resp.draft
        return {"logical_id": d.logical_id, "collection": d.collection,
                "title": d.title, "content": d.content, "meta": d.meta}

    def publish_platform_knowledge(self, logical_id: str, *, idem_key: str = "") -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.PublishPlatformKnowledge,
            knowledge_pb2.PublishPlatformKnowledgeRequest(
                logical_id=logical_id, idem_key=idem_key))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"version": self._platform_version_view(resp.version)}

    def withdraw_platform_knowledge_version(self, logical_id: str, version_no: int, *,
                                            reason: str = "") -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.WithdrawPlatformKnowledgeVersion,
            knowledge_pb2.WithdrawPlatformKnowledgeVersionRequest(
                logical_id=logical_id, version_no=int(version_no), reason=reason))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"version": self._platform_version_view(resp.version)}

    def delete_platform_knowledge_version(self, logical_id: str, version_no: int) -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.DeletePlatformKnowledgeVersion,
            knowledge_pb2.DeletePlatformKnowledgeVersionRequest(
                logical_id=logical_id, version_no=int(version_no)))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"deleted": bool(resp.deleted)}

    def get_platform_knowledge_version(self, logical_id: str, version_no: int) -> dict[str, Any] | None:
        def work() -> dict[str, Any] | None:
            resp = self._client.call(
                self._client.knowledge.GetPlatformKnowledgeVersion,
                knowledge_pb2.GetPlatformKnowledgeVersionRequest(
                    logical_id=logical_id, version_no=int(version_no)))
            err = _status_error(resp)
            if err:
                if "NOT_FOUND" in err:
                    return None
                raise CoreUnavailable(f"读取平台知识版本失败：{err}")
            return {"version": self._platform_version_view(resp.version),
                    "content": resp.content}
        return self._guard(None, work)

    def rebuild_platform_knowledge_index(self, *, fresh: bool = False) -> dict[str, Any]:
        resp = self._client.call(
            self._client.knowledge.RebuildPlatformKnowledgeIndex,
            knowledge_pb2.RebuildPlatformKnowledgeIndexRequest(fresh=fresh))
        err = _status_error(resp)
        if err:
            raise CoreUnavailable(err)
        return {"started": bool(resp.started), "detail": resp.detail}

def _parse_json_list(raw: Any) -> list[Any]:
    """JSON 数组文本（或已是 list 的值）→ list；空/坏 JSON → []（如实空着，不猜）。"""
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    return parsed if isinstance(parsed, list) else []


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    """JSON 对象文本（或已是 dict 的值）→ dict；空/坏 JSON → {}。"""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _ai_clock(rfc3339: str) -> str:
    """RFC3339 时间戳 → 界面显示的「时:分」（解析不了如实返回空，不编时间）。"""
    if not rfc3339:
        return ""
    try:
        dt = datetime.fromisoformat(rfc3339.replace("Z", "+00:00"))
    except ValueError:
        return ""
    return dt.astimezone().strftime("%H:%M")


def _ai_day_group(rfc3339: str) -> str:
    """RFC3339 时间戳 → 会话侧栏的时间分组（今天 / 昨天 / 更早 —— specs/chat.py 的口径）。"""
    if not rfc3339:
        return "更早"
    try:
        day = datetime.fromisoformat(rfc3339.replace("Z", "+00:00")).astimezone().date()
    except ValueError:
        return "更早"
    today = datetime.now().astimezone().date()
    if day == today:
        return "今天"
    if day == today - timedelta(days=1):
        return "昨天"
    return "更早"


#: 工具调用单个展示字段的字符上限。只作用于界面 / 导出副本，不落账本。
AI_TOOL_DISPLAY_MAX_CHARS = 2000


def _cap_tool_display_text(value: Any, limit: int = AI_TOOL_DISPLAY_MAX_CHARS) -> Any:
    if not isinstance(value, str) or len(value) <= limit:
        return value
    return value[:limit] + f"\n…（已截断 {len(value) - limit} 字；完整结果见任务中心）"


def _tool_result_data(raw: str) -> Any:
    """tool_result.data_json → 结果卡要的白名单结构化摘要。

    坏 JSON 不猜、不抛：返回 None，界面退回普通过程行。旧核心没有该字段时
    raw 为空，同样自然退化。
    """
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _ai_tool_calls(raw: str) -> list[dict[str, Any]]:
    """账本里 tool_calls JSON 列 → 界面要的时间线列表（坏 JSON 如实给空，不编记录）。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    calls: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        call = dict(item)
        # 截断机制上线前落库的旧会话可能带着很大的工具摘要 / 参数。这里只截
        # 展示副本，不改账本；否则重开会话或导出时会把整段大文本塞进界面控件，
        # 越聊越卡。完整结果仍可在任务中心查看。
        for key in ("arguments", "summary", "error"):
            if key in call:
                call[key] = _cap_tool_display_text(call[key])
        calls.append(call)
    return calls


def _workflow_view(w: workflow_pb2.Workflow) -> dict[str, Any]:
    """一个工作流 → 界面行。

    ⚠️ **状态必须翻中文**：`list_view` 与 `canvas` 都是拿中文显示名去查
    `WORKFLOW_STATUS_TONE` 的，透出代号会让徽标整列变灰底（且不报错）。
    """
    inputs = []
    for item in w.inputs:
        default_value: Any = None
        if item.default_json:
            try:
                default_value = json.loads(item.default_json)
            except ValueError:
                default_value = None
        inputs.append({
            "name": item.name,
            "type": item.type,
            "required": bool(item.required),
            "default": default_value,
            "description": item.description,
        })
    return {
        "id": w.id,
        "name": w.name,
        "description": w.description,
        "status": mapping.workflow_status(w.status),
        # 节点数由**核心解析定义算好**（-1 = 定义读不出来 → 显示「—」，不显示 0）
        "nodes": str(w.node_count) if w.node_count >= 0 else NOT_AVAILABLE,
        # 跑过几次 / 最后一次：第二批（引擎落地）起是真数；没跑过就是 0 与「—」
        "runs": str(w.run_count),
        "last": mapping.format_time(w.last_run_at) or NOT_AVAILABLE,
        "version": int(w.version),
        "trigger": mapping.workflow_trigger(w.trigger_type),
        "definition": w.definition,
        "inputs_declared": bool(w.inputs_declared),
        "input_schema": inputs,
        "requires_project": bool(w.requires_project),
    }


def _workflow_node_view(
    n: workflow_pb2.WorkflowNode,
    *,
    skill_choices: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """一个节点 → 画布节点（稳定 key 的 props + 落库 config 各带一份）。"""
    try:
        cfg = json.loads(n.config) if n.config else {}
    except ValueError:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}

    type_name = workflow_spec.node_type_name(n.type)
    props = workflow_spec.node_props(
        n.type,
        title=n.title or type_name,
        config=cfg,
        available_tools=workflow_spec.tool_choices(),
        available_skills=list(skill_choices or []),
    )

    # 可引用的产出字段（Output Schema，本批新增）：核心已经算好
    # （本节点自己的产出 + 全部上游的产出），这里只翻成界面形状 ——
    # 一个**只读**的 props 项（kind="fields"，inspector.py 认得它）。
    # ⚠️ 空列表也要给：含义是"相关工具没登记字段表"，不是"没这项配置"。
    fields = [
        {
            "node_id": f.node_id,
            "tool": f.tool,
            "name": f.name,
            "type": f.type,
            "desc": f.desc,
        }
        for f in n.output_fields
    ]
    if fields:
        props.append({
            "key": "output_fields",
            "label": "可引用结果",
            "kind": "fields",
            "value": None,
            "section": "fields",
            "required": False,
            "placeholder": "",
            "help": "",
            "options": [],
            "insert_refs": False,
            "visible_if": None,
            "sensitive": False,
            "fields": fields,
        })

    # 画布摆放坐标（自由画布批③，2026-10-09）：**消息缺席 = 旧图没有坐标**
    # → 界面首次打开时自动排布；**不能**默认成 (0,0) —— 那会被当成"真的
    # 摆在左上角"。有坐标就照搬，保存时随定义回写。
    position = None
    if n.HasField("position"):
        position = {"x": int(n.position.x), "y": int(n.position.y)}

    # 节点宽度（2026-10-12）：0 = 没拖过（界面按内容自适应宽）→ 给 None，
    # 与"拖过 120"区分开（拖成 120 也得是真 120，不能被 0 吞掉）。
    width = int(n.width) if n.width else None

    return {
        "id": n.id,
        "type": n.type,
        "title": n.title or type_name,
        "props": props,
        # 落库形状随行带回：保存时按它回写（见 workflow_nodes 的说明）
        "config": cfg,
        "position": position,
        "width": width,
    }


def _ports_text(value: Any) -> str:
    """端口配置 → 界面文本。

    库里是列表（`[80, 443]`），界面上是文本（`"80,443"`）—— 与探测表单同一个写法。
    ⚠️ 核心两种都收（`internal/workflow/nodes.go` 的 `toIntList`），
    所以这里只是"显示得更顺手"，不是"必须转成某一种"。
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value)
    return str(value)


def _run_input_target(raw: str) -> str:
    """从运行的入参 JSON 里取目标（读不出来就是空串 —— 界面显示「—」）。"""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    value = data.get("target")
    return str(value) if value is not None else ""


def _run_input_ports(raw: str) -> str:
    """从运行的入参 JSON 里取端口（转成界面上那种文本写法）。"""
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    return _ports_text(data.get("ports"))


def _workflow_run_view(r: workflow_pb2.WorkflowRun) -> dict[str, Any]:
    """一条执行记录 → 界面行。

    「进度」由核心算好"已结束节点数 / 总节点数"，**0/0 时显示「—」** ——
    "查不到显示「—」、不显示 0"是本项目的既定口径（0% 会被读成"卡住了"）。
    """
    settled, total = int(r.settled_nodes), int(r.total_nodes)
    progress = f"{settled} / {total}" if total > 0 else NOT_AVAILABLE
    return {
        "id": r.id,
        # 空名 = 这条工作流**已经删掉了**（运行记录按裁定 ②B 保留，读取侧是 LEFT JOIN）。
        # 显示「该工作流已删除」而不是「—」—— "查不到"与"来源已不在"是两件事。
        "workflow": r.workflow_name or workflow_spec.DELETED_WORKFLOW_NAME,
        "workflow_id": r.workflow_id,
        "trigger": mapping.workflow_trigger(r.trigger_type),
        "status": mapping.workflow_run_status(r.status),
        "status_code": r.status,
        "progress": progress,
        "started": mapping.format_time(r.created_at) or NOT_AVAILABLE,
        "cost": mapping.format_duration(r.created_at, r.finished_at) or NOT_AVAILABLE,
        "error": r.error,
        # 这次运行落在哪个项目 / 对谁跑的 —— 「重跑此流程」靠它照上次再来一次，
        # 明细窗里也显示它（否则"这次跑的是什么"看不出来）。
        "project_id": r.project_id,
        "input_raw": r.input,
        "target": _run_input_target(r.input),
        "ports_text": _run_input_ports(r.input),
        # 「取消执行」只对还在跑的运行有意义 —— 判据**只在这里给一次**
        # （界面自己按中文状态判断会漂移：核心加状态时这里不改、界面也不改，
        #  于是"已取消的运行也能点取消"）。
        "cancelable": r.status in ("pending", "running"),
        "active_task_count": int(r.active_task_count),
        "resumed_from_run_id": r.resumed_from_run_id,
        "resumed_from_step_id": r.resumed_from_step_id,
        "resume_target_node_id": r.resume_target_node_id,
    }


def _workflow_run_node_view(n, status_name: str) -> dict[str, Any]:
    """一个节点的执行痕迹 → 界面行（执行记录「详情」用）。

    `output` 在协议里是 JSON **字符串**，这里必须先解析成信封再给界面：
    详情弹窗的「产出」行要按字段念人话（与试运行命令层的解析同口径）——
    透出字符串的话界面只能整行 raw JSON，复盘就又变回"自己翻明细"了。
    """
    return {
        "id": n.node_id,
        "type": n.type,
        "name": n.title or workflow_spec.node_type_name(n.type),
        "type_name": workflow_spec.node_type_name(n.type),
        "status": status_name,
        "status_code": n.status,
        "started": mapping.format_time(n.started_at) or NOT_AVAILABLE,
        "cost": f"{n.duration_ms} 毫秒" if n.duration_ms > 0 else NOT_AVAILABLE,
        "error_code": n.error_code,
        "error": n.error,
        "reason": n.reason,
        # 工具节点留下的那条任务：给界面一个"去任务中心看它"的跳转依据
        "task_id": n.task_id,
        "output": _parse_json_dict(n.output),
    }


def _builtin_tool_view(t: tools_pb2.BuiltinTool) -> dict[str, Any]:
    """一条内置工具登记 → 界面行。

    **只搬运核心真有的字段，一个默认值都不补**（理由见 `builtin_tools` 的 docstring）：
      · `name` —— 核心给的显示名。**不再走 `mapping.TOOL_NAME` 那张镜像表**
        （那张表现在只服务任务列表，见它的注释）；
      · `kind` —— 核心的 kind 代号经 `mapping.BUILTIN_KIND_NAME` 翻成中文；
        未收录的代号**原样透出**，不编中文名；
      · `risk` —— 风险等级（设计方案 §6.4.2 的「风险级别」列），界面据此上色与提示；
      · `full_ports` —— 是否扫全端口。它是这一页**唯一**能让人看出"这个动作会很响"
        的标记，必须显示出来；
      · `usage` —— 用核心的 `impact`（"它对目标做什么"）。使用者最该先看到这个事实，
        而不是"版本号"之类内置工具压根没有的东西。
    """
    return {
        # 落库代号就是它的编号 —— `tasks.tool` 存的就是这个值，不是另编一个 id
        "id": t.name,
        "name": t.display_name,
        "kind": mapping.BUILTIN_KIND_NAME.get(t.kind, t.kind),
        "kind_code": t.kind,
        "risk": mapping.BUILTIN_RISK_NAME.get(t.risk_level, t.risk_level),
        "risk_code": t.risk_level,
        "full_ports": t.full_ports,
        "description": t.description,
        "usage": t.impact or t.description,
    }


#: 外部工具检测状态 → 界面显示词（后台代号 → 人话，翻译只此一份）。
#: 空串 = 登记后从未点过「测试」。
_EXTERNAL_DETECT_STATE = {
    "ok": "正常",
    "not_installed": "未安装",
    "detect_error": "检测异常",
}


def _external_tool_view(t: tools_pb2.ExternalTool) -> dict[str, Any]:
    """一条外部工具登记 → 界面行。

    已禁用盖过检测状态显示（禁用的工具即使装了也不可用 ——
    这是使用者最需要先看到的事实）；「版本过旧」没有判定依据
    （后台不做版本下限比较），所以不存在这个状态，不编造。
    """
    if not t.enabled:
        display_status = "已禁用"
    else:
        display_status = _EXTERNAL_DETECT_STATE.get(t.detect_state, "未检测")
    return {
        "id": t.id,
        "name": t.name,
        "kind": t.kind,
        "command": t.command,
        "enabled": t.enabled,
        "version": t.version or NOT_AVAILABLE,
        "detect_state": t.detect_state,
        "status": display_status,
        "note": t.note,
        "updated": mapping.format_time(t.updated_at) or NOT_AVAILABLE,
    }


def _storage_usage_rows(items: Any) -> list[dict[str, Any]]:
    """核心实测的存储占用 × 界面产品定义 → 「三库一目录」卡片要的行（★ C-45）。

    ⚠️ **两份 `note` 不是一回事，绝不许合成一个键**：
      · `note`             = 产品定义的**职责说明**（恒有内容）
      · `unhealthy_reason` = **核心给的不健康原因**（健康时为空串）
    合成一个键的话，"审计链只追加不修改"那句会被一句故障原因顶掉，
    故障恢复后又再也回不来 —— 那是产品文案，不是运行态数据。

    ⚠️ **两个方向的"对不上"都要如实透出，不许静默丢**：
      · 核心报了、SPEC 里没配 → 仍然列出，中文名退回裸代号
        （静默丢掉一整块存储，比显示一个代号糟得多）；
      · SPEC 配了、核心没报 → 该项标成"量不到"，界面显示「—」而不是 0。
    这类对不上的根因由**跨语言静态断言**在验收阶段抓（`check_backend_ui.py`）。
    """
    facts: dict[str, Any] = {it.key: it for it in items}
    rows: list[dict[str, Any]] = []

    for spec in settings_spec.DATA_RESOURCES:
        it = facts.pop(spec["key"], None)
        row = dict(spec)
        if it is None:
            row.update(bytes=0, measurable=False, healthy=False,
                       unhealthy_reason="核心未上报这一项", path="")
        else:
            row.update(
                bytes=it.bytes,
                measurable=it.measurable,
                healthy=it.healthy,
                unhealthy_reason=it.note,
                path=it.path,
            )
        rows.append(row)

    # 核心多报的（界面还没配中文名）—— 照"认不得的原样透出"列在最后，不静默丢。
    for key, it in facts.items():
        rows.append({
            "key": key, "name": key, "tech": "", "icon": "database",
            "tone": "primary", "quota_bytes": 0, "note": "",
            "bytes": it.bytes, "measurable": it.measurable,
            "healthy": it.healthy, "unhealthy_reason": it.note, "path": it.path,
        })
    return rows


def _log_file_row(f: Any) -> dict[str, Any]:
    """核心上报的一个日志文件 → 界面表格的一行（★ 2026-10-23）。

    **核心给事实，界面做翻译**：这里只把"代号"翻成中文，把字段名对齐成界面要的键。
    大小与时间的**显示格式**不在这里做（那是渲染层的事，一处口径）。

    ⚠️ **`level` 空串绝不许猜成 INFO**：空串的含义是"核心不知道这个组件的级别"
       （界面进程自己的级别，核心确实不掌握）。全平台规矩是「查不到显示「—」」，
       不是「给个合理的默认值」—— 后者会让使用者以为"这文件现在记的就是 INFO"。
       例外只有一条、而且是**事实不是猜**：`app` 的文件由界面自己写，
       界面当然知道自己的级别 → 由界面补上。
    """
    names = {c["key"]: c["name"] for c in settings_spec.LOG_COMPONENTS}
    level = (f.level or "").strip()
    if not level and f.component == "app":
        level = _app_log_level()
    return {
        "name": f.name,
        "component": names.get(f.component, f.component),
        # 代号另存一份：渲染层要按代号排序/着色，而中文名是**可能改的文案**。
        "component_key": f.component,
        "level": level,
        "bytes": int(f.bytes or 0),
        "updated_at": f.updated_at,
        "writable": bool(f.writable),
        "note": f.note,
    }


def _app_log_level() -> str:
    """界面进程当前生效的日志级别（`INFO` / `WARN` / `ERROR` / `DEBUG`）。

    取的是**真实生效值**（`getEffectiveLevel`），不是配置文件里写的那个 ——
    两者可能不一样（比如日志模块没初始化成功时仍是默认级别）。

    ⚠️ **没初始化就回空串（= 不知道），不许读 root 的默认值**：
       未配置 handler 时 `getEffectiveLevel()` 返回的是 root 的 `WARNING`，
       那**不代表界面日志真的在按 WARN 过滤**（它根本一个文件都没写）。
       报上去就是编 —— 与核心那边"不知道就回空串"同一条纪律。
    """
    logger = py_logging.getLogger(app_logging.LOGGER_NAME)
    if not logger.handlers:
        return ""
    name = py_logging.getLevelName(logger.getEffectiveLevel())
    return {"WARNING": "WARN"}.get(str(name), str(name))


def _log_stamp(raw: str) -> str:
    """ISO 时间（核心给 UTC）→ 本地 `MM-DD HH:MM:SS`。

    **带日期**：系统日志经常跨天连着看，只给时分秒会在跨天时把两天混成一片
    （本项目出过"时间对不上"的投诉）。秒要留 —— 排障时"同一秒内发生了什么"有意义。
    认不出就截前 14 个字符原样给，不编造。
    """
    if not raw:
        return ""
    try:
        moment = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return str(raw)[:14]
    return moment.astimezone().strftime("%m-%d %H:%M:%S")


def _log_line_row(index: int, line: Any) -> dict[str, Any]:
    """核心解析好的一行日志 → `LogView` 要的行（★ 2026-10-24）。

    **级别放在正文行首**（等宽字体下自然对齐成列）—— `LogView` 的三列是
    「序号 / 时间 / 正文」，没有级别列，而日志没有级别根本不好扫。
    这也顺带让 `tone_of` 能按行首判断颜色（不用给组件再加一个字段）。

    ⚠️ 额外带一个 `raw_time`（核心给的**原始** RFC3339）：实时跟随要靠它做
       "上次查到哪儿"的锚点。**不能拿格式化后的 `time` 去比** ——
       那是给人看的本地时间串（`10-24 17:38:33`），拿去和核心的时间比会全错。
    """
    level = (line.level or "").strip()
    message = str(line.message or "")
    text = f"{level:<5} {message}" if level else message
    return {
        "seq": index + 1,
        "time": _log_stamp(line.time),
        "line": text,
        "level": level,
        "raw_time": str(line.time or ""),
    }


def _api_key_view(k: tools_pb2.ApiKey) -> dict[str, Any]:
    """一条密钥台账 → 界面行。

    ⚠️ **只搬 `masked`，完整密钥在这条路上不存在**（proto 里没有那个字段，
    核心也不会回）。这是这一页的立身之本，不是"忘了带"。

    三个"空值"要分清（本项目最容易混的一处）：
      · `expires` 空 → 「不设过期」：**使用者的选择**，不是缺数据；
      · `expires` 有值 → 按核心给的 `status_code` 上色（核心算好，界面只翻译）；
      · `masked` 空 → 不该出现（新建时密钥必填），真出现就如实显示「—」。
    """
    return {
        "id": k.id,
        "name": k.name,
        "purpose": tools_spec.KEY_PURPOSES.get(k.purpose, k.purpose),
        "purpose_code": k.purpose,
        # 脱敏值是**核心给的字符串**，界面不再二次加工（再切一刀就成了第三份表示）。
        "masked": k.masked or NOT_AVAILABLE,
        "status": tools_spec.KEY_STATUS.get(k.status_code, k.status_code),
        "status_code": k.status_code,
        # 启用位：行内菜单据此决定显示「停用」还是「启用」。
        # ⚠️ 别从 status_code 反推（那是第二份规则），核心已经单独给了。
        "enabled": k.enabled,
        "expires": mapping.format_time(k.expires_at) or "不设过期",
        "created": mapping.format_time(k.created_at) or NOT_AVAILABLE,
        "updated": mapping.format_time(k.updated_at) or NOT_AVAILABLE,
    }


def _mcp_view(m: mcp_pb2.McpStatus) -> dict[str, Any]:
    """McpStatus → 界面形状。

    ⚠️ 状态代号原样透出（`state`），中文名与色调由界面层翻 ——
    与任务状态同一套纪律（唯一翻译处在 specs，不在这里散落）。
    """
    return {
        "enabled": m.enabled,
        "listening": m.listening,
        "state": m.state,
        "port": m.port,
        "endpoint": m.endpoint,
        "protocol_version": m.protocol_version,
        "token": m.token,
        "token_masked": m.token_masked,
        "error": m.error,
        "notice": m.notice,
        "high_risk_allowed": m.high_risk_allowed,
        # ── 外部接入痕迹（2026-10-20）──────────────────────────────────
        # 三者都由核心给，界面不推导。空串 = 本次启动以来"从来没有过"。
        # 时间统一走 format_time（与审计、任务行同一套显示口径）。
        "last_seen": mapping.format_time(m.last_seen_utc),
        "last_seen_client": m.last_seen_client,
        "last_reject": mapping.format_time(m.last_reject_utc),
        "last_reject_reason": m.last_reject_reason,
        "reject_count": m.reject_count,
        # 业务层拒绝（项目已归档 / 名字对不上 / 缺目标 / 高危没开 / 工具刚被关掉）。
        # 与 last_reject 分开：一个"没进来"，一个"进来了没干成"。
        "last_denied": mapping.format_time(m.last_denied_utc),
        "last_denied_utc": m.last_denied_utc,
        "last_denied_tool": m.last_denied_tool,
        "last_denied_reason": m.last_denied_reason,
        "project_bound": m.project_bound,
        "bound_project_id": m.bound_project_id,
        "tools": [{
            "name": t.name,
            "alias": t.alias,
            "display_name": t.display_name,
            "risk_level": t.risk_level,
            "risk_label": mapping.BUILTIN_RISK_NAME.get(t.risk_level, t.risk_level),
            "tier": t.tier,
            "description": t.description,
        } for t in m.tools],
    }


def _data_source_view(s: tools_pb2.DataSource) -> dict[str, Any]:
    """一条第三方数据源台账 → 界面行。

    `last_sync` 空 → 「从未同步」：本批没有同步这条路径，所以每一行都是它。
    显示「—」会把"确实没同步过"说成"核心给不出这个字段"，两者的下一步动作
    完全不同（前者是去点同步，后者是去查故障）。
    """
    return {
        "id": s.id,
        "name": s.name,
        "type": tools_spec.SOURCE_TYPES.get(s.type, s.type),
        "type_code": s.type,
        "vendor": s.vendor or NOT_AVAILABLE,
        "enabled": s.enabled,
        "status": tools_spec.SOURCE_STATUS.get(s.status_code, s.status_code),
        "status_code": s.status_code,
        "frequency": s.frequency or NOT_AVAILABLE,
        "last_sync": mapping.format_time(s.last_sync) or "从未同步",
        "coverage": s.coverage or NOT_AVAILABLE,
        "key_id": s.key_id,
        "updated": mapping.format_time(s.updated_at) or NOT_AVAILABLE,
    }


# ---------------------------------------------------------------------------
# 外部工具 → 显示名（翻译表）
# ---------------------------------------------------------------------------

#: 外部工具登记 id → 界面显示名（如 "外部 nmap"）。
#:
#: 为什么需要它：任务行的 `tool` 字段落的是**外部登记 id**（t-xxxx，批次 B），
#: 静态翻译表（mapping.RECON_TYPE_BY_TOOL）里没有它，界面就会把内部编号
#: 显示给使用者。由 ApiProvider 在取任务列表时刷新本表（`_sync_external_names`）。
#: 刷新失败时本表保持原值 / 为空 —— 任务照样显示类型名，不因为翻译失败让整页取数崩掉。
_EXTERNAL_TOOL_NAMES: dict[str, str] = {}


def external_tool_names() -> dict[str, str]:
    """当前生效的外部工具显示名表（只读用；测试也用它核对）。"""
    return dict(_EXTERNAL_TOOL_NAMES)


def set_external_tool_names(names: dict[str, str]) -> None:
    """替换外部工具显示名表（由 ApiProvider 调用；测试注入用）。"""
    global _EXTERNAL_TOOL_NAMES
    _EXTERNAL_TOOL_NAMES = dict(names)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _is_unsupported(filter_value: str) -> bool:
    """筛选框给了一个"后台判不了"的值。

    界面未选择时传的是「全部XX」，那不算筛选；除此之外的值才是真的筛选条件。
    """
    value = (filter_value or "").strip()
    return bool(value) and not value.startswith(ANY_PREFIX)


#: 台账「状态」筛选的显示值 → 落库值。「已下线 / 待确认」是手工操作语义，
#: 第一批没有写入口，不在表内 —— 选了它们按"认不得"如实返回空。
_ASSET_STATE_FILTER: dict[str, str] = {"活跃": "open", "不活跃": "closed"}

#: 项目列表「风险」筛选的显示值 → 判据（True = 只要高风险的）。
#:
#: 口径：**高风险项目 = 名下有 ≥1 条「严重 / 高危」漏洞**。
#: ⚠️ 判据**由核心算好给界面**（`Project.high_risk_vuln_count`），这里只做
#: "显示值 → 布尔"的翻译 —— 界面**不自己按严重程度过滤**。若在这里再写一遍
#: 严重程度清单，就又多了一份会漂移的规则（本项目"同一语义两处实现"复发过多次）。
#: `medium` / `low` / `info` 不算高风险：否则项目只要被扫过就几乎必然变红，筛选也就没用了。
_PROJECT_RISK_FILTER: dict[str, bool] = {"高风险": True, "常规": False}


def _skill_params(raw: str) -> list[dict[str, Any]]:
    """把技能的参数约定（JSON Schema 文本）摊成界面行（参数名 / 类型 / 必填 / 默认值 / 说明）。

    ⚠️ **不猜**：解不出来就返回空列表 —— 界面如实说"这条技能的参数约定读不出来"，
    绝不编几个看起来正常的参数出来。
    正常情况总能解开：核心在写入时就校验过它必须是合法 JSON 对象且带
    `additionalProperties: false`（设计 §6.3.3 参数严格校验）。
    """
    try:
        obj = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return []
    if not isinstance(obj, dict):
        return []
    props = obj.get("properties")
    if not isinstance(props, dict):
        return []
    required = set(obj.get("required") or [])
    rows: list[dict[str, Any]] = []
    for name, spec in props.items():
        item = spec if isinstance(spec, dict) else {}
        rows.append({
            "name": name,
            "type": str(item.get("type", NOT_AVAILABLE)),
            "required": name in required,
            "default": item.get("default", NOT_AVAILABLE) if "default" in item else NOT_AVAILABLE,
            "desc": str(item.get("description", NOT_AVAILABLE)),
        })
    return rows


def _asset_view(a: asset_pb2.Asset) -> dict[str, Any]:
    """资产行的界面形状（台账与项目详情共用一份映射）。

    「风险 / 标签」第一批没有数据来源：风险给空串（界面显示「—」），
    标签给空串。**不编造值**。

    `value` 是 2026-10-08 服务识别批加进协议的（此前协议里刻意没有这个字段，
    理由是"界面用不到"）—— 现在它的消费者是资产详情「识别产品」列
    （服务资产的原话）与证书资产的身份（SHA-256，界面暂不显示）。
    """
    return {
        "id": a.id,
        "name": a.name,
        "value": a.value,
        "ip": a.host,
        "type": a.type or "端口",
        "status": mapping.asset_state(a.state),
        "risk": a.risk or "",
        "tag": a.tags or "",
        "first_seen": mapping.format_time(a.first_seen_at) or NOT_AVAILABLE,
        "last_seen": mapping.format_time(a.last_seen_at) or NOT_AVAILABLE,
    }


def _activity_item(e: event_pb2.Event, task_titles: dict[str, str]) -> dict[str, Any]:
    """一条事件 → 首页「最近活动」的一行（icon / 色调 / 人话 / 时间）。

    文案只从事件里**确实有**的字段取：任务的带任务标题，漏洞的带名称 ——
    取不到就只显示动作动词，不编造对象。
    """
    try:
        payload = json.loads(e.payload) if e.payload else {}
    except ValueError:
        payload = {}

    icon, tone = _EVENT_STYLE.get(e.type, ("dot", "neutral"))
    text = ""

    if e.type in ("task_status_changed", "task_failed"):
        title = task_titles.get(e.task_id, e.task_id)
        status_word = mapping.task_status(payload.get("status", "")) if payload else ""
        text = f"任务「{title}」" + (f"（{status_word}）" if status_word else "")
    elif e.type in ("vuln_created", "finding_reviewed", "project_created",
                    "project_updated", "project_archived"):
        text = str(payload.get("title") or payload.get("name")
                   or payload.get("value") or "")

    if e.type in ("task_failed", "audit_degraded"):
        tone = "danger"

    return {
        "icon": icon,
        "tone": tone,
        "label": mapping.event_name(e.type),
        "text": text,
        "time": mapping.format_time(e.timestamp_utc) or NOT_AVAILABLE,
    }


#: 事件类型 → 图标（色调按事件性质在 _activity_item 里判定）
_EVENT_STYLE: dict[str, tuple[str, str]] = {
    "project_created": ("folder", "primary"),
    "project_updated": ("folder", "neutral"),
    "project_archived": ("folder", "neutral"),
    "task_status_changed": ("play", "primary"),
    "task_failed": ("x-circle", "danger"),
    "task_log_appended": ("terminal", "neutral"),
    "vuln_created": ("bug", "danger"),
    # ⚠️ 补的两条（2026-09-22）：这两个事件一直在发，但样式表里没有 ——
    #    症状是「最近活动」里那两行是**默认的灰点**，与旁边的图标不一致
    #    （不报错、不显代号，所以一直没人发现）。同类的还有下面的 poc_deleted。
    "vuln_updated": ("bug", "primary"),
    "vuln_status_changed": ("bug", "primary"),
    "finding_reviewed": ("layers", "primary"),
    "audit_degraded": ("shield-lock", "danger"),
    # AI 子进程可用性（★ 2026-10-26 通知接真）：与 audit_degraded 同族（平台自身状态）。
    # **与 mapping.EVENT_NAME 必须成对**——只加一边的症状是「最近活动」里显示英文代号。
    "ai_unavailable": ("cpu", "danger"),
    "ai_restored": ("cpu", "success"),
    # 工作流运行（第二批）：四类。**与 mapping.EVENT_NAME 必须成对**——
    # 只加一边的症状是「最近活动」里显示英文代号（静默失效，不报错）。
    "poc_installed": ("plug", "primary"),
    "poc_deleted": ("trash", "neutral"),
    "workflow_started": ("play-circle", "primary"),
    "workflow_node_settled": ("check-circle", "info"),
    "workflow_finished": ("check-circle", "success"),
    "workflow_failed": ("x-circle", "danger"),
    "workflow_changed": ("workflow", "primary"),
    # 对外 MCP（2026-10-17 B3）：被拒的调用。安全事件，与 audit_degraded 同族色调。
    "mcp_call_rejected": ("shield-lock", "danger"),
}


def _audit_item(r: audit_pb2.AuditRecord) -> dict[str, Any]:
    """一条审计记录 → 项目详情「操作记录」的一行。

    形状与首页「最近活动」的行**完全一致**（icon / tone / label / text / time）——
    两处用的是同一个 `ActivityList` 组件，形状不同就会有一边显示不全。

    文案只从记录里**确实有**的字段取：有 target 就带上，没有就只显示动作动词，
    不编造对象。`detail` 是 JSON 详情，**原样透出、界面不解析** ——
    解析它就得跟着核心的载荷格式走，那是"两处各写一份"的老路（proto 注释已写明）。
    """
    icon, tone = _AUDIT_EVENT_STYLE.get(r.event_type, ("dot", "neutral"))
    # 被中止的操作要显眼：那是"为什么没成"的答案，不是一条流水账。
    # 状态由核心给（intent / committed / aborted），界面只做呈现，不改判。
    if r.status == "aborted":
        tone = "danger"
    return {
        "icon": icon,
        "tone": tone,
        "label": mapping.audit_event_name(r.event_type),
        "text": r.target,
        "time": mapping.format_time(r.ts_utc) or NOT_AVAILABLE,
    }


def _audit_row(r: audit_pb2.AuditRecord, project_names: dict[str, str]) -> dict[str, Any]:
    """一条审计记录 → 日志页「审计记录」表格的一行。

    与上面的 `_audit_item` 取**同一批语义**（动词 / 操作者名都走 `mapping` 的同一份表），
    但形状不同：那边是时间线一行（icon/tone/label/text/time），这边是表格分列 + 状态。
    两处共用翻译表、不共用形状 —— 形状跟着各自的组件走。

    取不到的字段给 `NOT_AVAILABLE`（界面显示「—」），**不编造**：
    比如 `project_updated_intent` 本来就没有 target，那一栏就该是「—」。
    """
    icon, tone = _AUDIT_EVENT_STYLE.get(r.event_type, ("dot", "neutral"))
    # 被中止的操作要显眼：那是"为什么没成"的答案，不是一条流水账。
    if r.status == "aborted":
        tone = "danger"
    return {
        "time": mapping.format_time(r.ts_utc) or NOT_AVAILABLE,
        "action": {"text": mapping.audit_event_name(r.event_type), "icon": icon},
        "actor": mapping.audit_actor_name(r.actor),
        "project": project_names.get(r.project_id, "") or NOT_AVAILABLE,
        "target": r.target or NOT_AVAILABLE,
        "status": mapping.audit_record_status(r.status),
        "tone": tone,
    }


def _detail_field(detail: str, key: str) -> str:
    """从审计记录的 `detail`（JSON 字符串）里取一个字符串字段，取不到给空串。

    ⚠️ 这是**界面侧唯一**解析审计载荷的地方，且只服务一件事：显示"外部客户端
    调用了哪个工具"（那个信息只在 detail 里，`target` 只有目标）。

    proto 注释要求"detail 原样透出、界面不解析"，那条纪律的理由是"别两处各写
    一份载荷格式"。这里取一个键的代价是可控的：**取不到就返回空串**，界面降级
    为只显示目标，绝不因为解析失败把整块说成"没有记录"（那是把格式问题伪装成
    业务结论）。
    """
    if not detail:
        return ""
    try:
        raw = json.loads(detail)
    except ValueError:
        return ""
    if not isinstance(raw, dict):
        return ""
    value = raw.get(key)
    return value if isinstance(value, str) else ""


def _detail_ports(detail: str) -> str:
    """从审计记录的 `detail` 里取端口集合，格式化成「9701、9702」。

    只服务"外部 AI 扫了什么"这一句：`target` 只有主机，端口在 detail 里，
    而"扫了 1-1000 还是只扫了 2 个端口"对使用者是**两件很不一样的事**。
    取不到就给空串（界面不显示这一段）—— 不猜、不补默认值。
    """
    if not detail:
        return ""
    try:
        raw = json.loads(detail)
    except ValueError:
        return ""
    if not isinstance(raw, dict):
        return ""
    ports = raw.get("ports")
    if not isinstance(ports, list):
        return ""
    nums = [str(p) for p in ports if isinstance(p, int)]
    if not nums:
        return ""
    # 超过 6 个就折起来：这一行是要一眼看懂的摘要，不是端口清单。
    if len(nums) > 6:
        return "、".join(nums[:6]) + f" 等 {len(nums)} 个"
    return "、".join(nums)


#: 审计事件类型 → 图标与色调。
#: 与上面的 `_EVENT_STYLE` 同一角色，但**键不同**：审计记录的 event_type 带
#: `_intent` 后缀、来自审计库；`_EVENT_STYLE` 的键来自事件总线（无后缀）。
#: 两套词汇表的区别与理由写在 `mapping.AUDIT_EVENT_NAME` 上方。
_AUDIT_EVENT_STYLE: dict[str, tuple[str, str]] = {
    # 项目
    "project_created_intent": ("folder-plus", "primary"),
    "project_updated_intent": ("edit", "neutral"),
    "project_archived_intent": ("box", "neutral"),
    # 任务
    "task_created_intent": ("tasks", "primary"),
    "task_retry_intent": ("refresh", "primary"),
    "task_start_intent": ("play", "primary"),
    "task_cancel_intent": ("stop", "neutral"),
    "task_pause_intent": ("pause", "neutral"),
    "task_resume_intent": ("play-circle", "primary"),
    "task_succeeded_intent": ("check-circle", "success"),
    "task_failed_intent": ("x-circle", "danger"),
    # 结果与漏洞
    "finding_reviewed_intent": ("layers", "primary"),
    "vuln_created_intent": ("bug", "danger"),
    "vuln_status_changed_intent": ("git-branch", "primary"),
    # 外部工具
    "external_tool_registered_intent": ("plug", "primary"),
    "external_tool_removed_intent": ("trash", "neutral"),
    "external_tool_state_intent": ("sliders", "primary"),
    # 工作流（2026-09-22 第一批）
    "workflow_created_intent": ("workflow", "primary"),
    "workflow_saved_intent": ("save", "primary"),
    "agent_run_requested_intent": ("cpu", "primary"),
    "agent_run_confirmed_intent": ("play-circle", "primary"),
    "ai_capability_knowledge_search_intent": ("book", "neutral"),
    "ai_capability_project_data_read_intent": ("database", "neutral"),
    "ai_capability_invoked_intent": ("sparkles", "neutral"),
    "ai_capability_rejected": ("x-circle", "danger"),
    "ai_capability_result": ("check-circle", "neutral"),
    "ai_capability_agent_list_intent": ("users", "neutral"),
    "ai_capability_agent_run_status_intent": ("activity", "neutral"),
}


def _recon_type_of(t: task_pb2.Task) -> str:
    """探测页的「探测类型」显示：按能力叫，对不上工具的退回任务类型名。

    外部工具任务的 `tool` 是**外部登记的 id**（批次 B 起），静态表里查不到 ——
    由 `_EXTERNAL_TOOL_NAMES` 补上（ApiProvider 在取任务时刷新它）。
    """
    return (mapping.RECON_TYPE_BY_TOOL.get(t.tool)
            or _EXTERNAL_TOOL_NAMES.get(t.tool)
            or mapping.task_type(t.type))


def _task_type_of(t: task_pb2.Task) -> str:
    """任务列表「类型」列：外部工具任务显示「外部 <名字>」，其余显示任务类型中文名。

    为什么只有外部工具特殊：它的 `tool` 是**外部登记 id**（`t-xxxx`），而任务类型
    仍是通用代号（recon / port_scan）—— 只显示「信息探测」，使用者看不出这条任务
    是哪个外部工具跑的。内置工具不加这一层：任务中心的类型列回答"这是什么类型的
    任务"，能力名由信息探测页的类型列回答（`_recon_type_of`）。
    """
    return _EXTERNAL_TOOL_NAMES.get(t.tool) or mapping.task_type(t.type)


#: 外部工具登记 id 的前缀。核心生成规则见 `core/internal/server/tools.go`：
#: `"t-" + uuid[:8]`。用它判断"这个代号是不是一条外部登记"——内置工具的代号是
#: 「内置 xxx」/「port_scan_full」这类，不会以 `t-` 开头，所以不会误伤内置工具。
_EXTERNAL_ID_PREFIX = "t-"

#: 登记已被移除（或显示名表读不到）时的兜底显示。
#:
#: 措辞刻意**不写"已移除"**：这里分辨不出"工具真的被移除了"和"显示名表这次没刷新成功"，
#: 而断言前者会是一句可能为假的话。写「登记信息不可用」在两种情况下都成立。
_EXTERNAL_UNKNOWN = "外部工具（登记信息不可用）"


def _tool_display(tool: str, *, static_table: bool = False) -> str:
    """工具代号 → 界面显示名（批次 B：外部登记 id 也要翻成人话）。

    任务行上的 `tool` 落的是**外部登记的 id**（`t-xxxx`），静态翻译表里
    没有它 —— 不翻译就是把内部编号显示给使用者。所以两种口径**都**先查
    `_EXTERNAL_TOOL_NAMES`（由 ApiProvider 取任务时刷新），认不得的代号原样
    透出，不编名字。

    `static_table=True` 时对内置工具走静态翻译表（只认静态表的口径：
    「内置 portscan」→「端口扫描（内置）」）；默认原样透出（任务详情原来的
    口径：显示落库的代号）—— 两种口径各自保持不变，避免无谓改界面。

    **第三种情况：登记被移除之后。** 任务行的 `tool` 仍指向那条已不存在的登记，
    显示名表里查不到。这时同样**不能把内部编号露给使用者** —— 退回
    `_EXTERNAL_UNKNOWN`。与任务列表口径一致：那边走 `_task_type_of`（退回任务
    类型名），两边都是"认不得的代号一律退成人话，绝不显示 t-xxxx"。
    """
    if not tool:
        return ""
    if tool in _EXTERNAL_TOOL_NAMES:
        return _EXTERNAL_TOOL_NAMES[tool]
    if tool.startswith(_EXTERNAL_ID_PREFIX):
        # 形如 t-xxxx 但表里没有 = 登记已不在（被移除 / 这次没刷新成功）
        return _EXTERNAL_UNKNOWN
    return mapping.tool_name(tool) if static_table else tool


def _task_title(t: task_pb2.Task) -> str:
    """给任务拼一个列表里能看的标题。

    后台的 `tasks` 表**没有名称字段** —— 任务由"类型 + 目标"描述，
    界面那一列叫「任务名称」。这里按「类型 · 目标」拼出来：
    例如「端口扫描 · 10.1.2.3」。类型与探测页同一口径（_recon_type_of），
    两处不会出现同一个任务两个叫法。
    """
    kind = _recon_type_of(t) or "任务"
    target = (t.target or "").strip()
    return f"{kind} · {target}" if target else kind


def _search_text(t: task_pb2.Task) -> str:
    """任务的关键字搜索范围。

    对应列表页搜索框的提示语：「搜索任务名称、编号、执行器」——
    名称是拼出来的，编号是 id，执行器对应 `tool`。
    """
    return " ".join([_task_title(t), t.id, t.tool, t.target])


_SECRET_MASK = "••••••（已脱敏）"
_SENSITIVE_KEY_PARTS = (
    "authorization", "cookie", "token", "secret", "password", "passwd",
    "api_key", "apikey", "api-key", "credential",
)


def _sensitive_key(key: str) -> bool:
    lowered = str(key).strip().lower().replace("-", "_")
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _redact_text(value: Any) -> str:
    """对错误文本 / URL / 参数摘要做保守脱敏，避免把凭据带到界面。"""
    text = str(value or "")
    text = re.sub(
        r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+",
        lambda m: f"{m.group(1)} ••••", text,
    )
    text = re.sub(
        r"(?i)([?&](?:access_token|token|api_key|apikey|key|secret|password|"
        r"cookie|authorization)=)[^&#\s]+",
        r"\1••••", text,
    )
    text = re.sub(
        r"(?i)\b(authorization|cookie|token|access_token|api[_-]?key|"
        r"password|passwd|secret)\b(\s*[:=]\s*)([^,;\r\n}]+)",
        lambda m: f"{m.group(1)}{m.group(2)}{_SECRET_MASK}", text,
    )
    return text


def _redact_value(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:40]:
            if _sensitive_key(str(key)):
                out[str(key)] = _SECRET_MASK
            else:
                out[str(key)] = _redact_value(item, depth=depth + 1)
        if len(value) > 40:
            out["…"] = f"其余 {len(value) - 40} 项已省略"
        return out
    if isinstance(value, list):
        items = [_redact_value(x, depth=depth + 1) for x in value[:30]]
        if len(value) > 30:
            items.append(f"…其余 {len(value) - 30} 项")
        return items
    if isinstance(value, str):
        return _redact_text(value)
    return value


def _task_config_summary(raw: str) -> tuple[list[dict[str, Any]], str]:
    """把任务执行配置变成不含密钥的展示摘要。"""
    if not str(raw or "").strip():
        return [], ""
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return [], "配置不是合法 JSON，已隐藏原文"
    if isinstance(parsed, dict):
        safe: Any = {
            str(key): (_SECRET_MASK if _sensitive_key(str(key))
                       else _redact_value(value))
            for key, value in list(parsed.items())[:40]
        }
        if len(parsed) > 40:
            safe["…"] = f"其余 {len(parsed) - 40} 项已省略"
    else:
        safe = _redact_value(parsed)
    items: list[dict[str, Any]] = []
    if isinstance(safe, dict):
        for key, value in safe.items():
            if isinstance(value, str):
                shown = value
            else:
                try:
                    shown = json.dumps(value, ensure_ascii=False, sort_keys=True)
                except (TypeError, ValueError):
                    shown = str(value)
            if len(shown) > 180:
                shown = shown[:179] + "…"
            items.append({
                "key": str(key),
                "value": shown,
                "sensitive": str(value) == _SECRET_MASK,
            })
    try:
        combined = json.dumps(safe, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        combined = str(safe)
    combined = _redact_text(combined)
    if len(combined) > 900:
        combined = combined[:899] + "…"
    return items, combined


def _task_origin_view(t: task_pb2.Task) -> dict[str, Any] | None:
    if not t.HasField("origin") or not t.origin.channel:
        return None
    origin = t.origin
    return {
        "channel": origin.channel,
        "channel_label": mapping.task_source(origin.channel),
        "root_ref": origin.root_ref,
        "parent_ref": origin.parent_ref,
        "item_ref": origin.item_ref,
        "label": origin.label,
        "created_at": mapping.format_time(origin.created_at) or NOT_AVAILABLE,
    }


def _task_error_text(t: task_pb2.Task) -> str:
    if not t.error:
        return ""
    raw = t.error
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        message = str(parsed.get("message") or "").strip()
        details = str(parsed.get("details") or "").strip()
        parts = [part for part in (message, details) if part]
        if parts:
            raw = " · ".join(parts)
    return _redact_text(raw)[:500]


def _task_attempt_view(t: task_pb2.Task) -> dict[str, Any]:
    """同组尝试的紧凑视图；用于详情列表与两次尝试对比。"""
    attempt_no = int(t.attempt_no) if int(t.attempt_no) > 0 else 1
    authorization = _task_authorization_view(t)
    return {
        "id": t.id,
        "attempt_group_id": t.attempt_group_id or t.id,
        "attempt_no": attempt_no,
        "previous_task_id": t.previous_task_id,
        "trigger_kind": t.trigger_kind or "initial",
        "trigger_label": _task_trigger_label(t),
        "status_code": t.status,
        "status": mapping.task_status(t.status),
        "source": mapping.task_source(t.source),
        "tool": _tool_display(t.tool) or NOT_AVAILABLE,
        "tool_code": t.tool,
        "target": t.target,
        "ports": [int(p) for p in t.ports],
        "spec_hash": t.spec_hash,
        "created_at": mapping.format_time(t.created_at) or NOT_AVAILABLE,
        "finished_at": mapping.format_time(t.finished_at) or NOT_AVAILABLE,
        "duration": (mapping.format_duration(t.started_at, t.finished_at)
                     or NOT_AVAILABLE),
        "result_summary": _redact_text(t.result_summary)[:300],
        "error_text": _task_error_text(t),
        "origin": _task_origin_view(t),
        "plan": _task_plan_view(t),
        "authorization": authorization,
        "auth_state": authorization["state"],
        "auth_label": authorization["label"],
        "stop_state": authorization["stop_state"],
        "stop_label": authorization["stop_label"],
    }


def _task_trigger_label(t: task_pb2.Task) -> str:
    """升级前任务没有来源关系也没有可信摘要 → 明确标注历史尝试。"""
    if not t.spec_hash and not t.HasField("origin"):
        return "历史尝试"
    return mapping.task_trigger_kind(t.trigger_kind)


_AUTH_STATE_TONE = {
    "allowed": "success",
    "consumed": "success",
    "approved": "primary",
    "approval_required": "warning",
    "unrecorded": "neutral",
    "denied": "danger",
    "rejected": "danger",
    "expired": "danger",
    "revoked": "danger",
    "superseded": "danger",
}

_STOP_STATE_TONE = {
    "stop_requested": "warning",
    "stop_confirmed": "neutral",
    "stop_unconfirmed": "danger",
}


def _task_authorization_view(t: task_pb2.Task) -> dict[str, Any]:
    """任务行上的授权/审批紧凑状态。历史与旧核心不得误判为已授权。"""
    state = (t.authorization_state or "").strip() or "unrecorded"
    stop_state = (t.stop_state or "").strip()
    reason = _redact_text(t.authorization_reason or "")
    if state == "unrecorded" and not reason:
        reason = "历史任务未记录授权依据"
    return {
        "state": state,
        "state_code": state,
        "label": mapping.task_authorization_state(state),
        "short_label": mapping.task_authorization_short(state),
        "tone": _AUTH_STATE_TONE.get(state, "neutral"),
        "reason": reason[:300],
        "decision_id": t.authorization_decision_id,
        "approval_id": t.approval_request_id,
        "stop_state": stop_state,
        "stop_label": mapping.task_stop_state(stop_state) if stop_state else "",
        "stop_tone": _STOP_STATE_TONE.get(stop_state, "neutral"),
        "stop_reason": _redact_text(t.stop_reason or "")[:240],
    }


_PLAN_STATUS_TONE = {
    "draft": "neutral",
    "pending_approval": "warning",
    "approved": "success",
    "rejected": "danger",
    "superseded": "neutral",
    "revoked": "danger",
    "expired": "danger",
}

_RISK_LABELS = {"low": "低风险", "high": "高风险", "destructive": "破坏性"}


def _task_plan_view(t: Any) -> dict[str, Any] | None:
    """任务行上的执行计划绑定摘要；历史任务未绑定时返回 None。"""
    plan_version_id = str(getattr(t, "plan_version_id", "") or "")
    if not plan_version_id:
        return None
    status = str(getattr(t, "plan_status", "") or "")
    return {
        "plan_version_id": plan_version_id,
        "plan_step_id": str(getattr(t, "plan_step_id", "") or ""),
        "plan_key": str(getattr(t, "plan_key", "") or ""),
        "plan_version_no": int(getattr(t, "plan_version_no", 0) or 0),
        "plan_status": status,
        "plan_status_label": mapping.plan_status(status) if status else "",
        "plan_tone": _PLAN_STATUS_TONE.get(status, "neutral"),
        "plan_step_no": int(getattr(t, "plan_step_no", 0) or 0),
        "plan_step_key": str(getattr(t, "plan_step_key", "") or ""),
        "plan_title": _redact_text(str(getattr(t, "plan_title", "") or ""))[:200],
        "plan_step_title": _redact_text(str(getattr(t, "plan_step_title", "") or ""))[:200],
        "plan_step_action": str(getattr(t, "plan_step_action", "") or ""),
        "plan_baseline_id": str(getattr(t, "plan_baseline_id", "") or ""),
        "plan_baseline_version": int(getattr(t, "plan_baseline_version", 0) or 0),
        "plan_content_hash": str(getattr(t, "plan_content_hash", "") or ""),
        "plan_step_spec_hash": str(getattr(t, "plan_step_spec_hash", "") or ""),
    }


def _execution_plan_step_view(step: Any) -> dict[str, Any]:
    raw_params = str(step.params_json or "{}")
    return {
        "id": step.id,
        "plan_id": step.plan_id,
        "step_key": step.step_key,
        "step_no": int(step.step_no),
        "title": _redact_text(step.title or "")[:200],
        "action": step.action,
        "action_label": mapping.task_type(step.action) if step.action else "",
        "tool_id": step.tool_id,
        "tool_label": _tool_display(step.tool_id) or step.tool_id,
        "target": _redact_text(step.target or "")[:300],
        "ports": [int(p) for p in step.ports],
        "params_json": _redact_text(raw_params)[:800],
        "params_json_exact": raw_params[:16384],
        "spec_hash": step.spec_hash,
        "risk_level": step.risk_level,
        "risk_label": _RISK_LABELS.get(step.risk_level, step.risk_level),
        "expected_outputs": _redact_text(step.expected_outputs or "[]")[:500],
        "depends_on": step.depends_on or "[]",
        "stop_condition": _redact_text(step.stop_condition or "")[:300],
        "content_hash": step.content_hash,
        "created_at": mapping.format_time(step.created_at) if step.created_at else "",
    }


def _execution_plan_review_view(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "plan_id": row.plan_id,
        "action": row.action,
        "action_label": mapping.plan_review_action(row.action),
        "actor": mapping.audit_actor_name(row.actor or "") if row.actor else "",
        "reason": _redact_text(row.reason or "")[:300],
        "created_at": mapping.format_time(row.created_at) if row.created_at else "",
    }


def _execution_plan_view(
    plan: Any,
    *,
    steps: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    status = str(plan.status or "")
    effective_valid = bool(getattr(plan, "effective_valid", False))
    tone = _PLAN_STATUS_TONE.get(status, "neutral")
    if status == "approved" and not effective_valid:
        tone = "danger"
    return {
        "id": plan.id,
        "plan_key": plan.plan_key,
        "project_id": plan.project_id,
        "version": int(plan.version),
        "status": status,
        "status_label": mapping.plan_status(status),
        "status_tone": tone,
        "title": _redact_text(plan.title or "")[:200],
        "goal": _redact_text(plan.goal or "")[:500],
        "description": _redact_text(plan.description or "")[:1000],
        "baseline_id": plan.baseline_id,
        "baseline_version": int(plan.baseline_version),
        "content_hash": plan.content_hash,
        "content_hash_short": plan.content_hash[:16],
        "budget_json": _redact_text(plan.budget_json or "{}")[:500],
        "created_by": mapping.audit_actor_name(plan.created_by or "")
        if plan.created_by else "",
        "created_at": mapping.format_time(plan.created_at) if plan.created_at else "",
        "submitted_by": mapping.audit_actor_name(plan.submitted_by or "")
        if plan.submitted_by else "",
        "submitted_at": mapping.format_time(plan.submitted_at)
        if plan.submitted_at else "",
        "decided_by": mapping.audit_actor_name(plan.decided_by or "")
        if plan.decided_by else "",
        "decided_at": mapping.format_time(plan.decided_at) if plan.decided_at else "",
        "decision_reason": _redact_text(plan.decision_reason or "")[:300],
        "expires_at": mapping.format_time(plan.expires_at) if plan.expires_at else "",
        "expires_at_raw": plan.expires_at,
        "superseded_by": plan.superseded_by,
        "revoked_by": mapping.audit_actor_name(plan.revoked_by or "")
        if plan.revoked_by else "",
        "revoked_at": mapping.format_time(plan.revoked_at) if plan.revoked_at else "",
        "revoke_reason": _redact_text(plan.revoke_reason or "")[:300],
        "step_count": int(plan.step_count),
        "baseline_current": bool(getattr(plan, "baseline_current", False)),
        "effective_valid": effective_valid,
        "invalid_reason": _redact_text(getattr(plan, "invalid_reason", "") or "")[:300],
        "steps": steps if steps is not None else [],
        "reviews": reviews if reviews is not None else [],
    }


def _authorization_baseline_view(b: Any) -> dict[str, Any]:
    """授权基线摘要（脱敏；基线本身不存密钥）。"""
    return {
        "id": b.id,
        "project_id": b.project_id,
        "version": int(b.version),
        "status": b.status,
        "status_label": mapping.baseline_status(b.status),
        "allowed_actions": [mapping.authorization_action(a) for a in b.allowed_actions],
        "allowed_actions_codes": list(b.allowed_actions),
        "allowed_targets": [_redact_text(x) for x in b.allowed_targets],
        "allowed_ports": b.allowed_ports or "不限",
        "approval_required_risks": list(b.approval_required_risks),
        "not_before": mapping.format_time(b.not_before) if b.not_before else "",
        "expires_at": mapping.format_time(b.expires_at) if b.expires_at else "",
        "not_before_raw": b.not_before,
        "expires_at_raw": b.expires_at,
        "budget_json": _redact_text(b.budget_json or "{}")[:500],
        "created_by": mapping.audit_actor_name(b.created_by or "") if b.created_by else "",
        "created_at": mapping.format_time(b.created_at) if b.created_at else "",
        "revoked_by": mapping.audit_actor_name(b.revoked_by or "") if b.revoked_by else "",
        "revoked_at": mapping.format_time(b.revoked_at) if b.revoked_at else "",
        "revoke_reason": _redact_text(b.revoke_reason or "")[:240],
        "superseded_by": b.superseded_by,
    }


def _authorization_decision_view(d: Any) -> dict[str, Any]:
    return {
        "id": d.id,
        "project_id": d.project_id,
        "baseline_id": d.baseline_id,
        "baseline_version": int(d.baseline_version),
        "task_id": d.task_id,
        "attempt_group_id": d.attempt_group_id,
        "attempt_no": int(d.attempt_no),
        "action": d.action,
        "action_label": mapping.authorization_action(d.action),
        "trigger_kind": d.trigger_kind,
        "tool_id": d.tool_id,
        "tool_label": _tool_display(d.tool_id) or d.tool_id,
        "tool_version": d.tool_version,
        "tool_fingerprint": d.tool_fingerprint,
        "risk_level": d.risk_level,
        "target": _redact_text(d.target)[:240],
        "ports": [int(p) for p in d.ports],
        "spec_hash": d.spec_hash,
        "decision": d.decision,
        "decision_label": mapping.authorization_decision(d.decision),
        "reason_code": d.reason_code,
        "reason_message": _redact_text(d.reason_message)[:400],
        "expires_at": mapping.format_time(d.expires_at) if d.expires_at else "",
        "created_by": mapping.audit_actor_name(d.created_by or "") if d.created_by else "",
        "created_at": mapping.format_time(d.created_at) if d.created_at else "",
        "plan_ref": str(getattr(d, "plan_ref", "") or ""),
        "step_ref": str(getattr(d, "step_ref", "") or ""),
    }


def _approval_request_view(a: Any) -> dict[str, Any]:
    try:
        scope = json.loads(a.scope_snapshot) if a.scope_snapshot else {}
    except (TypeError, ValueError):
        scope = {}
    return {
        "id": a.id,
        "project_id": a.project_id,
        "decision_id": a.decision_id,
        "task_id": a.task_id,
        "attempt_group_id": a.attempt_group_id,
        "attempt_no": int(a.attempt_no),
        "spec_hash": a.spec_hash,
        "scope": _redact_value(scope) if isinstance(scope, dict) else {},
        "scope_text": _redact_text(a.scope_snapshot or "{}")[:800],
        "status": a.status,
        "status_label": mapping.approval_status(a.status),
        "requested_by": mapping.audit_actor_name(a.requested_by or "") if a.requested_by else "",
        "requested_at": mapping.format_time(a.requested_at) if a.requested_at else "",
        "decided_by": mapping.audit_actor_name(a.decided_by or "") if a.decided_by else "",
        "decided_at": mapping.format_time(a.decided_at) if a.decided_at else "",
        "decision_reason": _redact_text(a.decision_reason or "")[:300],
        "expires_at": mapping.format_time(a.expires_at) if a.expires_at else "",
        "consumed_at": mapping.format_time(a.consumed_at) if a.consumed_at else "",
        "consumed_by": mapping.audit_actor_name(a.consumed_by or "") if a.consumed_by else "",
    }


# ------------------------------------------------------------------ 报告
def _report_view(r: report_pb2.ReportRecord) -> dict[str, Any]:
    """报告台账行 → 界面形状。

    格式与校验状态都翻人话（**认不得的原样透出**，不猜 —— 猜错比显示代号更糟）。
    """
    return {
        "id": r.id,
        "project_id": r.project_id,
        "title": r.title,
        "format": mapping.report_format(r.format),
        "format_code": r.format,
        "origin": r.origin,
        "origin_text": mapping.report_origin(r.origin),
        "file_path": r.file_path,
        "sha256": r.file_sha256,
        "chain_seq": int(r.chain_seq),
        "created": mapping.format_time(r.created_at) or NOT_AVAILABLE,
        "verify_status": r.verify_status,
        "verify_text": mapping.report_verify_status(r.verify_status),
    }


def _report_content(spec: dict[str, Any]) -> report_pb2.ReportContent:
    """把界面组装好的结构化内容翻成契约消息（**只用于 PDF**）。

    块类型是**显示语义**（heading / sub / para / bullet / meta / rule / table / code），
    没有变量也没有控制流 —— 注入面为零（设计 §6.2.6；P0-4 裁定不引入模板系统，
    所以这里**不是**模板引擎，只是一次形状转换）。
    """
    msg = report_pb2.ReportContent(
        title=str(spec.get("title", "")),
        meta_lines=[str(x) for x in spec.get("meta_lines", [])],
    )
    for block in spec.get("blocks", []):
        kind = str(block.get("kind", ""))
        b = msg.blocks.add()
        b.kind = kind
        if kind == "code":
            b.code = str(block.get("code", ""))
            b.code_title = str(block.get("code_title", ""))
        elif kind == "table":
            table = block.get("table") or {}
            b.table.columns.extend(str(c) for c in table.get("columns", []))
            for row in table.get("rows", []):
                cells = b.table.rows.add()
                cells.cells.extend(str(c) for c in row)
        else:
            b.text = str(block.get("text", ""))
    return msg


__all__ = [
    "MAX_ROWS", "NOT_AVAILABLE", "PAGE_SIZE", "ApiProvider",
    "external_tool_names", "set_external_tool_names",
]
