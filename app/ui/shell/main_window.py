"""主窗口 —— Sidebar + TopBar + ContentArea 三段式骨架。

关于主题切换（重要）：
    组件取色分两类 ——
    1. **绘制期取色**：`paintEvent` 里读 `tokens.PALETTE[...]`（图表、开关、
       进度条、画布点阵）。令牌是就地变更的，重绘即自动换色。
    2. **构造期取色**：`icons.pixmap()` 生成的像素图、`setStyleSheet()` 写死的
       内联样式、页面 `_build()` 里算好的颜色字典。颜色在对象创建那一刻就固化了。

    只重设 QSS 会让界面变成"骨架换了色、内容还是浅色"的混合态，比不换更糟。
    因此主题切换走 `rebuild_for_theme()`：整棵界面重建，并把用户还原到
    原来的页面与页内 Tab —— 对使用者而言只是"颜色变了"，不是"被踢回首页"。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...core import config
from ...infrastructure import bootstrap
from ...services import services
from ...services.session import ALL_PROJECTS
from ...core import prefs
from ..events import CoreEventBridge
from ..notifications import NotificationCenter
from ..widgets.toast import Toast
from ..navigation import breadcrumb, find_nav_key_of_page, find_page_of
from ..pages import build_factories
from ..pages.dashboard import project_switch_toast
from ..theme import theme
from .router import Router
from .sidebar import Sidebar
from .topbar import TopBar


class MainWindow(QMainWindow):
    """SagePT 主窗口。

    MainWindow
    ├── Sidebar       一级分组 + 二级导航 + 底部系统状态
    ├── TopBar        面包屑 / 全局搜索 / 当前项目 / 通知 / 主题切换 / 帮助
    └── ContentArea   QStackedWidget，承载所有业务页面
    """

    def __init__(self):
        super().__init__()
        self._apply_window_title()
        self.resize(*config.DEFAULT_WINDOW_SIZE)
        self.setMinimumSize(*config.MIN_WINDOW_SIZE)

        self.sidebar: Sidebar | None = None
        self.topbar: TopBar | None = None
        self.stack: QStackedWidget | None = None
        self.router: Router | None = None
        self.toast_widget: Toast | None = None
        self._pending_sub_key: str | None = None

        # 核心事件桥（SubscribeEvents → 自动刷新）。只在 __init__ 建一次：
        # 它不属于界面树，换主题重建界面时不动它。
        self.core_events = CoreEventBridge(bootstrap.active_client, self)
        self.core_events.changed.connect(self._on_core_events)

        # 通知中心（★ 2026-10-21）：顶栏铃铛的真实数据源。
        # 与事件桥**同一条流** —— 桥只管搬，判断"这条要不要提醒"在通知中心里。
        # ⚠️ 必须在 `_build_ui()` **之前**建：顶栏构造时就要读未读数，
        #    建晚了首帧角标是 0（虽然随后会刷回来，但那是"闪一下"的假信号）。
        # ⚠️ 连接要在 `start()` **之前**：start 之后流里随时可能来事件。
        self.notifications = NotificationCenter(self)
        self.core_events.event_received.connect(self.notifications.feed)
        # ★ 2026-10-26：核心断开 / 恢复的客户端自产提醒 —— 核心断了**推不出事件**，
        #    只能由事件桥观察流状态（边沿检测：断开与恢复各只报一次，启动首连不算恢复）。
        #    与审计链降级同属「系统状态异常」一类，同一个开关管（设置页可关）。
        self.core_events.stream_lost.connect(self._on_core_stream_lost)
        self.core_events.stream_restored.connect(self._on_core_stream_restored)

        self.core_events.start()

        self._build_ui()

        # 主题切换 → 重建界面（见模块 docstring）
        theme().changed.connect(self._on_theme_changed)

        # 当前项目 → 订阅服务层（全软件唯一状态），各视图自己跟上。
        # **只在 __init__ 里连一次**：_build_ui() 每次换主题都会被调用，
        # 若把连接写在 _build_ui() 里，同一个 MainWindow 会重复订阅，
        # 一次项目变更就会触发多次。
        services.session.projectChanged.connect(self._on_session_project_changed)

        # 启动时把「当前项目」落到实处（还没选过时）—— 放在 `router.start()` **之前**：
        # 首页第一次构造时就是按项目口径取数的，不会先显示一遍全平台数字再跳。
        self.sync_project_context()

        # 落到默认页（仪表盘）。
        # 只在 __init__ 里做 —— rebuild_for_theme() 会自己还原原页面，
        # 若把 start() 放进 _build_ui()，每次换主题都会把用户弹回首页。
        self.router.start()

        # 下载告知窗的会话级闸门（2026-10-04 所有者二次裁定：不在启动时糊脸，
        # 本会话第一次进知识库模块才弹，触发点见 _on_page_changed）。
        # 挂在 __init__ 而非 _build_ui()：换主题重建界面不重置，仍是会话一次。
        self._model_offer_shown = False

    # -----------------------------------------------------------------
    # 界面构建 / 重建
    # -----------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)

        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------- Sidebar ----------------
        self.sidebar = Sidebar()
        root.addWidget(self.sidebar)

        # ---------------- 右侧：TopBar + ContentArea ----------------
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(0)

        self.topbar = TopBar(center=self.notifications)
        right_lay.addWidget(self.topbar)

        self.stack = QStackedWidget()
        self.stack.setObjectName("ContentArea")
        right_lay.addWidget(self.stack, 1)
        root.addWidget(right, 1)

        # ---------------- 路由 ----------------
        self.router = Router(self.stack, self)
        self.router.register_many(build_factories(self))
        self.router.pageChanged.connect(self._on_page_changed)

        # ---------------- 信号 ----------------
        self.sidebar.navigated.connect(self._on_nav_clicked)
        self.sidebar.subNavigated.connect(self._on_sub_nav_clicked)
        self.topbar.searchSubmitted.connect(self._on_search)
        self.topbar.projectChanged.connect(self._on_project_changed)

        self._pending_sub_key = None

        # ---------------- 全局提示条 ----------------
        # 挂在 MainWindow 上（不参与布局），需要覆盖整窗，包括侧边栏
        self.toast_widget = Toast(self)

    def _teardown_ui(self) -> None:
        """拆掉当前界面。所有控件都先摘出控件树再 deleteLater —— 只 deleteLater
        的话，旧控件在 DeferredDelete 被处理前仍会继续绘制，出现新旧叠影。"""
        if self.toast_widget is not None:
            self.toast_widget.setParent(None)
            self.toast_widget.deleteLater()
            self.toast_widget = None

        if self.router is not None:
            self.router.setParent(None)
            self.router.deleteLater()
            self.router = None

        central = self.takeCentralWidget()
        if central is not None:
            central.setParent(None)
            central.deleteLater()

        self.sidebar = None
        self.topbar = None
        self.stack = None

    def _on_theme_changed(self, _mode: str) -> None:
        self.rebuild_ui()

    def rebuild_for_theme(self) -> None:
        """主题切换后重建整棵界面（保留旧名字 —— 已有调用方与断言认它）。"""
        self.rebuild_ui()

    def _apply_window_title(self) -> None:
        """把平台名称应用到窗口标题栏（★ 2026-10-13 接真）。

        ⚠️ 抽成方法、并在 `rebuild_ui()` 里也调 —— 原先只在 `__init__` 里设一次，
        改完平台名称要**等重启**标题才变，与"改完立刻看得见"的预期不符。
        ⚠️ 只读 `prefs.platform_name()`（唯一取值入口）。`config.APP_NAME` 是 Qt
        配置命名空间的一部分（`main.py::setApplicationName` 与 `ORG_NAME` 配对），
        **不能跟着偏好变** —— 改了会让 QSettings 换位置、使用者已有偏好当场丢失。
        """
        self.setWindowTitle(f"{prefs.platform_name()} · AI 驱动智能安全运营平台")

    def rebuild_ui(self) -> None:
        """重建整棵界面，并还原到原页面与原 Tab。

        谁需要它：**凡是"改了要在下一次构造时才生效"的偏好** ——
        换主题、改界面密度、改列表每页条数、改时间显示。
        页面实例是**缓存的一次性构造**（`Router.page()` 建好就存着），
        不重建的话旧尺寸 / 旧分页大小会一直用下去 —— 那正是"改了不生效"。

        ⚠️ 名字原来叫 `rebuild_for_theme`，但它做的事从来与主题无关
        （存页面 → 拆 → 建 → 还原）。2026-10-13 抽出本名，
        旧名保留为别名，免得改一堆调用点。
        """
        page_key = self.router.current_page_key() if self.router else None
        tab = self._current_tab_index()
        # 当前项目从服务层读，**不从控件读** —— 控件马上要被销毁，
        # 而它本来就只是服务层状态的"视图"。改前是从旧控件里把值捡回来，
        # 一旦哪天忘了捡就静默丢失。
        project = services.session.current_project()
        expanded = self.sidebar.expanded_key() if self.sidebar else None
        sub_key = self._pending_sub_key

        self._teardown_ui()
        self._build_ui()
        # 平台名称也是"构造期定死"的显示（侧边栏标题同理）→ 一起刷新。
        self._apply_window_title()

        # 还原侧边栏三级导航的展开项
        if expanded and self.sidebar is not None:
            self.sidebar.set_expanded(expanded, True)

        if page_key:
            self.navigate(page_key, tab=tab)

        # navigate() 会把 _pending_sub_key 清空；这里补回来，
        # 否则停在三级入口（如 知识库 → 知识库设置）时高亮会掉到二级项上
        if sub_key:
            self._pending_sub_key = sub_key
            self._on_page_changed(page_key or "")

        if project and self.topbar is not None:
            self.topbar.set_project(project)

    def _current_tab_index(self) -> int | None:
        if self.router is None:
            return None
        page = self.router.current_page()
        tabs = getattr(page, "tabs", None)
        if tabs is None:
            return None
        index = getattr(tabs, "current_index", None)
        return index() if callable(index) else None

    # -----------------------------------------------------------------
    # 对外接口（供页面调用）
    # -----------------------------------------------------------------
    def navigate(self, page_key: str, *, tab: int | None = None) -> None:
        self._pending_sub_key = None
        if self.router is not None:
            self.router.navigate(page_key, tab=tab)

    def navigate_by_nav_key(self, nav_key: str, *, tab: int | None = None) -> None:
        self._pending_sub_key = None
        if self.router is not None:
            self.router.navigate_by_nav_key(nav_key, tab=tab)

    def show_toast(self, text: str, *, icon: str = "info") -> None:
        if self.toast_widget is not None:
            self.toast_widget.show_message(text, icon=icon)

    def set_current_project(self, name: str) -> None:
        """切换当前项目 —— **全软件唯一入口**。

        只写服务层；视图更新由服务层的通知统一驱动（见 `_on_session_project_changed`）。
        改前是"顶栏改一次、当前页再改一次"，两处各自维护同一份状态。
        """
        services.session.set_current_project(name)

    def toggle_theme(self) -> None:
        """切换浅色 / 深色主题（TopBar 与系统设置共用）。"""
        theme().toggle()

    # -----------------------------------------------------------------
    # 内部
    # -----------------------------------------------------------------
    def _offer_model_download(self) -> None:
        """进知识库模块检测：没模型就弹「下载语义模型」告知窗（改自动为手动）。

        2026-10-04 所有者两次裁定合起来：①弹窗告知、人点【开始下载】才出网；
        ②**不在启动时弹**——只在本会话第一次进知识库页时弹（触发点在
        _on_page_changed），打开工具停在别的页面绝不弹。

        - 只在 model_state == missing（本机确实没有模型文件）时弹 —— 模型坏了
          的弹窗在知识库设置页进页时已有（_warn_if_anomaly），两处不重复打扰；
        - 每会话最多弹一次（_model_offer_shown）：核心没就绪/查状态失败不算
          弹过，下次进页重试；点过【暂不下载】本次不再弹（设置页随时可补）；
        - 弹窗经**模块属性**调用（`kn_dialogs.confirm_model_download`）——
          离屏 E2E 替换模块属性即可接管，与知识库页弹窗同一条纪律；
        - 【开始下载】→ 走 核心 → AI 专线，后台下载、完成后自动建索引；
          【暂不下载】→ 什么都不发生（零出网），设置页随时可以补。
        """
        from app.infrastructure.providers import backend as backend_state
        from app.services import services

        if not backend_state.BACKEND_READY:
            return
        try:
            st = services.knowledge.index_status()
        except Exception:  # noqa: BLE001 —— 进页检测是增强体验，失败绝不拦进页
            return
        # ⚠️ 下载中不弹"要不要下载"：那会儿 state 同样是 missing（模型确实还不可用），
        #    再弹一次等于问"你要不要下载你正在下载的东西"。
        if st.get("downloading"):
            return
        if st.get("model_state") != "missing":
            return
        if self._model_offer_shown:
            return
        self._model_offer_shown = True
        from app.ui.pages.knowledge import dialogs as kn_dialogs  # 模块引用，可替换

        if kn_dialogs.confirm_model_download(self, st):
            result = services.knowledge.download_model()
            if bool(result.get("started")):
                self.show_toast("模型开始后台下载，完成后自动整理资料（见知识库设置）",
                                icon="download")
            else:
                self.show_toast(str(result.get("detail") or "下载未开始"), icon="alert-triangle")

    def _on_nav_clicked(self, nav_key: str, _page: str = "") -> None:
        self._pending_sub_key = None
        page_key = find_page_of(nav_key)
        if page_key:
            self.navigate(page_key)

    def _on_sub_nav_clicked(self, child_key: str, page_key: str, tab: int) -> None:
        self._pending_sub_key = child_key
        self.navigate(page_key, tab=tab)

    def _on_page_changed(self, page_key: str) -> None:
        # 记下"上次停留的页面"（供「系统设置 → 启动时打开 = 上次停留的页面」用）。
        # ⚠️ 放在最前面：这一段是**所有页面切换的唯一出口**，早退（sidebar 还没建好）
        #    也不该漏记 —— 否则"上次停留"会停在启动那一页。
        prefs.remember_page(page_key)
        if self.sidebar is None or self.topbar is None:
            return
        nav_key = find_nav_key_of_page(page_key)
        self.sidebar.set_active(nav_key, self._pending_sub_key)
        group_title, item_title = breadcrumb(page_key)
        self.topbar.set_breadcrumb(group_title, item_title)
        if page_key == "knowledge":
            # 进知识库模块且没模型 → 弹一次下载告知窗（2026-10-04 所有者裁定：
            # 不在启动时弹，等人主动进知识库再说；内部自带会话一次闸门）。
            # 放在最后：先把页面导航画完，再让模态窗接管。
            self._offer_model_download()

    def _on_core_events(self) -> None:
        """事件桥说"核心有变化" → 只通知**当前页面**（别的页面进页时会自己刷）。

        页面各自实现 `on_core_events()`，不知道事件内容 —— 通知与取数分离。
        没实现这个钩子的页面就是不关心实时刷新（进页时自己会取一次）。
        """
        page = self.router.current_page() if self.router else None
        handler = getattr(page, "on_core_events", None)
        if callable(handler):
            handler()

    # ★ 2026-10-26：核心断开 / 恢复 → 通知中心（「系统状态异常」开关管着）。
    #   文案如实说"发生了什么"，不替使用者下"必须重启应用"的结论 ——
    #   重连由事件桥自己做（指数退避），恢复了铃铛会再响一次。
    def _on_core_stream_lost(self) -> None:
        self.notifications.push_system(
            "核心断开",
            "与核心的连接已断开，核心可能已退出或正在重启；恢复后这里会再提示一次。")

    def _on_core_stream_restored(self) -> None:
        self.notifications.push_system("核心已恢复", "已重新连上核心（事件流恢复）。")

    def _on_search(self, text: str) -> None:
        if not text.strip():
            return
        self.show_toast(f"全局搜索「{text.strip()}」：后端检索接口尚未接入", icon="search")

    def _on_project_changed(self, name: str) -> None:
        """顶栏下拉被改动 → 只负责给一条提示（状态已由 TopBar 写入服务层）。

        改前写「（Mock 数据）」—— 假数据已删除，这句不再成立。切换当前项目是
        界面自己的上下文设定、**确实立即生效**，故不加"未接入"的注脚。
        提示语与首页卡片那条路共用 `project_switch_toast`（唯一出处）——
        「全部项目」在这份提示里会被说成"视角"（见那支函数的说明）。
        """
        self.show_toast(project_switch_toast(name))

    def _on_session_project_changed(self, name: str) -> None:
        """服务层说当前项目变了 → 各视图跟上。

        这是"一份状态、多处视图"的落点：顶栏下拉与当前页的项目卡片
        都只是视图，**不再各自存一份**，因此新增页面时不需要再接一遍同步。

        ⚠️ 除了回填控件，还要**通知当前页面重取数据**（`on_project_changed` 钩子）：
        页面上的数字按当前项目口径统计（见 `DataProvider.dashboard()`），
        不重取就会继续显示上一个项目的数字 —— 那正是"切了项目、数据没变"
        在界面上的样子。钩子与取数分离：页面自己决定要重取哪几块。
        """
        if self.topbar is not None:
            self.topbar.set_project(name)
        page = self.router.current_page() if self.router else None
        if page is None:
            return
        card = getattr(page, "project_card", None)
        if card is not None:
            card.set_project(name)
        handler = getattr(page, "on_project_changed", None)
        if callable(handler):
            handler()

    def sync_project_context(self) -> None:
        """让「当前项目」始终落在一个**可选值**上（幂等）。

        可选值 = 「全部项目」+ 未归档项目名单。三处会用到它：
        **启动**（还没选过 → 默认就是「全部项目」）、项目**归档 / 恢复**之后
        （当前值可能已经不在可选名单里 → 落回「全部项目」）。

        ## 默认为什么是「全部项目」（2026-10-09 所有者裁定）

        打开工具想先"看全貌"是默认动作（看全部 = 不筛项目，所有信息都显示）；
        要聚焦某个项目再手动切过去 —— 那时候整个工具所有项目筛选都会跟着
        切到那个项目（各页订阅 `projectChanged` 自己跟上）。

        ## 为什么落回它而不是"第一个项目"

        改前是"退回第一个可选项目"——那等于**替使用者选了一个项目**，
        而各页数字/列表会立刻按它收窄，看起来像"我的数据丢了"。
        落回「全部项目」语义是"不筛"，不会造成类似的误读。

        ## 边界：它是"看"的视角，不是"干活"的位置

        写入类操作（建任务 / 跑工作流）必须落在具体项目上、由各自的入口把关
        （如综合探测在「全部项目」视角下如实拦下并提示）——
        见 `services/session.py` 的 `ALL_PROJECTS`。
        """
        names = services.project.selectable_names()
        current = services.session.current_project()
        if current == ALL_PROJECTS or current in names:
            return
        if current and not names:
            # 名单取不到（核心未连 / 暂不可用）→ **不动**：验证不了就不乱改，
            # 与改前"names 为空时不重置"同一条纪律。
            return
        services.session.set_current_project(ALL_PROJECTS)

    # -----------------------------------------------------------------
    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self.toast_widget is not None:
            self.toast_widget._reposition()  # noqa: SLF001
