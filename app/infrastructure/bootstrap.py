"""启动时把界面接到 Go 核心上，退出时收干净。

## 这个模块只做一件事：把"连接状态"变成界面能用的东西

具体三步，顺序固定：

    ① 找核心 → ② 连上它 → ③ 告诉数据层"现在用真实现"

## 为什么要界面自己拉起核心（P0-1 选 A）

对使用者来说 SagePT 是一个软件，不是"两个必须分别启动的东西"。
让使用者自己记得先开核心，忘了就只会看到"连不上" ——
那是最容易被误当成"软件坏了"的一种表现。

## 连不上时**必须**说清楚

连不上不是异常，是一种正常状态（核心没装 / 没起来）。此时界面照旧显示
"功能未完成开发"，并且把原因记在 `backend.BACKEND_ERROR` 里 ——
**不静默**：使用者分不清"这个功能没做"和"核心没起来"的时候，
会花时间去查一个根本不存在的问题。
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass

from ..core import config
from .providers import backend, set_provider
from .providers.api_provider import ApiProvider
from .rpc import client as rpc_client
from .rpc import core_process


@dataclass(frozen=True)
class BackendStatus:
    """后端连接状态。"""

    ready: bool = False
    error: str = ""
    endpoint: str = ""
    version: str = ""
    started_by_us: bool = False
    #: 跑着的核心进程与磁盘上的核心程序**不是同一次编译**时的人话提示
    #: （`core_process.stale_core_note`）。空串 = 一致 / 判不了，不加戏。
    #: 只提示不自动杀进程 —— 那是使用者正在用的会话，替他做主等于断他的活。
    stale_note: str = ""

    def describe(self) -> str:
        """一句话说明，用于日志与系统状态展示。"""
        if self.ready:
            who = "由本程序启动" if self.started_by_us else "已在运行"
            text = f"核心已连接（{self.endpoint}，{self.version}，{who}）"
            if self.stale_note:
                text += f"；⚠️ {self.stale_note}"
            return text
        return f"核心未连接：{self.error or '原因未知'}"


#: 当前连接（模块级单例）
_client: rpc_client.CoreClient | None = None
_process = core_process.CoreProcess()
_status = BackendStatus()
_atexit_registered = False


def backend_status() -> BackendStatus:
    """当前连接状态。界面各处据此决定显示真数据还是占位。"""
    return _status


def active_client() -> rpc_client.CoreClient | None:
    """当前的核心连接；没连上返回 None。

    "下发操作"那一层（`infrastructure/commands.py`）靠它拿连接 ——
    这样连接只由本模块持有，别处不需要自己再建一条通道。
    """
    return _client


def connect_backend(*, start_core: bool = True) -> BackendStatus:
    """把界面接到核心上。返回最终状态（**不抛异常**）。

    连不上是正常结果之一，不是错误 —— 抛异常会逼着调用方写 try/except，
    而"没连上"本来就该走正常流程（显示占位）。
    """
    global _client, _status

    if start_core:
        try:
            _process.start()
        except core_process.CoreProcessError as exc:
            # 拉起失败不致命：可能已经有一个核心在跑，下面照常尝试连接
            _status = BackendStatus(ready=False, error=str(exc))
            backend.set_backend_ready(False, str(exc))
            return _status

    try:
        _client = rpc_client.connect()
    except rpc_client.CoreUnavailable as exc:
        message = str(exc)
        if core_process.find_core_binary() is None:
            message = (
                "未找到核心程序（可执行文件 sagept-core）"
                f"，可用环境变量 {config.CORE_BIN_ENV} 指定路径"
            )
        _status = BackendStatus(ready=False, error=message)
        backend.set_backend_ready(False, message)
        return _status

    # ⚠️ 顺序不能颠倒：`set_provider()` 会**按当前状态**决定是否包装成空实现，
    #    所以必须先把状态置为"已连接"，再注入实现 ——
    #    反过来写不会报错，只会静静地把真实现包成空实现，界面永远显示占位。
    #    （这个 bug 真的发生过，是真机端到端验收抓出来的：单元测试全绿。）
    provider = ApiProvider(_client)
    backend.set_backend_ready(True)
    set_provider(provider)

    # 连上之后立刻探一次健康状态：既拿到版本号，也让 `runtime` 那一块有内容。
    # 探失败不影响"已连接"这个事实，只表示核心暂时答不上话。
    health = provider.health()
    _status = BackendStatus(
        ready=True,
        error="" if health.get("healthy") else health.get("hint", ""),
        endpoint=_client.endpoint.address,
        # ★ 2026-10-15：改用**干净字段**，不再从给人看的句子里抠版本号
        #   （原 `_version_from_text` 已删 —— 见 `ApiProvider.health()` 的说明）。
        version=str(health.get("version") or ""),
        started_by_us=_process.started_by_us,
        stale_note=str(health.get("stale_note", "") or ""),
    )
    # 「关于」页要显示核心真版本 —— 探测时顺手存下来，免得它为读一个版本号再发一次 RPC。
    # ⚠️ 断开时由 `set_backend_ready(False)` 清空（核心不在了不该还留着版本号）。
    backend.set_core_version(_status.version)

    _register_atexit()
    return _status


def shutdown_backend() -> None:
    """断开连接并关掉由本程序启动的核心。"""
    global _client, _status
    if _client is not None:
        _client.close()
        _client = None
    _process.stop()
    _status = BackendStatus()
    backend.set_backend_ready(False, "已断开")


def _register_atexit() -> None:
    """保证正常退出时会关掉自己启动的核心。

    ⚠️ 已知边界：进程被强杀（SIGKILL）时这里不会执行，核心会成为遗留进程。
    因此 `core_process.core_is_running()` 会在下次启动时识别出"已有核心在跑"，
    直接复用它 —— 遗留进程不会导致"起不来"。
    """
    global _atexit_registered
    if _atexit_registered:
        return
    atexit.register(shutdown_backend)
    _atexit_registered = True


__all__ = [
    "BackendStatus",
    "active_client",
    "backend_status",
    "connect_backend",
    "shutdown_backend",
]
