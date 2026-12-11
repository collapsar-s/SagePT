"""目录栏 —— 内网辅助范式（旧工程 inner_page.py 的 _build_side）。

能力：
    · 子页签行：Payload | 工具命令 + 行尾收起「‹」（收起后窄条「»」点击恢复
      —— V1.2 删模块标题行、V1.3 把收起钮并入本行，目录栏顶部不留空白带）；
    · 搜索框：关键词进服务端过滤（I-2，能搜命令正文），命中结果重建树；
    · 控制行：展开 | 折叠 | 共 N 个 | 导入 JSON（I-12 唯一写入口）；
    · 分类树（三层 = 分类加粗计数 → 子分类灰字计数 → 条目行尾 P/T 标记）；
      V1.3 去AI化：撤掉 V1.2 的逐分类彩色语义图标——每行一格同色图标正是
      "AI 生成界面"的典型观感，朴素文本树才是专业工具的样子；
      V1.6 分类/子分类行整行可点切换展开（所有者红框裁定 2026-10-02：
      只认最左侧三角才能展开太隐蔽，点行体任意处都要有反应）；
    · 空态诚实标签（树为空时）。

与内网辅助的差异（如实登记）：
    · 树初始折叠 —— 速查台 790+379 条全展开会淹没树；搜索命中时自动展开；
    · 子页签 / 导入是速查台业务件，内网辅助没有；
    · 模块标题行删除（内网辅助有「内网辅助」标题）。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QHeaderView, QLabel, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ....theme import tokens
from ....widgets.button import GhostButton, SecondaryButton
from ....widgets.inputs import SearchBox
from ....widgets.tabs import Tabs

KIND_TABS = ["Payload", "工具命令"]
KIND_CODES = {"Payload": "payload", "工具命令": "tool"}


class CategorySidebar(QWidget):
    """左栏：标题 + 收起钮 + 子页签 + 搜索 + 控制行 + 分类树 + 恢复窄条。"""

    #: 点中条目叶子（id）。
    entrySelected = pyqtSignal(str)
    #: 请求打开导入弹窗（页面层编排：守卫 → 弹窗 → 服务 → 刷新）。
    importRequested = pyqtSignal()
    #: 目录栏收起/恢复（视图层据此调整分栏宽度）。
    collapsedChanged = pyqtSignal(bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("quickref_sidebar")

        body = self.side_body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 0, 8, 0)
        lay.setSpacing(tokens.SPACE["xs"])

        # 子页签行（目录栏第一行）：Payload | 工具命令，行尾收起「‹」。
        # V1.2 删标题行后残留了一行只有收起钮的空白带（所有者红框点名的
        # 问题），V1.3 把收起钮并入本行，顶部不再有空行。
        self.collapse_btn = QToolButton()
        self.collapse_btn.setObjectName("quickref_side_toggle")
        self.collapse_btn.setText("‹")
        self.collapse_btn.setToolTip("收起目录")
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.clicked.connect(lambda: self.set_collapsed(True))
        self.kind_tabs = Tabs(KIND_TABS, current=0)
        self.kind_tabs.setObjectName("quickref_kind_tabs")
        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        top_row.addWidget(self.kind_tabs, 1)
        top_row.addWidget(self.collapse_btn)
        lay.addLayout(top_row)

        self.search = SearchBox("搜索条目 / 标签…")
        self.search.setObjectName("quickref_search")
        lay.addWidget(self.search)

        # 一键展开 / 折叠 + 条目总数 + 导入（紧凑左对齐）。
        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.expand_btn = SecondaryButton("展开", size="sm")
        self.expand_btn.setObjectName("quickref_expand")
        self.collapse_all_btn = SecondaryButton("折叠", size="sm")
        self.collapse_all_btn.setObjectName("quickref_collapse_all")
        ctrl.addWidget(self.expand_btn)
        ctrl.addWidget(self.collapse_all_btn)
        self.count_label = QLabel("共 0 个")
        self.count_label.setObjectName("quickref_count")
        # 共 N 个：薄荷底青字 chip（旧工程 WikiChip 同款，V1.1 视觉保真）。
        _cfg, _cbg = tokens.tone("success")
        self.count_label.setStyleSheet(
            f"color: {_cfg};"
            f"background: {_cbg};"
            f"border-radius: {tokens.RADIUS['sm']}px; padding: 2px 8px;"
            f"font-size: {tokens.FONT_SIZE['small']}px; font-weight: 600;")
        ctrl.addWidget(self.count_label)
        ctrl.addStretch(1)
        self.import_btn = GhostButton("导入 JSON", icon="upload", size="sm")
        self.import_btn.setObjectName("quickref_import")
        self.import_btn.clicked.connect(self.importRequested.emit)
        ctrl.addWidget(self.import_btn)
        lay.addLayout(ctrl)

        self.tree = QTreeWidget()
        self.tree.setObjectName("quickref_tree")
        self.tree.setHeaderHidden(True)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        self.tree.setUniformRowHeights(True)
        # 选中叶=薄荷底青字（旧工程 WikiTree 同款）；实例级样式表只覆盖
        # 本树的选中态，不触动全局 QTreeView 规则。
        _tfg, _tbg = tokens.tone("success")
        self.tree.setStyleSheet(
            f"QTreeWidget {{ background: transparent; border: none;"
            f" selection-background-color: {_tbg};"
            f" selection-color: {_tfg}; }}"
            f"QTreeWidget::item {{ height: 28px; }}"
            f"QTreeWidget::item:selected {{ background: {_tbg};"
            f" color: {_tfg}; }}"
            f"QTreeWidget::item:hover {{"
            f" background: {tokens.PALETTE['bg_hover']}; }}")
        # 第 0 列条目名自动伸展，第 1 列固定宽放 P/T 标记（V1.2）。
        self.tree.setColumnCount(2)
        _header = self.tree.header()
        _header.setStretchLastSection(False)
        _header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        _header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.tree.setColumnWidth(1, 26)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        # V1.6：分类/子分类行整行可点切换展开 —— itemClicked 只在行体
        # 点击时发（点三角走 Qt 原生展开、不发本信号，离屏实测），两条
        # 入路各切一次、互不重复；双击是原生切一次、信号静默，同样恰好
        # 一次。条目叶子不进本处理器（点叶子=开详情，不切换展开）。
        self.tree.itemClicked.connect(self._on_item_clicked)
        lay.addWidget(self.tree, 1)

        self.empty_label = QLabel("该子页签下暂无条目")
        self.empty_label.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};")
        self.empty_label.setVisible(False)
        lay.addWidget(self.empty_label)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.side_body, 1)

        # 收起后的窄条（点击恢复）。
        self.side_strip = QToolButton()
        self.side_strip.setObjectName("quickref_side_strip")
        self.side_strip.setText("»")
        self.side_strip.setToolTip("展开目录")
        self.side_strip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.side_strip.setFixedWidth(26)
        self.side_strip.clicked.connect(lambda: self.set_collapsed(False))
        self.side_strip.setVisible(False)
        outer.addWidget(self.side_strip, 0, Qt.AlignmentFlag.AlignTop)

        self.expand_btn.clicked.connect(self.tree.expandAll)
        self.collapse_all_btn.clicked.connect(self.tree.collapseAll)

    # -----------------------------------------------------------------
    def render(self, groups: list[tuple[str, list[dict]]], *, kind: str) -> None:
        """用分组条目重建树（取数在视图层，本组件只管渲染）。

        三层结构：分类（加粗+计数）→ 子分类（灰字+计数，子分类无数据时
        条目直接挂分类下）→ 条目（行尾 P/T 标记列）。分类/子分类节点不可选；
        搜索词非空时展开全部（命中跨分类可见），否则保持折叠。
        V1.3 去AI化：不再给分类配彩色图标——朴素文本树即专业观感。
        """
        _fg, _bg = tokens.tone("success")
        badge = "P" if kind == "payload" else "T"
        badge_tip = "Payload 条目" if kind == "payload" else "工具命令条目"
        badge_font = QFont()
        badge_font.setPixelSize(tokens.FONT_SIZE["tiny"])
        badge_font.setBold(True)
        sub_fg = QColor(tokens.PALETTE["text_secondary"])

        self.tree.blockSignals(True)
        self.tree.clear()
        for name, entries in groups:
            top = QTreeWidgetItem([f"{name}（{len(entries)}）"])
            top.setFlags(top.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            top.setData(0, Qt.ItemDataRole.UserRole, ("cat", name))
            self.tree.addTopLevelItem(top)

            # 子分类分组（保持首现顺序）；子分类为空的条目直接挂分类下。
            subs: dict[str, list[dict]] = {}
            bare: list[dict] = []
            for it in entries:
                sub = str(it.get("subcategory", "") or "").strip()
                if sub:
                    subs.setdefault(sub, []).append(it)
                else:
                    bare.append(it)
            for sub, items in subs.items():
                sub_node = QTreeWidgetItem([f"{sub}（{len(items)}）"])
                sub_node.setFlags(sub_node.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                sub_node.setForeground(0, QBrush(sub_fg))
                sub_node.setData(0, Qt.ItemDataRole.UserRole, ("sub", sub))
                top.addChild(sub_node)
                for it in items:
                    sub_node.addChild(self._leaf_item(it, badge, badge_tip,
                                                      badge_font, _fg))
            for it in bare:
                top.addChild(self._leaf_item(it, badge, badge_tip,
                                             badge_font, _fg))
        if self.search.text().strip():
            self.tree.expandAll()
        self.tree.blockSignals(False)
        has = bool(groups)
        self.tree.setVisible(has)
        self.empty_label.setVisible(not has)

    @staticmethod
    def _leaf_item(it: dict, badge: str, badge_tip: str, badge_font: QFont,
                   badge_color: str) -> QTreeWidgetItem:
        child = QTreeWidgetItem([str(it.get("title", "") or "（无标题）")])
        child.setData(0, Qt.ItemDataRole.UserRole, ("entry", str(it.get("id", ""))))
        tip = str(it.get("subcategory", "") or "")
        child.setToolTip(0, f"{tip} · {child.text(0)}" if tip else child.text(0))
        child.setText(1, badge)
        child.setFont(1, badge_font)
        child.setForeground(1, QBrush(QColor(badge_color)))
        child.setTextAlignment(
            1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        child.setToolTip(1, badge_tip)
        return child

    def _find_entry(self, item_id: str) -> QTreeWidgetItem | None:
        """深度优先找条目叶子（分类→子分类任意深度）。"""
        stack = [self.tree.topLevelItem(i)
                 for i in range(self.tree.topLevelItemCount())]
        while stack:
            node = stack.pop()
            data = node.data(0, Qt.ItemDataRole.UserRole) or ("", "")
            if data[0] == "entry" and data[1] == item_id:
                return node
            stack.extend(node.child(j) for j in range(node.childCount()))
        return None

    def _reveal(self, node: QTreeWidgetItem) -> None:
        """展开祖先链并选中滚动到该节点。"""
        cursor: QTreeWidgetItem | None = node
        while cursor is not None:
            cursor.setExpanded(True)
            cursor = cursor.parent()
        self.tree.setCurrentItem(node)
        self.tree.scrollToItem(node)

    def select_entry(self, item_id: str) -> bool:
        """定位条目叶子并选中（触发 entrySelected）；找不到返回 False。"""
        node = self._find_entry(item_id)
        if node is None:
            return False
        self._reveal(node)
        return True

    def select_first_entry(self, category: str = "") -> bool:
        """选中某分类下第一条条目叶子（空态分类卡入口）；无则 False。"""
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            data = top.data(0, Qt.ItemDataRole.UserRole) or ("", "")
            if category and data[1] != category:
                continue
            # 深度优先找第一条条目（子分类层与直挂条目混排时也成立）。
            stack = list(reversed([top.child(j)
                                   for j in range(top.childCount())]))
            while stack:
                node = stack.pop()
                node_data = node.data(0, Qt.ItemDataRole.UserRole) or ("", "")
                if node_data[0] == "entry":
                    self._reveal(node)
                    return True
                stack.extend(reversed([node.child(j)
                                       for j in range(node.childCount())]))
        return False

    def set_collapsed(self, collapsed: bool) -> None:
        self.side_body.setVisible(not collapsed)
        self.side_strip.setVisible(collapsed)
        self.collapsedChanged.emit(collapsed)

    # -----------------------------------------------------------------
    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """V1.6：点分类/子分类行任意位置（两列都算）切换展开折叠。"""
        data = item.data(0, Qt.ItemDataRole.UserRole) or ("", "")
        if data[0] in ("cat", "sub") and item.childCount():
            item.setExpanded(not item.isExpanded())

    def _on_selection(self) -> None:
        items = self.tree.selectedItems()
        if not items:
            return
        kind_tag, value = items[0].data(0, Qt.ItemDataRole.UserRole) or ("", "")
        if kind_tag == "entry" and value:
            self.entrySelected.emit(value)
