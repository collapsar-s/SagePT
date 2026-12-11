"""信息探测抽屉 —— 探测任务的统计与列表、发现结果、探测配置。

对应设计方案 §3.8 的「安全项目 · 信息探测」一行：
页面代码 `app/ui/pages/recon/`，主要 Core 模块 `discovery/` `executor/` `tool/`。

## 为什么这里只有"读"

信息探测会**真的向目标发包**，属于执行类动作。按五条红线，
探测任务的创建与执行一律经 Go Core 的 `executor/`（唯一执行出口），
GUI 侧不做任何执行逻辑 —— 本抽屉只把结果取回来给界面展示。

## 规格与记录的分界

`capabilities()` / `default_params()` / `result_rules()` 返回的是**产品预先定义好的
结构与选项**（有哪些探测能力、默认并发多少、结果怎么处理），属于规格，
后端未接入时也照常返回；而 `tasks()` / `results()` 是**记录**，后端未接入时为空。
两者都在本抽屉里，调用方不必关心这个区别。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class ReconService(Service):
    """信息探测抽屉。"""

    # ------------------------------------------------------------------
    # 记录（后端未接入时为空）
    # ------------------------------------------------------------------
    def stats(self, project: str = "") -> list[dict[str, Any]]:
        """探测任务页顶部的统计卡（任务总数 / 运行中 / 已完成 / 失败）。

        `project` 传**项目名**（界面筛选下拉的显示值）；空 / 「全部…」前缀
        = 全平台口径。列表页必须把与列表**同一个筛选值**传进来 ——
        两边口径不一致就会出现"卡片说 N 条、下面列表 0 条"的自相矛盾。
        """
        return self.provider.recon_stats(project=project)

    def tasks(
        self,
        *,
        keyword: str = "",
        status: str = "",
        project: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """探测任务列表。筛选参数是长期契约，接入后直接变成后端查询条件。"""
        return self.provider.recon_tasks(
            keyword=keyword, status=status, project=project, type=type
        )

    def results(
        self,
        *,
        keyword: str = "",
        type: str = "",
        state: str = "",
    ) -> list[dict[str, Any]]:
        """发现结果 —— 探测产出，标准化后进入资产中心。"""
        return self.provider.recon_results(keyword=keyword, type=type, state=state)

    def review_finding(self, *, finding_id: str, action: str) -> Any:
        """人工复核发现结果：确认入库 / 忽略。

        复核是**单向**的（只允许从「待确认」出发，结论给出后不能在本入口
        改判）；确认子域名会同时沉淀一条「子域名」资产。动作名与按钮文案
        一致（「确认入库」/「忽略」），换算成后台代号在命令层做。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().review_finding(
            finding_id=finding_id, action=action
        )

    # ------------------------------------------------------------------
    # 规格（照常返回）
    # ------------------------------------------------------------------
    def projects(self) -> list[str]:
        """「所属项目」筛选下拉与新建任务弹窗的选项来源。"""
        return self.provider.recon_projects()

    def capabilities(self) -> list[dict[str, Any]]:
        """7 项探测能力（子域名 / DNS / IP / 端口 / HTTP / 指纹 / 内容发现）。

        ## 两层开关，缺一不可

        1. **规格层**（后端定的）：该能力的工具已在核心注册表登记 ——
           没登记的能力 `enabled` 恒为 False，界面上开关也是灰的；
        2. **偏好层**（用户定的，存 `.config/preferences.json`）：
           在探测配置里关掉某个已登记的能力，它就从新建任务表单消失。

        每项附 `toggleable`（开关能不能动）：只有登记了工具的能力才可切换。
        """
        from ..core import prefs

        caps = self.provider.recon_capabilities()
        disabled = prefs.load().get(prefs.RECON_DISABLED_CAPABILITIES, [])
        for capability in caps:
            capability["toggleable"] = bool(capability["enabled"])
            if capability["name"] in disabled:
                capability["enabled"] = False
        return caps

    def default_params(self) -> list[dict[str, Any]]:
        """默认参数（并发数 / 超时 / 重试 / 请求间隔 / User-Agent）。"""
        return self.provider.recon_default_params()

    def result_rules(self) -> list[dict[str, Any]]:
        """结果处理规则（自动入库为资产 / 去重策略 / 记录资产变化）。"""
        return self.provider.recon_result_rules()

    # ------------------------------------------------------------------
    # 写：新建探测任务
    # ------------------------------------------------------------------
    def validate_target(self, target: str) -> str:
        """检查目标写法是否可用；返回错误说明（空串 = 没问题）。

        只挡明显不能用的值（空、含空格）—— 目标能否解析、工具是否已登记
        一律由 Go Core 在创建任务时判定并原样回传原因，界面不重复实现第二套判据。
        """
        text = (target or "").strip()
        if not text:
            return ""
        if any(ch.isspace() for ch in text):
            return f"目标「{text}」不能含空格"
        return ""

    def create_task(
        self,
        *,
        project_name: str,
        type_code: str,
        tool: str,
        target: str,
        ports_text: str = "",
    ) -> Any:
        """新建一条探测任务。

        ## 一次只建一条（所有者 2026-09-18 选定）

        后台的任务模型是"一条任务 = 一个目标"，而表单原本允许一次填多个目标、
        勾多项能力 —— 一个表单该拆成几条、父子关系怎么建，规则没定。
        因此当前把表单收窄成一次一条，语义清楚，不需要猜规则。

        ## 界面不做执行

        创建成功后任务状态是**等待中** —— 要人工到任务中心点「开始执行」才会跑。
        原因是**执行方式尚未接入**（执行器七种能力早已落地，不是"执行器没做"）。
        这一点在界面上如实说明，不假装它在跑。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().create_task(
            project_name=project_name,
            type_code=type_code,
            tool=tool,
            target=target,
            ports_text=ports_text,
        )
