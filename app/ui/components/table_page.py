"""列表页骨架 —— 统计卡 + 工具条 + 表格 + 分页。

项目 / 探测任务 / 发现结果 / 资产台账 / 资产变化 / 漏洞列表 … 都是同一套结构，
统一收敛到这里，避免每加一个模块就复制一遍（分页行为也因此只实现一次）。

约定：
    - 整页**不滚动**，表格内部滚动，分页条固定在卡片底部
    - 调用方负责取数与行映射，本组件只负责切片、渲染与交互转发
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from ..theme import tokens
from .card import Card
from .exporter import NOT_READY_TEXT, ExportSpec, export_rows
from ..widgets.empty_state import EmptyState
from ..widgets.inputs import Select
from ..widgets.pagination import Pagination
from .stats import build_stat_cards
from .table import Column, DataTable
from .toolbar import Toolbar
from ...services import services
from ...services.session import ALL_PROJECTS
from ...core import prefs
from ...infrastructure.providers.backend import (
    NOT_IMPLEMENTED_DESC,
    NOT_IMPLEMENTED_TITLE,
    backend_ready,
    empty_state_notice,
)


class TablePage(QWidget):
    """列表页骨架。"""

    #: 本页能导出的列（key → 表头）。**空 = 这一页没有可导出的列表**。
    #: 子类声明它就等于开了一个导出入口 —— 弹另存为 / 组装 / 写盘 / 结果回报
    #: 全走共用件，子类不需要各写一遍（那正是"同一语义两处实现"的温床）。
    EXPORT_COLUMNS: list[tuple[str, str]] = []
    #: 导出标题（报告 H1 与默认文件名前缀），如「资产台账」。与上面**成对**出现。
    EXPORT_TITLE: str = ""

    #: 搜索或筛选变化（调用方应重新取数并 set_rows）
    filterChanged = pyqtSignal()
    #: 行双击 / 回车，参数为**当前页**内的行序号
    rowActivated = pyqtSignal(int)
    #: 行内操作点击，参数为（当前页行序号, 操作名）
    actionTriggered = pyqtSignal(int, str)

    def __init__(
        self,
        columns: list[Column],
        *,
        stat_specs: list[dict[str, Any]] | None = None,
        placeholder: str = "搜索...",
        search_width: int = 250,
        filters: list[tuple[str, list[str]]] | None = None,
        filter_width: int | None = None,
        buttons: list[QWidget] | None = None,
        row_height: int = 48,
        header_height: int = 38,
        # ⚠️ `None` = 跟随「系统设置 → 基础设置 → 列表每页条数」的偏好；
        #    调用方显式传值时以传的为准。**默认不再是写死的 10** ——
        #    否则那个设置项对全站列表都不生效（假入口）。
        page_size: int | None = None,
        page_size_options: tuple[int, ...] = prefs.PAGE_SIZE_CHOICES,
        empty_text: str = NOT_IMPLEMENTED_TITLE,
        multi_select: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._columns = columns
        self._page_size = page_size or prefs.list_page_size()
        self._empty_text = empty_text
        # 页面定制的空态说明（`set_empty_text` 填）。核心没连上时要让位给
        # "核心程序未连接"，所以必须存一份 —— 见 `_render`。
        self._empty_desc: str = NOT_IMPLEMENTED_DESC
        self._multi_select = multi_select
        #: 存一份筛选定义 —— 导出时要把"当前筛了什么"说成人话写进报告抬头。
        #: （Toolbar 那边也有一份，但那是渲染用的；这里要的是键与选项。）
        self._filters: list[tuple[str, list[str]]] = list(filters or [])
        #: 「项目」筛选的**选项现取函数**（如 `services.vuln.projects`）。
        #: 由 `track_current_project()` 填 —— 目标值不在旧选项里时用它补一次。
        self._project_options_source: Callable[[], list[str]] | None = None
        self._all_rows: list[dict[str, Any]] = []
        self._page_rows: list[dict[str, Any]] = []
        self._page = 1

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        self.stats_box: QWidget | None = None
        #: 挂在工具条下面的一条**页面级提示**（可选，见 `set_notice`）。
        self._notice: QWidget | None = None
        if stat_specs:
            self.stats_box = self._build_stats(stat_specs)
            root.addWidget(self.stats_box)

        root.addWidget(
            self._build_card(
                placeholder, search_width, filters or [], filter_width,
                buttons or [], row_height, header_height, page_size_options,
                self._multi_select,
            ),
            1,
        )

    # -----------------------------------------------------------------
    def _build_stats(self, specs: list[dict[str, Any]]) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        for card in build_stat_cards(specs):
            lay.addWidget(card, 1)
        return holder

    def set_stats(self, specs: list[dict[str, Any]]) -> None:
        """用新的规格重建统计卡。

        构造时传入的 stat_specs 只算一次：列表会随 refresh() 刷新，
        统计卡不会 —— 需要统计跟着数据走的页面（探测任务）在 refresh() 里调本方法。
        specs 为空（取数失败）时撤掉卡片，不显示一排 0。
        """
        if self.stats_box is not None:
            self.stats_box.setParent(None)
            self.stats_box.deleteLater()
            self.stats_box = None
        if not specs:
            return
        self.stats_box = self._build_stats(specs)
        self.layout().insertWidget(0, self.stats_box)

    def _build_card(
        self,
        placeholder: str,
        search_width: int,
        filters: list[tuple[str, list[str]]],
        filter_width: int | None,
        buttons: list[QWidget],
        row_height: int,
        header_height: int,
        page_size_options: tuple[int, ...],
        multi_select: bool,
    ) -> Card:
        card = Card(padding=0, spacing=0)

        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        #: 留给 `set_notice()` 用（它要往工具条下面插一条提示）。
        self._inner_lay = lay

        # ---------------- 工具条 ----------------
        toolbar_wrap = QWidget()
        toolbar_wrap.setObjectName("CardToolbar")
        toolbar_lay = QHBoxLayout(toolbar_wrap)
        toolbar_lay.setContentsMargins(16, 14, 16, 14)
        toolbar_lay.setSpacing(0)

        self.toolbar = Toolbar(
            placeholder=placeholder,
            search_width=search_width,
            filter_width=filter_width,
            filters=filters,
            buttons=buttons,
        )
        self.toolbar.searchChanged.connect(lambda _t: self._on_filter_changed())
        self.toolbar.filterChanged.connect(lambda _k, _v: self._on_filter_changed())
        toolbar_lay.addWidget(self.toolbar)
        lay.addWidget(toolbar_wrap)

        # ---------------- 表格 ----------------
        # table_id = EXPORT_TITLE（如「资产台账」）：拖过的列宽按它记在本地偏好里，
        # 下次打开还是这个宽度。没起名字的页面（空标题）只可拖、不记忆。
        self.table = DataTable(self._columns, [], row_height=row_height,
                               header_height=header_height, multi_select=multi_select,
                               table_id=self.EXPORT_TITLE or None)
        self.table.setObjectName("TableScroll")
        self.table.setMinimumHeight(200)
        self.table.rowActivated.connect(self.rowActivated.emit)
        self.table.actionTriggered.connect(self.actionTriggered.emit)
        lay.addWidget(self.table, 1)

        # ---------------- 空态 ----------------
        # 后端未接入时，表格区显示"功能未完成开发"。
        # 注意：这里**只替换表格内容区** —— 工具条（搜索/筛选）、表头、分页条全部保留，
        # 使用者仍能看出"这一页将来会是什么样子、能筛什么"。
        self.empty = EmptyState(
            icon="inbox",
            title=self._empty_text,
            description=NOT_IMPLEMENTED_DESC,
            compact=True,
        )
        self.empty.setVisible(False)
        lay.addWidget(self.empty, 1)

        # ---------------- 分页 ----------------
        footer = QWidget()
        footer.setObjectName("CardFooter")
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(16, 0, 16, 14)
        footer_lay.setSpacing(0)

        self.pagination = Pagination(total=0, page=1, page_size=self._page_size)
        self.pagination.pageChanged.connect(self._on_page_changed)
        self.footer = footer

        if page_size_options:
            # ⚠️ **不许传 width**：这里原写的是 `width=104` —— 一个猜出来的数，
            #    它**绕过了 `Select` 的按内容自适应**，而 104 恰好是按
            #    "控件内消耗 = 46" 那个错口径算出来的地板宽。真实消耗是 60，
            #    于是「10 条/页」的文字区只剩 44 点、比文本本身（52 点）窄 8 点 ——
            #    全站 12 个分页器的「每页条数」下拉都在裁掉最后一个字
            #    （2026-10-08 全站扫描用 Qt 自己的矩形抓出）。交给自适应即可。
            size_select = Select(
                [f"{n} 条/页" for n in page_size_options], variant="filled"
            )
            size_select.setCurrentText(f"{self._page_size} 条/页")
            size_select.currentTextChanged.connect(self._on_page_size_changed)
            self.pagination.add_tail_widget(size_select)

        footer_lay.addWidget(self.pagination)
        lay.addWidget(footer)

        card.add(inner, 1)
        return card

    # -----------------------------------------------------------------
    # 数据
    # -----------------------------------------------------------------
    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        """设置**全量**数据，内部按当前页切片。"""
        self._all_rows = rows
        self.pagination.set_total(len(rows))
        self._page = self.pagination.current_page()
        self._render()

    def set_empty_text(self, title: str, description: str | None = None) -> None:
        """改空态文案（接了真数据的页面用）。

        默认空态是「功能未完成开发」——那是"功能还没做"的如实表现。
        页面接上真数据之后，空列表变成**真实状态**（查过了，就是没有），
        应改成人话（如「还没有资产」），不能让使用者误以为功能还是没做。

        ⚠️ 这里给的文案只在**核心连上**时生效：核心没连上时"还没有资产"是假话
        （数据根本没取到），空态会换成「核心程序未连接」——见 `_render`。
        """
        self._empty_text = title
        self._empty_desc = description if description is not None else NOT_IMPLEMENTED_DESC
        self.empty.set_text(title, description)

    def set_notice(self, widget: QWidget | None) -> None:
        """在工具条下面挂一条**页面级提示**（可选；再传一次会换掉旧的）。

        ⚠️ 为什么需要这个插槽：有些提示**属于整页、不属于某一行** ——
        例如"这类工具还没接上，该怎么接"。以前这种内容只能塞进**空态说明**，
        于是**表里一有数据，引导就消失了**，而"没接上"这件事并没有消失
        （需求 REQ-VULN-02 的 F1 要的正是"空态与非空态都要看得到"）。

        ⚠️ **不重建、只换挂**：调用方通常一次建好、之后只切 `setVisible()` ——
        每次刷新都重建控件会闪，也会把焦点与滚动位置弄丢（§6.1.3 同一条道理）。
        """
        if self._notice is not None:
            self._notice.setParent(None)
            self._notice.deleteLater()
            self._notice = None
        if widget is None:
            return
        self._notice = widget
        # 0 = 工具条；提示插在它下面、表格上面。
        self._inner_lay.insertWidget(1, widget)

    def set_empty_action(self, text: str | None, on_action=None) -> None:
        """（可选）给空态一个操作按钮 / 收起它（见 `EmptyState.set_action`）。

        ⚠️ 为什么空态需要按钮：**空列表往往正是最该给入口的时候** ——
        「POC 库里一条规则都没有」对新使用者不是"没有数据"，而是
        "我现在该做什么"（需求 REQ-VULN-01 F3：空态给主按钮）。
        只留一句文案不给出路，等于让人自己去找。

        ⚠️ 传空 = 收起：**核心没连上时不许给一个点了必然失败的入口**（假入口）。
        """
        self.empty.set_action(text, on_action)
        self.empty.setVisible(not bool(self._all_rows))

    def _render(self) -> None:
        start = (self._page - 1) * self._page_size
        self._page_rows = self._all_rows[start:start + self._page_size]
        self.table.set_rows(self._page_rows)
        has_rows = bool(self._all_rows)
        self.table.setVisible(has_rows)
        if not has_rows:
            # 空态文案按"核心连没连上"二选一（`empty_state_notice` 是唯一出处）：
            # 核心没连上时说"还没有 XX"是假话 —— 数据根本没取到，使用者会跑去
            # 翻自己的筛选条件。集中在这一处，各列表页不必各写一遍。
            self.empty.set_text(
                *((self._empty_text, self._empty_desc) if backend_ready()
                  else empty_state_notice())
            )
        self.empty.setVisible(not has_rows)

    def rows(self) -> list[dict[str, Any]]:
        """全量数据。"""
        return self._all_rows

    def page_rows(self) -> list[dict[str, Any]]:
        """当前页数据。"""
        return self._page_rows

    def row(self, index: int) -> dict[str, Any]:
        """当前页第 index 行。"""
        if 0 <= index < len(self._page_rows):
            return self._page_rows[index]
        return {}

    def total(self) -> int:
        return len(self._all_rows)

    # -----------------------------------------------------------------
    # 交互输入
    # -----------------------------------------------------------------
    def search_text(self) -> str:
        return self.toolbar.search.text()

    def set_search_text(self, text: str) -> None:
        """预填搜索框（跨页跳转带过滤条件用）。

        与手工输入同一通路：setText 触发 textChanged → 刷新。
        """
        self.toolbar.search.set_text(text)

    def filter_value(self, key: str) -> str:
        widget = self.toolbar.select(key)
        return widget.currentText() if widget is not None else ""

    def set_filter_value(self, key: str, value: str, *, fresh_options: list[str] | None = None) -> bool:
        """把某个筛选**就地**设成指定值（**屏蔽信号**，不触发 refresh）。

        返回"值是否真的变了" —— 调用方据此决定要不要重取数据（见
        `set_project_filter`）。

        ## 为什么需要它（2026-10-09）

        四个列表页的「项目」筛选要**跟着当前项目走**（切项目时自动切过来）。
        这类"程序性改值"不能走用户手动那条路：
        - 不屏蔽信号的话，`setCurrentText` 会触发 `currentTextChanged` → 刷新，
          调用方再刷一次就是两次取数；
        - 目标值可能**不在选项里**（如刚建的项目还没进这份名单）——
          `fresh_options` 给的正好就是"现取的最新名单"，补上之后再选，不会静默失败。
        """
        widget = self.toolbar.select(key)
        if widget is None or not value:
            return False
        before = widget.currentText()
        widget.blockSignals(True)
        try:
            if fresh_options is not None and widget.findText(value) < 0:
                widget.set_options(list(fresh_options))
            if widget.findText(value) >= 0 and widget.currentText() != value:
                widget.setCurrentText(value)
        finally:
            widget.blockSignals(False)
        return widget.currentText() != before

    # -----------------------------------------------------------------
    # 「项目」筛选跟随当前项目（2026-10-09）
    # -----------------------------------------------------------------
    def track_current_project(self, options_source: Callable[[], list[str]]) -> None:
        """让本页的「项目」筛选**跟随当前项目**（初始对齐 + 订阅切换）。

        ## 为什么要跟

        「当前项目」是全软件唯一的背景设定（见 `services.session`）—— 使用者在
        顶栏切到哪个项目，各列表就该看哪个项目；切到「全部项目」时所有列表
        都回到"不筛"、显示全部信息。不跟的话会出现"顶栏在 A 项目、列表还是
        全部混合"的口径打架（所有者 2026-10-09 裁定统一为跟随）。

        ## 实现要点

        - `options_source` = **含归档**的项目名单取数（与筛选下拉同一份，
          如 `services.vuln.projects`）——目标值不在页面手上这份旧选项里时
          现取一次补上（刚建的项目、或页面建得比切换早）。
        - 与用户手动改值**走同一条程序通路**（`set_filter_value` 屏蔽信号 +
          调用方显式 `refresh()`）：只多刷"值真的变了"的那一次。
        - 订阅传的是**本页的绑定方法**（`services.base.Signal` 要求可被弱引用
          的对象方法，别传就地闭包——出了作用域会静默失效）。
        """
        self._project_options_source = options_source
        self._apply_current_project(services.session.current_project())
        services.session.projectChanged.connect(self._on_project_context_changed)

    def _project_filter_options(self) -> list[str]:
        """现取「项目」筛选的完整选项：「全部项目」+（源名单，通常含归档）。"""
        source = self._project_options_source
        return [ALL_PROJECTS, *(source() if source is not None else [])]

    def _apply_current_project(self, name: str) -> bool:
        """把「项目」筛选对齐到当前项目的值；返回"值是否真的变了"。

        ⚠️ 「现取名单」**只在目标不在旧选项里时才执行**（懒求值）——
        无条件取的话，每次构造 / 每次切项目都会多打一次项目名单查询，
        而绝大多数时候目标本来就找得到。快照脚本的调用轨迹会照出这种多余动作。
        """
        value = name or ALL_PROJECTS
        select = self.toolbar.select("project")
        fresh = None
        if select is not None and select.findText(value) < 0:
            fresh = self._project_filter_options()
        return self.set_filter_value("project", value, fresh_options=fresh)

    def _on_project_context_changed(self, name: str) -> None:
        """服务层说当前项目变了 → 项目筛选跟着换；变了就重取（口径同步收口）。"""
        if self._apply_current_project(name):
            self.refresh()

    # -----------------------------------------------------------------
    # 导出（通用）—— 子类**只声明 `EXPORT_COLUMNS` / `EXPORT_TITLE`** 即可
    # -----------------------------------------------------------------
    def export_spec(self) -> ExportSpec | None:
        """本页能导出什么；`None` = 这一页没有可导出的列表。

        默认实现只看两个类属性。子类要导的东西不是"本页这几列"时（例如
        项目详情要导的是一份组合报告，不是这张表），覆写本方法即可。
        """
        if not self.EXPORT_COLUMNS or not self.EXPORT_TITLE:
            return None
        return ExportSpec(columns=self.EXPORT_COLUMNS, title=self.EXPORT_TITLE)

    def _filter_label(self, key: str) -> str:
        """筛选条件的**人话标签**：取该下拉第一项去掉「全部」。

        全平台的下拉第一项都是「全部X」（全部状态 / 全部类型 / 全部严重程度）——
        这是既有约定，比另开一张"键 → 标签"表可靠（那张表迟早和界面对不上）。
        拿不准时退回用键名，不编。
        """
        for item_key, options in self._filters:
            if item_key == key and options:
                first = str(options[0])
                if first.startswith("全部") and len(first) > 2:
                    return first[2:]
                break
        return key

    def filters_description(self) -> str:
        """把当前筛选说成人话，写进报告抬头。

        下拉里的第一项是「全部X」——那不是筛选条件，不写进报告
        （否则每份报告都写着"状态=全部状态"，等于没说）。
        """
        parts: list[str] = []
        keyword = self.search_text().strip()
        if keyword:
            parts.append(f"关键词={keyword}")
        for key, _options in self._filters:
            value = self.filter_value(key)
            if value and not value.startswith("全部"):
                parts.append(f"{self._filter_label(key)}={value}")
        return " · ".join(parts) if parts else "全部（未筛选）"

    def export_filtered(self, notify: Callable[[str], None]) -> None:
        """把**当前筛选出的全部行**导出（Markdown / CSV，格式在「另存为」里选）。

        ⚠️ 这里导的不是"勾选的行"：全平台**只有漏洞列表有勾选框**
        （`multi_select=True`），其余列表没有。菜单上写着「批量导出」时，
        导的就是**当前筛选出的这一批** —— 说清这一点，别让人以为漏了勾选。
        """
        spec = self.export_spec()
        if spec is None:
            # 没声明导出列 = **这一块的数据还没接上**（`ApiProvider` 里没有对应取数）。
            # 如实说"未接入"，不要说"没有列表" —— 列表是有的，缺的是数据。
            notify(f"导出：{NOT_READY_TEXT}")
            return
        export_rows(
            self,
            self.rows(),
            spec,
            scope_desc="当前列表的筛选结果",
            filters_desc=self.filters_description(),
            notify=notify,
        )

    def current_page(self) -> int:
        return self._page

    def current_page_size(self) -> int:
        return self._page_size

    def reset_page(self) -> None:
        self._page = 1
        self.pagination.go_to(1)

    # -----------------------------------------------------------------
    def _on_filter_changed(self) -> None:
        self._page = 1
        self.filterChanged.emit()

    def _on_page_changed(self, page: int) -> None:
        self._page = page
        self._render()

    def _on_page_size_changed(self, text: str) -> None:
        try:
            size = int(text.split()[0])
        except (ValueError, IndexError):
            return
        self._page_size = size
        self._page = 1
        self.pagination.set_page_size(size)
        self.pagination.set_total(len(self._all_rows))
        self._render()
