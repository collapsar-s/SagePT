"""资产中心 · 资产台账视图。"""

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
from ....infrastructure.providers.specs.assets import (
    ASSET_STATUS_TONE,
    ASSET_TYPES,
    RISK_TONE,
    TYPE_ICON,
)
from ...theme import tokens


class AssetLedgerView(TablePage):
    """资产台账。"""

    #: 导出列（见 `TablePage.export_spec`）。**与表格列一一对应** ——
    #: 屏幕上看得见什么，导出的文件里就该有什么（`actions` 是操作按钮，不是数据）。
    EXPORT_COLUMNS = [
        ("name", "资产名称"),
        ("ip", "IP 地址"),
        ("type", "类型"),
        ("project", "所属项目"),
        ("status", "状态"),
        ("risk", "风险"),
        ("tag", "标签"),
    ]
    EXPORT_TITLE = "资产台账"

    openRequested = pyqtSignal(str)  # asset_id
    #: 请求查看某资产的「变化记录」（参数 = 资产名，作为变化列表的预填搜索）
    changesRequested = pyqtSignal(str)
    #: 请求查看某资产的「关联漏洞」（参数 = 资产名，跳漏洞中心按名搜索）
    vulnsRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        super().__init__(
            self._columns(),
            placeholder="搜索资产名称、IP、域名、标签...",
            search_width=200,
            filters=[
                ("type", ["全部类型", *ASSET_TYPES]),
                ("project", [ALL_PROJECTS, *services.asset.projects()]),
                ("status", ["全部状态", "活跃", "不活跃"]),
                ("risk", ["全部风险", "高", "中", "低"]),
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
        self.track_current_project(services.asset.projects)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "资产名称", kind="icon_text", stretch=True),
            Column("ip", "IP 地址", kind="muted", width=146),
            Column("type", "类型", kind="muted", width=96),
            Column("project", "所属项目", kind="muted", width=146),
            Column("status", "状态", kind="badge", width=92),
            Column("risk", "风险", kind="badge", width=84),
            Column("tag", "标签", kind="muted", width=110),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义（资产入库第一批起）：后端已接时，空列表是**真实状态**
        # （还没有扫描产出资产），不再是「功能未完成开发」。
        # 后端未接 / 掉线时保持默认占位 —— "没做"和"做过是 0 条"是两件事。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有资产",
                "执行一次扫描任务后，扫到的开放端口会自动记到这里。",
            )
        # 统计卡与**列表同一口径**（同一个「项目」筛选值）：不跟的话会出现
        # "卡片说 N 条、下面列表 0 条"的自相矛盾（口径判据只此一处）。
        self.set_stats(services.asset.stats(project=self.filter_value("project")))
        rows = services.asset.assets(
            keyword=self.search_text(),
            type=self.filter_value("type"),
            project=self.filter_value("project"),
            status=self.filter_value("status"),
            risk=self.filter_value("risk"),
        )
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": TYPE_ICON.get(row["type"], "box"),
                "color": tokens.PALETTE["primary"],
            },
            "ip": row["ip"],
            "type": row["type"],
            "project": row["project"],
            "status": make_badge_spec(
                row["status"], ASSET_STATUS_TONE.get(row["status"], "neutral")
            ),
            # 风险列：第一批没有评级来源（P0-4 定案）→ 显示「—」，
            # 不是编一个「低风险」，也不显示成 0
            "risk": make_badge_spec(
                f"{row['risk']}风险" if row["risk"] else "—",
                RISK_TONE.get(row["risk"], "neutral"),
            ),
            "tag": row["tag"],
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["name"],
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        asset_id = self.row(index).get("_id")
        if asset_id:
            self.openRequested.emit(asset_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "详情" and row.get("_id"):
            self.openRequested.emit(row["_id"])
            return
        name = row.get("_name", "")
        menu = QMenu(self)
        menu.addAction("查看关联漏洞", lambda: self.vulnsRequested.emit(name))
        menu.addAction("查看变化记录", lambda: self.changesRequested.emit(name))
        menu.addSeparator()
        menu.addAction("标记为已下线",
                       lambda: self._notify("「标记为已下线」：未完成开发"))
        menu.exec(self.table.action_menu_pos(index, action))

    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("批量导出")
        menu.addAction("批量打标签")
        menu.addSeparator()
        menu.addAction("批量标记下线")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is not None:
            self._on_batch_action(chosen.text())

    def _on_batch_action(self, action: str) -> None:
        """批量菜单的编排。

        ⚠️ **与"弹菜单"分开写**：菜单的 `exec()` 是模态的，离屏环境里既点不掉、
        定时器也叫不醒（实测脚本直接卡死）。分开之后，验收能直接驱动这段**真编排**，
        不必去碰那个打不开的菜单。
        """
        if action == "批量导出":
            # 本页**没有勾选框**（全平台只有漏洞列表有），所以"批量导出"导的是
            # **当前筛选出的这一批**，不是"勾选的行"。说清这一点，别让人以为漏了勾选。
            self.export_filtered(self._notify)
            return
        self._notify("批量操作：该功能尚未实现")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
