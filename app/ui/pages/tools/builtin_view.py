"""工具与集成 · 内置工具视图。

## 这一页显示什么

**平台**编译进 Go 核心的能力清单（`core/internal/tools` 的登记表）——
回答"平台自带哪些探测能力、哪些风险高、哪些会扫全端口"，
**不是**"你机器上装了什么"（那看隔壁「外部工具」页）。

## ⚠️ 与外部工具的根本区别（改这一页之前先读）

内置工具是核心里的**静态表**：不落库、不可增删、不可改路径。因此它**根本没有**
版本 / 安装路径 / 启用状态 / 调用次数 / 最近调用这些属性 —— 那些是"装在你机器上的
东西"才有的。2026-09-20 接真时按"**核心给得出什么就显示什么**"重排了列，
并**删掉了两样永远筛不出结果的东西**：

  · **状态筛选**（正常 / 版本过旧 / 未安装 / 已禁用）—— 内置工具不存在这些状态，
    留着它等于给使用者一个永远筛不出结果的下拉；
  · **批量操作按钮**（批量检查状态与版本 / 批量启用 / 批量禁用）—— 同上，全是空头。

删而不是留着：留一个点了没反应的入口，比没有这个入口更糟。

## 取数时机

**构造期一律不取数**，一律 `on_enter()` 懒加载。理由不只是省一次白查：
`snapshot_ui` 的基线记录**构造期的取数轨迹**，构造期打 RPC 会让它报"轨迹不一致"，
你就得重录基线、并丢掉"这次改动没影响别处"的证据。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QWidget

from ...widgets.badge import make_badge_spec
from ...components.dialog import InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.tools import RISK_TONE
from ...theme import tokens

#: 核心的风险等级代号 → 徽标色。**唯一出处已移到 `specs/tools.py` 的 `RISK_TONE`**
#: （2026-09-28：技能中心的「风险级别」列要用同一份 —— 技能的风险级别本就是从
#: 绑定工具派生的，两边各写一份会分叉）。这里只做一次导入，不再留副本。
_RISK_TONE = RISK_TONE


class BuiltinToolsView(TablePage):
    """内置工具：SagePT 自带（编译进核心）的探测能力。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    #: ⚠️ 只有核心**真给得出**的字段才在这里 —— 内置工具没有版本 / 安装路径 /
    #: 启用状态 / 调用次数（它是编译进程序的），编不出数据就不列。
    EXPORT_COLUMNS = [
        ("name", "工具名称"),
        ("kind", "类别"),
        ("risk", "风险级别"),
        ("full_ports", "全端口"),
        ("usage", "说明"),
    ]
    EXPORT_TITLE = "内置工具登记"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        super().__init__(
            self._columns(),
            # 统计卡构造期不给：数字要等 on_enter 取到真数据才填。
            # 传 None 而不是一排 0 ——「0 个工具」是个**结论**（"查过了，一个都没有"），
            # 而构造期其实还没查过。
            stat_specs=None,
            placeholder="搜索工具名称、类别、说明...",
            search_width=240,
            # ⚠️ 只有「类别」一个筛选：内置工具没有"状态"可筛（见文件头）。
            filters=[("kind", ["全部类别", *services.tool.builtin_kinds()])],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "工具名称", kind="icon_text", stretch=True),
            Column("kind", "类别", kind="muted", width=132),
            Column("risk", "风险级别", kind="badge", width=108),
            Column("full_ports", "全端口", kind="text", width=88, align="center"),
            Column("usage", "说明", kind="muted", stretch=True),
            Column("actions", "操作", kind="actions", width=88, actions=["详情"]),
        ]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        """进页面才取数（构造期一律不取，见文件头）。"""
        self.refresh()

    def refresh(self) -> None:
        # 空态语义：**后端已接**时，空列表只可能是"筛没了"（内置能力是固定的，
        # 不会因为筛选而增减），所以换一句说清"换条件试试"；
        # **掉线时保持默认占位**「功能未完成开发」—— 那时后端确实没接上，
        # 那句占位是实话，不能改。
        # ⚠️ 必须写在 `BACKEND_READY` 判断里，且读的是**实时值**
        # （`backend_state.BACKEND_READY`，不是导入时复制的副本）——
        # `audit_ui.py` 有一条断言盯着"未完成提示文案全仓统一"，写错了会红。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "没有符合条件的内置工具",
                "换一个关键词或类别试试。平台内置的能力是固定的，不会因为筛选而增减。",
            )

        rows = services.tool.builtin(
            keyword=self.search_text(),
            kind=self.filter_value("kind"),
        )
        self.set_stats(self._stat_specs(rows))
        self.set_rows([{
            "name": {
                "text": row["name"],
                # 这一页全是内置能力，图标统一 cpu（不再按 builtin 真假分图标 ——
                # 那套分支是"内置 / 外部混在一页"时代的遗留，现在这一页没有外部的行）
                "icon": "cpu",
                "color": tokens.PALETTE["primary"],
            },
            "kind": row["kind"],
            "risk": make_badge_spec(
                row["risk"], _RISK_TONE.get(row["risk_code"], "neutral")
            ),
            # 「全端口」是**是非题**，不是"有没有数据" —— 所以给"是 / 否"，
            # 不给「—」（「—」在这一页专门表示"核心给不出这个字段"）。
            "full_ports": "是" if row["full_ports"] else "否",
            "usage": row["usage"],
            "actions": ["详情"],
            "_row": row,
        } for row in rows])

    @staticmethod
    def _stat_specs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """统计卡。

        取数失败或还没取到时返回空列表 → `set_stats` 会把卡片撤掉，
        **不显示一排 0**（`0 个工具` 是个结论，而那时其实没查过）。
        """
        if not rows:
            return []
        kinds = {row["kind_code"] for row in rows}
        risky = sum(1 for row in rows if row["risk_code"] in ("high", "destructive"))
        full = sum(1 for row in rows if row["full_ports"])
        return [
            {"label": "工具总数", "value": str(len(rows)),
             "icon": "wrench", "tone": "primary"},
            {"label": "能力类别", "value": str(len(kinds)),
             "icon": "layers", "tone": "info"},
            {"label": "高风险动作", "value": str(risky),
             "icon": "alert-triangle", "tone": "warning"},
            {"label": "全端口动作", "value": str(full),
             "icon": "target", "tone": "warning"},
        ]

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if action == "详情":
            self._show_detail(row)

    def _show_detail(self, row: dict) -> None:
        dialog = InfoDialog(
            row["name"],
            [
                ("工具编号", row["id"]),
                ("类别", row["kind"]),
                ("风险级别", row["risk"]),
                ("全端口", "是 —— 会扫 1-65535 全部端口" if row["full_ports"] else "否"),
                ("这个能力做什么", row["description"]),
                ("它对目标做什么", row["usage"]),
            ],
            subtitle="内置工具信息",
            # ⚠️ 这张表**只列核心真有的字段**。版本 / 安装路径 / 调用次数 / 最近调用
            # 一律不列 —— 内置工具是编译进核心的，它没有这些属性。
            # 列一个永远是「—」的字段，只会让人以为"数据还没取到"。
            description="内置工具由 Go Core 统一登记与调度；"
                        "GUI 只展示，不直接调用任何工具。",
            parent=self.window_ref,
        )
        dialog.exec()
