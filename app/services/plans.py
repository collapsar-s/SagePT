"""计划任务抽屉 —— 到点自动发扫描任务的长期定义。

对应登记簿 §102①（2026-10-26 所有者拍板）：简单档周期 / 错过不补 /
source=scheduler / 同一计划同时只跑一个实例 / 第一版只支持扫描类。
页面代码 `app/ui/pages/plans/`，主要 Core 模块 `server/plan.go`（RPC）
与 `server/scheduler.go`（每分钟一轮的调度循环）。

## 与任务中心的关系

计划本身**不执行任何东西** —— 到点由核心走 `createTaskCore`（与界面 /
工作流 / AI 同一道门）建任务并立即起跑，`source` 恒为 `scheduler`。
产物在任务中心（来源筛「定时任务」），这里**不建第二份运行历史**。

## 读写分工

读走 `DataProvider.plans()`（api_provider 实现，离线空形状兜底）；
写走 `commands` 层（CommandResult 人话结果，离线如实失败）——
与任务控制同一分工。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class PlanService(Service):
    """计划任务抽屉。"""

    def list(self, *, keyword: str = "") -> list[dict[str, Any]]:
        """计划列表（名称 / 项目 / 工具 / 周期 / 下次该跑 / 上次跑）。"""
        return self.provider.plans(keyword=keyword)

    # ------------------------------------------------------------------ 写路径
    # ⚠️ 写方法都要求核心已连上 —— 调用方（页面）**必须**先用
    # `backend_state.BACKEND_READY` 守卫，否则会把"没跑"显示成"跑完了"。
    def upsert(self, **fields: Any) -> Any:
        """新建或更新一条计划（返回 CommandResult；next_run 由核心算好）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().plan_upsert(**fields)

    def delete(self, plan_id: str) -> Any:
        """删除一条计划（历史任务一条不动；返回 CommandResult）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().plan_delete(plan_id=plan_id)
