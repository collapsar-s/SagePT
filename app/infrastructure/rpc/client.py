"""与 Go 核心之间的通道（只连本机回环）。

## 三件事在这一层统一做掉，业务代码不必各写一遍

| 事项 | 做法 | 为什么 |
|---|---|---|
| 每次调用带暗号 | 请求头 `x-sagept-token` | 服务端逐调用校验；漏带会被拒（Unauthenticated），不会"静默降级成只读" |
| 每次调用有超时 | 默认 2 秒 | 界面是单线程的，核心若卡住，没有超时界面就会一直僵着 |
| 消息有上限 | 收发各 16 MB | 与服务端一致；防止一条超大消息把内存打爆 |

## ⚠️ 一个已知限制（如实写明，不掩饰）

界面取数是**同步调用**，发生在界面线程上。本机内部通道的正常耗时是毫秒级，
但如果核心正处于卡顿或半死状态，界面会**最多僵住一个超时的时间**（默认 2 秒）。
彻底解决要把取数搬到后台线程 —— 那是"界面数据加载策略"的题目，
不在本批次范围内。当前用**短超时**把最坏情况压到可接受范围。
"""

from __future__ import annotations

import grpc
from google.rpc import error_details_pb2
from google.rpc import status_pb2 as rpc_status_pb2

from .endpoint import Endpoint, discover_endpoint
from .scope import (
    CLASS_INTERNAL,
    CLASS_PLATFORM,
    CLASS_PROJECT,
    PROJECT_SCOPE_CLOSED,
    PROJECT_SCOPE_REQUIRED,
    RpcScope,
    SCOPE_ID_HEADER,
    WINDOW_ID_HEADER,
    classify_method,
    current_scope,
    method_path,
)
from .gen.core.v1 import (
    ai_pb2_grpc,
    asset_pb2_grpc,
    audit_pb2_grpc,
    agent_pb2_grpc,
    dashboard_pb2_grpc,
    event_pb2_grpc,
    execution_plan_pb2_grpc,
    knowledge_pb2_grpc,
    mcp_pb2_grpc,
    plan_pb2_grpc,
    poc_pb2_grpc,
    project_pb2_grpc,
    report_pb2_grpc,
    skill_pb2_grpc,
    system_pb2_grpc,
    task_pb2_grpc,
    tools_pb2_grpc,
    vuln_pb2_grpc,
    workflow_pb2_grpc,
)
from .gen.core.v1 import system_pb2

#: 握手令牌所在的请求头，必须与服务端 `core/internal/server/auth.go` 的 `TokenHeader` 一致
TOKEN_HEADER = "x-sagept-token"

#: 单条消息上限，与服务端 `Config.maxMsgSize()` 的默认值一致
DEFAULT_MAX_MESSAGE_BYTES = 16 << 20

#: 单次调用超时（秒）
DEFAULT_TIMEOUT_SECONDS = 2.0


class CoreUnavailable(RuntimeError):
    """连不上核心。

    调用方应据此维持"后端未接入"的状态，**而不是**把空结果当成"真的没有数据"。
    """


class CoreRpcError(CoreUnavailable):
    """A gRPC failure with the core's machine-readable error reason kept."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "",
        grpc_code: str = "",
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.grpc_code = grpc_code


def _rpc_error(exc: grpc.RpcError, prefix: str = "") -> CoreRpcError:
    detail = exc.details() if hasattr(exc, "details") else str(exc)
    code = ""
    reason = ""
    try:
        status_obj = exc.code()
        code = getattr(status_obj, "name", str(status_obj))
    except Exception:  # noqa: BLE001
        pass
    try:
        trailing = exc.trailing_metadata() if hasattr(exc, "trailing_metadata") else ()
        for key, value in trailing or ():
            if key != "grpc-status-details-bin" or not value:
                continue
            status_obj = rpc_status_pb2.Status()
            status_obj.ParseFromString(value)
            if status_obj.message:
                detail = status_obj.message
            for item in status_obj.details:
                info = error_details_pb2.ErrorInfo()
                try:
                    if hasattr(item, "Unpack") and item.Unpack(info):
                        reason = info.reason
                    else:
                        raw = getattr(item, "value", b"")
                        if raw:
                            info.ParseFromString(raw)
                            reason = info.reason
                except Exception:  # noqa: BLE001 - try the next detail entry
                    continue
                if reason:
                    break
            if reason:
                break
    except Exception:  # noqa: BLE001 - string details remain the fallback
        pass
    message = f"{prefix}{detail}" if prefix else str(detail)
    return CoreRpcError(message, reason=reason, grpc_code=code)


class CoreClient:
    """一条已就绪的核心通道。

    用法：

        client = CoreClient(endpoint, token)
        client.open()
        resp = client.call(client.project.ListProjects, req)
        client.close()
    """

    def __init__(
        self,
        endpoint: Endpoint,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        self.endpoint = endpoint
        self._token = token
        self._timeout = timeout
        self._max_bytes = max_message_bytes
        self._channel: grpc.Channel | None = None
        self._stubs_ready = False

        #: 各服务的调用句柄，`open()` 之后才有效。
        #: 这里显式声明为 None，是为了让"没 open 就取用"给出清晰的 AttributeError/None，
        #: 而不是一个含糊的"对象没有这个属性"。
        self.project = None
        self.system = None
        self.dashboard = None
        self.event = None
        self.task = None
        self.asset = None
        self.vuln = None
        self.audit = None
        self.workflow = None
        self.execution_plan = None

    # ------------------------------------------------------------------ 生命周期
    def open(self) -> None:
        """建通道并建立各服务的调用句柄（不做网络往返）。"""
        if self._channel is not None:
            return
        options = [
            ("grpc.max_receive_message_length", self._max_bytes),
            ("grpc.max_send_message_length", self._max_bytes),
            ("grpc.keepalive_time_ms", 30_000),
            ("grpc.keepalive_timeout_ms", 10_000),
        ]
        self._channel = grpc.insecure_channel(self.endpoint.address, options=options)

        self.project = project_pb2_grpc.ProjectServiceStub(self._channel)
        self.system = system_pb2_grpc.SystemServiceStub(self._channel)
        self.dashboard = dashboard_pb2_grpc.DashboardServiceStub(self._channel)
        self.event = event_pb2_grpc.EventServiceStub(self._channel)
        self.task = task_pb2_grpc.TaskServiceStub(self._channel)
        self.asset = asset_pb2_grpc.AssetServiceStub(self._channel)
        self.vuln = vuln_pb2_grpc.VulnServiceStub(self._channel)
        self.poc = poc_pb2_grpc.PocServiceStub(self._channel)
        self.tools = tools_pb2_grpc.ToolServiceStub(self._channel)
        self.audit = audit_pb2_grpc.AuditServiceStub(self._channel)
        self.workflow = workflow_pb2_grpc.WorkflowServiceStub(self._channel)
        self.ai = ai_pb2_grpc.AIServiceStub(self._channel)
        self.skill = skill_pb2_grpc.SkillServiceStub(self._channel)
        self.agent = agent_pb2_grpc.AgentServiceStub(self._channel)
        self.knowledge = knowledge_pb2_grpc.KnowledgeServiceStub(self._channel)
        self.report = report_pb2_grpc.ReportServiceStub(self._channel)
        self.mcp = mcp_pb2_grpc.McpServiceStub(self._channel)
        self.plan = plan_pb2_grpc.PlanServiceStub(self._channel)
        self.execution_plan = execution_plan_pb2_grpc.ExecutionPlanServiceStub(self._channel)
        self._stubs_ready = True

    def close(self) -> None:
        if self._channel is not None:
            self._channel.close()
            self._channel = None
        self._stubs_ready = False

    def fork(self) -> "CoreClient":
        """Create an independent channel to the same core for one window.

        Closing a window's fork cancels only that window's in-flight calls and
        streams; other windows stay connected.
        """
        client = CoreClient(
            self.endpoint,
            self._token,
            timeout=self._timeout,
            max_message_bytes=self._max_bytes,
        )
        client.open()
        return client

    def __enter__(self) -> "CoreClient":
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ 调用
    @property
    def metadata(self) -> tuple[tuple[str, str], ...]:
        return ((TOKEN_HEADER, self._token),)

    def metadata_for(
        self, method, *, scope: RpcScope | None = None
    ) -> tuple[tuple[str, str], ...]:
        """Build per-call metadata by the core's method classification."""

        path = method_path(method)
        method_class, known = classify_method(path)
        if not known:
            raise CoreRpcError(
                f"核心方法未登记访问类别：{path or method!r}",
                reason="METHOD_ACCESS_UNCLASSIFIED",
            )
        if method_class == CLASS_INTERNAL:
            raise CoreRpcError("内部维护方法不能从桌面端调用", reason="PLATFORM_SCOPE_REJECTED")
        if method_class == CLASS_PLATFORM:
            return ((TOKEN_HEADER, self._token),)
        if method_class != CLASS_PROJECT:
            raise CoreRpcError("未知的项目访问类别", reason="METHOD_ACCESS_UNCLASSIFIED")

        chosen = scope if scope is not None else current_scope()
        if chosen is None or not chosen.scope_id or not chosen.window_id:
            raise CoreRpcError(
                "该操作需要先打开项目并取得有效项目作用域",
                reason=PROJECT_SCOPE_REQUIRED,
            )
        return (
            (TOKEN_HEADER, self._token),
            (SCOPE_ID_HEADER, chosen.scope_id),
            (WINDOW_ID_HEADER, chosen.window_id),
        )

    def call(
        self,
        method,
        request,
        *,
        timeout: float | None = None,
        scope: RpcScope | None = None,
    ):
        """统一带令牌与超时地调用一个方法。

        抛 `CoreUnavailable` 的场景（都是"现在没法拿到数据"，不是"数据为空"）：
        通道没开、超时、连不上、握手被拒。
        **业务层面的失败不走异常** —— 后端统一用响应里的 `Status` 字段表达
        （见 `proto/core/v1/common.proto`），由调用方判断 `status.code`。
        """
        if not self._stubs_ready:
            raise CoreUnavailable("通道尚未建立")

        metadata = self.metadata_for(method, scope=scope)
        try:
            return method(
                request,
                metadata=metadata,
                timeout=self._timeout if timeout is None else timeout,
            )
        except grpc.RpcError as exc:  # noqa: PERF203 - 统一在这里翻译成自己的异常类型
            raise _rpc_error(exc, "调用核心失败：") from exc

    def watch(
        self,
        method,
        request,
        *,
        timeout: float | None = None,
        scope: RpcScope | None = None,
    ):
        """流式调用的统一入口（与 call() 同一令牌纪律）。

        返回事件迭代器；连接 / 握手问题在此翻译成 `CoreUnavailable`。
        流**中途**断开由调用方处理（迭代器抛 `CoreUnavailable`）——
        事件订阅本来就是"断了就重连"的语义。
        `timeout` 只约束"开始收到响应"的等待（gRPC 语义：整条流的期限），
        事件订阅不带（断了重连）；**有界的动作流**（如备份）应该带，
        不然核心卡住时界面按钮永远转不完。
        """
        if not self._stubs_ready:
            raise CoreUnavailable("通道尚未建立")
        metadata = self.metadata_for(method, scope=scope)
        try:
            kwargs = {} if timeout is None else {"timeout": timeout}
            return method(request, metadata=metadata, **kwargs)
        except grpc.RpcError as exc:
            raise _rpc_error(exc, "订阅核心事件失败：") from exc

    @staticmethod
    def rpc_error(exc: grpc.RpcError, prefix: str = "") -> CoreRpcError:
        """Translate a mid-stream gRPC error with the same reason extraction."""

        return _rpc_error(exc, prefix)

    def health(self, *, timeout: float | None = None) -> system_pb2.HealthCheckResponse:
        """健康检查。既用于启动探测，也用于系统状态卡。"""
        return self.call(
            self.system.HealthCheck,
            system_pb2.HealthCheckRequest(),
            timeout=timeout,
        )

    def storage_usage(self, *, timeout: float | None = None) -> system_pb2.GetStorageUsageResponse:
        """「三库一目录」的实测占用与自身可用性（★ C-45，2026-10-13）。

        核心走一遍数据目录算出来的**事实**：字节数 / 量没量到 / 健不健康 / 量的是哪里。
        **中文名与配额不在这里** —— 那是界面侧的产品定义（`specs/settings.py`），
        由取数层按 key 合并进来。
        """
        return self.call(
            self.system.GetStorageUsage,
            system_pb2.GetStorageUsageRequest(),
            timeout=timeout,
        )

    def verify(self, *, timeout: float | None = None) -> system_pb2.HealthCheckResponse:
        """探测连接是否真的可用（建通道不等于连得上）。

        用健康检查做探测，而不是只建通道：gRPC 的通道是懒连接的，
        "建了通道"不代表对端在。
        """
        resp = self.health(timeout=timeout)
        return resp

    # ---------------------------------------------------------------- 配置项
    # ★ 2026-10-13「默认 User-Agent」第一批：核心配置项的读写通道。
    #   键名与出厂默认值的**唯一出处** = `app/core/core_settings.py`。
    def get_config(
        self, keys: list[str], *, timeout: float | None = None
    ) -> system_pb2.GetConfigResponse:
        """读**已经设过**的配置项（★ 2026-10-13）。

        ⚠️ 只回库里**真有**的键 —— **没设过的键不会出现在 `settings` 里**。
        调用方靠这一点区分「跟随出厂默认」与「被设成了空」：这两件事含义相反，
        合并成一个"读到空"就没法如实显示（本项目"两份含义相反的东西绝不合并"）。
        """
        return self.call(
            self.system.GetConfig,
            system_pb2.GetConfigRequest(keys=list(keys)),
            timeout=timeout,
        )

    def update_config(
        self,
        entries: dict[str, str],
        *,
        expected_version: int = 0,
        timeout: float | None = None,
    ) -> system_pb2.UpdateConfigResponse:
        """写配置项（★ 2026-10-13）。

        ⚠️ 核心侧**只负责存**：写进去 **≠ 生效**。生效时机由读方决定 ——
        扫描参数是「**重启核心**才生效」（读方在核心启动装配处，
        见 `executor.Deps.UserAgent`），界面必须如实这么讲。
        ⚠️ `expected_version=0` = 不校验（新增场景）；带版本号时是乐观锁。
        """
        return self.call(
            self.system.UpdateConfig,
            system_pb2.UpdateConfigRequest(
                entries=dict(entries), expected_version=expected_version
            ),
            timeout=timeout,
        )

    def delete_config(
        self, keys: list[str], *, timeout: float | None = None
    ) -> system_pb2.DeleteConfigResponse:
        """删配置项 = 「恢复出厂默认」（★ 2026-10-26）。

        核心侧按**白名单**拒绝界面配置项以外的键（settings 表里还有 API 密钥、
        工具绑定等键，不允许这个 RPC 碰）。响应 `deleted` 只列**库里真有而删掉**
        的键 —— 白名单内但本来就没设过的键不算删除（幂等）。
        删掉后该键回到「没设过 → 跟随出厂默认」；扫描 / 日志参数照旧
        **重启核心才生效**。
        """
        return self.call(
            self.system.DeleteConfig,
            system_pb2.DeleteConfigRequest(keys=list(keys)),
            timeout=timeout,
        )

    def reset_business_data(
        self, *, timeout: float | None = None
    ) -> system_pb2.ResetBusinessDataResponse:
        """重置业务库（★ 2026-10-25「危险操作」卡接真）。

        核心侧按白名单清表（项目 / 资产 / 漏洞 / 任务及其派生数据），
        审计链、知识库、配置、技能 / POC / 工作流定义、AI 会话一律不动；
        响应 `deleted` 逐表回报删除行数，核心同时往审计链记一笔。
        ⚠️ 整库删除在 SQLite 上通常很快，但量级没有上界 —— 给足超时
        （与恢复备份同一纪律：有界动作必须带期限）。
        """
        return self.call(
            self.system.ResetBusinessData,
            system_pb2.ResetBusinessDataRequest(),
            timeout=timeout if timeout is not None else 60.0,
        )


def connect(*, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> CoreClient:
    """发现核心并建立可用连接；不可用则抛 `CoreUnavailable`。

    路径来自 `app.core.config.DATA_DIR`（可用环境变量 `SAGEPT_DATA_ROOT` 覆盖），
    因此这里不需要参数 —— 少一个可以传错的入口。
    """
    try:
        endpoint, token = discover_endpoint()
    except Exception as exc:  # noqa: BLE001 - EndpointError 及其它读取失败一律视为不可用
        raise CoreUnavailable(str(exc)) from exc

    client = CoreClient(endpoint, token, timeout=timeout)
    client.open()
    try:
        client.verify(timeout=min(timeout, 1.5))
    except CoreUnavailable:
        client.close()
        raise
    except Exception as exc:  # noqa: BLE001
        client.close()
        raise CoreUnavailable(f"核心无响应：{exc}") from exc
    return client


__all__ = [
    "DEFAULT_MAX_MESSAGE_BYTES",
    "DEFAULT_TIMEOUT_SECONDS",
    "TOKEN_HEADER",
    "CoreClient",
    "CoreRpcError",
    "CoreUnavailable",
    "connect",
]
