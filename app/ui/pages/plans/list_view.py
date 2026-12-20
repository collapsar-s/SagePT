"""计划任务 · 计划列表。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ...components.table import Column
from ...components.table_page import TablePage
from ...theme import tokens
from ...widgets.badge import make_badge_spec
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.plans import (
    interval_hours_label,
    schedule_kind_label,
)
from ....infrastructure.rpc import mapping
from ....infrastructure.providers.specs.tasks import STATUS_TONE
from ....services import services


def schedule_text(row: dict) -> str:
    """一条计划 → 「周期」列的人话（"每天 09:00" / "每 6 小时"）。"""
    kind = row.get("schedule_kind", "")
    value = str(row.get("schedule_value", ""))
    if kind == "daily":
        return f"每天 {value}"
    if kind == "interval_hours":
        return interval_hours_label(int(value)) if value.isdigit() else f"每 {value} 小时"
    return schedule_kind_label(kind)


class PlanListView(TablePage):
    """计划列表：到点自动发扫描任务的长期定义。

    ⚠️ 列表里**没有运行历史** —— 每条计划发过的任务在任务中心
    （来源筛「定时任务」）看，这里不建第二份真相（双栏清单边界 ④）。
    """

    EXPORT_COLUMNS = [
        ("name", "计划名称"),
        ("project", "所属项目"),
        ("tool", "工具"),
        ("target", "目标"),
        ("schedule", "周期"),
        ("next_run", "下次运行"),
        ("last_run", "上次运行"),
        ("last_result", "上次结果"),
        ("enabled", "状态"),
    ]
    EXPORT_TITLE = "计划任务"

    editRequested = pyqtSignal(dict)
    toggleRequested = pyqtSignal(dict)
    deleteRequested = pyqtSignal(dict)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        super().__init__(
            self._columns(),
            placeholder="搜索计划名称、目标...",
            search_width=220,
            row_height=50,
            parent=parent,
        )
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "计划名称", kind="icon_text", stretch=True),
            Column("project", "所属项目", kind="muted", width=140),
            Column("tool", "工具", kind="muted", width=130),
            Column("target", "目标", kind="muted", width=150),
            Column("schedule", "周期", kind="muted", width=110),
            Column("next_run", "下次运行", kind="muted", width=140),
            Column("last_result", "上次结果", kind="badge", width=100),
            Column("enabled", "状态", kind="badge", width=88),
            Column("actions", "操作", kind="actions", width=126, actions=["编辑", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：核心已连时空列表 = 真实状态（还没建过计划），
        # 不是「功能未完成开发」。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有计划任务",
                "点右上角「新建计划」建一条 —— 选好项目、工具与周期，"
                "到点核心会自动发扫描任务（产生的任务在任务中心，来源是「定时任务」）。",
            )
        rows = services.plan.list(keyword=self.search_text())
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "clock",
                "color": tokens.tone("success" if row["enabled"] else "neutral")[0],
            },
            "project": row["project_name"] or "（项目已删除）",
            "tool": row["tool"],
            "target": row["target"],
            "schedule": schedule_text(row),
            "next_run": mapping.format_time(row["next_run_at"]) if row["enabled"] else "—",
            "last_result": self._last_result_badge(row),
            "enabled": make_badge_spec(
                "已启用" if row["enabled"] else "已停用",
                "success" if row["enabled"] else "neutral",
            ),
            "actions": ["编辑", "更多"],
            "_row": row,
        } for row in rows])

    @staticmethod
    def _last_result_badge(row: dict):
        """「上次结果」：上次任务现在的状态（库是唯一真值，读取时现查）。

        没跑过显示「未运行」；"到期却没跑"的原因在弹窗/菜单里看全句 ——
        列里只放状态徽标，塞长句会顶爆列宽。
        """
        status = row.get("last_task_status") or ""
        if row.get("last_skip_reason") and not status:
            return make_badge_spec("有跳过", "warning")
        if not status:
            return make_badge_spec("未运行", "neutral")
        label = mapping.task_status(status)
        return make_badge_spec(label, STATUS_TONE.get(status, "neutral"))

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        row = self.row(index).get("_row")
        if row:
            self.editRequested.emit(row)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row")
        if not row:
            return
        if action == "编辑":
            self.editRequested.emit(row)
            return
        menu = QMenu(self)
        menu.addAction("停用计划" if row["enabled"] else "启用计划")
        menu.addSeparator()
        menu.addAction("删除计划")
        chosen = menu.exec(self.table.action_menu_pos(index, action))
        if chosen is None:
            return
        if chosen.text() == "删除计划":
            self.deleteRequested.emit(row)
        else:
            self.toggleRequested.emit(row)
