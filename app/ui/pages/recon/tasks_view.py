"""信息探测 · 探测任务视图。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....services.session import ALL_PROJECTS
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.recon import RECON_TYPES, TASK_STATUS_TONE, TYPE_ICON
from ...theme import tokens

#: 任务状态 → 语义色名（运行时求值，勿在模块级固化）。
#: 词表与任务中心同源（「运行中」，specs/tasks.py），不用探测页旧稿的「进行中」。
_STATUS_TONE_KEY = {
    "运行中": "primary",
    "已完成": "success",
    "失败": "danger",
    "等待中": "warning",
}


def status_color(status: str) -> str:
    return tokens.tone(_STATUS_TONE_KEY.get(status, "primary"))[0]


class ReconTasksView(TablePage):
    """探测任务列表。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("name", "任务名称"),
        ("target", "目标"),
        ("type", "探测类型"),
        ("status", "状态"),
        ("started", "开始时间"),
        ("cost", "耗时"),
    ]
    EXPORT_TITLE = "探测任务"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        super().__init__(
            self._columns(),
            placeholder="搜索任务名称、目标、编号...",
            search_width=250,
            filters=[
                ("status", ["全部状态", "等待中", "运行中", "已完成", "失败"]),
                ("project", [ALL_PROJECTS, *services.recon.projects()]),
                ("type", ["全部类型", *RECON_TYPES]),
            ],
            buttons=[batch_btn],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))
        # 项目筛选跟随当前项目（初始对齐一次 + 订阅切换后同步）。
        self.track_current_project(services.recon.projects)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "任务名称", kind="icon_text", stretch=True),
            Column("target", "目标", kind="muted", width=170),
            Column("type", "探测类型", kind="muted", width=120),
            Column("status", "状态", kind="badge", width=96),
            Column("started", "开始时间", kind="muted", width=152),
            Column("cost", "耗时", kind="muted", width=96),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：核心已连时，空列表是**真实状态**（还没发起过探测），
        # 不是「功能未完成开发」（探测能力七种早已落地，说没做是假话）。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有探测任务",
                "点右上角「新建探测任务」发起一次。",
            )
        # 统计卡与**列表同一口径**：两者都按同一个「项目」筛选值取数
        # （不跟的话会出现"卡片说 N 条、下面列表 0 条"的自相矛盾）。
        # 每次刷新都重算，不留在页面打开那一刻。
        self.set_stats(services.recon.stats(project=self.filter_value("project")))
        rows = services.recon.tasks(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            project=self.filter_value("project"),
            type=self.filter_value("type"),
        )
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": TYPE_ICON.get(row["type"], "radar"),
                "color": status_color(row["status"]),
            },
            "target": row["target"],
            "type": row["type"],
            "status": make_badge_spec(
                row["status"], TASK_STATUS_TONE.get(row["status"], "neutral")
            ),
            "started": row["started"],
            "cost": row["cost"],
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["name"],
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        self._open_task(self.row(index).get("_id", ""))

    def _open_task(self, task_id: str) -> None:
        """跳任务中心看详情 —— 探测任务与任务中心同源，详情只有一份真的。"""
        router = getattr(self.window_ref, "router", None)
        if task_id and router is not None and router.navigate("task_center"):
            router.page("task_center").open_task(task_id)
            return
        self._notify("探测任务详情：该功能尚未实现")

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        task_id = row.get("_id", "")
        if action == "详情":
            self._open_task(task_id)
            return
        name = row.get("_name", "")
        menu = QMenu(self)
        menu.addAction("查看结果", lambda: self._open_task(task_id))
        menu.addAction("重新执行", lambda: self._rerun(task_id, name))
        menu.addSeparator()
        menu.addAction("取消任务", lambda: self._cancel(task_id, name))
        menu.exec(self.table.action_menu_pos(index, action))

    def _cancel(self, task_id: str, name: str) -> None:
        # 合法性由后台状态机单点判定：取消已完成的任务会被核心拒绝并原样提示
        result = services.task.control(task_id=task_id, action="取消")
        self._notify(result.message or f"已取消「{name}」")
        if result.ok:
            self.refresh()

    def _rerun(self, task_id: str, name: str) -> None:
        result = services.task.control(task_id=task_id, action="重新执行")
        self._notify(result.message or f"已重新执行「{name}」")
        if result.ok:
            self.refresh()

    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("批量重试")
        menu.addAction("批量导出结果")
        menu.addSeparator()
        menu.addAction("批量取消")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is not None:
            self._on_batch_action(chosen.text())

    def _on_batch_action(self, action: str) -> None:
        """批量菜单的编排（与"弹菜单"分开 —— 菜单是模态的，离屏环境里点不掉）。"""
        if action == "批量导出结果":
            # 本页**没有勾选框**，导的是**当前筛选出的这一批**。
            self.export_filtered(self._notify)
            return
        self._notify("批量操作：该功能尚未实现")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
