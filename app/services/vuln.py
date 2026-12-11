"""漏洞中心抽屉 —— 漏洞列表、详情、状态流转。

对应设计方案 §3.8 的「安全项目 · 漏洞中心」一行：
页面代码 `app/ui/pages/vuln_center/`，主要 Core 模块 `vulnerability/` `executor/`。

## 为什么没有「复测」与「漏洞验证」

2026-09-20 所有者裁定 **C-35**：漏洞生命周期去掉「修复」「复测」两个环节
（平台不跟踪"修没修、复测通没通过"，那是客户侧的事）。「复测管理」页签
与它的取数方法一并删除。

同日另行裁定：「漏洞验证」页签**撤掉**（不是接真）—— 它的取数
`vuln_verify_rows` 在 `ApiProvider` 里**从来没实现过**，整页靠兜底返回空，
还带一个假的「批量验证」按钮。页签与 `verify_rows` 一并删除，
**不新增数据表与接口**。

## 只提供界面用得上的方法

`DataProvider.vuln(vuln_id)`（取单个漏洞的摘要）界面层没有调用者 ——
详情页用的是 `detail()`。因此本抽屉**不提供**它。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class VulnService(Service):
    """漏洞中心抽屉。"""

    def stats(self, project: str = "") -> list[dict[str, Any]]:
        """列表页顶部的统计卡（漏洞总数 / 严重 / 高危 / 中危）。

        `project` 传**项目名**（界面筛选下拉的显示值）；空 / 「全部…」前缀
        = 全平台口径。列表页必须把与列表**同一个筛选值**传进来 ——
        两边口径不一致就会出现"卡片说 N 条、下面列表 0 条"的自相矛盾。
        """
        return self.provider.vuln_stats(project=project)

    def vulns(
        self,
        *,
        keyword: str = "",
        severity: str = "",
        status: str = "",
        project: str = "",
        type: str = "",
    ) -> list[dict[str, Any]]:
        """漏洞列表。筛选参数是长期契约，接入后直接变成后端查询条件。"""
        return self.provider.vulns(
            keyword=keyword, severity=severity, status=status, project=project, type=type
        )

    def projects(self) -> list[str]:
        """「所属项目」筛选下拉的选项来源。"""
        return self.provider.vuln_projects()

    def detail(self, vuln_id: str) -> dict[str, Any] | None:
        """漏洞详情：基本信息 / 影响资产 / 检测证据（三个页签）。"""
        return self.provider.vuln_detail(vuln_id)

    def create(
        self,
        *,
        project_name: str,
        title: str,
        severity: str,
        vuln_type: str = "",
        cve_id: str = "",
        affected_asset: str = "",
        description: str = "",
    ) -> Any:
        """人工登记漏洞（漏洞中心「报告漏洞」按钮走的就是这里）。

        ## 为什么"写"放在服务层却不出现在 DataProvider 里

        与项目 / 任务同一纪律：`DataProvider` 只读，写走命令层
        （`app/infrastructure/commands.py`）。`severity` 传**界面显示值**，
        显示值 → 代号的换算在命令层完成（同一张翻译表，翻译只此一份）。

        ## 界面不做任何业务判定

        项目是否存在、是否已归档、严重程度是否合法，最终都由 Go Core
        单点校验；这里只负责把表单值原样递过去，把结果原样带回来。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().create_vuln(
            project_name=project_name,
            title=title,
            severity=severity,
            vuln_type=vuln_type,
            cve_id=cve_id,
            affected_asset=affected_asset,
            description=description,
        )

    def update(
        self,
        *,
        vuln_id: str,
        title: str,
        severity: str,
        vuln_type: str = "",
        cve_id: str = "",
        affected_asset: str = "",
        description: str = "",
    ) -> Any:
        """编辑漏洞的**基本信息**（漏洞详情页「编辑」按钮走的就是这里）。

        ## ⚠️ 这里没有 status 参数，是**故意**的

        状态改不了 —— 它只能走 `transition()`（带流转表校验与证据门槛）。
        给编辑留一个状态参数，等于给证据门槛开后门：先编辑成「已确认」、
        再补证据，那道"转待确认必须原始请求 + 响应两样都齐"的要求就白设了。
        核心侧的 `UpdateVulnRequest` 里也**结构上没有** status 字段，
        两边同一意图 —— 不是"界面不做"，是"根本传不进去"。

        ## 项目也不在可改范围

        漏洞不换项目（换项目会打断审计链上"这条漏洞属于哪个项目"的归属）。

        `severity` 传**界面显示值**，显示值 → 代号的换算在命令层完成；
        最终合法性由 Go Core 单点校验，界面不做业务判定。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().update_vuln(
            vuln_id=vuln_id,
            title=title,
            severity=severity,
            vuln_type=vuln_type,
            cve_id=cve_id,
            affected_asset=affected_asset,
            description=description,
        )

    def transition(
        self,
        *,
        vuln_id: str,
        to_status: str,
        note: str = "",
        raw_request: str = "",
        raw_response: str = "",
    ) -> Any:
        """漏洞状态流转（详情页「变更状态」与列表「标记为误报」走的就是这里）。

        与 `create` 同一纪律：写走命令层（`DataProvider` 只读），
        `to_status` 传**界面显示值**，显示值 → 代号的换算在命令层完成。

        ## 界面不判断"这一步合不合法"

        哪些状态能转过去由**核心**给（详情取数的 `allowed_next`），
        合不合法也由核心单点判定（`vulnerability.Validate`）——
        界面只负责把选中的状态原样递过去、把结果原样带回来。
        本方法因此**不做**任何流转规则判断，免得规则在两处各有一份。
        """
        from ..infrastructure import commands as command_layer

        return command_layer.current().transition_vuln(
            vuln_id=vuln_id,
            to_status=to_status,
            note=note,
            raw_request=raw_request,
            raw_response=raw_response,
        )

    # ⚠️ `verify_rows`（「漏洞验证」页签的行）已随该页签撤掉（2026-09-20 所有者
    # 裁定）—— 它转调的 `vuln_verify_rows` 在 `ApiProvider` 里从来没实现过。
    # 不新增数据表与接口。
