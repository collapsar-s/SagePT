"""系统设置页面 —— 基础设置 / 扫描默认参数 / 日志 / 数据管理 / 关于。

对应《SagePT 最新版功能架构与模块职责说明》§37–42。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QStackedWidget, QWidget

from ....core import config
from ....core import core_settings
from ....core import prefs
from ....infrastructure import logging as app_logging
from ....services import services
from ...components.dialog import ConfirmDialog
from ...theme import theme
from ...widgets.button import SecondaryButton
from ...components.page import PageHeader
from ...widgets.tabs import Tabs
from ..base import BasePage
from .about_view import AboutView
from .basic_view import BasicSettingsView
from .platform_knowledge_view import PlatformKnowledgeView
from .data_view import DataManagementView
from .log_view import LogSettingsView
from .scan_view import ScanSettingsView

TAB_TITLES = ["基础设置", "扫描默认参数", "日志", "数据管理", "关于", "平台知识"]


def _confirm_reset_defaults(parent: QWidget | None) -> bool:
    """「恢复默认」的确认框（★ 2026-10-26 接真）。

    ⚠️ **范围必须在弹窗里说清** —— 这颗按钮作用面是五个页签的全部设置，
    覆盖面大，确认值得弹；哪些立即生效、哪些要重启核心、不碰什么，
    三条分列（承诺必须与实现一致，不许含糊成一句"恢复默认"）。
    """
    return bool(ConfirmDialog(
        "恢复默认设置",
        "把系统设置五个页签的全部设置恢复出厂默认：\n"
        "· 界面类（平台名称 / 主题 / 密度 / 启动页 / 时间显示 / 每页条数 / "
        "通知开关 / 界面日志级别）—— 立即生效；\n"
        "· 核心类（速率上限 / User-Agent / 默认协议 / 核心与 AI 日志级别）"
        "—— 需「重启核心」生效；\n"
        "· 不删除任何业务数据、审计链与备份。",
        confirm_text="恢复默认",
        parent=parent,
    ))


class SettingsPage(BasePage):
    """系统设置。"""

    page_key = "settings"

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, scroll=False)

        reset_btn = SecondaryButton("恢复默认", icon="refresh")
        # ★ 2026-10-26 接真：此前是颗点了弹「该功能尚未实现」的死按钮（挂账
        #   「诚实性清尾」文档）。同页「更改目录」死按钮的先例是"决定不做就删"，
        #   而这一项是**该做没做** —— 所以接真，不是删。
        reset_btn.clicked.connect(self._on_reset_defaults)

        self.header = PageHeader(
            "系统设置",
            description="管理 SagePT 自身的基础运行参数：界面、扫描默认值、日志、"
                        "数据存储与版本信息。",
            actions=[reset_btn],
        )
        self.add(self.header)

        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._on_tab_changed)
        self.add(self.tabs)

        self.stack = QStackedWidget()
        self.stack.setObjectName("TabStack")
        self.add(self.stack, 1)

        self.basic_view = BasicSettingsView(window)
        self.scan_view = ScanSettingsView(window)
        self.log_view = LogSettingsView(window)
        self.data_view = DataManagementView(window)
        self.about_view = AboutView(window)
        self.platform_knowledge_view = PlatformKnowledgeView(window)
        for view in (self.basic_view, self.scan_view, self.log_view,
                     self.data_view, self.about_view,
                     self.platform_knowledge_view):
            self.stack.addWidget(view)

    # -----------------------------------------------------------------
    def _on_reset_defaults(self) -> None:
        """页头「恢复默认」（★ 2026-10-26 接真）。

        两半设置两条路，**各自的成败各自说**：
          · 客户端偏好 → `prefs.reset_settings()`（删键回落默认，立即生效）；
          · 核心配置项 → `services.setting.reset_core_settings()`（删核心
            `settings` 表的行，回到「没设过 → 跟随出厂默认」；
            核心没连时如实说"核心侧没有动"，**不**假装恢复过）。

        主题不在 `prefs` 的账上（ThemeManager 独占那个键），单独走
        `theme().set_mode(默认)`。⚠️ 若主题真的变了，`changed` 信号会触发
        **整树重建（含本页）** —— 所以重建只托付给它；主题没变时才自己补一次
        `rebuild_ui()`（界面日志级别 / 每页条数等需要构造期重读的控件要重建才见新值）。
        """
        if not _confirm_reset_defaults(self.window_ref):
            return
        # ⚠️ `show_toast` / `rebuild_ui` 都要在重建**之前**取到手 ——
        #    主题变了会连本页一起重建（与 `common.py::_on_pref_changed` 同一条坑）。
        show = getattr(self.window_ref, "show_toast", None)
        rebuild = getattr(self.window_ref, "rebuild_ui", None)

        # 客户端偏好。⚠️ 与 `common.py::_set_app_log_level` 同一条纪律：
        # 只有真的写成功了才改进程内的日志级别，否则"这次生效、下次启动又弹回去"。
        prefs_ok = prefs.reset_settings()
        if prefs_ok:
            app_logging.set_level(prefs.log_level())

        # 核心配置项。键全集的唯一出处 = `core_settings.DEFAULTS`（不另抄清单）。
        core_ok, deleted = services.setting.reset_core_settings(
            list(core_settings.DEFAULTS)
        )

        # 主题放最后：真变了它会当场重建整树（含本页），此后本方法只碰已捕获的引用。
        was_dark = theme().mode == "dark"
        if was_dark:
            theme().set_mode(config.DEFAULT_THEME_MODE)
        elif callable(rebuild):
            rebuild()

        if not prefs_ok:
            if callable(show):
                show("恢复默认没有完成：偏好文件写不进去"
                     + ("；核心侧设置也未能重置" if not core_ok else ""))
            return
        if core_ok:
            core_part = (
                f"核心侧设置已回到出厂默认（清掉 {len(deleted)} 项自定义，"
                f"{core_settings.RESTART_NOTICE}）"
                if deleted else
                f"核心侧设置已回到出厂默认（本来没有自定义项，"
                f"{core_settings.RESTART_NOTICE}）"
            )
        else:
            core_part = "核心侧设置未能重置（核心未连接或拒绝了操作）"
        if callable(show):
            show(f"已恢复出厂默认：界面类设置已还原并生效；{core_part}")

    # -----------------------------------------------------------------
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
