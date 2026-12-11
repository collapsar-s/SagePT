"""任务中心 · 任务列表。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtWidgets import QAbstractItemView, QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....services.session import ALL_PROJECTS
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.tasks import (
    SOURCE_ICON,
    STATUS_TONE,
    TASK_SOURCE_FILTERS,
    TASK_TYPES,
    TYPE_ICON,
    available_actions,
)
from ...theme import tokens

#: 进度条颜色随状态变化
_PROGRESS_TONE = {
    "已完成": "success",
    "运行中": "primary",
    "失败": "danger",
    "已取消": "neutral",
    "已暂停": "warning",
    "等待中": "warning",
    "已中断": "danger",
}


class TaskListView(TablePage):
    """任务列表：所有异步执行的统一入口。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("name", "任务名称"),
        ("source", "来源"),
        ("type", "类型"),
        ("project", "所属项目"),
        ("status", "状态"),
        ("progress", "进度"),
        ("started", "开始时间"),
        ("cost", "耗时"),
    ]
    EXPORT_TITLE = "任务记录"

    openRequested = pyqtSignal(str)
    #: 单个控制动作（task_id, 动作显示名）；编排（确认 / 刷新）在页面层
    controlRequested = pyqtSignal(str, str)
    #: 批量控制（动作显示名）
    batchRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        #: 上次刷新拿到的任务行（id → 行），供详情页判断状态用（★ 2026-10-26）
        self._rows_by_id: dict[str, dict] = {}
        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        super().__init__(
            self._columns(),
            placeholder="搜索任务名称、编号、执行器...",
            search_width=220,
            filters=[
                # ⚠️ 「已暂停」**不在筛选项里**（★ 2026-10-26）：暂停入口已于 10-25 撤除，
                #    后台没有任何路径再写入 paused（历史行启动即收成「已中断」）——
                #    摆一个永远筛不出结果的选项，就是本项目最忌的假入口。
                ("status", ["全部状态", "运行中", "等待中", "已完成", "失败", "已取消", "已中断"]),
                ("source", ["全部来源", *TASK_SOURCE_FILTERS]),
                ("type", ["全部类型", *TASK_TYPES]),
                ("project", [ALL_PROJECTS, *services.task.projects()]),
            ],
            buttons=[batch_btn],
            row_height=50,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))

        # 批量取消 / 批量重试需要一次选多行。只对任务列表放开，不动全局默认单选。
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # 项目筛选跟随当前项目（初始对齐一次 + 订阅切换后同步）。
        self.track_current_project(services.task.projects)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "任务名称", kind="icon_text", stretch=True),
            Column("source", "来源", kind="muted", width=110),
            Column("type", "类型", kind="muted", width=110),
            Column("project", "所属项目", kind="muted", width=150),
            Column("status", "状态", kind="badge", width=96),
            Column("progress", "进度", kind="progress", width=150),
            Column("started", "开始时间", kind="muted", width=152),
            Column("cost", "耗时", kind="muted", width=92),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def status_of(self, task_id: str) -> str:
        """某条任务**上次刷新时**的状态（查不到返回空串）。

        详情页用它决定"继续跟随"还是"整页重载"（★ 2026-10-26「实时输出」批）：
        任务跑着的时候整页重载会把滚动位置和页签挪走，人正看日志却跳回"概览"。
        查不到（比如被当前筛选筛掉、或核心刚断）→ 返回空串，调用方走重载兜底。
        """
        row = self._rows_by_id.get(task_id)
        return str(row.get("status", "")) if row else ""

    def refresh(self) -> None:
        # 空态语义：核心已连时，空列表是**真实状态**（还没建过任务），
        # 不是「功能未完成开发」。任务中心没有"新建"按钮 ——
        # 任务从信息探测 / 项目详情发起，所以文案要指对地方。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有任务",
                "在「信息探测」里新建探测任务、在项目详情里发起扫描，"
                "或建一条「计划任务」让核心到点自动发 —— 产生的执行都会汇到这里。",
            )
        # 统计卡与**列表同一口径**（同一个「项目」筛选值）：不跟的话会出现
        # "卡片说 N 条、下面列表 0 条"的自相矛盾（口径判据只此一处）。
        self.set_stats(services.task.stats(project=self.filter_value("project")))
        rows = services.task.tasks(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            source=self.filter_value("source"),
            type=self.filter_value("type"),
            project=self.filter_value("project"),
        )
        # ★ 2026-10-26「实时输出」批：详情页跟随要判断"这条任务还在跑吗"，
        # 直接用这里**已经刷到的**行，不再额外发一次请求。
        # 查不到 = 被当前筛选筛掉了 → 调用方退回整页重载（那是最稳的兜底）。
        self._rows_by_id = {row["id"]: row for row in rows}
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": TYPE_ICON.get(row["type"], "tasks"),
                "color": tokens.tone(
                    STATUS_TONE.get(row["status"], "neutral"))[0],
            },
            "source": row["source"],
            "type": row["type"],
            "project": row["project"],
            "status": make_badge_spec(
                row["status"], STATUS_TONE.get(row["status"], "neutral")
            ),
            "progress": {
                "value": row["progress"],
                "tone": _PROGRESS_TONE.get(row["status"], "primary"),
            },
            "started": row["started"],
            "cost": row["cost"],
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["name"],
            # 行菜单要按状态给「取消 / 重试…」；badge 列是渲染字典，另存原文
            "_status": row["status"],
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        task_id = self.row(index).get("_id")
        if task_id:
            self.openRequested.emit(task_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "详情" and row.get("_id"):
            self.openRequested.emit(row["_id"])
            return
        # 控制动作与后台状态机同一张表（specs 里镜像），当前状态不允许的不出现
        status = row.get("_status", "")
        menu = QMenu(self)
        for item in available_actions(status):
            menu.addAction(item)
        if menu.actions():
            menu.addSeparator()
        menu.addAction("查看执行日志")
        menu.addAction("查看输出结果")
        menu.addSeparator()
        menu.addAction("复制任务参数")
        chosen = menu.exec(self.table.action_menu_pos(index, action))
        if chosen is None:
            return
        text = chosen.text()
        task_id = row.get("_id", "")
        if text in available_actions(status) and task_id:
            self.controlRequested.emit(task_id, text)
        else:
            self._notify(f"「{text}」：该功能尚未实现")

    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("批量重试")
        menu.addAction("批量取消")
        menu.addSeparator()
        menu.addAction("批量导出结果")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is None:
            return
        self._on_batch_action(chosen.text())

    def _on_batch_action(self, action: str) -> None:
        """批量菜单的编排（与"弹菜单"分开 —— 菜单是模态的，离屏环境里点不掉）。"""
        if action == "批量取消":
            self.batchRequested.emit("取消")
        elif action == "批量重试":
            self.batchRequested.emit("重试")
        elif action == "批量导出结果":
            # 本页**没有勾选框**（行选中只供批量控制用），导的是
            # **当前筛选出的这一批**。
            self.export_filtered(self._notify)
        else:
            self._notify(f"{action}：该功能尚未实现")

    def selected_task_ids(self) -> list[str]:
        """当前勾选（选中）的任务 id 列表，供批量控制用。"""
        selection = self.table.selectionModel()
        if selection is None:
            return []
        ids = []
        for model_index in selection.selectedRows():
            tid = self.row(model_index.row()).get("_id")
            if tid and tid not in ids:
                ids.append(tid)
        return ids

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
