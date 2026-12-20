"""工作流 · 我的工作流。"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import SecondaryButton
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers.specs.workflows import (
    WORKFLOW_STATUSES,
    WORKFLOW_STATUS_TONE,
)
from ...theme import tokens


def ask_workflow_name(parent: QWidget | None = None, *,
                      title: str = "新建工作流", initial: str = "") -> str:
    """弹一个"给工作流起个名字"。取消时返回空串。

    `initial` 供**改名**用（预填现在的名字）；`title` 区分建与改两个场景。

    ⚠️ **模块级函数**（不是嵌在按钮回调里的内联弹窗）：端到端脚本要能替换它。
    离屏环境里模态框**点不掉**，真弹出来会把整条验收卡死 ——
    这与 `exporter.ask_save_path` 是同一条先例。
    """
    from PyQt6.QtWidgets import QInputDialog

    name, ok = QInputDialog.getText(
        parent, title, "给这条工作流起个名字（之后可以在列表里改）：", text=initial)
    return name.strip() if ok else ""


class WorkflowListView(TablePage):
    """我的工作流：全部工作流的列表管理。"""

    openRequested = pyqtSignal(str)
    #: 请求"新建工作流"。**弹名字与调核心都交给页面层**（`page.py` 的
    #: `_on_create`）—— 页面上的「新建工作流」按钮与这里的按钮走同一条路，
    #: 两处各写一份就会慢慢分叉（一个能建、一个不能建）。
    createRequested = pyqtSignal()
    #: 请求"从模板新建"（清尾 P0-4）。同样只发信号：选模板、问名字、
    #: 调核心都由页面层编排 —— 与「新建工作流」同一条纪律。
    templateCreateRequested = pyqtSignal()
    #: 请求"运行某一条"（带工作流 id）。与画布上的「运行」走同一条编排
    #: （`page.py` 的 `_on_run`）—— 两处各写一份就会慢慢分叉。
    runRequested = pyqtSignal(str)
    #: 改名（工作流 id, 现名）。弹窗与调核心都在页面层 —— 与「新建」同一条路。
    renameRequested = pyqtSignal(str, str)
    #: 启用 / 停用（工作流 id, **目标状态**的显示名）。菜单里给哪一项由当前状态定，
    #: 这里收到的是"要变成什么"，不是"现在是什么"。
    toggleStatusRequested = pyqtSignal(str, str)
    #: 删除（工作流 id, 现名）。确认弹窗在页面层 —— 弹窗必须可替换（见上）。
    deleteRequested = pyqtSignal(str, str)
    #: 复制（工作流 id, 现名）。**无弹窗**：名字自动解析成「原名 · 副本」
    #: （服务层 `copy_name`）—— 复制要的是快，改名是复制之后的事。
    copyRequested = pyqtSignal(str, str)
    #: 导出定义（工作流 id, 现名）。问路径与写文件都在页面层（走 exporter
    #: 唯一出口）—— 菜单只发信号，与其它动作同一条纪律。
    exportRequested = pyqtSignal(str, str)
    #: 请求"导入定义"。选文件、预检、问冲突、调核心全在页面层编排 ——
    #: 与「从模板新建」同一条路。
    importRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        workflows = services.workflow.list()

        counts: dict[str, int] = {}
        for row in workflows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        specs = [
            {"label": "工作流总数", "value": str(len(workflows)), "icon": "workflow",
             "tone": "primary"},
            {"label": "已启用", "value": str(counts.get("已启用", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "已停用", "value": str(counts.get("已停用", 0)), "icon": "pause",
             "tone": "neutral"},
            {"label": "累计执行", "value": "—", "icon": "play-circle", "tone": "info"},
        ]

        create_btn = SecondaryButton("新建工作流", icon="plus")
        template_btn = SecondaryButton("从模板新建", icon="copy")
        import_btn = SecondaryButton("导入定义", icon="download")
        super().__init__(
            self._columns(),
            stat_specs=specs,
            placeholder="搜索工作流名称、描述...",
            search_width=250,
            filters=[("status", ["全部状态", *WORKFLOW_STATUSES])],
            buttons=[import_btn, template_btn, create_btn],
            row_height=52,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        create_btn.clicked.connect(self.createRequested.emit)
        template_btn.clicked.connect(self.templateCreateRequested.emit)
        import_btn.clicked.connect(self.importRequested.emit)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "工作流名称", kind="icon_text", stretch=True),
            Column("status", "状态", kind="badge", width=96),
            Column("nodes", "节点数", kind="text", width=88, align="center"),
            Column("last", "最近执行", kind="muted", width=160),
            Column("runs", "执行次数", kind="text", width=96, align="center"),
            Column("actions", "操作", kind="actions", width=150,
                   actions=["设计", "运行", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 统计卡**每次刷新都重算**（探测任务页同款），而且走 `services.workflow.stats()`
        # —— 与列表分两次取数。⚠️ 不能拿下面的 rows 求和：那会被当前筛选带着走，
        # "筛一下已启用就剩 1 条"会读成"平台上只有 1 条已启用"。
        # （这张卡此前写死过 78、后来写死「—」，根因都是统计和取数搅在一起。）
        self.set_stats(services.workflow.stats())
        rows = services.workflow.list(
            keyword=self.search_text(), status=self.filter_value("status")
        )
        self.set_rows([{
            "name": {"text": row["name"], "icon": "workflow",
                     "color": tokens.PALETTE["primary"]},
            "status": make_badge_spec(
                row["status"], WORKFLOW_STATUS_TONE.get(row["status"], "neutral")
            ),
            "nodes": str(row["nodes"]),
            "last": row["last"],
            "runs": row["runs"],
            "actions": ["设计", "运行", "更多"],
            "_id": row["id"],
            "_name": row["name"],
            # 菜单要按当前状态给"启用"还是"停用" —— 判据用核心给的这一份，
            # 不在界面再判一次（两份判据迟早漂移）。
            "_status": row["status"],
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        workflow_id = self.row(index).get("_id")
        if workflow_id:
            self.openRequested.emit(workflow_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "设计" and row.get("_id"):
            self.openRequested.emit(row["_id"])
            return
        if action == "运行" and row.get("_id"):
            self.runRequested.emit(row["_id"])
            return
        if action == "更多":
            self._show_more_menu(index)
            return
        self._notify(f"「{row.get('_name', '')}」：这条操作还没有对应动作")

    def _show_more_menu(self, index: int) -> None:
        """弹「更多」菜单。**编排都在 `_on_more_action`**（菜单是模态的，
        离屏环境里点不掉，端到端要能直接调编排那一半）。"""
        row = self.row(index)
        menu = QMenu(self)
        menu.addAction("编辑信息")
        menu.addAction("复制工作流")
        menu.addAction("导出定义")
        menu.addSeparator()
        # 给**目标动作**而不是一个"启用 / 停用"二合一的标签：
        # 草稿和已停用给「启用」，已启用给「停用」—— 使用者不用先想"我现在是什么态"。
        target = "停用" if row.get("_status") == "已启用" else "启用"
        menu.addAction(target)
        menu.addSeparator()
        menu.addAction("删除工作流")
        chosen = menu.exec(self.table.action_menu_pos(index, "更多"))
        if chosen is not None:
            self._on_more_action(index, chosen.text())

    def _on_more_action(self, index: int, action: str) -> None:
        """「更多」菜单的编排（与"弹菜单"分开，见上）。"""
        row = self.row(index)
        workflow_id = str(row.get("_id", "") or "")
        name = str(row.get("_name", "") or "")
        if not workflow_id:
            return
        if action == "编辑信息":
            self.renameRequested.emit(workflow_id, name)
            return
        if action == "复制工作流":
            self.copyRequested.emit(workflow_id, name)
            return
        if action == "导出定义":
            self.exportRequested.emit(workflow_id, name)
            return
        if action in ("启用", "停用"):
            self.toggleStatusRequested.emit(workflow_id, action)
            return
        if action == "删除工作流":
            self.deleteRequested.emit(workflow_id, name)
            return
        self._notify(f"「{action}」：这条操作还没有对应动作")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
