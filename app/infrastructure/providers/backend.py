"""后端接入状态与统一占位文案。

"后端还没接入"是一个**状态**，不是零散的写法。集中在一处定义，
界面各处据此决定"显示真数据"还是"显示占位"，不需要满仓找判断。

## 这个状态是动态的

Go 核心是一个**可以被关掉**的独立进程。所以 `BACKEND_READY` 不是编译期常量，
而是**运行时探测的结果**：程序启动时探一次，之后按需要再探。

由此带来一条必须遵守的写法：

    ✅ from ...providers import backend            # 取模块
       ...  if backend.BACKEND_READY:              # 每次读当前值
    ❌ from ...providers import BACKEND_READY      # 取的是**导入那一刻的副本**

后者在"启动时后端还没起来、后来起来了"的场景下会一直用旧值 ——
界面就会一直显示"未接入"，而实际上早就连上了。这类 bug 不报错，只是不动，
排查起来很费时间，所以在导入方式上直接堵掉。
"""

from __future__ import annotations

#: Go 核心当前是否可用。由 `set_backend_ready()` 更新，**不要直接赋值**。
_BACKEND_READY: bool = False

#: 最近一次探测的失败原因（空串 = 可用）。供界面如实说明"为什么是空的"。
BACKEND_ERROR: str = ""

#: 核心自己上报的版本号（`HealthCheck.version`）—— ★ 2026-10-15 新增。
#:
#: ⚠️ **为什么要有它**：「关于」页原先写死一个 `v0.9.0`，而侧栏显示的核心真版本是
#: `0.1.0-phase0` —— 同一屏两个版本号。真值的唯一来源是核心的健康检查，
#: 而那个调用发生在 `bootstrap.connect_backend()`（启动时一次），
#: 界面层（设置页）不该为了读一个版本号再发一次 RPC。
#: 所以：**探测时顺手存下来，谁要谁读**。
#:
#: ⚠️ 它是**事实缓存**，不是第二份定义：`set_backend_ready(False)` 会把它清空 ——
#: 核心断了还留着一个版本号，等于告诉使用者"它还在"。
_CORE_VERSION: str = ""


def set_core_version(version: str) -> None:
    """记下核心上报的版本（由 `bootstrap.connect_backend()` 在探测后调用）。"""
    global _CORE_VERSION
    _CORE_VERSION = str(version or "")


def core_version() -> str:
    """核心自己上报的版本号；空串 = **不知道**（没连上 / 核心没答）。

    ⚠️ 空串**不是**"版本为空"，调用方必须如实说"读不到"，**不许**拿别的值顶上。
    """
    return _CORE_VERSION

#: 统一占位标题 —— 全仓只允许用这一处文案
NOT_IMPLEMENTED_TITLE: str = "功能未完成开发"

#: 统一占位说明（**功能没做**的口径）。
#:
#: ⚠️ 措辞不许再出现"后端 / 核心未接入" —— 那是"核心没连上"的意思（见下面的
#: `CORE_OFFLINE_*`）。两者混用会把使用者往"环境坏了、去重连后端"的方向指，
#: 而实际上他等的是一次版本更新。2026-10-02 的 T6-4 已定口径
#: 「功能没做一律说『该功能尚未实现』」，本常量是该口径的落点。
NOT_IMPLEMENTED_DESC: str = "该功能尚未实现"

#: 核心没连上时的空态 —— 与"功能没做"**必须分开**：两件事的处置完全不同
#: （一个是去把核心跑起来，一个是等版本更新）。用 `empty_state_notice()` 二选一。
#: ⚠️ 标题与 `app/ui/pages/base.py` 的断连盖层**同字**（那里是本条的另一个落点），
#: 改这里必须同改那里 —— 否则同一件事在屏幕上会有两种说法。
CORE_OFFLINE_TITLE: str = "核心未连接"

CORE_OFFLINE_DESC: str = "界面当前连不上核心程序。把核心启动起来，本页会自动恢复。"


def set_backend_ready(ready: bool, error: str = "") -> None:
    """更新后端可用状态。启动探测与"连不上了"的重探都走这里。

    ⚠️ 断开时**同时清掉核心版本号** —— 核心不在了还留着它的版本，
    等于告诉使用者"它还在"（与侧栏那盏灯"不知道 ≠ 正常"同一条口径）。
    """
    global _BACKEND_READY, BACKEND_ERROR, _CORE_VERSION
    _BACKEND_READY = bool(ready)
    BACKEND_ERROR = "" if ready else (error or "")
    if not _BACKEND_READY:
        _CORE_VERSION = ""


def backend_ready() -> bool:
    """当前后端是否可用。**推荐用这个函数**，它每次读的都是实时值。"""
    return _BACKEND_READY


def empty_state_notice() -> tuple[str, str]:
    """空态该显示哪一句：`(标题, 说明)` —— **核心没连上** 与 **功能没做** 二选一。

    这两件事以前共用一句话，使用者看到"后端未接入"会以为是自己环境坏了、
    跑去重连后端，而实际上该功能只是还没做（2026-10-02 §二.54 登记的口径问题）。

    ⚠️ 调用方必须在**显示空态的那一刻**调它，别把返回值存成变量 ——
    核心是可以后来才起来的，存下来的旧值会一直说"未连接"。
    """
    if not _BACKEND_READY:
        return CORE_OFFLINE_TITLE, CORE_OFFLINE_DESC
    return NOT_IMPLEMENTED_TITLE, NOT_IMPLEMENTED_DESC


def __getattr__(name: str) -> object:
    """让 `BACKEND_READY` 这个旧名字仍然能取到**实时值**（PEP 562 模块级属性）。

    保留它是因为它在多处被引用；但要注意 Python 的 `from X import Y`
    会在导入时**复制**这个值，所以新代码请用 `backend.BACKEND_READY`
    （取模块再读属性）或 `backend_ready()`。
    """
    if name == "BACKEND_READY":
        return _BACKEND_READY
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def not_implemented_notice() -> str:
    """一句话提示，用于浮层 / 状态栏等单行场景。"""
    return f"{NOT_IMPLEMENTED_TITLE} —— {NOT_IMPLEMENTED_DESC}"
