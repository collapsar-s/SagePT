"""智能体运行的取消登记表（agent.run ↔ agent.cancel 的配对点）。

线程模型见包注释：agent.run 的 handler 在工作线程里跑，agent.cancel 在另一个
工作线程里到达 —— 两者唯一的交点是这里的登记表（锁 + Event）。

为什么用 threading.Event 而不是"查个布尔"：Event 的 set/wait 语义是线程安全的
标准件，查的时机由 Assistant 的 should_stop 钩子决定（每轮迭代开头）——
登记表不管"什么时候查"，只保证"set 了就查得到"。
"""

from __future__ import annotations

import threading

_LOCK = threading.Lock()
_STOPS: dict[str, threading.Event] = {}


def register(run_id: str) -> threading.Event:
    """登记一次运行，返回它的停止信号（agent.run 的 handler 进来时调）。"""
    event = threading.Event()
    with _LOCK:
        _STOPS[run_id] = event
    return event


def cancel(run_id: str) -> bool:
    """请求停下一次运行。返回 False = 没有登记（不在跑 / 进程刚重启过）。"""
    with _LOCK:
        event = _STOPS.get(run_id)
    if event is None:
        return False
    event.set()
    return True


def unregister(run_id: str) -> None:
    """运行收尾时注销（防登记表无限增长 —— 每个 run 只登记一次）。"""
    with _LOCK:
        _STOPS.pop(run_id, None)
