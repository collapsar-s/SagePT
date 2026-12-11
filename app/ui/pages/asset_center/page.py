"""资产中心页面 —— 资产台账 / 资产关系 / 资产变化 + 资产详情。"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...widgets.button import SecondaryButton
from ...components import exporter
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ..base import BasePage
from .change_view import AssetChangeView
from .detail_view import AssetDetailView
from .ledger_view import AssetLedgerView
from .relation_view import AssetRelationView

TAB_TITLES = ["资产台账", "资产关系", "资产变化"]


class AssetCenterPage(BasePage):
    """资产中心。

    与参考设计图 A-03 一致：页头 + 三个页面级 Tab。
    资产详情通过子视图切换承载（与项目管理一致），不新增一级导航。
    """

    page_key = "asset_center"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        self.stack = QStackedWidget()
        self.add(self.stack, 1)

        # ---------------- 列表视图（页头 + 3 个 Tab） ----------------
        self.tabs_view = QWidget()
        from PyQt6.QtWidgets import QVBoxLayout

        tabs_lay = QVBoxLayout(self.tabs_view)
        tabs_lay.setContentsMargins(0, 0, 0, 0)
        tabs_lay.setSpacing(16)

        export_btn = SecondaryButton("导出资产", icon="download")
        export_btn.clicked.connect(self._export_current_tab)
        self.header = PageHeader(
            "资产中心",
            description="沉淀、管理和追踪安全资产：台账、关系、变化与详情。",
            actions=[export_btn],
        )
        tabs_lay.addWidget(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        tabs_lay.addWidget(self.tabs)

        self.tab_stack = QStackedWidget()
        self.tab_stack.setObjectName("TabStack")
        tabs_lay.addWidget(self.tab_stack, 1)

        self.ledger_view = AssetLedgerView(window)
        self.ledger_view.openRequested.connect(self.open_asset)
        self.ledger_view.changesRequested.connect(self._show_asset_changes)
        self.ledger_view.vulnsRequested.connect(self._show_asset_vulns)
        self.relation_view = AssetRelationView(window)
        self.change_view = AssetChangeView(window)
        for view in (self.ledger_view, self.relation_view, self.change_view):
            self.tab_stack.addWidget(view)

        # ---------------- 详情视图 ----------------
        self.detail_view = AssetDetailView(window)
        self.detail_view.backRequested.connect(self.show_list)

        self.stack.addWidget(self.tabs_view)
        self.stack.addWidget(self.detail_view)

    # -----------------------------------------------------------------
    def _export_current_tab(self) -> None:
        """导出**当前页签**的列表（见 `exporter.export_view`）。

        按钮在**页头**（页签之外），跟着眼前这个视图走最不容易让人困惑。
        各页签自己声明能导出什么（`TablePage.EXPORT_COLUMNS`）；没有列表的
        页签如实说明，不假装导出成功。

        ⚠️ 这句原先写着「「资产关系」现在如实显示"功能未完成开发"，没有可导出的东西」
        —— **2026-10-08 关系链批起它已经有真列表了**（`AssetRelationView` 是
        `TablePage`，导的是当前筛选出的关系）。过期话已改准。
        """
        exporter.export_view(self.tab_stack.currentWidget(), self.toast)

    def _refresh_tab(self, index: int) -> None:
        """刷新指定页签的视图（三个视图的刷新方法都叫 `refresh`）。"""
        if index == 0:
            self.ledger_view.refresh()
        elif index == 1:
            self.relation_view.refresh()
        elif index == 2:
            self.change_view.refresh()

    def _on_tab_changed(self, index: int) -> None:
        self.tab_stack.setCurrentIndex(index)
        self._refresh_tab(index)

    def open_asset(self, asset_id: str) -> None:
        self.detail_view.load(asset_id)
        self.stack.setCurrentWidget(self.detail_view)

    def show_list(self) -> None:
        """从资产详情**返回列表**，并刷新**当前页签**的视图。

        ⚠️ 这里原先也是**写死刷台账**（与 `on_enter` 同一个毛病）：停在「资产关系」
        页签时点返回，刷的是台账、关系那一页不刷新 —— 而使用者正看着它。
        默认页签是台账（index 0），所以这条改动**不改变原来的取数次数**。
        """
        self.stack.setCurrentWidget(self.tabs_view)
        self._refresh_tab(self.tab_stack.currentIndex())

    def _show_asset_changes(self, asset_name: str) -> None:
        """台账「更多 → 查看变化记录」：切到资产变化 Tab，按资产名预筛。"""
        self.set_tab(2)
        self.change_view.set_search_text(asset_name)

    def _show_asset_vulns(self, asset_name: str) -> None:
        """台账「更多 → 查看关联漏洞」：跳漏洞中心，按资产名预填搜索。

        漏洞的「受影响资产」是登记时手工填的 —— 按名字搜索是当前数据
        能表达的最近关联（完全对得上的才会在结果里）。
        """
        router = getattr(self.window_ref, "router", None)
        if router is None or not router.navigate("vuln_center"):
            return
        vuln_page = router.page("vuln_center")
        vuln_page.set_tab(0)
        vuln_page.list_view.set_search_text(asset_name)

    # -----------------------------------------------------------------
    def set_tab(self, index: int) -> None:
        """由侧边栏三级导航驱动时，回到列表视图并切到对应 Tab。"""
        self.show_list()
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.tab_stack.setCurrentIndex(index)

    def on_enter(self) -> None:
        """进入本页时刷新**当前页签**的视图。

        ⚠️ 这里原先是**写死刷台账**。改成"刷当前页签"是因为 `Tabs.set_current`
        在**索引没变**时会**直接 return、不发信号**（`tabs.py` 的早退）——
        于是"页签已经停在资产关系、再次导航进来"时，`_on_tab_changed` 不会触发，
        那个页签就**永远不刷新**（表现：明明有数据、页面却是空态）。
        默认页签是台账（index 0），所以这条改动**不改变原来的取数次数**。
        """
        if self.stack.currentWidget() is self.tabs_view:
            self._refresh_tab(self.tab_stack.currentIndex())
