"""仪表盘抽屉 —— 工作台首页的聚合数据。

对应设计方案 §8.1 的 **`DashboardService`**（OP-6 已确认补上这个归属）：
仪表盘要**一次把所有数字取回来**，不能一个卡片问一次。

当前阶段后端未接入，本抽屉只做转发；后端接入后由本层负责"一次取全 + 缓存"，
界面侧不用改。

## 首页继承窗口作用域（P2）

数据源由当前窗口激活的 `WorkspaceController` 绑定；仪表盘只聚合当前项目
的安全与任务数据，平台元数据只用于项目入口，跨项目业务统计/趋势不再出现在
普通工作空间路径。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class DashboardService(Service):
    """仪表盘抽屉。"""

    def overview(self) -> dict[str, Any]:
        """Current-project dashboard aggregate (no cross-project business data)."""

        return self.provider.dashboard()

    def recent_activities(self) -> list[dict[str, Any]]:
        """最近活动单独取（首页每次进入时重取 —— 活动是时间线，陈旧了没意义）。"""
        return self.provider.recent_activities()

    def runtime(self) -> dict[str, Any]:
        """系统运行状态 —— 侧边栏底部那一条用。

        **注意**：这里会再取一次聚合数据（当前实现直接复用 `dashboard()`）。
        与原先侧边栏的写法调用次数一致（改前改后各一次）。
        后端接入后本抽屉应改为取一次、各处复用（§8.1 的要求），
        届时界面侧无需改动。
        """
        health = getattr(self.provider, "health", None)
        if callable(health):
            try:
                result = health()
            except Exception:  # noqa: BLE001 - offline provider has no health method
                result = None
            if isinstance(result, dict):
                return result
        return self.provider.dashboard().get("runtime", {})
