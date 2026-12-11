"""任务中心抽屉 —— 任务的统计、列表、详情。

对应设计方案 §3.8 的「工作台 · 任务中心」一行：
页面代码 `app/ui/pages/task_center/`，主要 Core 模块 `task/` `scheduler/` `process/`。

## 任务中心在平台里的位置

它是 SagePT 的**统一执行管理中心** —— 人工 / AI 助手 / Agent / Workflow / 信息探测 /
漏洞验证 / 定时任务 这 7 类来源产生的执行，最终都汇入这里，
避免"每个模块各维护一套任务状态"（来源枚举见 `specs/tasks.py` 的 `SOURCE_ENUM`）。

## 读写分工

**读**（统计 / 列表 / 详情）在本抽屉；**写**（创建、暂停、取消等控制）转发给命令层，
一律经 Go Core 的任务接口（设计方案 §5.5.1「单点强制：唯一的任务创建入口」），
GUI 侧不做任何执行逻辑、不做任何状态伪造。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class TaskService(Service):
    """任务中心抽屉。"""

    def stats(self, project: str = "") -> list[dict[str, Any]]:
        """列表页顶部的统计卡（任务总数 / 运行中 / 等待中 / 已完成 …）。

        `project` 传**项目名**（界面筛选下拉的显示值）；空 / 「全部…」前缀
        = 全平台口径。列表页必须把与列表**同一个筛选值**传进来 ——
        两边口径不一致就会出现"卡片说 N 条、下面列表 0 条"的自相矛盾。
        """
        return self.provider.task_stats(project=project)

    def tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        source: str = "",
        type: str = "",
        project: str = "",
    ) -> list[dict[str, Any]]:
        """任务列表。

        这组筛选参数是**长期契约**：现在在本地过滤，接入 Go Core 后直接变成
        后端的查询条件，签名不变（见设计方案 §8.1）。
        """
        return self.provider.tasks(
            keyword=keyword, status=status, source=source, type=type, project=project
        )

    def projects(self) -> list[str]:
        """任务列表「所属项目」筛选下拉的选项来源。"""
        return self.provider.task_projects()

    def task(self, task_id: str) -> dict[str, Any] | None:
        return self.provider.task(task_id)

    def detail(self, task_id: str) -> dict[str, Any] | None:
        """任务详情：概览 / 执行日志 / 输出结果 / 错误信息 四块的数据。"""
        return self.provider.task_detail(task_id)

    def logs(
        self, task_id: str, *, after_seq: int = 0, limit: int = 0
    ) -> list[dict[str, Any]] | None:
        """执行日志**增量读**（★ 2026-10-26「实时输出」批）。

        只给 `seq > after_seq` 的行。任务详情在运行期间用它"跟着滚"：
        全端口扫描一次几万条结果，跟随路径不该每 1.5 秒重取一遍全量。

        三态用法见 `ApiProvider.task_logs`：空列表 = 没有新行；
        `None` = 连不上（界面必须停下跟随并如实说明，不许装成"没有新日志"）。
        """
        return self.provider.task_logs(task_id, after_seq=after_seq, limit=limit)

    # ------------------------------------------------------------------ 写
    def control(self, *, task_id: str, action: str) -> Any:
        """任务控制（取消 / 暂停 / 恢复 / 重试 / 重新执行）。

        `action` 是**界面显示动作名**（与按钮文案一致），换算成后台指令在命令层做。
        重试 / 重新执行会派生新任务，结果里带回新任务编号（`derived_task_id`）。
        动作合法性由后台状态机单点判定 —— 界面按钮的亮灭只是提前告诉用户，
        不构成放行依据。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().control_task(task_id=task_id, action=action)
