"""项目管理抽屉 —— 项目的统计、列表、详情。

对应设计方案 §3.8 的「安全项目 · 项目管理」一行：
页面代码 `app/ui/pages/project_management/`，主要 Core 模块 `project/` `policy/`。

## 项目是平台的"业务载体"

SagePT 以**安全项目**为业务载体 —— 资产、漏洞、任务、工作流都挂在某个项目之下。
因此「当前项目」是整个界面的背景设定（见 `services.session`），本抽屉只管
**项目本身的读写**。

## 只提供界面用得上的方法

`DataProvider.project(project_id)`（取单个项目的摘要）界面层没有调用者 ——
页面用的是 `project_detail()`（详情页需要的那一大块）。因此本抽屉**不提供**它，
不建用不上的方法。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class ProjectService(Service):
    """项目管理抽屉。"""

    def stats(self) -> list[dict[str, Any]]:
        """列表页顶部的统计卡（项目总数 / 进行中 / 已完成 / 高风险）。"""
        return self.provider.project_stats()

    def list(
        self,
        *,
        keyword: str = "",
        status: str = "",
        risk: str = "",
        sort: str = "",
    ) -> list[dict[str, Any]]:
        """项目列表。

        这组筛选参数是**长期契约**：现在在本地过滤，接入 Go Core 后直接变成
        后端的查询条件，签名不变（见设计方案 §8.1）。
        """
        return self.provider.projects(keyword=keyword, status=status, risk=risk, sort=sort)

    def selectable_names(self) -> list[str]:
        """「当前项目」这类**上下文选择器**用的名单：**不含已归档项目**。

        ⚠️ 与 `session.project_names()` 的区别要记牢（2026-09-20 实测确认，
        别"顺手"把两处合成一处）：
        - `session.project_names()` —— **含归档**，服务**筛选**下拉：
          归档项目的旧任务 / 资产 / 漏洞仍要能筛出来，过滤掉就再也找不到了；
        - 本方法 —— **不含归档**，服务"当前上下文"入口（顶栏切换器 / 首页卡片）：
          在一个已归档的项目里工作没有意义（核心会拒绝一切新写入）。

        实现照既有先例（`recon/dialogs.py` 与 `vuln_center/dialogs.py` 的
        `_project_options()`）：**从项目列表按状态过滤，不新增取数接口**。
        """
        return [row["name"] for row in self.list() if row["status"] != "已归档"]

    def detail(self, project_id: str) -> dict[str, Any] | None:
        """项目详情：概览 / 资产 / 漏洞 / 任务 / 工作流 / 操作记录 六块的数据。"""
        return self.provider.project_detail(project_id)

    def get(self, project_id: str) -> dict[str, Any] | None:
        """单个项目的摘要（名称 / 描述 / 状态 / 创建时间）。

        「编辑项目」预填用的是它而不是 `detail()` —— 详情页的七块数据
        后台还没有接齐，而编辑只需要项目本身这几样。
        """
        return self.provider.project(project_id)

    # ------------------------------------------------------------- 报告
    def reports(self, project_id: str) -> list[dict[str, Any]]:
        """项目内报告台账（详情页「报告」页签的数据源）。"""
        return self.provider.reports(project_id)

    def generate_report(self, **fields: Any) -> dict[str, Any]:
        """生成一份报告（写路径）。

        核心负责**写文件 + `.sha256` 侧车 + HMAC 签名 + 记台账 + 审计三段式**；
        界面只负责把内容组装好传下去（红线：报告在界面侧生成 —— 精确口径见
        `DataProvider.report_generate` 的说明）。

        失败抛 `CoreUnavailable`（带核心原话），调用方如实显示 ——
        不伪装成取消、也不伪装成成功。
        """
        return self.provider.report_generate(**fields)

    def verify_report(self, report_id: str) -> dict[str, Any]:
        """当场校验一份报告：文件在不在、摘要对不对、签名对不对（四态如实）。"""
        return self.provider.report_verify(report_id)

    # ------------------------------------------------------------------ 写
    def create(
        self,
        *,
        name: str,
        description: str = "",
        roe_level: str = "",
    ) -> Any:
        """新建项目。

        ## 为什么"写"放在服务层却不出现在 DataProvider 里

        取数与下发操作是**两件事**（见 `app/infrastructure/commands.py` 的说明）：
        `DataProvider` 只读，本方法转发给命令层。

        ## 界面不做任何执行逻辑

        名称非空这类基础检查在命令层做一次；项目合法性的最终判定
        **只有 Go Core 一份实现** —— 界面这一侧的任何检查都只是"提前少走一趟"，
        不构成放行依据。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().create_project(
            name=name,
            description=description,
            roe_level=roe_level,
        )

    def update(
        self,
        *,
        project_id: str,
        name: str = "",
        description: str = "",
        status: str = "",
    ) -> Any:
        """修改项目（名称 / 描述 / 状态）。

        `status` 传**界面显示值**（进行中 / 暂停 / 已完成…），显示值 → 后台代码的
        换算在命令层完成（与取数筛选同一张翻译表，翻译只此一份）。

        已知边界：**清空描述做不到** —— 后台把空描述理解为"不更新这一项"，
        保存后仍是旧值。界面如实回显后台返回值，不假装清空成功了。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().update_project(
            project_id=project_id,
            name=name,
            description=description,
            status=status,
        )

    def archive(self, *, project_id: str) -> Any:
        """归档项目。归档后核心会拒绝再对它建任务（单点强制，界面藏不藏无关）。"""
        from ..infrastructure import commands as command_layer

        return command_layer.current().archive_project(project_id=project_id)
