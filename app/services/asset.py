"""资产中心抽屉 —— 资产台账、关系、变化、详情。

对应设计方案 §3.8 的「安全项目 · 资产中心」一行：
页面代码 `app/ui/pages/asset_center/`，主要 Core 模块 `asset/`。

## 资产在平台里的位置

信息探测的产出**标准化后**进入资产中心（发现结果 → 资产台账），
漏洞再挂在资产之下。所以资产中心是"探测"与"风险"之间的中转层。

## 只提供界面用得上的方法

`DataProvider.asset(asset_id)`（取单个资产的摘要）界面层没有调用者 ——
详情页用的是 `detail()`。因此本抽屉**不提供**它。

## ✅ 关系链（`relations`）已于 2026-10-08 落地 —— 这一段是它的来龙去脉

它有过一段"撤掉又加回来"的历史，值得记清楚：

1. **2026-09-21 撤掉**：它原先转发 `DataProvider.asset_relations()`，而那个方法
   **在真实数据源里从来没有实现过**（`ApiProvider` 未覆盖 → 走兜底恒返回 `[]`），
   界面上表现为一个**永远空白的页签**。按"**没实现的方法不声明**"这条既有约定
   （同 `VerifyBatch`），声明与转发一并删除，「资产关系」页签改为如实显示
   「功能未完成开发」。
2. **2026-10-08 加回来**：**连实现一起**（迁移 `0030` 建关系表 + 核心
   `ListAssetRelations` + 本抽屉 + 页签改造）。当年那句"阻塞点在资产节点还没被采集"
   —— 域名 / IP / URL / 技术指纹（10-02）、证书 / 服务（10-08）**都补齐了**，
   所以「域名 → IP → 端口 → 服务」这条主干技术上可做。

⚠️ 别只把声明加回来：这条链路上任何一环缺了，界面就会退回"永远空白的页签"。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class AssetService(Service):
    """资产中心抽屉。"""

    def stats(self, project: str = "") -> list[dict[str, Any]]:
        """台账页顶部的统计卡（资产总数 / 活跃资产 / 新增资产 / 高风险资产）。

        `project` 传**项目名**（界面筛选下拉的显示值）；空 / 「全部…」前缀
        = 全平台口径。列表页必须把与列表**同一个筛选值**传进来 ——
        两边口径不一致就会出现"卡片说 N 条、下面列表 0 条"的自相矛盾。
        """
        return self.provider.asset_stats(project=project)

    def assets(
        self,
        *,
        keyword: str = "",
        type: str = "",
        project: str = "",
        status: str = "",
        risk: str = "",
    ) -> list[dict[str, Any]]:
        """资产台账列表。筛选参数是长期契约，接入后直接变成后端查询条件。"""
        return self.provider.assets(
            keyword=keyword, type=type, project=project, status=status, risk=risk
        )

    def projects(self) -> list[str]:
        """「所属项目」筛选下拉的选项来源。"""
        return self.provider.asset_projects()

    def detail(self, asset_id: str) -> dict[str, Any] | None:
        """资产详情：概览 / 端口与服务 / 关联漏洞 / 变化记录 四块的数据。"""
        return self.provider.asset_detail(asset_id)

    def changes(self, *, keyword: str = "", type: str = "") -> list[dict[str, Any]]:
        """资产变化记录（首次发现 / 属性变化 / 端口变化 / 状态变化）。"""
        return self.provider.asset_changes(keyword=keyword, type=type)

    def relations(self, *, project: str = "") -> dict[str, Any]:
        """资产关系链（域名 → IP → 端口 → 服务 等）。

        ⚠️ 返回 `{"relations": [...], "total": int}` —— **不是列表**：
        服务端最多给 500 条，而总数要如实透出（页面据此写
        「共 N 条，本页显示 M 条」）。别照 `changes()` 的形状改。
        """
        return self.provider.asset_relations(project=project)
