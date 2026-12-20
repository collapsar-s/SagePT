"""工具与集成页面 —— 内置工具 / 外部工具 / MCP / 模型配置 / API Key / 第三方数据源。

对应《SagePT 最新版功能架构与模块职责说明》§25–31。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ...widgets.button import SecondaryButton
from ...components import exporter
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ..base import BasePage
from .apikey_view import ApiKeysView
from .builtin_view import BuiltinToolsView
from .datasource_view import DataSourcesView
from .external_view import ExternalToolsView
from .mcp_view import McpView
from .model_view import ModelsView

TAB_TITLES = ["内置工具", "外部工具", "MCP", "模型配置", "API Key", "第三方数据源"]


class ToolsPage(BasePage):
    """工具与集成。

    统一管理 SagePT 可以调用的外部能力：工具 / MCP / 模型 / API / 第三方数据源。
    这一层是「能力接入」，不是日常业务入口。
    """

    page_key = "tools"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        # 页头「刷新」—— 只管**当前页签**重新取一次数。
        #
        # ⚠️ 这个按钮原先是「检查工具状态」，点了弹"该功能尚未实现"：
        #    假入口比没有入口更糟 —— 使用者点完会以为"平台连检查都做不了"，
        #    而真实需求往往只是"我这页怎么不动了"（本页原来只在进入时取一次数）。
        #    "逐个探测内置/外部工具的可用性"是另一件事，不在这里假装。
        refresh_btn = SecondaryButton("刷新", icon="refresh")
        refresh_btn.clicked.connect(self._refresh_current_tab)
        export_btn = SecondaryButton("导出集成配置", icon="download")
        export_btn.clicked.connect(self._export_current_tab)

        self.header = PageHeader(
            "工具与集成",
            description="统一管理 SagePT 可以调用的外部能力：内置 / 外部工具、MCP、"
                        "模型、API Key 与第三方数据源。",
            actions=[export_btn, refresh_btn],
        )
        self.add(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        self.add(self.tabs)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.builtin_view = BuiltinToolsView(window)
        self.external_view = ExternalToolsView(window)
        self.mcp_view = McpView(window)
        self.model_view = ModelsView(window)
        self.apikey_view = ApiKeysView(window)
        self.datasource_view = DataSourcesView(window)
        for view in (self.builtin_view, self.external_view, self.mcp_view,
                     self.model_view, self.apikey_view, self.datasource_view):
            self.stack.addWidget(view)

    # -----------------------------------------------------------------
    def _export_current_tab(self) -> None:
        """导出**当前页签**的列表（见 `exporter.export_view`）。

        按钮在**页头**（页签之外），跟着眼前这个视图走最不容易让人困惑。
        页签自己声明能导出什么（`TablePage.EXPORT_COLUMNS`）；没有列表可导的
        页签如实说"当前页签没有可导出的列表"，不假装导出成功。
        （模型页签已接客户端配置数据；API Key 与第三方数据源自 2026-10-12
        接真，均可导出 —— 密钥值永远不在导出内容里，只导出脱敏值。
        **MCP** 页签 2026-10-17 B4 起导的不是列表，是核心生成的
        「接入说明书」（`McpView.export_filtered`）—— 那个文件里不含令牌全文。）
        """
        exporter.export_view(self.stack.currentWidget(), self.toast)

    def _refresh_current_tab(self) -> None:
        """重取当前页签的数据，并给一句回执。

        一定要有回执：这一页多数时候"刷新完看起来一模一样"（状态没变），
        没有回执的话，使用者会以为按钮坏了，然后去重启核心。
        """
        self.on_enter()
        self.toast("已刷新当前页签")

    def _on_tab_changed(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()

    def set_tab(self, index: int) -> None:
        if 0 <= index < self.tabs.count():
            self.tabs.set_current(index)
            self.stack.setCurrentIndex(index)

    def on_enter(self) -> None:
        view = self.stack.currentWidget()
        enter = getattr(view, "on_enter", None)
        if callable(enter):
            enter()
