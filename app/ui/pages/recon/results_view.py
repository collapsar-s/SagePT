"""信息探测 · 发现结果视图。"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.recon import (
    RESULT_STATE_TONE,
    RESULT_TYPE_ICON,
    RESULT_TYPES,
)
from ...theme import tokens

#: 待确认的行才有复核动作；已复核的发现结论不能在本界面改判（核心单点强制）
PENDING_STATE = "待确认"


class ReconResultsView(TablePage):
    """发现结果：探测产出，标准化后进入资产中心。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        super().__init__(
            self._columns(),
            placeholder="搜索结果值、来源目标、来源任务...",
            search_width=250,
            filters=[
                ("type", ["全部类型", *RESULT_TYPES]),
                ("state", ["全部状态", "已入库", "待确认", "已忽略"]),
            ],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._open_source_task)
        self.actionTriggered.connect(self._on_action)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("value", "结果", kind="icon_text", stretch=True),
            Column("type", "类型", kind="muted", width=110),
            Column("source", "来源目标", kind="muted", width=160),
            Column("task", "来源任务", kind="muted", width=150),
            Column("asset", "关联资产", kind="muted", width=150),
            Column("state", "入库状态", kind="badge", width=104),
            Column("found", "发现时间", kind="muted", width=152),
            Column("actions", "操作", kind="actions", width=170,
                   actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：核心已连时，空列表是**真实状态**（还没扫出东西），
        # 不是「功能未完成开发」（发现结果早已接真数据）。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有发现结果",
                "执行一次探测任务后，扫到的子域名 / 端点 / 目录会记到这里。",
            )
        # 统计卡与列表同一口径的新鲜度：每次刷新都重算，不留在页面打开那一刻
        results = services.recon.results(
            keyword=self.search_text(),
            type=self.filter_value("type"),
            state=self.filter_value("state"),
        )
        counts: dict[str, int] = {}
        for row in results:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        # 统计卡看的是**全部**结果，不看当前筛选 —— 数字是"一共有多少"
        all_rows = services.recon.results()
        all_counts: dict[str, int] = {}
        for row in all_rows:
            all_counts[row["state"]] = all_counts.get(row["state"], 0) + 1
        self.set_stats([
            {"label": "结果总数", "value": str(len(all_rows)), "icon": "layers",
             "tone": "primary"},
            {"label": "已入库", "value": str(all_counts.get("已入库", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "待确认", "value": str(all_counts.get("待确认", 0)), "icon": "help",
             "tone": "warning"},
            {"label": "已忽略", "value": str(all_counts.get("已忽略", 0)), "icon": "x-circle",
             "tone": "neutral"},
        ])

        self.set_rows([{
            "value": {
                "text": row["value"],
                "icon": RESULT_TYPE_ICON.get(row["type"], "layers"),
                "color": tokens.PALETTE["primary"],
            },
            "type": row["type"],
            "source": row["source"],
            "task": row["task"],
            "asset": row["asset"],
            "state": make_badge_spec(
                row["state"], RESULT_STATE_TONE.get(row["state"], "neutral")
            ),
            "found": row["found"],
            # 待确认的行给复核按钮；已复核的只剩查看类动作（结论不能在本界面改判）
            "actions": (["确认入库", "忽略"] if row["state"] == PENDING_STATE
                        else (["查看资产", "更多"] if row.get("asset_id")
                              else ["详情", "更多"])),
            "_id": row["id"],
            "_value": row["value"],
            "_state": row["state"],
            "_task_id": row["task_id"],
            "_asset_id": row.get("asset_id", ""),
        } for row in results])

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        value = row.get("_value", "")
        if action == "确认入库":
            self._review(row, "确认入库")
            return
        if action == "忽略":
            self._review(row, "忽略")
            return
        if action == "查看资产":
            self._open_asset(index)
            return
        if action == "详情":
            self._open_source_task(index)
            return
        self._show_more_menu(row, value, index, action)

    def _review(self, row: dict, action: str) -> None:
        result = services.recon.review_finding(
            finding_id=row.get("_id", ""), action=action
        )
        self._notify(result.message)
        if result.ok:
            self.refresh()

    def _show_more_menu(self, row: dict, value: str, index: int, action: str) -> None:
        menu = QMenu(self)
        if row.get("_asset_id"):
            menu.addAction("查看关联资产", lambda: self._open_asset_row(row))
        menu.addAction("查看来源任务", lambda: self._open_task(row.get("_task_id", "")))
        menu.addAction("复制结果值", lambda: self._copy(value))
        if row.get("_state") == PENDING_STATE:
            menu.addSeparator()
            menu.addAction("忽略此结果", lambda: self._review(row, "忽略"))
        menu.exec(self.table.action_menu_pos(index, action))

    def _open_asset(self, index: int) -> None:
        self._open_asset_row(self.row(index))

    def _open_asset_row(self, row: dict) -> None:
        """跳资产中心并打开该资产的详情 —— 发现与资产是同一条事实的两面。"""
        asset_id = row.get("_asset_id", "")
        router = getattr(self.window_ref, "router", None)
        if asset_id and router is not None and router.navigate("asset_center"):
            router.page("asset_center").open_asset(asset_id)
            return
        self._notify("关联资产详情：该功能尚未实现")

    def _open_source_task(self, index: int) -> None:
        self._open_task(self.row(index).get("_task_id", ""))

    def _open_task(self, task_id: str) -> None:
        """跳任务中心的详情页 —— 来源任务的人话标题点到底下是真任务。"""
        router = getattr(self.window_ref, "router", None)
        if task_id and router is not None and router.navigate("task_center"):
            router.page("task_center").open_task(task_id)
            return
        self._notify("来源任务详情：该功能尚未实现")

    def _copy(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self._notify(f"已复制「{text}」")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
