"""知识库 · Payload 速查视图（B2 建成；内网辅助范式重构批 2026-10-01）。

本文件是**组装层**：目录栏 / 详情面板在 `quickref/` 包里，布局与交互范式
对齐本产品旧版「内网辅助」页（两栏 QSplitter：左目录树｜右 空态/详情 栈），
视觉全部走 SagePT 现有组件与 tokens，不引入新设计。

交互范式（内网辅助同款，V1.2 两处所有者裁定修订）：
    · 树=分类→子分类→条目三层（子分类无数据的条目直挂分类下），叶子=条目，
      点中即出详情；「← 返回列表」钮已删 —— 回条目选择页 = 重新点本页签
      （on_enter → refresh 带回着陆页；切换子页签同样回着陆页）；
    · 侧栏搜索进服务端过滤（I-2 能搜命令正文），命中结果重建树并展开；
    · 详情内「筛选当前 Payload…」客户端过滤命令卡，「复制当前列表」
      复制筛选后全部命令（I-7 的新口径）。

⚠️ 三条红线（改任一条都先改设计）：
  · **L-1 只复制不执行** —— 本视图与 quickref 包没有任何"执行/运行"
    控件，将来也不加（执行走「建任务 → 执行器」另批）；
  · **L-2 同名不同物** —— 工具命令子页签是"用法说明书"，与「工具与集成」
    的已登记工具互不相通；
  · **L-3 变量值只在界面内存** —— 「目标地址」输入框的值只用于本视图内的
    文本替换，不落库、不同步、不进日志：它不会被放进任何请求体，本视图
    也没有任何能把值发出去的路径。

数据来源：速查台是"主"（payload_items / tool_commands），知识库是它的
"投影"（B3）：写入（种子/导入）的同一事务里核心自动投影，条目元信息卡上的
「同步状态」是真状态（失败用警示色 G-7）；知识库检索命中可经 focus_item()
跳回本视图原条目（I-9 深链）。树 / 详情 / 命令正文全部吃核心真数据。

验收契约（端到端 ㉝ 与 audit_ui ⑮⑯ 依赖的属性，重命名先改验收脚本）：
    kind_tabs / search / count_label / import_btn / tree /
    offline_empty / detail_scroll / target_input / mode_switch /
    _items / _detail / _CmdBlock（从本模块 re-export）
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QSplitter, QStackedWidget,
    QVBoxLayout, QWidget,
)

from ....infrastructure.providers import backend as backend_state
from ....services import services
from ...theme import tokens
from ...widgets.empty_state import EmptyState
from .quickref import adapter
from .quickref.detail_view import DetailPane
from .quickref.sidebar import KIND_CODES, CategorySidebar
from .quickref.step_item import _CmdBlock  # noqa: F401 — e2e 契约 re-export

__all__ = ["QuickrefView", "_CmdBlock"]

_KINDS = list(KIND_CODES.values())

#: 条目选择页「分类快捷卡」的可视高度上限（px = 10 行 × 34 + 9 × 4 间距）。
#: 卡片本身保持自然高度（`CONTROL["nav_item"]`），超上限就**滚动**——
#: 2026-10-26 真机缺陷：真库 41 个分类时整列卡被塞进固定高度，
#: 每张被压到 5px、文字只剩一条线（截图即此状）。
#: 取整 10 行，滚动区底边正好落在卡的间隙上，不会露出半张卡。
_CARDS_MAX_H = 380

#: 分类快捷卡的列宽（内网辅助范式同一版心）。
_CARDS_COL_W = 620


class QuickrefView(QWidget):
    """「Payload 速查」页签（第 4 页签，B2；内网辅助范式）。"""

    #: 请求打开导入弹窗（页面层编排：守卫 → 弹窗 → 服务 → 刷新）。
    importRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        self._kind = "payload"
        self._items: list[dict] = []
        self._detail: dict | None = None
        self._pending_focus_id = ""
        self._side_sizes: list[int] | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---- 两栏（内网辅助范式：左目录栏 | 右 空态/详情 栈）----
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.setHandleWidth(1)

        self.sidebar = CategorySidebar()
        self.kind_tabs = self.sidebar.kind_tabs
        self.search = self.sidebar.search
        self.count_label = self.sidebar.count_label
        self.import_btn = self.sidebar.import_btn
        self.tree = self.sidebar.tree
        self.tree.setObjectName("quickref_tree")
        self.kind_tabs.changed.connect(self._on_kind_changed)
        self.search.textChanged.connect(self._on_search_changed)
        self.sidebar.entrySelected.connect(self._on_entry_selected)
        self.sidebar.importRequested.connect(self.importRequested.emit)
        self.sidebar.collapsedChanged.connect(self._on_collapsed)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_picker())      # 0 条目选择页（空态）
        self.detail = DetailPane()
        self.detail.copied.connect(self._notify)
        self.stack.addWidget(self.detail)               # 1 详情
        self.offline_empty = EmptyState(
            icon="zap", title="核心未连接",
            description="先连上核心再查速查台；连接后这里会列出全部条目。",
        )
        self.stack.addWidget(self.offline_empty)        # 2 离线诚实空态
        self.stack.setCurrentIndex(2)

        self.split.addWidget(self.sidebar)
        self.split.addWidget(self.stack)
        self.split.setSizes([300, 940])
        root.addWidget(self.split, 1)

        # 搜索去抖（I-2 实时刷新；250ms 停顿才发请求）。
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._load)

    # ------------------------------------------------------------------
    # 条目选择页（内网辅助空态：标题 + 分类快捷卡，点卡片直达该分类首条）
    # ------------------------------------------------------------------
    def _build_picker(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addStretch(2)
        self._picker_title = QLabel("选择一个条目")
        self._picker_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._picker_title.setStyleSheet(
            f"font-size: {tokens.FONT_SIZE['h1']}px; font-weight: 700;")
        lay.addWidget(self._picker_title)
        self._picker_sub = QLabel("从左侧目录选择条目，查看说明、命令、攻击链与防护建议")
        self._picker_sub.setObjectName("Muted")
        self._picker_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._picker_sub.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};")
        lay.addWidget(self._picker_sub)
        lay.addSpacing(20)

        # 分类快捷卡列表：卡保持自然高度，卡多了滚动（绝不压缩 —— 见 _CARDS_MAX_H）
        self._cards_scroll = QScrollArea()
        self._cards_scroll.setObjectName("quickref_picker_scroll")
        self._cards_scroll.setWidgetResizable(True)
        self._cards_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cards_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._cards_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # 容器样式表必须带选择器，否则会下发到卡内所有子控件（多出一圈边框）
        self._cards_scroll.setStyleSheet(
            "QScrollArea#quickref_picker_scroll { background: transparent;"
            " border: none; }"
            "QWidget#quickref_picker_host { background: transparent; }")

        host = QWidget()
        host.setObjectName("quickref_picker_host")
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        host_lay.setSpacing(0)

        self._cards_host = QVBoxLayout()
        self._cards_host.setContentsMargins(0, 0, 0, 0)
        self._cards_host.setSpacing(tokens.SPACE["xs"])
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        column = QWidget()
        column.setFixedWidth(_CARDS_COL_W)
        column.setLayout(self._cards_host)
        row.addWidget(column)
        row.addStretch(1)
        host_lay.addLayout(row)
        host_lay.addStretch(1)
        self._cards_scroll.setWidget(host)
        # 滚动条贴着卡列（不留到面板最右边当"孤零零一条竖线"）
        self._cards_scroll.setFixedWidth(_CARDS_COL_W + tokens.SPACE["md"])

        lay.addWidget(self._cards_scroll, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(3)
        return w

    def _render_picker(self, groups: list[tuple[str, list[dict]]]) -> None:
        while self._cards_host.count():
            item = self._cards_host.takeAt(0)
            if (w := item.widget()) is not None:
                w.deleteLater()
        need = 0
        for name, entries in groups:
            card = self._cat_card(name, len(entries))
            self._cards_host.addWidget(card)
            need += max(card.sizeHint().height(), card.minimumHeight())
        if groups:
            need += self._cards_host.spacing() * (len(groups) - 1)
        # 高度照实算：装得下就贴着内容高，装不下就封顶 + 滚动条
        self._cards_scroll.setFixedHeight(min(need, _CARDS_MAX_H) if groups else 1)
        self._cards_scroll.setVisible(bool(groups))
        self._cards_scroll.verticalScrollBar().setValue(0)

    def _cat_card(self, name: str, count: int) -> QWidget:
        card = QWidget()
        # 样式用 objectName 限定在卡片自身——裸 QWidget 选择器会把边框
        # 染到卡内所有子控件上（名称/条目数会多出一圈小边框）。
        card.setObjectName("quickref_cat_card")
        # 高度钉死（QSS 里没有 min-height，不会被盖掉）：卡再多也不许压扁
        card.setFixedHeight(tokens.CONTROL["nav_item"])
        card.setCursor(Qt.CursorShape.PointingHandCursor)

        h = QHBoxLayout(card)
        h.setContentsMargins(tokens.SPACE["sm"], tokens.SPACE["xs"],
                             tokens.SPACE["sm"], tokens.SPACE["xs"])
        name_lbl = QLabel(name)
        name_lbl.setStyleSheet("font-weight: 600;")
        h.addWidget(name_lbl)
        h.addStretch(1)
        hint = QLabel(f"{count} 条目　打开分类 ›")
        hint.setStyleSheet(f"color: {tokens.PALETTE['text_secondary']};")
        h.addWidget(hint)
        # 旧工程 CatCard 同款：悬停染青碧描边（V1.1 视觉保真）。
        _cfg, _cbg = tokens.tone("success")
        card.setStyleSheet(
            f"QWidget#quickref_cat_card {{ border: 1px solid {tokens.PALETTE['border']};"
            f" border-radius: {tokens.RADIUS['md']}px;"
            f" background: {tokens.PALETTE['bg_surface']}; }}"
            f"QWidget#quickref_cat_card:hover {{ border: 1px solid {_cfg};"
            f" background: {tokens.PALETTE['bg_surface']}; }}")

        def go() -> None:
            self.sidebar.select_first_entry(name)
        card.mouseReleaseEvent = lambda _ev: go()
        return card

    # ------------------------------------------------------------------
    # e2e 契约：详情相关控件在渲染期才存在，用 property 转发。
    # ------------------------------------------------------------------
    @property
    def detail_scroll(self):
        return self.detail.detail_scroll

    @property
    def target_input(self):
        return self.detail.target_input

    @property
    def mode_switch(self):
        return self.detail.mode_switch

    # ------------------------------------------------------------------
    # 生命周期（BasePage 约定）
    # ------------------------------------------------------------------
    def on_enter(self) -> None:
        """页签进入 —— 与 refresh 同一件事。"""
        self.refresh()

    def refresh(self) -> None:
        """整页刷新（进页签 / 导入后 / 深链）。构造期不取数。"""
        if not backend_state.BACKEND_READY:
            self.import_btn.setEnabled(False)
            self.count_label.setText("—")
            self.sidebar.tree.clear()
            self.detail.clear("核心未连接", "先连上核心再查速查台。")
            self.stack.setCurrentIndex(2)
            return
        self.import_btn.setEnabled(True)
        self._load()

    # ------------------------------------------------------------------
    # 取数
    # ------------------------------------------------------------------
    def _load(self) -> None:
        keyword = self.search.text() if hasattr(self, "search") else ""
        self._items = services.knowledge.payload_items(
            kind=self._kind, keyword=keyword)
        groups = adapter.group_entries(self._items)
        self.sidebar.render(groups, kind=self._kind)
        self.count_label.setText(f"共 {len(self._items)} 个")
        self._render_picker(groups)

        if not self._items:
            if keyword.strip():
                self._picker_title.setText("没有匹配的条目")
                self._picker_sub.setText(f"换个关键词试试：「{keyword.strip()}」")
            else:
                self._picker_title.setText("暂无数据")
                self._picker_sub.setText(
                    "点左侧「导入 JSON」装全量数据；首次启动会自动装一份样例。")
            self.stack.setCurrentIndex(0)
            return

        self._picker_title.setText("选择一个条目")
        self._picker_sub.setText("从左侧目录选择条目，查看说明、命令、攻击链与防护建议")
        # I-9 深链：带着"要定位的条目"来的，树里选中它（触发详情渲染）。
        pending = self._pending_focus_id
        if pending:
            self._pending_focus_id = ""
            if not self.sidebar.select_entry(pending):
                self._notify("没有找到那条速查条目 —— 它可能已被重新导入覆盖")
                self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(0)

    # ------------------------------------------------------------------
    # 交互（I-1 ~ I-9）
    # ------------------------------------------------------------------
    def focus_item(self, kind: str, item_id: str) -> None:
        """切到对应子页签、清掉筛选，把目录树定位到那条并打开详情。

        找不到（条目刚被覆盖/删除）就如实提示，不静默、不假装定位成功。
        """
        if kind not in _KINDS:
            kind = "payload"
        self._kind = kind
        self.kind_tabs.blockSignals(True)          # 不发 changed：refresh 只跑一遍
        self.kind_tabs.set_current(_KINDS.index(kind), emit=False)
        self.kind_tabs.blockSignals(False)
        self.search.line_edit().blockSignals(True)  # 清关键词也不触发去抖重查
        self.search.set_text("")
        self.search.line_edit().blockSignals(False)
        self._pending_focus_id = item_id
        self.refresh()

    # ------------------------------------------------------------------
    def _on_kind_changed(self, index: int) -> None:
        self._kind = _KINDS[index]
        self.refresh()

    def _on_search_changed(self, _text: str) -> None:
        self._search_timer.start()

    def _on_entry_selected(self, item_id: str) -> None:
        detail = services.knowledge.payload_detail(self._kind, item_id)
        if detail is None:
            self.detail.render_error("条目不存在（可能刚被重新导入覆盖）")
            self.stack.setCurrentIndex(1)
            return
        self._detail = detail
        self.detail.render(adapter.detail_from_rpc(detail))
        self.stack.setCurrentIndex(1)

    def _on_collapsed(self, collapsed: bool) -> None:
        """目录栏收起/恢复：记住并还原分栏宽度（内网辅助同款）。"""
        if collapsed:
            self._side_sizes = self.split.sizes()
            total = sum(self._side_sizes) or 1
            self.split.setSizes([28, total - 28])
        else:
            sizes = self._side_sizes or [300, max(self.split.width() - 300, 300)]
            self.split.setSizes(sizes)

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
