"""服务层基类与最小订阅机制。

## 为什么这里不 import Qt

`app/ui/__init__.py` 写明「界面层是**唯一允许 import PyQt6 的地方**」。
服务层一旦 import Qt，这条约束就破了；而且服务层也就无法脱离 QApplication
单独跑测试 —— 而"能脱离界面测试"正是分层的意义之一（设计方案 §3.7.3）。

所以这里用最朴素的回调列表做订阅，界面侧收到通知后自己转成 Qt 信号。
"""

from __future__ import annotations

import weakref
from typing import Any, Callable


class Signal:
    """极简订阅 / 通知（纯 Python，替代 Qt 信号）。

    用法：

        signal.connect(some_bound_method)   # 返回一个"取消订阅"的函数
        signal.emit(value)

    ## 为什么订阅者用弱引用

    界面切换主题时会**整棵重建**：旧的 TopBar / 页面全部销毁，新的建出来。
    若这里强引用着旧对象的方法，通知一发就会调到已销毁的 Qt 对象上 ——
    轻则静默失效，重则 `RuntimeError: wrapped C/C++ object has been deleted`。

    用弱引用后，对象一销毁订阅就自动失效，`emit()` 顺手把它摘掉，
    不需要任何一方记得"退订"。

    ## 一个必须知道的边界

    弱引用要求订阅者**本身有别的引用持有者**。因此请传：
    - 绑定方法（`self._on_changed`）—— 对象活着，方法就活着；或
    - 模块级函数 / 单例上的方法。

    **不要传就地定义的匿名函数**（`lambda`、闭包里的 `def`）—— 它们出了作用域
    就被回收，订阅会静默失效，且不报错。
    """

    def __init__(self) -> None:
        self._slots: list[Any] = []

    def connect(self, slot: Callable[..., None]) -> Callable[[], None]:
        ref = _weak_ref(slot)
        self._slots.append(ref)

        def _disconnect() -> None:
            if ref in self._slots:
                self._slots.remove(ref)

        return _disconnect

    def disconnect(self, slot: Callable[..., None]) -> None:
        """按原方法退订（弱引用不能直接比较，故逐个解引用后比对）。"""
        for ref in list(self._slots):
            target = ref()
            if target is None:
                self._slots.remove(ref)
            elif target == slot:
                self._slots.remove(ref)

    def emit(self, *args: Any) -> None:
        # 先取快照再遍历：通知过程中若有订阅者销毁自己，不会影响本轮遍历
        for ref in list(self._slots):
            target = ref()
            if target is None:
                self._slots.remove(ref)  # 订阅者已销毁，顺手摘除
                continue
            target(*args)

    def count(self) -> int:
        """当前有效订阅者数量（供自检使用）。"""
        self._slots = [r for r in self._slots if r() is not None]
        return len(self._slots)


def _weak_ref(slot: Callable[..., None]) -> Any:
    """绑定方法用 WeakMethod，其余用弱引用。"""
    try:
        return weakref.WeakMethod(slot)
    except TypeError:
        return weakref.ref(slot)


class Service:
    """所有业务抽屉的基类。

    ## 为什么每次都现取数据源、不缓存

    `get_provider()` 每次现取。理由：后端接入时会调 `set_provider()` 换掉底层实现，
    若本层在构造期把数据源缓存住，换实现之后本层仍握着旧的 ——
    "以后只改一处"这个目标就落空了，而且要再排查一遍。
    一次模块级字典读取，开销可以忽略。
    """

    def __init__(self, provider: Any | None = None) -> None:
        #: 仅供测试注入替身用；正常情况为 None，走 get_provider()
        self._injected = provider

    @property
    def provider(self) -> Any:
        if self._injected is not None:
            return self._injected
        from ..infrastructure.providers import get_provider

        return get_provider()


__all__ = ["Service", "Signal"]
