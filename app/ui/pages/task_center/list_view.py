"""任务中心 · 任务列表。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QAbstractItemView, QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.rpc.mapping import task_authorization_short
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
    "结果待确认": "warning",
    "失败": "danger",
    "已取消": "neutral",
    "已暂停": "warning",
    "等待中": "warning",
    "已中断": "danger",
}


class TaskListView(TablePage):
    """任务列表：所有异步执行的统一入口。"""

    #: 默认隐藏的低优先级列（可在「列设置」里重新打开）
    DEFAULT_HIDDEN_COLUMNS = ("attempt", "cost")
    #: 支撑行识别与操作的列不允许隐藏
    LOCKED_COLUMNS = ("name", "actions")

    #: 导出列（见 `TablePage.export_spec`）：保留完整字段（含列表默认隐藏的
    #: 尝试/耗时，以及完整的开始时间与授权文案），不跟随合并列的短文案。
    EXPORT_COLUMNS = [
        ("name", "任务名称"),
        ("attempt", "尝试"),
        ("source", "来源"),
        ("type", "类型"),
        ("project", "所属项目"),
        ("status", "状态"),
        ("auth_full", "授权/审批"),
        ("progress", "进度"),
        ("started", "开始时间"),
        ("cost", "耗时"),
    ]
    EXPORT_TITLE = "任务记录"

    openRequested = pyqtSignal(str)
    openWithTabRequested = pyqtSignal(str, str)
    #: 单个控制动作（task_id, 动作显示名）；编排（确认 / 刷新）在页面层
    controlRequested = pyqtSignal(str, str)
    #: 批量控制（动作显示名）
    batchRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        #: 上次刷新拿到的任务行（id → 行），供详情页判断状态用（★ 2026-10-26）
        self._rows_by_id: dict[str, dict] = {}
        #: 服务端 keyset 游标：第 N 页从哪个位置继续。筛选或页长变化后只保留
        #: 第一页；跳到尚未访问的页时顺序补齐前一页游标，不能拿 page×size 猜。
        self._cursors: dict[int, str] = {1: ""}
        self._filter_signature: tuple[object, ...] | None = None
        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        column_btn = SecondaryButton("列设置", icon="sliders")
        super().__init__(
            self._columns(),
            placeholder="搜索任务编号、目标、工具...",
            search_width=220,
            filters=[
                # ⚠️ 「已暂停」**不在筛选项里**（★ 2026-10-26）：暂停入口已于 10-25 撤除，
                #    后台没有任何路径再写入 paused（历史行启动即收成「已中断」）——
                #    摆一个永远筛不出结果的选项，就是本项目最忌的假入口。
                ("status", ["全部状态", "运行中", "等待中", "结果待确认", "已完成", "失败", "已取消", "已中断"]),
                ("source", ["全部来源", *TASK_SOURCE_FILTERS]),
                ("type", ["全部类型", *TASK_TYPES]),
            ],
            buttons=[column_btn, batch_btn],
            row_height=50,
            server_paginated=True,
            parent=parent,
        )
        self._hidden_columns: set[str] = set(self.DEFAULT_HIDDEN_COLUMNS)
        self._apply_column_visibility()
        self.filterChanged.connect(self.refresh)
        self.pageRequested.connect(self._load_page)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))
        column_btn.clicked.connect(lambda: self._show_column_menu(column_btn))

        # 批量取消 / 批量重试需要一次选多行。只对任务列表放开，不动全局默认单选。
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "任务名称", kind="icon_text", stretch=True, min_width=180),
            Column("attempt", "尝试", kind="muted", width=78),
            Column("source_type", "来源/类型", kind="muted", width=136),
            Column("project", "所属项目", kind="muted", width=140),
            Column("status", "状态", kind="badge", width=104),
            Column("authorization", "授权/审批", kind="badge", width=100),
            Column("progress", "进度", kind="progress", width=120),
            Column("started_short", "开始时间", kind="muted", width=112,
                   tooltip_key="started"),
            Column("cost", "耗时", kind="muted", width=92),
            Column("actions", "操作", kind="actions", width=100, actions=["详情", "更多"]),
        ]

    def _apply_column_visibility(self) -> None:
        for col in type(self)._columns():
            if col.key in self.LOCKED_COLUMNS:
                self.table.set_column_visible(col.key, True)
                continue
            self.table.set_column_visible(
                col.key, col.key not in self._hidden_columns
            )

    def visible_column_keys(self) -> list[str]:
        return [
            col.key for col in type(self)._columns()
            if self.table.is_column_visible(col.key)
        ]

    def set_column_visible(self, key: str, visible: bool) -> bool:
        keys = {col.key for col in type(self)._columns()}
        if key not in keys or key in self.LOCKED_COLUMNS:
            return False
        if visible:
            self._hidden_columns.discard(key)
        else:
            self._hidden_columns.add(key)
        return self.table.set_column_visible(key, visible)

    def reset_column_display(self) -> None:
        self._hidden_columns = set(self.DEFAULT_HIDDEN_COLUMNS)
        self._apply_column_visibility()

    def reset_column_widths(self) -> None:
        self.table.reset_column_widths()
        self._notify("已恢复默认列宽")

    def _build_column_menu(self) -> QMenu:
        menu = QMenu(self)
        for col in type(self)._columns():
            if col.key in self.LOCKED_COLUMNS:
                continue
            action = menu.addAction(col.title)
            action.setCheckable(True)
            action.setChecked(self.table.is_column_visible(col.key))
            action.triggered.connect(
                lambda checked, key=col.key: self.set_column_visible(
                    key, bool(checked)
                )
            )
        menu.addSeparator()
        reset_display = menu.addAction("恢复默认列显示")
        reset_display.triggered.connect(
            lambda _checked=False: self.reset_column_display()
        )
        reset_widths = menu.addAction("恢复默认列宽")
        reset_widths.triggered.connect(
            lambda _checked=False: self.reset_column_widths()
        )
        return menu

    def _show_column_menu(self, anchor: QWidget) -> None:
        menu = self._build_column_menu()
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))

    @staticmethod
    def _short_started(value: str) -> str:
        """完整显示值 `YYYY-MM-DD HH:MM` → 列表用 `MM-DD HH:MM`。"""
        text = str(value or "").strip()
        if not text or text in ("—", "-"):
            return text
        prefix, sep, rest = text.partition("-")
        if sep and len(prefix) == 4 and prefix.isdigit() and rest:
            return rest
        return text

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
                "在「信息探测」里新建探测任务，或在项目详情里发起扫描——"
                "产生的执行都会汇到这里。",
            )
        self.set_stats(services.task.stats())
        signature = (
            self.search_text(), self.filter_value("status"),
            self.filter_value("source"), self.filter_value("type"),
            self.current_page_size(),
        )
        if signature != self._filter_signature:
            self._filter_signature = signature
            self._cursors = {1: ""}
        page_no = self.current_page()
        cursor = self._cursor_for(page_no)
        if cursor is None:
            self.pagination.blockSignals(True)
            self.reset_page()
            self.pagination.blockSignals(False)
            page_no = 1
            cursor = ""
        payload = services.task.tasks_page(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            source=self.filter_value("source"),
            type=self.filter_value("type"),
            page=page_no,
            page_size=self.current_page_size(),
            cursor=cursor,
        )
        rows = payload.get("items") or []
        total = int(payload.get("total") or 0)
        next_cursor = str(payload.get("next_cursor") or "")
        if next_cursor:
            self._cursors[page_no + 1] = next_cursor
        else:
            self._cursors.pop(page_no + 1, None)
        if not rows and self.current_page() > 1 and total > 0:
            self.pagination.blockSignals(True)
            self.reset_page()
            self.pagination.blockSignals(False)
            self.refresh()
            return
        # ★ 2026-10-26「实时输出」批：详情页跟随要判断"这条任务还在跑吗"，
        # 直接用这里**已经刷到的**行，不再额外发一次请求。
        # 查不到 = 被当前筛选筛掉了 → 调用方退回整页重载（那是最稳的兜底）。
        self._rows_by_id = {row["id"]: row for row in rows}
        self.set_page([self._row_view(row) for row in rows], total)

    @staticmethod
    def _row_view(row: dict) -> dict:
        source = str(row.get("source") or "").strip()
        task_type = str(row.get("type") or "").strip()
        source_type = " · ".join(part for part in (source, task_type) if part)
        auth = row.get("authorization")
        auth_view = auth if isinstance(auth, dict) else {}
        auth_state = str(row.get("auth_state") or "").strip()
        auth_short = str(
            row.get("auth_short_label")
            or auth_view.get("short_label")
            or task_authorization_short(auth_state)
        )
        auth_full = str(
            row.get("auth_label")
            or auth_view.get("label")
            or "未记录授权依据"
        )
        auth_reason = str(
            row.get("auth_reason") or auth_view.get("reason") or ""
        ).strip()
        stop_label = str(row.get("stop_label") or "").strip()
        tip_parts = [auth_full]
        if auth_reason and auth_reason != auth_full:
            tip_parts.append(auth_reason)
        if stop_label:
            tip_parts.append(f"停止状态：{stop_label}")
        return {
            "name": {
                "text": row["name"],
                "icon": TYPE_ICON.get(row["type"], "tasks"),
                "color": tokens.tone(
                    STATUS_TONE.get(row["status"], "neutral"))[0],
                "tooltip": row["name"],
            },
            "attempt": f"第 {int(row.get('attempt_no') or 1)} 次",
            "source": row["source"],
            "type": row["type"],
            "source_type": source_type,
            "project": row["project"],
            "status": make_badge_spec(
                row["status"], STATUS_TONE.get(row["status"], "neutral")
            ),
            "authorization": make_badge_spec(
                auth_short,
                row.get("auth_tone") or "neutral",
                tooltip="\n".join(tip_parts),
            ),
            "auth_full": auth_full,
            "progress": {
                "value": row["progress"],
                "tone": _PROGRESS_TONE.get(row["status"], "primary"),
            },
            "started": row["started"],
            "started_short": TaskListView._short_started(row["started"]),
            "cost": row["cost"],
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["name"],
            # 行菜单要按状态给「取消 / 重试…」；badge 列是渲染字典，另存原文
            "_status": row["status"],
            "_auth_state": row.get("auth_state") or "",
        }

    def _load_page(self, page: int, _page_size: int) -> None:
        self.refresh()

    def _fetch_page(self, page_no: int) -> dict:
        return services.task.tasks_page(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            source=self.filter_value("source"),
            type=self.filter_value("type"),
            page=page_no,
            page_size=self.current_page_size(),
            cursor=self._cursors.get(page_no, ""),
        )

    def _cursor_for(self, page_no: int) -> str | None:
        if page_no in self._cursors:
            return self._cursors[page_no]
        page = max(
            (known for known in self._cursors if known < page_no),
            default=1,
        )
        while page < page_no:
            if page not in self._cursors:
                return None
            payload = self._fetch_page(page)
            next_cursor = str(payload.get("next_cursor") or "")
            if not next_cursor:
                return None
            self._cursors[page + 1] = next_cursor
            page += 1
        return self._cursors.get(page_no, "")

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
        auth_state = row.get("_auth_state", "")
        actions = available_actions(status)
        if status == "等待中" and auth_state in {
            "approval_required", "rejected", "revoked", "expired",
            "superseded", "denied",
        }:
            actions = [a for a in actions if a != "开始执行"]
        menu = QMenu(self)
        for item in actions:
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
        if text in actions and task_id:
            self.controlRequested.emit(task_id, text)
        elif text == "查看执行日志" and task_id:
            self.openWithTabRequested.emit(task_id, "执行日志")
        elif text == "查看输出结果" and task_id:
            self.openWithTabRequested.emit(task_id, "输出结果")
        elif text == "复制任务参数" and task_id:
            detail = services.task.detail(task_id)
            if detail is None:
                self._notify("读取任务参数失败，未复制")
                return
            text_value = "\n".join(
                f"{item['label']}：{item['value']}" for item in detail["params"]
            )
            QGuiApplication.clipboard().setText(text_value)
            self._notify("任务参数已复制")
        else:
            self._notify(f"「{text}」暂无可用操作")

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
