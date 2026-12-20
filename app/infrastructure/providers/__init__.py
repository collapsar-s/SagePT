"""数据访问层 —— 界面的唯一取数入口。

界面只通过 `get_provider()` 取数，不直接依赖具体实现。

## 两种运行状态

| 状态 | `get_provider()` 返回 | 界面表现 |
|---|---|---|
| **核心已连接**（`backend.BACKEND_READY` 为真） | `ApiProvider`：能提供的那部分给真数据，其余仍为空 | 首页统计 / 项目列表 / 任务列表显示**真数据**；其余显示"功能未完成开发" |
| **核心未连接** | `NotConnectedProvider`：业务数据一律为空 | 数据区一律显示"功能未完成开发" |

规格类数据（枚举 / 选项 / 流程示意 / 关于页）**两种状态下都照常返回** ——
它们是产品定义，不是后端数据。白名单见 `not_connected.SPEC_METHODS`。

**谁负责切换状态**：`app/infrastructure/bootstrap.py`（启动时探测 / 拉起核心）。
本模块只管"当前该用哪个实现"。

## 接入状态为什么要按模块读

`BACKEND_READY` 是**运行时值**。`from ...providers import BACKEND_READY` 拿到的是
导入那一刻的副本，核心后来起来了它也不会变。所以：

    from ..infrastructure import bootstrap      # 取模块
    bootstrap.backend_status()                  # 每次问当前状态
"""

from __future__ import annotations

from typing import Any

from ..runtime_context import current_runtime
from . import backend
from .backend import (
    CORE_OFFLINE_DESC,
    CORE_OFFLINE_TITLE,
    NOT_IMPLEMENTED_DESC,
    NOT_IMPLEMENTED_TITLE,
    empty_state_notice,
    not_implemented_notice,
)
from .data_provider import DataProvider
from .not_connected import SPEC_METHODS, NotConnectedProvider
from .spec_provider import SpecProvider

__all__ = [
    "CORE_OFFLINE_DESC",
    "CORE_OFFLINE_TITLE",
    "NOT_IMPLEMENTED_DESC",
    "NOT_IMPLEMENTED_TITLE",
    "SPEC_METHODS",
    "DataProvider",
    "NotConnectedProvider",
    "SpecProvider",
    "backend",
    "empty_state_notice",
    "get_provider",
    "not_implemented_notice",
    "set_provider",
]

#: 对外数据源（已按后端状态包装）
_provider: object | None = None


def __getattr__(name: str) -> Any:
    """兼容旧写法 `from app.infrastructure.providers import BACKEND_READY`。

    返回的是**实时值**（PEP 562）—— 但要注意 `from X import Y` 会在导入时复制它，
    需要"随状态变化"的地方请用 `backend.BACKEND_READY` 或 `backend.backend_ready()`。
    """
    if name == "BACKEND_READY":
        return backend.BACKEND_READY
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_provider() -> DataProvider:
    """获取当前数据源。

    未接入核心时返回**空实现**：业务数据为空，只有规格照常返回。
    界面据此显示"功能未完成开发"，而不是拿假数据假装能用。
    """
    runtime = current_runtime()
    if (
        runtime is not None
        and runtime.provider is not None
        and backend.BACKEND_READY
    ):
        return runtime.provider  # type: ignore[return-value]

    global _provider
    if _provider is None:
        _provider = default_provider()
    return _provider  # type: ignore[return-value]


def default_provider() -> object:
    """按当前状态给出没有显式注入时的数据源。

    已连接时真实实现是由 `bootstrap` 通过 `set_provider()` 注入的。
    如果状态是"已连接"却没有实现，那是接线出错 —— 但不能因此让界面崩，
    也不能拿假数据顶上，所以退回空实现（界面显示占位，问题能看出来）。
    """
    return NotConnectedProvider()


def set_provider(provider: DataProvider) -> None:
    """替换底层数据源（接入 Go Core 时由 bootstrap 调用）。"""
    global _provider
    _provider = provider if backend.BACKEND_READY else NotConnectedProvider(provider)


def reset_provider() -> None:
    """清掉当前数据源，下次取数重新按状态选择。测试与"断开连接"用。"""
    global _provider
    _provider = None
