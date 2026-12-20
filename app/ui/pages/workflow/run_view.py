"""工作流 · 执行记录。"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers.specs.workflows import RUN_STATUS_TONE, TRIGGERS
from ...theme import tokens


class WorkflowRunView(TablePage):
    """执行记录：每次工作流执行的结果。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    #: key 必须与 `set_rows` 的行字段对齐 —— 给的是**显示值**（人话，不是落库代号）。
    EXPORT_COLUMNS = [
        ("id", "执行编号"),
        ("workflow", "工作流"),
        ("trigger", "触发方式"),
        ("status", "状态"),
        ("progress", "进度"),
        ("started", "开始时间"),
        ("cost", "耗时"),
        ("error", "失败原因"),
    ]
    EXPORT_TITLE = "工作流执行记录"

    #: 请求看详情（带执行编号）。**编排在页面层**（与画布/列表的运行入口同款）：
    #: 弹窗是模态的，离屏环境点不掉，所以要用可替换的模块级函数去弹（见 dialogs.py）。
    detailRequested = pyqtSignal(str)
    #: 「更多」菜单里选了一项（带执行编号与动作名）
    moreActionRequested = pyqtSignal(str, str)
    #: 请求"清理已结束的执行记录"（范围与确认都由页面层做 —— 弹窗要可替换）。
    purgeRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        runs = services.workflow.runs()

        counts: dict[str, int] = {}
        for row in runs:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        specs = [
            {"label": "执行总数", "value": str(len(runs)), "icon": "play-circle",
             "tone": "primary"},
            {"label": "进行中", "value": str(counts.get("运行中", 0) + counts.get("正在取消", 0)),
             "icon": "refresh",
             "tone": "info"},
            {"label": "已完成", "value": str(counts.get("已完成", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "失败 / 停止", "value": str(
                counts.get("失败", 0) + counts.get("已取消", 0) + counts.get("已停止", 0)),
             "icon": "x-circle",
             "tone": "danger"},
        ]

        export_btn = SecondaryButton("导出记录", icon="download")
        # 清理与导出并排：清的是**已结束**的记录（在跑的不动）——
        # 确认弹窗与调用核心都在页面层（弹窗必须可替换，见 dialogs.py）。
        purge_btn = SecondaryButton("清理记录", icon="trash")
        super().__init__(
            self._columns(),
            stat_specs=specs,
            placeholder="搜索工作流名称、执行编号...",
            search_width=250,
            filters=[
                ("status", ["全部状态", "运行中", "正在取消", "已停止", "已完成", "失败", "已取消", "等待中"]),
                # ⚠️ 触发方式**从这里取，不再本文件硬编码**：此前这里是第三份
                # 清单（4 项、且写着「任务触发」），与设计 4 值、规格 5 值三处
                # 各不相同 —— 正是 B0.5 审计的 A-5。现在唯一出处是
                # `specs/workflows.py` 的 `TRIGGERS`（= 设计方案 §7.3.5 的 4 值）。
                ("trigger", ["全部触发方式", *TRIGGERS]),
            ],
            buttons=[export_btn, purge_btn],
            row_height=50,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        # 导出走**共用的那条路**（声明列定义即可）—— 弹另存为 / 组装 / 写盘 /
        # 四种结果分开报，全在 `TablePage.export_filtered` 里，这里不重写一遍。
        export_btn.clicked.connect(lambda: self.export_filtered(self._notify))
        purge_btn.clicked.connect(self.purgeRequested.emit)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("id", "执行编号", kind="icon_text", stretch=True),
            Column("workflow", "工作流", kind="muted", width=190),
            Column("trigger", "触发方式", kind="muted", width=120),
            Column("status", "状态", kind="badge", width=100),
            Column("progress", "进度", kind="muted", width=96, align="center"),
            Column("started", "开始时间", kind="muted", width=160),
            Column("cost", "耗时", kind="muted", width=100),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 统计卡每次刷新都重算（列表页同款，且**计数下推**、不拿列表求和）。
        self.set_stats(services.workflow.run_stats())
        rows = services.workflow.runs(
            keyword=self.search_text(),
            status=self.filter_value("status"),
            trigger=self.filter_value("trigger"),
        )
        self.set_rows([{
            "id": {"text": row["id"], "icon": "play-circle",
                   "color": tokens.tone(
                       RUN_STATUS_TONE.get(row["status"], "neutral"))[0]},
            "workflow": row["workflow"],
            "trigger": row["trigger"],
            "status": make_badge_spec(
                row["status"], RUN_STATUS_TONE.get(row["status"], "neutral")
            ),
            "progress": row["progress"],
            "started": row["started"],
            "cost": row["cost"],
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["workflow"],
            # 「取消执行」能不能点，判据来自数据层（核心的运行状态），
            # 不在界面按中文状态再判一次 —— 那会成为第二份会漂移的判据。
            "_cancelable": bool(row.get("cancelable")),
            "_workflow_id": row.get("workflow_id", ""),
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "详情":
            self.detailRequested.emit(row.get("_id", ""))
            return
        if action == "更多":
            # 菜单里的三项按"这条运行现在能不能做"来给，**不弹一个点不动的菜单**：
            #   · 取消执行 —— 只有还在跑的运行能取消（判据来自数据层，见 cancelable）；
            #   · 重跑此流程 —— 复用这条运行的入参（项目与目标）重跑一次；
            #   · 查看节点日志 —— 就是「详情」，两者不再各指一处。
            menu = QMenu(self)
            menu.addAction("查看节点日志")
            menu.addAction("重跑此流程")
            menu.addSeparator()
            stop_action = menu.addAction("停止流程")
            stop_cancel_action = menu.addAction("停止并取消任务")
            stop_action.setEnabled(bool(row.get("_cancelable")))
            stop_cancel_action.setEnabled(bool(row.get("_cancelable")))
            chosen = menu.exec(self.table.action_menu_pos(index, action))
            if chosen is None:
                return
            self.moreActionRequested.emit(row.get("_id", ""), chosen.text())
            return
        self._notify(f"「{row.get('_id', '')}」：这条操作还没有对应动作")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
