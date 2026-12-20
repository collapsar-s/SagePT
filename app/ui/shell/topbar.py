"""TopBar —— 面包屑 / 全局搜索 / 项目切换 / 主题切换 / 通知 / 帮助。

注意：SagePT 是工具型单用户桌面客户端，不存在账号体系，
因此 TopBar 不提供任何用户身份展示或身份切换入口。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QWidget,
)

from ...core import config
from ...services import services
from ...services.session import ALL_PROJECTS
from ..widgets.base import stretch_spacer
from ..widgets.button import IconButton
from ..widgets.inputs import SearchBox, Select
from ..theme import theme

if TYPE_CHECKING:  # 只为注解；运行时由主窗口注入实例，不在这里 import 具体类
    from ..notifications import NotificationCenter


class NotificationButton(QWidget):
    """通知铃铛 + 未读角标。"""

    def __init__(self, count: int = 0, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(34, 34)

        self._button = IconButton("bell", size=32, icon_size=18, tooltip="通知")
        self._button.setParent(self)
        self._button.move(1, 1)

        self._badge = QLabel(str(count))
        self._badge.setObjectName("NotificationDot")
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.setFixedHeight(15)
        self._badge.setMinimumWidth(15)
        self._badge.setParent(self)
        self._badge.setVisible(count > 0)
        self._badge.adjustSize()
        self._badge.move(34 - self._badge.width() - 1, 0)

    def button(self) -> IconButton:
        return self._button

    def set_count(self, count: int) -> None:
        self._badge.setText(str(count))
        self._badge.adjustSize()
        self._badge.move(34 - self._badge.width() - 1, 0)
        self._badge.setVisible(count > 0)


class TopBar(QFrame):
    """顶部栏。"""

    searchSubmitted = pyqtSignal(str)
    projectChanged = pyqtSignal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        center: "NotificationCenter | None" = None,
    ):
        super().__init__(parent)
        self.setObjectName("TopBar")
        self.setFixedHeight(config.TOPBAR_HEIGHT)
        # 通知中心（★ 2026-10-21）—— 由主窗口注入，**不在这里 new**：
        # 它在换主题重建界面时必须活着（通知是本次运行的记忆，不能一换主题就清空）。
        # `None` = 没有数据源（离屏单独构造 TopBar 的场合），角标恒为空。
        self._center = center

        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 0, 20, 0)
        lay.setSpacing(0)

        # ---------------- 面包屑 ----------------
        crumb = QWidget()
        crumb_lay = QHBoxLayout(crumb)
        crumb_lay.setContentsMargins(0, 0, 0, 0)
        crumb_lay.setSpacing(6)
        self._crumb_root = QLabel("工作台")
        self._crumb_root.setObjectName("BreadcrumbRoot")
        sep = QLabel("/")
        sep.setObjectName("BreadcrumbSep")
        self._crumb_current = QLabel("仪表盘")
        self._crumb_current.setObjectName("BreadcrumbCurrent")
        crumb_lay.addWidget(self._crumb_root)
        crumb_lay.addWidget(sep)
        crumb_lay.addWidget(self._crumb_current)
        # 多余空间留给末尾，避免三个标签被等分拉伸而产生虚假间距
        crumb_lay.addStretch(1)
        # 固定为最长面包屑（"系统管理 / 系统设置"）的宽度，防止全局搜索框随页面名长度抖动
        crumb.setFixedWidth(132)
        lay.addWidget(crumb, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(stretch_spacer())

        # ---------------- 全局搜索 ----------------
        self.search = SearchBox("搜索项目、资产、漏洞、任务、知识库...", width=360, height=32)
        self.search.submitted.connect(self.searchSubmitted.emit)
        lay.addWidget(self.search, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addWidget(stretch_spacer())

        # ---------------- 当前项目 ----------------
        # 项目名单经服务层取（唯一取数入口）。
        # ⚠️ 用 `selectable_names()`（**不含已归档**）而不是 `project_names()`：
        #    顶栏是"当前上下文"入口，在一个已归档项目里工作没有意义
        #    （核心会拒绝一切新写入）。**筛选下拉**仍用 `project_names()`
        #    —— 归档项目的旧记录要能筛出来，两处**不能合并**。
        # ⚠️ 第一项固定是「全部项目」（`ALL_PROJECTS` 唯一出处见 `services/session`）：
        #    它的语义是"不筛项目 / 看全部"，作为**默认值**；选它时整个工具
        #    所有项目筛选都会跟着变成「全部项目」（各页订阅 `projectChanged` 自己跟上）。
        self.project_select = Select(
            self._options(), width=170, variant="filled"
        )
        self.project_select.setToolTip("切换当前项目上下文（「全部项目」= 不筛项目，看全部）")
        self.project_select.currentTextChanged.connect(self._on_project_selected)
        lay.addWidget(self.project_select, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addSpacing(12)

        # ---------------- 主题切换 ----------------
        # 约定：按钮显示的是「点击后会切换到的那个模式」的图标 ——
        # 当前浅色 → 显示月亮（切到深色）；当前深色 → 显示太阳。
        # 图标语义若与直觉相反，用户每次都要点一下才知道效果。
        self.theme_button = IconButton(
            self._theme_icon(), size=32, icon_size=18, tooltip=self._theme_tooltip()
        )
        self.theme_button.clicked.connect(self._on_toggle_theme)
        lay.addWidget(self.theme_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # ---------------- 通知 ----------------
        # 角度数字**从通知列表派生，不写死** —— 改前写死 9，
        # 而后端未接入时通知列表是空的，界面等于在显示一个**不存在的未读数**，
        # 与「界面不显示假数据」的原则冲突。数量为 0 时角标自动隐藏。
        #
        # ★ 2026-10-21：数据源从"永远为空的取数层方法"换成**通知中心**
        #   （`app/ui/notifications.py`，由核心事件流喂养）。
        #   并且**订阅它的变化** —— 改前只在构造时读一次，
        #   于是新通知来了角标也不动，要等换主题重建界面才更新。
        self.notifications = NotificationButton(
            center.unread() if center is not None else 0)
        self.notifications.button().clicked.connect(self._show_notifications)
        lay.addWidget(self.notifications, 0, Qt.AlignmentFlag.AlignVCenter)
        if center is not None:
            center.changed.connect(self._refresh_notifications)

        # ---------------- 帮助 ----------------
        help_btn = IconButton("help", size=32, icon_size=18, tooltip="帮助")
        help_btn.clicked.connect(lambda: self._show_help_menu(help_btn))
        lay.addWidget(help_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    # -----------------------------------------------------------------
    # 主题
    # -----------------------------------------------------------------
    @staticmethod
    def _theme_icon() -> str:
        return "sun" if theme().is_dark() else "moon"

    @staticmethod
    def _theme_tooltip() -> str:
        return "切换到浅色主题" if theme().is_dark() else "切换到深色主题"

    def _on_toggle_theme(self) -> None:
        # 切换会触发 MainWindow 重建整棵界面（含本 TopBar），
        # 因此这里不需要手动更新按钮图标 —— 新按钮会按新主题构造。
        theme().toggle()

    # -----------------------------------------------------------------
    @staticmethod
    def _options() -> list[str]:
        """下拉名单 = 「全部项目」+ 未归档项目。

        **一处定义、建与刷两处用**（`__init__` 与 `reload_projects`）——
        分成两份写的话，改了名单来源只改一处，就会出现"新装的是新名单、
        刷新用的是旧名单"这种半死不活的状态。
        """
        return [ALL_PROJECTS, *services.project.selectable_names()]

    def set_breadcrumb(self, group_title: str, item_title: str) -> None:
        self._crumb_root.setText(group_title)
        self._crumb_current.setText(item_title)

    def _on_project_selected(self, name: str) -> None:
        """用户改了下拉框 → 写入服务层（全软件唯一状态），再发本控件自己的信号。

        信号只负责"让主窗口弹一条提示"，**不再承担状态传递** ——
        状态由服务层持有，各视图订阅服务层自己跟进。
        这样再加新页面时，不需要在新页面里再接一遍同步。
        """
        services.session.set_current_project(name)
        self.projectChanged.emit(name)

    def set_project(self, name: str) -> None:
        """把服务层里的当前项目**回填到控件上**（视图更新，不产生信号）。

        必须 blockSignals：否则回填会再次触发 currentTextChanged，
        绕回服务层 —— 服务层虽然挡住了"值没变"的情况，但这里也不该依赖它兜底。
        """
        index = self.project_select.findText(name)
        if index >= 0 and index != self.project_select.currentIndex():
            self.project_select.blockSignals(True)
            self.project_select.setCurrentIndex(index)
            self.project_select.blockSignals(False)

    def reload_projects(self) -> None:
        """重新取项目名单（**归档 / 恢复 / 新建项目之后必须调**）。

        ⚠️ 顶栏的选项只在构造时取一次 —— 不主动刷新的话，刚归档的项目会
        **一直留在下拉里**、刚新建的项目**一直进不来**（都要等整棵界面重建：
        切主题或重启），看起来像"归档 / 新建没生效"。名单用 `_options()`：
        未归档项目 + 「全部项目」打头（见 `services/project.py` 里与筛选下拉的区别说明）。

        ⚠️ 刷新后还要**把选中项对齐到服务层的当前值**（`set_project`）：
        名单刷新那一刻，控件显示的可能已经不是"当前项目"了（例如服务层此前
        切到了一个当时还不在名单里的项目，`set_project` 找不着就静默没动）——
        不对齐的话，下拉**显示**着 A、服务层**实际**在 B，之后再从下拉里选
        A 这种"看起来没变"的操作**不会产生信号**，两边就一直分叉。刷新即对齐，
        是"切换器只是服务层视图"这条纪律的落地。
        """
        self.project_select.set_options(self._options())
        self.set_project(services.session.current_project())

    # -----------------------------------------------------------------
    def _refresh_notifications(self) -> None:
        """通知有变化 → 重算角标（信号来自通知中心，主线程）。"""
        if self._center is not None:
            self.notifications.set_count(self._center.unread())

    def _show_notifications(self) -> None:
        """铃铛下拉：本次运行期间的通知（★ 2026-10-21 接真）。

        ⚠️ **这是"列表"，不是"历史"** —— 所有者裁定通知不保留，关掉软件即清空。
           所以空的时候必须说明"什么情况下会有"，只给一个空菜单等于让人以为坏了。

        ⚠️ 未读数在**下拉关闭之后**才清零：还没看就清零是"假装看过了"。
        """
        menu = QMenu(self)
        items = self._center.items() if self._center is not None else []
        if not items:
            head = menu.addAction("暂无通知")
            head.setEnabled(False)
            why = menu.addAction(
                "    任务完成 / 失败、审计降级、MCP 调用被拒时会出现在这里")
            why.setEnabled(False)
        for item in items:
            # 第一行可点（跳转），第二行是详情、不可点 —— 与改版前同一个版式，
            # 区别是现在真的能点进去，而不是只有一条死掉的「查看全部通知」。
            action = menu.addAction(f"{item['title']}    {item['time']}")
            action.triggered.connect(
                lambda _checked=False, page=item["page_key"]: self._goto(page)
            )
            detail = menu.addAction(f"    {item['text']}")
            detail.setEnabled(False)
            menu.addSeparator()
        menu.exec(self.notifications.button().mapToGlobal(QPoint(0, 34)))
        if self._center is not None:
            self._center.mark_all_read()

    def _goto(self, page_key: str) -> None:
        """跳到通知对应的页面。

        ⚠️ 只跳到**页**，不定位到具体那一条 —— 任务中心没有"按 id 打开详情"的入口。
           假装能跳到一条不存在的深链，比老老实实跳到列表页更糟。
        """
        go = getattr(self.window(), "navigate", None)
        if callable(go):
            go(page_key)

    def _show_help_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("使用文档")
        menu.addAction("快捷键")
        menu.addAction("问题反馈")
        menu.addSeparator()
        menu.addAction("关于 SagePT")
        menu.exec(anchor.mapToGlobal(QPoint(0, 34)))
