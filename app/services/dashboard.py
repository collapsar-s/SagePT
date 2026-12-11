"""仪表盘抽屉 —— 工作台首页的聚合数据。

对应设计方案 §8.1 的 **`DashboardService`**（OP-6 已确认补上这个归属）：
仪表盘要**一次把所有数字取回来**，不能一个卡片问一次。

当前阶段后端未接入，本抽屉只做转发；后端接入后由本层负责"一次取全 + 缓存"，
界面侧不用改。

## 首页不是"全平台"的（2026-10-08）

「当前项目」是全软件唯一的**背景设定**（见 `services.session`），
而首页上"这个项目里有多少资产 / 漏洞 / 任务"本来就该跟着它走。
此前本抽屉不带项目取数 → 首页数字恒为全平台口径 → **切了项目数据不变**。
现在由本层把 `session.current_project_id()` 带下去（界面侧一个字不用改）。
"平台上一共有几个项目 / 最近项目"仍是全平台口径 —— 口径划分见
`DataProvider.dashboard()` 的说明与工作台设计 Q-2。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class DashboardService(Service):
    """仪表盘抽屉。"""

    def trend(self, *, days: int = 7) -> dict[str, Any]:
        """安全态势趋势（★ 2026-10-26）：最近 N 天的每日平台快照。

        页面切范围走这里（不直接摸 provider —— 服务层是页面的唯一取数口）。
        """
        return self.provider.dashboard_trend(days=days)

    def overview(self) -> dict[str, Any]:
        """首页聚合数据：概览数字 / 安全态势趋势 / 漏洞风险分布 / 最近项目 / 最近活动。

        ⚠️ **带当前项目取数**：安全数据概览 / 任务概览 / 漏洞风险分布按当前项目统计，
        项目概览与最近项目保持全平台口径（理由见模块说明）。
        """
        # 延迟导入：本模块在 `services/__init__.py` 里被导入，模块级 import 会成环。
        from . import services

        return self.provider.dashboard(
            project_id=services.session.current_project_id()
        )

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
        return self.provider.dashboard().get("runtime", {})
