"""信息探测页面 —— 探测任务 / 发现结果 / 探测配置 三个页面级 Tab。"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...widgets.button import PrimaryButton
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ....services import services
from ..base import BasePage
from ..placeholder import CapabilityUnavailablePanel
from .config_view import ReconConfigView
from .dialogs import ReconTaskDialog
from .results_view import ReconResultsView
from .tasks_view import ReconTasksView

TAB_TITLES = ["探测任务", "发现结果", "综合探测", "探测配置"]


class ReconPage(BasePage):
    """信息探测。

    与参考设计图 A-02 一致：页头 + 三个页面级 Tab。
    每个 Tab 自带滚动策略 —— 任务/结果列表页不整页滚动（分页条固定在卡片底部），
    配置页整页滚动。
    """

    page_key = "recon"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        create_btn = PrimaryButton("新建探测任务", icon="plus")
        create_btn.clicked.connect(self.create_task)
        self.header = PageHeader(
            "信息探测",
            description="发现目标环境中的信息和潜在资产：子域名 / DNS / IP / 端口 / HTTP / 指纹 / 内容发现。",
            actions=[create_btn],
        )
        self.add(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        self.add(self.tabs)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.tasks_view = ReconTasksView(window)
        self.results_view = ReconResultsView(window)
        # 综合探测（第四批）：预置流程的发起与运行记录。
        # ⚠️ 页头那个「新建探测任务」按钮对本页签不适用（这里发起的是**流程**），
        #    但页头是三个页签共享的 —— 按钮文案保持"新建探测任务"，
        #    发起综合探测的入口在本页签自己手里（「开始综合探测」）。
        self.composite_view = CapabilityUnavailablePanel(
            "综合探测 · 当前不可用",
            "综合探测依赖工作流编排，P1 已关闭其项目作用域入口；"
            "编排的项目级执行授权与派发收口属于 P3，本页不重新接线旧流程。",
            icon="lock",
        )
        self.config_view = ReconConfigView(window)
        for view in (self.tasks_view, self.results_view,
                     self.composite_view, self.config_view):
            self.stack.addWidget(view)

    # -----------------------------------------------------------------
    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        if index == 0:
            self.tasks_view.refresh()
        elif index == 1:
            self.results_view.refresh()
        elif index == 2:
            self.composite_view.refresh()

    def create_task(self) -> None:
        """新建探测任务 —— 真的建，不是提示"未接入"。

        ⚠️ 建完之后任务是**等待中**，要人工到任务中心点「开始执行」才会跑起来。
        原因是**执行方式尚未接入**（不是执行器没做 —— 执行器七种能力早已落地），
        这句话必须提示出来，否则会被当成"建了也没用"。
        """
        dialog = ReconTaskDialog(self.window_ref)
        if not dialog.exec():
            return

        values = dialog.values()
        result = services.recon.create_task(
            project_name=values["project"],
            type_code=values["type_code"],
            tool=values["tool"],
            target=values["target"],
            ports_text=values["ports"],
        )

        if result.ok:
            self.toast(
                f"{result.message}（建好后停在「等待中」；到任务中心点「开始执行」才会真的开跑）",
                icon="check-circle",
            )
            self.tasks_view.refresh()
            return

        self.toast(result.message, icon="alert-triangle")

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.stack.setCurrentIndex(index)

    def on_enter(self) -> None:
        self.tasks_view.refresh()

    def on_core_events(self) -> None:
        """核心事件流说"有变化" → 正看着的页签自己刷新。

        只刷当前页签：探测任务在「探测任务」页签；发现结果是任务跑完才有
        新增，同样由任务事件驱动（跑完 = task_status_changed）。

        ⚠️ 2026-09-21 起事件源从 `WatchTasks`（只管任务）改成**全量事件流**
        （见 `app/ui/events.py`）—— 刷新本身仍然安全：只重取当前页签一次。
        """
        if not self.isVisible():
            return
        index = self.stack.currentIndex()
        if index == 0:
            self.tasks_view.refresh()
        elif index == 1:
            self.results_view.refresh()
