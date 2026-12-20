"""后端未接入时的数据源实现。

Go 核心尚未实现。本模块提供一个"空实现"：**业务数据一律返回空**，
**规格（枚举 / 选项 / 色调 / 流程示意）照常返回**。

## 为什么用"代理 + 白名单"

把 116 个方法重写一遍等于把接口抄第二遍，将来接口一改就要两边同步，迟早不一致。
代理只由两份声明驱动，都一眼可审：

| 声明 | 位置 | 作用 |
|---|---|---|
| 规格方法白名单 | 本文件 `SPEC_METHODS` | 哪些方法返回的是**产品定义**而非业务记录 |
| 返回形状 | 从 `DataProvider` 接口**动态推导** | 空值该给 `[]` 还是 `{}` 还是 `None` |

**返回形状为什么动态推导**：写死一张"方法 → 形状"的表，接口一改就会脱节；
直接从接口的返回类型注解推导，永远不会不同步。

## 安全方向

白名单是**放行制**（allowlist）：没被列进规格的方法一律按"无数据"处理。
宁可少显示一个选项，也绝不显示假数据 —— 与全平台 fail-closed 的原则一致。
漏放的代价是"界面上少一个选项"（导入自检 + UI 验收能发现），
错放的代价是"假数据又回来了"，后者严重得多。
"""

from __future__ import annotations

import types
import typing
from typing import Any, Callable

from . import backend
from .data_provider import DataProvider
from .spec_provider import SpecProvider

#: 规格类方法 —— 返回的是"产品定义"而非业务记录，界面渲染时需要，故照常返回。
#: 分类依据：这些内容是**产品预先定义好的结构与选项**，不随后端数据变化；
#: 而"记录 / 统计数字 / 详情 / 日志"必须由后端产生，不在本名单内。
SPEC_METHODS: frozenset[str] = frozenset({
    "node_types", "node_categories",
    # 信息探测：能力矩阵、默认参数、结果规则
    "recon_capabilities", "recon_default_params", "recon_result_rules",
    # 知识库：检索策略 / TopK 选项 / 两条流程示意 / 文档类型与分类 / 快捷查询
    "knowledge_search_strategies", "knowledge_top_k_options",
    "knowledge_rag_pipeline", "knowledge_ingest_pipeline",
    "knowledge_doc_types", "knowledge_categories",
    "knowledge_quick_queries",
    # AI 助手：快捷提问模板、会话时间分组名
    "chat_quick_prompts", "chat_session_groups",
    # 技能中心：技能分类
    "skill_categories",
    # POC 库：三种 POC 类型（产品定义，见 specs/pocs.py）
    "poc_types",
    # 工具与集成：内置工具种类 / 外部工具模式 / 密钥范围 / 数据源类型
    # （模型页签已改为客户端配置数据，不走数据源接口 —— 见 infrastructure/ai_channels.py）
    "builtin_tool_kinds", "external_tool_modes", "key_scopes", "source_types",
    # 系统设置：各分组定义与说明（设置项本身属于界面自带内容，不是后端数据）
    "basic_setting_groups", "scan_setting_groups", "log_setting_groups",
    # ⚠️ `data_resources`（三库一目录）**2026-10-13 已移出本名单**（★ C-45）：
    #    它现在是**真数据**（占用字节数与可用性由核心实测），不再是纯产品定义。
    #    留在名单里的话，核心没连时会渲染出四块带「—」的卡片，
    #    而不是应有的「核心未连接」—— 使用者就分不清"读不了磁盘"与"核心没起"。
    "retention_groups", "log_dir",
    # 关于页（界面自带内容）
    "about_versions", "open_source_components", "about_links",
})


# ---------------------------------------------------------------------------
# 返回形状：从接口的返回类型注解推导，不写死
# ---------------------------------------------------------------------------
NoneType = type(None)


def _shape_of(method: str) -> str:
    """读 `DataProvider` 上该方法声明的返回类型，归类成一种"空值形状"。

    未知方法一律按 `list` 处理 —— 接口里 80/116 个方法返回列表，
    且"给一个空列表"比"给 None"更不容易让调用方崩。
    """
    func = getattr(DataProvider, method, None)
    if func is None:
        return "list"
    try:
        ann = typing.get_type_hints(func).get("return")
    except Exception:  # noqa: BLE001 - 注解异常时退回最保守的形状
        return "list"
    if ann is None:
        return "list"

    origin = typing.get_origin(ann)

    # 形如 X | None：get_origin 是 types.UnionType（或 typing.Union）
    if origin is types.UnionType or origin is typing.Union:
        args = [a for a in typing.get_args(ann) if a is not NoneType]
        # 单取"非 None 的那一支"，再判它的形状
        return _shape_of_type(args[0]) if args else "maybe"

    return _shape_of_type(ann)


def _shape_of_type(ann: Any) -> str:
    origin = typing.get_origin(ann)
    if origin is list:
        return "list"
    if origin is dict:
        return "dict"
    if origin is tuple:
        return "tuple"
    if ann is str:
        return "str"
    if ann is bool:
        return "bool"
    if ann in (int, float):
        return "num"
    if ann is NoneType:
        return "maybe"
    return "list"


#: 各形状对应的空值。注意 `dict` 给的是"空字典"而不是"没有键"——
#: 调用方若按键取值仍会 KeyError，因此**整页依赖 data 的页面必须自己判空**
#: （例如仪表盘：后端未接入时应直接显示占位，而不是去读 data["greeting"]）。
_EMPTY: dict[str, Any] = {
    "list": [],
    "dict": {},
    "tuple": (),
    "str": "",
    "bool": False,
    "num": 0,
    "maybe": None,
}


def _blank(value: Any) -> Any:
    """按形状抹空。

    保留字典的键（值递归抹空）、清空列表（列表元素才是"业务记录"）。
    保留键是为了让"按已知结构取值"的页面不会崩 —— 页面崩是**界面故障**，
    与"这个功能还没做"是两回事，必须分清。
    """
    if isinstance(value, dict):
        return {k: _blank(v) for k, v in value.items()}
    if isinstance(value, list):
        return []
    if isinstance(value, tuple):
        return tuple(_blank(v) for v in value)
    if isinstance(value, str):
        return ""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return 0
    return None


class NotConnectedProvider:
    """后端未接入时的数据源。

    规格方法转发给 `SpecProvider`；其余方法按接口声明的形状返回空值。
    """

    def __init__(self, inner: Any | None = None):
        self._inner = inner if inner is not None else SpecProvider()

    def health(self) -> dict[str, Any]:
        """Platform health is unavailable without a connected core."""

        return {}

    # ---- ★ 2026-10-13：核心配置项必须**显式**定义，不能靠形状推导 ----
    # `_shape_of` 会把 `str | None` 里"非 None 的那一支"（str）当形状 → 返空串 ""。
    # 那界面就会把「**核心没连**」显示成「**用户把它设成了空**」—— 两件相反的事
    # （本项目"两份含义相反的东西绝不合并"）。所以这两个方法在类上显式给出。
    def core_setting(self, key: str) -> str | None:  # noqa: ARG002 - 接口一致
        """核心没连 → **读不到**（`None`）。界面据此如实说"读不到当前值"，
        而不是显示成"跟随出厂默认"或空串。"""
        return None

    def save_core_setting(self, key: str, value: str) -> bool:  # noqa: ARG002
        """核心没连 → **写不进去**。如实返回 `False`，界面提示失败，**不假装成功**。"""
        return False

    def reset_core_settings(self, keys: list[str]) -> tuple[bool, list[str]]:  # noqa: ARG002
        """核心没连 → **删不动**。如实返回 `(False, [])`，界面提示核心侧
        未能恢复（不假装恢复过），客户端偏好那一半照常执行。"""
        return (False, [])

    def reset_business_data(self, *, factory: bool = False) -> dict[str, Any]:  # noqa: ARG002
        """核心没连 → **重置不了**。如实返回 `{}`，界面提示失败 ——
        重置业务库假装成功是最不能发生的假话。"""
        return {}

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("_"):
            raise AttributeError(name)

        if name in SPEC_METHODS:
            func = getattr(self._inner, name, None)
            if callable(func):
                return func

        empty = _EMPTY[_shape_of(name)]

        def _empty(*args: Any, **kwargs: Any) -> Any:
            # 返回新的容器，避免调用方就地修改把这份"空值"改脏
            return _blank(empty)

        _empty.__name__ = name
        _empty.__doc__ = f"（后端未接入）{name} 返回空"
        return _empty


def wrap(provider: Any) -> Any:
    """按当前后端状态包装数据源；后端已接入时原样返回。

    注意这里读的是 `backend.BACKEND_READY`（实时值），不是导入时复制的副本 ——
    本模块在程序启动早期就被导入，那时状态一定是"未接入"。
    """
    if backend.BACKEND_READY:
        return provider
    return NotConnectedProvider(provider)
