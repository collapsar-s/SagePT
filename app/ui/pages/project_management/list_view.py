"""项目管理 —— 项目列表视图（Stage 2）。

对应参考设计图 A-01：页头 + 统计卡 + 搜索/筛选工具条 + 项目列表 + 分页。
列表骨架统一复用 components/table_page.py。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import make_badge_spec
from ...widgets.button import PrimaryButton, SecondaryButton
from ...widgets.switch import Switch
from ...components.page import PageHeader
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.projects import STATUS_TONE
from ...theme import tokens

#: 项目状态 → 语义色名。
#: **不要在模块级求值成颜色** —— 那会固化浅色值，切深色后图标颜色不变。
_STATUS_TONE_KEY = {
    "进行中": "primary",
    "准备中": "warning",
    "已完成": "success",
    "暂停": "neutral",
    "已归档": "neutral",
}


def status_color(status: str) -> str:
    """项目状态对应的图标色（运行时取当前主题令牌）。"""
    return tokens.tone(_STATUS_TONE_KEY.get(status, "neutral"))[0]


class ProjectListView(QWidget):
    """项目列表（页头 + 统计 + 表格）。"""

    openRequested = pyqtSignal(str)
    createRequested = pyqtSignal()
    #: 行菜单与详情页共用的三个动作，编排（弹窗 / 确认 / 刷新）在页面层做
    editRequested = pyqtSignal(str)
    archiveRequested = pyqtSignal(str)
    restoreRequested = pyqtSignal(str)
    batchArchiveRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        create_btn = PrimaryButton("新建项目", icon="plus")
        create_btn.clicked.connect(self.createRequested.emit)
        root.addWidget(PageHeader(
            "项目管理",
            description="定义一次安全作业的业务边界：项目、资产、任务与操作记录。",
            actions=[create_btn],
        ))

        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        self.table_page = TablePage(
            self._columns(),
            stat_specs=services.project.stats(),
            placeholder="搜索项目名称、标签、编号...",
            search_width=250,
            filters=[
                ("status", ["全部状态", "进行中", "准备中", "暂停", "已完成", "已归档"]),
                ("risk", ["全部风险", "高风险", "常规"]),
            ],
            buttons=[self._build_archived_toggle(), batch_btn],
            row_height=48,
        )
        # 导出列与表格列一一对应（`actions` 是操作按钮，不是数据）。
        # 本页不是 TablePage 子类（它自己就是容器），所以按实例声明 ——
        # `TablePage.export_spec` 读的就是这两个名字。
        self.table_page.EXPORT_COLUMNS = [
            ("name", "项目名称"),
            ("status", "状态"),
            ("created", "创建时间"),
            ("assets", "资产数"),
            ("vulns", "漏洞数"),
        ]
        self.table_page.EXPORT_TITLE = "项目列表"
        self.table_page.filterChanged.connect(self.refresh)
        self.table_page.rowActivated.connect(self._on_row_activated)
        self.table_page.actionTriggered.connect(self._on_action)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))
        root.addWidget(self.table_page, 1)

        # 批量归档需要一次选多行。只对项目列表放开，不动全局表格的默认单选 ——
        # 其他列表页没有确认过的批量语义，不该跟着变。
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

        self.refresh()

    def _build_archived_toggle(self) -> QWidget:
        """「显示已归档」开关（默认**开**）。

        默认开的原因：首页统计的「项目总数」包含已归档 —— 默认关掉的话，
        列表数出来和统计对不上，看起来像软件出错了。想收起时随手关掉即可。
        """
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self._archived_switch = Switch(checked=True)
        self._archived_switch.toggled.connect(lambda _checked: self.refresh())
        lay.addWidget(self._archived_switch)
        lay.addWidget(QLabel("显示已归档"))
        return box

    # -----------------------------------------------------------------
    @property
    def table(self):
        return self.table_page.table

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "项目名称", kind="icon_text", stretch=True),
            Column("status", "状态", kind="badge", width=88),
            Column("created", "创建时间", kind="muted", width=152),
            Column("assets", "资产数", kind="text", width=88, align="center"),
            Column("vulns", "漏洞数", kind="text", width=88, align="center"),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：核心已连时，空列表是**真实状态**（还没有项目），
        # 不是「功能未完成开发」—— 项目管理从 Stage 2 起就是真数据。
        # 注意这个视图把 TablePage 包了一层（`self.table_page`），
        # 所以空态文案要设在被包的那个上面。
        if backend_state.BACKEND_READY:
            self.table_page.set_empty_text(
                "还没有项目",
                "点右上角「新建项目」创建第一个安全项目。",
            )
        # 统计卡与列表**同一口径的新鲜度**：每次刷新都重算，不留在页面打开那一刻。
        # ⚠️ 这四张卡原先只在**构造期**取一次（`stat_specs=`）—— 建完项目 / 归档完
        #    再回来，列表已经是「共 5 条」、卡片还写着「项目总数 4」，**同一屏自相矛盾**
        #    （2026-10-08 修）。`TablePage.set_stats()` 的注释本来就写明"需要统计跟着
        #    数据走的页面要在 refresh() 里调本方法"，本页是那一族的**漏网之鱼**
        #    （探测任务 / 工作流 / 知识库 / 技能 / 工具 / POC 库 / 资产关系都调了）。
        # 取数失败时 `project.stats()` 给空 → `set_stats([])` 撤掉卡片，
        # **不显示一排 0**（"读不到"与"真的是 0"是两件事）。
        self.table_page.set_stats(services.project.stats())
        rows = services.project.list(
            keyword=self.table_page.search_text(),
            status=self.table_page.filter_value("status"),
            risk=self.table_page.filter_value("risk"),
        )
        # 「显示已归档」是本地过滤：关掉时收起归档项目，但**明确筛选「已归档」时
        # 仍然显示** —— 否则用户找不到把它们找回来的入口。
        show_archived = self._archived_switch.isChecked()
        wanted = self.table_page.filter_value("status")
        visible = []
        for row in rows:
            if (row["status"] == "已归档" and not show_archived
                    and wanted != "已归档"):
                continue
            visible.append(row)
        self.table_page.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "folder",
                "color": status_color(row["status"]),
            },
            "status": make_badge_spec(
                row["status"], STATUS_TONE.get(row["status"], "neutral")
            ),
            "created": row["created"],
            "assets": str(row["assets"]),
            "vulns": str(row["vulns"]),
            "actions": ["详情", "更多"],
            "_id": row["id"],
            "_name": row["name"],
            # 行菜单要按状态决定「归档」还是「恢复」；badge 列是渲染字典，另存原文
            "_status": row["status"],
        } for row in visible])

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        project_id = self.table_page.row(index).get("_id")
        if project_id:
            self.openRequested.emit(project_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.table_page.row(index)
        if action == "详情" and row.get("_id"):
            self.openRequested.emit(row["_id"])
            return
        archived = row.get("_status") == "已归档"
        menu = QMenu(self)
        menu.addAction("编辑项目")
        menu.addAction("复制项目")
        menu.addSeparator()
        menu.addAction("恢复项目" if archived else "归档项目")
        chosen = menu.exec(self.table.action_menu_pos(index, action))
        if chosen is None:
            return
        pid = row.get("_id", "")
        if chosen.text() == "编辑项目" and pid:
            self.editRequested.emit(pid)
        elif chosen.text() == "归档项目" and pid:
            self.archiveRequested.emit(pid)
        elif chosen.text() == "恢复项目" and pid:
            self.restoreRequested.emit(pid)
        elif chosen.text() == "复制项目":
            # 后台没有对应能力（原型里也没有复制语义），如实说明，不假装失败
            self._notify(f"「{row.get('_name', '')}」复制项目：该功能尚未实现")

    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("批量导出")
        menu.addAction("批量归档")
        menu.addSeparator()
        menu.addAction("批量删除")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is not None:
            self._on_batch_action(chosen.text())

    def _on_batch_action(self, action: str) -> None:
        """批量菜单的编排（与"弹菜单"分开 —— 菜单是模态的，离屏环境里点不掉）。"""
        if action == "批量归档":
            self.batchArchiveRequested.emit()
        elif action == "批量导出":
            # 本页**没有勾选框**（行选中只供批量归档用），导的是
            # **当前筛选出的这一批**。流程全在共用件里。
            self.table_page.export_filtered(self._notify)
        else:
            self._notify(f"{action}：该功能尚未实现")

    # -----------------------------------------------------------------
    def export_spec(self):
        """本页能导出什么 —— 直接借内部表格页的声明（列定义只有那一份）。"""
        return self.table_page.export_spec()

    def export_filtered(self, notify) -> None:
        """供页面层/页头按钮统一调用（见 `exporter.export_view`）。"""
        self.table_page.export_filtered(notify)

    def selected_project_ids(self) -> list[str]:
        """当前勾选（选中）的项目 id 列表，供批量归档用。"""
        selection = self.table.selectionModel()
        if selection is None:
            return []
        ids = []
        for model_index in selection.selectedRows():
            pid = self.table_page.row(model_index.row()).get("_id")
            if pid and pid not in ids:
                ids.append(pid)
        return ids

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.refresh()
