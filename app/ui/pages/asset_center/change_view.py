"""资产中心 · 资产变化视图。"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.assets import CHANGE_TYPE_TONE, CHANGE_TYPES
from ...theme import tokens

_CHANGE_ICON = {
    "首次发现": "plus",
    "属性变化": "edit",
    "端口变化": "scan",
    "状态变化": "activity",
    "已下线": "x-circle",
}


class AssetChangeView(TablePage):
    """资产变化。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("asset", "资产"),
        ("type", "变化类型"),
        ("before", "变化前"),
        ("after", "变化后"),
        ("source", "来源任务"),
        ("time", "变化时间"),
    ]
    EXPORT_TITLE = "资产变化记录"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        changes = services.asset.changes()

        counts: dict[str, int] = {}
        for row in changes:
            counts[row["type"]] = counts.get(row["type"], 0) + 1
        specs = [
            {"label": "变化总数", "value": str(len(changes)), "icon": "activity",
             "tone": "primary"},
            {"label": "首次发现", "value": str(counts.get("首次发现", 0)), "icon": "plus",
             "tone": "success"},
            # 属性变化还没有产生来源（第一批资产没有服务名/指纹等可对比的属性），
            # 显示「—」（无从查起）而不是 0 —— "0"会被读成"查过了、真的没有"。
            {"label": "属性变化", "value": "—", "icon": "edit",
             "tone": "info"},
            {"label": "状态变化", "value": str(counts.get("状态变化", 0)), "icon": "refresh",
             "tone": "warning"},
        ]

        export_btn = SecondaryButton("导出变化记录", icon="download")
        super().__init__(
            self._columns(),
            stat_specs=specs,
            placeholder="搜索资产名称、变化内容...",
            search_width=250,
            filters=[("type", ["全部类型", *CHANGE_TYPES])],
            buttons=[export_btn],
            row_height=52,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(
            lambda _row, action: self._notify(f"「{action}」：该功能尚未实现")
        )
        # 导出**当前筛选出的全部变化记录**（本页没有勾选框）。
        # 流程全在共用件里：弹另存为 → 组装 → 写盘 → 三种结果分开报。
        export_btn.clicked.connect(lambda: self.export_filtered(self._notify))
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("asset", "资产", kind="icon_text", stretch=True),
            Column("type", "变化类型", kind="badge", width=110),
            Column("before", "变化前", kind="muted", width=230),
            Column("after", "变化后", kind="muted", width=230),
            Column("source", "来源任务", kind="muted", width=140),
            Column("time", "变化时间", kind="muted", width=152),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义（资产变化批次起后端已接）：核心已连时，空列表是**真实状态**
        # （还没发生过变化），不再是「功能未完成开发」。
        # 与资产台账同一写法：核心未连时保持默认占位。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有资产变化",
                "扫描产出资产后，新增 / 消失 / 属性变化的记录会出现在这里。",
            )
        rows = services.asset.changes(
            keyword=self.search_text(),
            type=self.filter_value("type"),
        )
        self.set_rows([{
            "asset": {
                "text": row["asset"],
                "icon": _CHANGE_ICON.get(row["type"], "activity"),
                "color": tokens.tone(CHANGE_TYPE_TONE.get(row["type"], "neutral"))[0],
            },
            "type": make_badge_spec(
                row["type"], CHANGE_TYPE_TONE.get(row["type"], "neutral")
            ),
            "before": row["before"],
            "after": row["after"],
            "source": row["source"],
            "time": row["time"],
        } for row in rows])

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
