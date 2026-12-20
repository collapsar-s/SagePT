"""SagePT 全局样式表（QSS）。

由 Design Tokens 生成，是全平台唯一的样式来源。
业务页面 / 组件一律通过 objectName 或动态属性（role / tone / active ...）命中这里的规则，
禁止在页面内部写独立样式。
"""

from __future__ import annotations

from string import Template

from . import assets
from .tokens import (
    PALETTE,
    RADIUS,
    CONTROL,
    FONT_SIZE,
    font_qss_stack,
    mono_qss_stack,
)

# ---------------------------------------------------------------------
# 模板
# ---------------------------------------------------------------------
_TEMPLATE = Template(
    """
/* ==================================================================
   0. 全局
   ================================================================== */
* { outline: none; }

QWidget {
    font-family: $font_stack;
    font-size: ${fs_body}px;
    color: $text_primary;
    background: transparent;
}

QMainWindow, QDialog { background: $bg_app; }

QToolTip {
    background: $tooltip_bg;
    color: $tooltip_fg;
    border: none;
    border-radius: ${radius_sm}px;
    padding: 6px 9px;
    font-size: ${fs_small}px;
}

/* ==================================================================
   1. 主框架
   ================================================================== */
#ContentArea { background: $bg_app; }
#PageScroll, #PageScroll > QWidget > QWidget { background: transparent; }
#PageScroll { border: none; }

/* ==================================================================
   2. Sidebar
   ================================================================== */
#Sidebar {
    background: $bg_surface;
    border-right: 1px solid $border;
}
#SidebarHeader { border-bottom: 1px solid $divider; }
#SidebarLogoText {
    font-size: ${fs_h3}px;
    font-weight: 600;
    color: $text_primary;
    letter-spacing: 0.3px;
}
#SidebarNav { background: transparent; }
#NavGroupLabel {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    letter-spacing: 0.4px;
    background: transparent;
}
#NavItem { border-radius: ${radius_md}px; background: transparent; }
#NavItem QLabel { background: transparent; color: $text_secondary; font-size: ${fs_body}px; }
#NavItem:hover { background: $bg_hover; }
#NavItem:hover QLabel { color: $text_primary; }
#NavItem[active="true"] { background: $primary_soft; }
#NavItem[active="true"] QLabel { color: $primary; font-weight: 600; }
#NavChild { border-radius: ${radius_sm}px; background: transparent; }
#NavChild QLabel { background: transparent; color: $text_tertiary; font-size: ${fs_caption}px; }
#NavChild:hover { background: $bg_hover; }
#NavChild:hover QLabel { color: $text_primary; }
#NavChild[active="true"] { background: $primary_soft; }
#NavChild[active="true"] QLabel { color: $primary; font-weight: 600; }
#SidebarFooter { border-top: 1px solid $divider; background: transparent; }
#SidebarFooterHint { color: $text_tertiary; font-size: ${fs_tiny}px; }
#SidebarFooterStatus { color: $text_secondary; font-size: ${fs_caption}px; font-weight: 500; }

/* ==================================================================
   3. TopBar
   ================================================================== */
#TopBar {
    background: $bg_surface;
    border-bottom: 1px solid $border;
}
#BreadcrumbRoot { color: $text_tertiary; font-size: ${fs_body}px; }
#BreadcrumbSep { color: $text_disabled; font-size: ${fs_body}px; }
#BreadcrumbCurrent { color: $text_primary; font-size: ${fs_body}px; font-weight: 600; }
#TopBarDivider { background: $divider; }
#TopBarSearch {
    background: $bg_muted;
    border: 1px solid transparent;
    border-radius: ${radius_pill}px;
    padding: 0 12px 0 0;
    color: $text_primary;
    font-size: ${fs_body}px;
}
#TopBarSearch:focus {
    background: $bg_surface;
    border: 1px solid $primary;
}
#TopBarSearch::placeholder { color: $text_tertiary; }

/* ==================================================================
   4. 卡片
   ================================================================== */
#Card {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#Card[flat="true"] { background: $bg_subtle; border-color: $divider; }
#CardTitle {
    font-size: ${fs_body_lg}px;
    font-weight: 600;
    color: $text_primary;
    background: transparent;
}
#CardSubtitle { font-size: ${fs_caption}px; color: $text_tertiary; background: transparent; }
/* 表格页的**页面级提示条**（`TablePage.set_notice`）：一句口径说明 ——
   它不属于某一行、也不属于空态，表里有数据时照样在（2026-10-08 关系链批首次使用）。 */
#TableNotice { font-size: ${fs_caption}px; color: $text_tertiary; background: transparent; }
#CardAction { color: $text_tertiary; font-size: ${fs_caption}px; background: transparent; }
#CardAction:hover { color: $primary; }
#CardLink { color: $text_tertiary; font-size: ${fs_caption}px; background: transparent; }
#CardLink:hover { color: $primary; }
#SectionDivider { background: $divider; }

/* ==================================================================
   5. 页面头
   ================================================================== */
#PageTitle { font-size: ${fs_h1}px; font-weight: 600; color: $text_primary; }
#PageDescription { font-size: ${fs_caption}px; color: $text_secondary; }
#PageHeader { background: transparent; }
#GreetingTitle { font-size: ${fs_display}px; font-weight: 600; color: $text_primary; }
#GreetingSubtitle { font-size: ${fs_body}px; color: $text_secondary; }

/* ==================================================================
   6. 统计块
   ================================================================== */
#StatTile { background: $bg_subtle; border: 1px solid $divider; border-radius: ${radius_md}px; }
#StatTile:hover { background: $primary_soft_hover; border-color: $primary_border; }
#StatTile[flat="true"] { background: transparent; border-color: transparent; }
#StatLabel { font-size: ${fs_small}px; color: $text_secondary; background: transparent; }
#StatValue { font-size: 22px; font-weight: 600; color: $text_primary; background: transparent; }
#StatDelta { font-size: ${fs_tiny}px; background: transparent; }
#StatIconBox { border-radius: ${radius_md}px; }

/* ==================================================================
   7. 按钮
   ================================================================== */
QPushButton {
    font-size: ${fs_body}px;
    border-radius: ${radius_md}px;
    padding: 0 14px;
    min-height: ${ctrl_button_content}px; /* 内容盒口径：+2px 边框 = ctrl_button 总高 */
    background: $bg_surface;
    color: $text_primary;
    border: 1px solid $border_strong;
}
QPushButton:hover { background: $bg_hover; border-color: $border_strong; }
QPushButton:pressed { background: $bg_muted; }
QPushButton:disabled { color: $text_disabled; background: $bg_subtle; border-color: $divider; }

QPushButton[role="primary"] {
    background: $primary;
    color: $primary_fg;
    border: 1px solid $primary;
    font-weight: 500;
}
QPushButton[role="primary"]:hover { background: $primary_hover; border-color: $primary_hover; }
QPushButton[role="primary"]:pressed { background: $primary_active; border-color: $primary_active; }
QPushButton[role="primary"]:disabled { background: $primary_border; border-color: $primary_border; color: $bg_surface; }

QPushButton[role="ghost"] { background: transparent; border-color: transparent; color: $text_secondary; }
QPushButton[role="ghost"]:hover { background: $bg_hover; color: $text_primary; }

QPushButton[role="soft"] { background: $primary_soft; color: $primary; border-color: transparent; font-weight: 500; }
QPushButton[role="soft"]:hover { background: $primary_soft_hover; border-color: $primary_border; }

QPushButton[role="danger"] { background: $danger; color: $primary_fg; border-color: $danger; }
QPushButton[role="danger"]:hover { background: $danger_hover; border-color: $danger_hover; }

QPushButton[size="sm"] { min-height: ${ctrl_button_sm_content}px; padding: 0 10px; font-size: ${fs_caption}px; }

/* ⚠️ `min-height: 0` 是**故意**的：基类规则 `QPushButton` 钉了 32 点最小高，
   图标按钮要按自己请求的 size（28/32/34）走，必须把它按下去。
   但 QSS 的 min-height 同时会盖掉 `setFixedSize()` 的最小高 —— 布局随即退回
   样式算出的高度，图标按钮被压成扁条（实测关闭叉 28×28 → 28×17，hover 底色
   也成扁条）。所以**光去掉 min-height: 0 不够**（那会退回基类的 32，28 的按钮
   变成 28×32 的长方形）：配套地在 `IconButton` 里覆写 `sizeHint()` 返回请求的
   正方尺寸。两处必须同时存在（2026-10-04 红框截图诊断实测）。 */
#IconButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: ${radius_md}px;
    padding: 0;
    min-height: 0;
}
#IconButton:hover { background: $bg_hover; }
#IconButton:pressed { background: $bg_muted; }
#IconButton[active="true"] { background: $primary_soft; }

/* ==================================================================
   8. 输入控件
   ================================================================== */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QDateEdit {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
    padding: 0 10px;
    min-height: ${ctrl_input_content}px; /* 内容盒口径：+2px 边框 = ctrl_input 总高 */
    color: $text_primary;
    selection-background-color: $primary_soft;
    selection-color: $text_primary;
}
QPlainTextEdit, QTextEdit { padding: 8px 10px; }
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QDateEdit:hover { border-color: $text_disabled; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus,
QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus { border: 1px solid $primary; }
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled { background: $bg_subtle; color: $text_disabled; }
QLineEdit[search="true"] {
    background: $bg_muted;
    border-color: transparent;
    border-radius: ${radius_md}px;
}
QLineEdit[search="true"]:focus { background: $bg_surface; border-color: $primary; }

QComboBox {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
    padding: 0 24px 0 10px;
    min-height: ${ctrl_input_content}px; /* 内容盒口径：+2px 边框 = ctrl_input 总高 */
    color: $text_primary;
}
QComboBox:hover { border-color: $text_disabled; }
QComboBox:focus { border-color: $primary; }
QComboBox:disabled { background: $bg_subtle; color: $text_disabled; }

/* filled 变体：工具条 / 顶栏里与搜索框并排的下拉框。
   用填充色定义控件边界，避免"白底 + 1px 极浅描边"看起来像一条白线。 */
QComboBox[variant="filled"] {
    background: $bg_muted;
    border: 1px solid transparent;
}
QComboBox[variant="filled"]:hover { background: $bg_muted_hover; }
QComboBox[variant="filled"]:focus,
QComboBox[variant="filled"]:on {
    background: $bg_surface;
    border-color: $primary;
}
QComboBox[variant="filled"]:disabled { background: $bg_subtle; color: $text_disabled; }

QComboBox::drop-down { border: none; background: transparent; width: 24px; }
QComboBox::down-arrow { image: none; width: 0; height: 0; }
QComboBox QAbstractItemView {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
    padding: 4px;
    outline: none;
    selection-background-color: $primary_soft;
    selection-color: $primary;
}
QComboBox QAbstractItemView::item { min-height: 28px; padding: 0 8px; border-radius: ${radius_sm}px; }

QCheckBox, QRadioButton { spacing: 8px; color: $text_primary; font-size: ${fs_body}px; }
QCheckBox::indicator, QRadioButton::indicator { width: 16px; height: 16px; }
QCheckBox::indicator {
    border: 1px solid $border_input;
    border-radius: ${radius_sm}px;
    background: $bg_surface;
}
QCheckBox::indicator:hover { border-color: $primary; }
QCheckBox::indicator:checked {
    background: $primary;
    border-color: $primary;
    image: url($icon_check_white);
}
QCheckBox::indicator:indeterminate {
    background: $primary;
    border-color: $primary;
    image: url($icon_minus_white);
}
QRadioButton::indicator {
    border: 1px solid $border_input;
    border-radius: 8px;
    background: $bg_surface;
}
/* 选中态 = 实心蓝盘 + 白点（与复选框「蓝底白勾」同一语言）。
   ⚠️ 不能用「5px 粗边框留白心」的画法：16px 盒上 5px 边框 + radius 8 的
   白心只剩 6px，真机渲染成一坨圆角方块（2026-10-11 真机截图，分支标注
   弹窗是全站第一个单选钮用户，这条样式才第一次被真用上）。
   border-radius 必须在选中态**显式重写**——Qt 对 :checked 规则里重设的
   border 不保证继承基础规则的 radius。 */
QRadioButton::indicator:hover { border-color: $primary; }
QRadioButton::indicator:checked {
    border: 1px solid $primary;
    border-radius: 8px;
    background: $primary;
    image: url($icon_dot_white);
}

QSlider::groove:horizontal { height: 4px; background: $bg_muted; border-radius: 2px; }
QSlider::sub-page:horizontal { background: $primary; border-radius: 2px; }
QSlider::handle:horizontal {
    background: $bg_surface;
    border: 2px solid $primary;
    width: 12px; height: 12px;
    margin: -5px 0;
    border-radius: 8px;
}
QProgressBar {
    background: $bg_muted;
    border: none;
    border-radius: 3px;
    height: 6px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk { background: $primary; border-radius: 3px; }

/* ==================================================================
   9. Tab
   ================================================================== */
#TabBar { background: transparent; border-bottom: 1px solid $border; }
QPushButton[role="tab"] {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    padding: 0 4px;
    min-height: ${ctrl_tab}px;
    color: $text_secondary;
    font-size: ${fs_body}px;
    font-weight: 500;
}
QPushButton[role="tab"]:hover { color: $text_primary; }
QPushButton[role="tab"][active="true"] { color: $primary; border-bottom: 2px solid $primary; font-weight: 600; }
/* 置灰的 Tab（如新建 Agent 时还没内容的「概览 / 运行轨迹」）。
   特异性必须压过上面两条与全局 QPushButton:disabled（等特异性时后写者胜），
   否则禁用态不显灰、看着能点其实点不动 —— 那是假开关的形态。 */
QPushButton[role="tab"]:disabled { color: $text_disabled; }

QTabWidget::pane { border: none; background: transparent; }
QTabBar::tab {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 6px 2px;
    margin-right: 22px;
    color: $text_secondary;
}
QTabBar::tab:selected { color: $primary; border-bottom-color: $primary; font-weight: 600; }

/* ==================================================================
   10. 表格
   ================================================================== */
QTableView, QTreeView, QListView {
    background: $bg_surface;
    border: none;
    gridline-color: transparent;
    outline: none;
    selection-background-color: $primary_soft;
    selection-color: $text_primary;
    alternate-background-color: $bg_surface;
}
QTableView::item, QTreeView::item, QListView::item {
    border: none;
    border-bottom: 1px solid $divider;
    padding: 0 10px;
    color: $text_primary;
}
QTableView::item:hover { background: $bg_subtle; }
QTableView::item:selected { background: $primary_soft; color: $text_primary; }
QHeaderView { background: $bg_subtle; border: none; }
QHeaderView::section {
    background: $bg_subtle;
    color: $text_secondary;
    border: none;
    border-bottom: 1px solid $border;
    padding: 0 10px;
    height: ${ctrl_table_header}px;
    font-size: ${fs_caption}px;
    font-weight: 600;
}
QHeaderView::section:first { border-top-left-radius: ${radius_lg}px; }
QHeaderView::section:last { border-top-right-radius: ${radius_lg}px; }
QHeaderView::section:hover { color: $text_primary; }
QTableCornerButton::section { background: $bg_subtle; border: none; }
QHeaderView::up-arrow { image: url($icon_arrow_up); width: 12px; height: 12px; }
QHeaderView::down-arrow { image: url($icon_arrow_down); width: 12px; height: 12px; }

/* 紧凑密度（仪表盘 / 窄卡片内的表格） */
QTableView[density="compact"] { font-size: ${fs_small}px; }
QTableView[density="compact"]::item { padding: 0 8px; }
QTableView[density="compact"] QHeaderView::section { font-size: ${fs_small}px; padding: 0 8px; }

/* ==================================================================
   11. 滚动条
   ================================================================== */
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px 0 2px 0;
}
QScrollBar::handle:vertical {
    background: $scrollbar;
    border-radius: 4px;
    min-height: 32px;
    margin: 0 3px;
}
QScrollBar::handle:vertical:hover { background: $scrollbar_hover; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 0 2px 0 2px;
}
QScrollBar::handle:horizontal {
    background: $scrollbar;
    border-radius: 4px;
    min-width: 32px;
    margin: 3px 0;
}
QScrollBar::handle:horizontal:hover { background: $scrollbar_hover; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

QScrollBar::corner { background: transparent; }

/* ==================================================================
   12. 菜单 / 下拉
   ================================================================== */
QMenu {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
    padding: 5px;
}
QMenu::item {
    padding: 6px 22px 6px 12px;
    border-radius: ${radius_sm}px;
    color: $text_primary;
    font-size: ${fs_body}px;
}
QMenu::item:selected { background: $primary_soft; color: $primary; }
QMenu::separator { height: 1px; background: $divider; margin: 5px 8px; }

/* ==================================================================
   13. 弹窗 / 抽屉
   ================================================================== */
QDialog { background: $bg_surface; }
#DialogTitle { font-size: ${fs_h2}px; font-weight: 600; color: $text_primary; }
#DialogSubtitle { font-size: ${fs_caption}px; color: $text_secondary; }
/* 头部下边框：与 #DialogFooterBar 的上边框**成对** —— 弹窗上下各有一条界线，
   标题不再"浮"在一大片空白里（2026-10-04 红框截图诊断后补）。
   ⚠️ 必须带圆角：不透明底会盖掉 DialogRoot 的圆角（FooterBar 同理）。 */
#DialogHeader {
    background: $bg_surface;
    border-bottom: 1px solid $divider;
    border-top-left-radius: ${radius_xl}px;
    border-top-right-radius: ${radius_xl}px;
}
#DialogFooter { background: $bg_subtle; border-top: 1px solid $divider; }
#DrawerPanel { background: $bg_surface; border-left: 1px solid $border; }
#DrawerHeader { border-bottom: 1px solid $divider; }

/* ==================================================================
   14. 通用文本 / 标签
   ================================================================== */
#TextPrimary { color: $text_primary; }
#TextSecondary { color: $text_secondary; }
#TextTertiary { color: $text_tertiary; }
#TextCaption { color: $text_secondary; font-size: ${fs_caption}px; }
#TextTiny { color: $text_tertiary; font-size: ${fs_tiny}px; }
#TextStrong { font-weight: 600; color: $text_primary; }
#TextLink { color: $primary; font-size: ${fs_caption}px; }
#TextLink:hover { color: $primary_hover; }
#SectionTitle { font-size: ${fs_body}px; font-weight: 600; color: $text_primary; }

#Tag {
    border-radius: ${radius_sm}px;
    padding: 1px 7px;
    font-size: ${fs_small}px;
    font-weight: 500;
}
#StatusBadge {
    border-radius: ${radius_sm}px;
    padding: 2px 8px;
    font-size: ${fs_small}px;
    font-weight: 500;
}

/* ==================================================================
   15. 空态 / 加载
   ================================================================== */
#EmptyTitle { font-size: ${fs_body_lg}px; font-weight: 600; color: $text_primary; }
#EmptyDesc { font-size: ${fs_caption}px; color: $text_tertiary; }
#EmptyState { background: transparent; }
#LoadingText { color: $text_tertiary; font-size: ${fs_caption}px; }

/* ==================================================================
   16. 分隔器 / 其他
   ================================================================== */
QSplitter::handle { background: $divider; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }
QSplitter::handle:hover { background: $primary_border; }

QGroupBox {
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
    margin-top: 10px;
    padding-top: 10px;
    font-size: ${fs_body}px;
    font-weight: 600;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 4px; color: $text_primary; }

#NotificationDot {
    background: $danger;
    color: $primary_fg;
    border-radius: 7px;
    font-size: ${fs_tiny}px;
    font-weight: 600;
}
#Chip {
    background: $bg_muted;
    border-radius: ${radius_sm}px;
    padding: 2px 8px;
    color: $text_secondary;
    font-size: ${fs_small}px;
}
#QuickAction {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_md}px;
}
#QuickAction:hover { background: $primary_soft_hover; border-color: $primary_border; }
#QuickAction QLabel { background: transparent; }
#QuickActionLabel { font-size: ${fs_small}px; color: $text_primary; font-weight: 500; }
#QuickAction:hover #QuickActionLabel { color: $primary; }

#ListRow { border-radius: ${radius_md}px; background: transparent; }
#ListRow:hover { background: $bg_subtle; }
#ListRowTitle { font-size: ${fs_caption}px; color: $text_primary; background: transparent; }
#ListRowMeta { font-size: ${fs_tiny}px; color: $text_tertiary; background: transparent; }
#ListRowTime { font-size: ${fs_tiny}px; color: $text_tertiary; background: transparent; }

#TypeIconBox { border-radius: ${radius_sm}px; }

/* ==================================================================
   17. 图表容器
   ================================================================== */
#ChartLegendLabel { font-size: ${fs_caption}px; color: $text_secondary; background: transparent; }
#ChartLegendValue { font-size: ${fs_caption}px; color: $text_primary; font-weight: 600; background: transparent; }
#ChartLegendPercent { font-size: ${fs_caption}px; color: $text_tertiary; background: transparent; }
#ChartCenterValue { font-size: 24px; font-weight: 600; color: $text_primary; background: transparent; }
#ChartCenterLabel { font-size: ${fs_caption}px; color: $text_tertiary; background: transparent; }
#ChartAxisLabel { font-size: ${fs_tiny}px; color: $text_tertiary; background: transparent; }

/* ==================================================================
   18. 占位页
   ================================================================== */
#PlaceholderCard {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}

/* ==================================================================
   19. 分页
   ================================================================== */
#PaginationBar { background: transparent; }
#PaginationTotal { color: $text_secondary; font-size: ${fs_caption}px; }
#PaginationTotalNum { color: $text_primary; font-size: ${fs_caption}px; font-weight: 600; }
QPushButton[role="page"] {
    /* 26 + 2px 边框 = 28 总高，与 pagination.py 的 setFixedHeight(28) 对齐；
       写成 28 会顶出 minimumHeight(30) > maximumHeight(28) 的非法几何，底边被裁 */
    min-height: 26px;
    min-width: 28px;
    padding: 0 6px;
    border-radius: ${radius_sm}px;
    background: transparent;
    border: 1px solid transparent;
    color: $text_secondary;
    font-size: ${fs_caption}px;
}
QPushButton[role="page"]:hover { background: $bg_hover; color: $text_primary; }
QPushButton[role="page"][active="true"] {
    background: $primary_soft;
    border-color: $primary_border;
    color: $primary;
    font-weight: 600;
}
QPushButton[role="page"]:disabled { color: $text_disabled; background: transparent; }
#PaginationEllipsis { color: $text_disabled; font-size: ${fs_caption}px; }

/* ==================================================================
   20. 弹窗（无边框卡片式）
   ================================================================== */
#ModalOverlay { background: $bg_overlay; }
#DialogRoot {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_xl}px;
}
#DialogBody { background: transparent; }
#DialogFooterBar {
    background: $bg_subtle;
    border-top: 1px solid $divider;
    border-bottom-left-radius: ${radius_xl}px;
    border-bottom-right-radius: ${radius_xl}px;
}
#DialogClose:hover { background: $bg_hover; }

/* ==================================================================
   21. 描述列表（详情页 键值对）
   ================================================================== */
#DescLabel { color: $text_tertiary; font-size: ${fs_caption}px; }
#DescValue { color: $text_primary; font-size: ${fs_body}px; }
#DescValueMono { color: $text_primary; font-size: ${fs_caption}px; }

/* ==================================================================
   22. 表单
   ================================================================== */
#FormLabel { color: $text_primary; font-size: ${fs_caption}px; font-weight: 500; }
#FormHint { color: $text_tertiary; font-size: ${fs_tiny}px; }
#FormRequired { color: $danger; font-size: ${fs_caption}px; }
#FormSectionTitle {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    letter-spacing: 0.4px;
}
QTextEdit#TemplateEditor { padding: 6px 8px; }
QTextEdit#TemplateEditor[singleLine="true"] {
    padding: 4px 8px;
    min-height: 0;
}
#ConditionPreview {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_md}px;
    padding: 8px 10px;
    color: $text_secondary;
    font-size: ${fs_small}px;
}
#ConditionPreview[ready="true"] { color: $text_primary; }

/* ==================================================================
   23. 详情页
   ================================================================== */
#DetailTitle { font-size: ${fs_h1}px; font-weight: 600; color: $text_primary; }
#DetailMeta { font-size: ${fs_caption}px; color: $text_secondary; }
#DetailMetaLabel { font-size: ${fs_caption}px; color: $text_tertiary; }
#DetailCode {
    font-family: $font_mono_stack;
    font-size: ${fs_caption}px;
    color: $text_secondary;
}
#DetailMetaSep { color: $text_disabled; font-size: ${fs_caption}px; }
#InfoPanel {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_lg}px;
}
#InfoPanelTitle { font-size: ${fs_body}px; font-weight: 600; color: $text_primary; }
#InfoPanelHint { font-size: ${fs_tiny}px; color: $text_tertiary; }
#CodeChip {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_sm}px;
    padding: 3px 9px;
    color: $text_primary;
    font-size: ${fs_caption}px;
}
#CodeChip[forbidden="true"] {
    background: $danger_soft;
    border-color: $danger_border;
    color: $danger;
}
#CodeChip[allowed="true"] {
    background: $success_soft;
    border-color: $success_border;
    color: $success;
}

/* ==================================================================
   24. 表格卡片的工具条 / 页脚
   ================================================================== */
#CardToolbar { background: transparent; }
#CardFooter {
    background: transparent;
    border-top: 1px solid $divider;
}
#TableScroll { background: transparent; }

/* ==================================================================
   25. 勾选卡片 / 设置行 / 开关
   ================================================================== */
#CheckTile {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
}
#CheckTile:hover { background: $bg_subtle; border-color: $text_disabled; }
#CheckTile[checked="true"] {
    background: $primary_soft;
    border-color: $primary_border;
}
#CheckTileTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 500;
    background: transparent;
}
#CheckTile[checked="true"] QLabel#CheckTileTitle { color: $primary; font-weight: 600; }
#CheckTileDesc {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#PickerListScroll, #PickerListScroll > QWidget > QWidget {
    background: transparent;
}
#PickerListScroll { border: none; }
#PickerSelectionSummary {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#PickerSelectionSummary[selected="true"] {
    color: $primary;
    font-weight: 500;
}

#SettingLabel { color: $text_primary; font-size: ${fs_body}px; font-weight: 500; }
#SettingDesc { color: $text_tertiary; font-size: ${fs_caption}px; }
/* 模型下载进度条右边的百分比（2026-10-04）：要压过下面的小字，所以用正文色 +
   中等字重，跟 #SettingLabel 同款。进度条本体是 Meter 自绘，没有 QSS。 */
#DownloadPercent { color: $text_primary; font-size: ${fs_body}px; font-weight: 500; }
/* 建索引进度条右边的百分比（2026-10-05）：与下载那个同款。 */
#IndexPercent { color: $text_primary; font-size: ${fs_body}px; font-weight: 500; }

/* ==================================================================
   25.5 （原）资产关系树

   这里曾有 #RelationNameRoot / #RelationName / #RelationMeta / #RelationGuide
   四条规则。它们**只服务于 `relation_view.py` 的 `_RelationRow`**，而那个视图
   渲染的是恒为空的取数结果 —— 视图与这组样式已于 2026-09-21 一并删除
   （「资产关系」页签改为如实显示「功能未完成开发」）。
   将来真做关系链时**重新设计**样式，别把这几条捡回来。
   ================================================================== */

/* ==================================================================
   25.6 代码块 / 执行日志

   两者视觉上是同一种块（浅底 + 描边 + 等宽正文），所以共用一组规则 ——
   各写一份的结果是改了一处、另一处不一致。

   **等宽字体必须写在这里，不能写在代码里。** 全局的
   `QWidget { font-family }` 规则会覆盖 `widget.setFont()`，
   于是"曾经设了等宽字体"和"什么都没设"在界面上完全一样 ——
   实测代码里设的 Menlo 12px 被渲染成了 PingFang SC 13px。

   正文内边距同样**不能写成 padding**：对滚动文本框（QAbstractScrollArea）
   来说 padding 缩掉的是视口而不是挪动正文，和全局规则叠加后高度永远算不准。
   内边距由组件调用 `document().setDocumentMargin()` 设定，
   这里显式置 0 顶掉全局规则，让"内边距是多少"只有这一处出处。
   ================================================================== */
#CodeBlock, #LogView {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#CodeBlockHeader, #LogViewHeader {
    background: transparent;
    border-bottom: 1px solid $divider;
}
#CodeBlockTitle, #LogViewTitle {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 500;
    background: transparent;
}
#CodeBlockBody, #LogViewBody {
    background: transparent;
    border: none;
    padding: 0;
    color: $text_primary;
    font-family: $font_mono_stack;
    font-size: ${fs_caption}px;
}
/* AI 对话里的代码围栏：深色证据面板（参考图同款），不影响其他页面的 CodeBlock */
#CodeBlock[variant="chat"] {
    background: $code_panel_bg;
    border: 1px solid $code_panel_border;
}
#CodeBlock[variant="chat"] #CodeBlockHeader {
    background: $code_panel_header;
    border-bottom: 1px solid $code_panel_border;
}
#CodeBlock[variant="chat"] #CodeBlockTitle {
    color: $code_panel_muted;
    font-family: $font_mono_stack;
}
#CodeBlock[variant="chat"] #CodeBlockBody {
    color: $code_panel_fg;
    background: transparent;
}
#CodeBlock[variant="chat"] QPushButton[role="ghost"] {
    color: $code_panel_muted;
    background: transparent;
    border: none;
}
#CodeBlock[variant="chat"] QPushButton[role="ghost"]:hover {
    color: $code_panel_fg;
    background: $code_panel_header;
}

/* ==================================================================
   25.7 生命周期进度
   ================================================================== */
#LifecycleActive {
    color: $primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#LifecycleDone {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    background: transparent;
}
#LifecycleTodo {
    color: $text_disabled;
    font-size: ${fs_caption}px;
    background: transparent;
}
#LifecycleLineDone { background: $primary_border; border-radius: 1px; }
#LifecycleLineTodo { background: $divider; border-radius: 1px; }

/* ==================================================================
   27. 对话（AI 助手 / Agent 执行轨迹）
   ================================================================== */
#ChatPanel { background: $bg_surface; }
#ChatPanelHeader { background: transparent; border-bottom: 1px solid $divider; }
#ChatPanelTitle { color: $text_primary; font-size: ${fs_body_lg}px; font-weight: 600; }
#ChatPanelDivider { background: $divider; }

#ChatScroll, #ChatScroll > QWidget, #ChatScroll > QWidget > QWidget { background: transparent; }
#ChatScroll { border: none; }
#ChatEmpty { background: transparent; }
/* 2026-10-06（方案 B）：会话表面内缩成一块圆角浅色面 ——
   圆角与底色都画在 `#ChatSurface`（QFrame）上，里面的滚动区与内容全部透明。
   这样**不用**去给 `QScrollArea` 的 viewport 做圆角（那件事在 Qt 里很容易画歪）。 */
#ChatSurface { background: $bg_subtle; border-radius: ${radius_2xl}px; }

/* 2026-10-06（方案 A）：气泡更轻 —— 助手气泡描边降到最浅一档、圆角放大；
   用户气泡去掉**可见**描边，但保留 1px 透明边框占位 ——
   搜索命中时只换颜色不换宽度，否则每跳一次气泡尺寸就抖一下（见下面 searchHit 注释）。 */
#ChatBubbleUser {
    background: $primary_soft;
    border: 1px solid transparent;
    border-radius: ${radius_2xl}px;
}
#ChatBubbleAssistant {
    background: $bg_surface;
    border: 1px solid $divider;
    border-radius: ${radius_2xl}px;
}

/* 对话内搜索：命中的那条消息加主色描边。
   ⚠️ **只换颜色、不换宽度** —— 改宽度会让气泡尺寸变化，每跳一次就抖一下。 */
#ChatBubbleUser[searchHit="true"], #ChatBubbleAssistant[searchHit="true"] {
    border: 1px solid $primary;
}

/* 对话内搜索条（默认隐藏，点 🔍 或按 ⌘F/Ctrl+F 展开） */
#ChatSearchBar { background: $bg_subtle; border-bottom: 1px solid $divider; }

/* 历史提问下拉面板（`Qt.WindowType.Popup`，非模态） */
#HistoryPanel {
    background: $bg_surface;
    border: 1px solid $border_strong;
    border-radius: ${radius_lg}px;
}
#HistoryRow { border-radius: ${radius_md}px; }
#HistoryRow:hover { background: $bg_hover; }
#HistoryRowText { color: $text_primary; font-size: ${fs_body}px; }

/* 输入框 `@` 能力候选（Qt.Popup，非模态；数据来自 Core 能力快照） */
#MentionMenu {
    background: $bg_surface;
    border: 1px solid $border_strong;
    border-radius: ${radius_lg}px;
}
#MentionSearch {
    background: $bg_subtle;
    border: 1px solid $border_input;
    border-radius: ${radius_md}px;
    padding: 4px 8px;
    min-height: 26px;
    color: $text_primary;
    font-size: ${fs_caption}px;
}
#MentionSearch:focus { border-color: $primary; }
#MentionHead { color: $text_primary; font-size: ${fs_caption}px; font-weight: 600; }
#MentionCount { color: $text_tertiary; font-size: ${fs_tiny}px; }
#MentionHint { color: $text_tertiary; font-size: ${fs_tiny}px; }
#MentionScroll, #MentionBody { background: transparent; border: none; }
#MentionGroup {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    font-weight: 600;
    padding: 7px 8px 3px 8px;
    background: transparent;
}
#MentionRow { background: transparent; border-radius: ${radius_md}px; }
#MentionRow:hover, #MentionRow[active="true"] { background: $primary_soft; }
#MentionTitle { color: $text_primary; font-size: ${fs_caption}px; background: transparent; }
#MentionMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }
#MentionEmpty {
    color: $text_tertiary;
    font-size: ${fs_caption}px;
    padding: 14px 10px;
    background: transparent;
}
#ChatRole { color: $text_primary; font-size: ${fs_caption}px; font-weight: 600; }
#ChatTime { color: $text_tertiary; font-size: ${fs_tiny}px; }
#ChatSimulatedTag {
    background: $warning_soft;
    color: $warning;
    border-radius: ${radius_sm}px;
    padding: 1px 6px;
    font-size: ${fs_tiny}px;
    font-weight: 500;
}
#ChatModelTag {
    background: $bg_muted;
    color: $text_tertiary;
    border-radius: ${radius_sm}px;
    padding: 1px 6px;
    font-size: ${fs_tiny}px;
    font-weight: 500;
}
#ChatText { color: $text_primary; font-size: ${fs_body}px; background: transparent; }
#ChatListMarker { color: $text_tertiary; font-size: ${fs_body}px; background: transparent; }

/* AI 回复的 Markdown 模板：标题 / 表格 / 列表 / 引用各有清晰层级 */
#ChatMarkdown { background: transparent; }
#ChatMarkdownParagraph {
    color: $text_primary;
    font-size: ${fs_body}px;
    background: transparent;
}
#ChatMarkdownH1 {
    color: $text_primary;
    font-size: ${fs_h1}px;
    font-weight: 600;
    background: transparent;
}
#ChatMarkdownH2 {
    color: $text_primary;
    font-size: ${fs_h2}px;
    font-weight: 600;
    background: transparent;
}
#ChatMarkdownH3 {
    color: $text_primary;
    font-size: ${fs_h3}px;
    font-weight: 600;
    background: transparent;
}
#ChatMarkdownH4 {
    color: $text_secondary;
    font-size: ${fs_body_lg}px;
    font-weight: 600;
    background: transparent;
}
#ChatMarkdownList { background: transparent; }
#ChatMarkdownListMarker {
    color: $text_tertiary;
    font-size: ${fs_body}px;
    background: transparent;
}
#ChatMarkdownQuote {
    background: $primary_soft;
    border: none;
    border-left: 3px solid $primary_border;
    border-radius: ${radius_md}px;
}
#ChatMarkdownRule {
    background: $divider;
    border: none;
}
#ChatMarkdownTable {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#ChatMarkdownTableScroll {
    background: transparent;
    border: none;
}
#ChatMarkdownTableCell {
    background: transparent;
    border: none;
    border-right: 1px solid $divider;
    border-bottom: 1px solid $divider;
}
#ChatMarkdownTableCell[header="true"] { background: $bg_subtle; }
#ChatMarkdownTableCell[lastColumn="true"] { border-right: none; }
#ChatMarkdownTableCell[lastRow="true"] { border-bottom: none; }
#ChatMarkdownTableHeader {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#ChatMarkdownTableCellText {
    color: $text_primary;
    font-size: ${fs_body}px;
    background: transparent;
}
#ChatSystemNote {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: $bg_muted;
    border-radius: ${radius_md}px;
    padding: 4px 12px;
}
#ChatTyping { color: $text_tertiary; font-size: ${fs_caption}px; }

/* 能力工具结果卡：只展示白名单摘要，不铺完整工具输出 */
#ChatToolResult {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_lg}px;
}
#ChatToolResult[tone="success"] { border-color: $success_soft; }
#ChatToolResult[tone="warning"] { border-color: $warning_soft; }
#ChatToolResult[tone="danger"] { border-color: $danger_soft; }
#ChatToolResultTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#ChatToolResultSubtitle {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#ChatToolResultKey {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#ChatToolResultValue {
    color: $text_primary;
    font-size: ${fs_caption}px;
    background: transparent;
}

/* 思考过程块（第十一批）：默认折叠可展开；不吐思考的模型没有这个块 */
#ChatThinking {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_md}px;
}
#ChatThinkingTitle { color: $text_secondary; font-size: ${fs_caption}px; font-weight: 600; }
#ChatThinkingChevron { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }
#ChatThinkingBody {
    color: $text_tertiary;
    font-size: ${fs_caption}px;
    background: transparent;
}

#CitationPanel {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_lg}px;
}
#CitationTitle { color: $text_secondary; font-size: ${fs_caption}px; font-weight: 600; }
#CitationItem { color: $text_primary; font-size: ${fs_caption}px; background: transparent; }
#CitationMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }

/* 引用来源折叠面板（2026-10-09）：默认收起，头行整行可点、可 Tab 聚焦。
   全局 `* { outline: none; }` 抹掉了焦点圈，hover/focus 用底色补回状态指示。 */
#CitationHead {
    background: transparent;
    border-radius: ${radius_sm}px;
}
#CitationHead:hover { background: $bg_hover; }
#CitationHead:focus { background: $primary_soft; }
#CitationCount { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }
#CitationSummary { color: $text_tertiary; font-size: ${fs_caption}px; background: transparent; }
#CitationRow {
    background: transparent;
    border-radius: ${radius_sm}px;
}
#CitationRow:hover { background: $bg_hover; }
#CitationRow:focus { background: $primary_soft; }

/* 2026-10-06（方案 A）：输入区收成一个整体 —— 模型选择行与输入框同一个圆角容器。
   容器自己带边框，里面的 `#ChatInput` 必须**去掉自己的边框**（否则双边框）。 */
#ChatComposer {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_xl}px;
}
#ChatInput[inComposer="true"] { border: none; background: transparent; }
#ChatInput {
    background: $bg_surface;
    border: 1px solid $border_input;
    border-radius: ${radius_xl}px;
}
#ChatInputEdit {
    background: transparent;
    color: $text_primary;
    font-size: ${fs_body}px;
    /* 2026-10-06（方案 A）：全局 `QPlainTextEdit` 那条规则会给它画一圈输入框边框 ——
       现在外面已经有 `#ChatComposer` 那一圈了，这里必须让出位置，否则是**双边框**
       （既有问题，收成一体时才看出来）。用"透明边框"占位而不是 `none`：
       宽度不变，聚焦时只换颜色，不会因为多出 1px 而抖一下。 */
    border: 1px solid transparent;
}
#ChatInputEdit:focus { border-color: $primary; }
#ChatInputHint { color: $text_tertiary; font-size: ${fs_tiny}px; }

/* ---------------- 会话列表 ---------------- */
#SessionGroupLabel {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#SessionItem { border-radius: ${radius_md}px; background: transparent; }
#SessionItem:hover { background: $bg_hover; }
#SessionItem[active="true"] { background: $primary_soft; }
#SessionTitle { color: $text_primary; font-size: ${fs_caption}px; background: transparent; }
#SessionItem[active="true"] QLabel#SessionTitle { color: $primary; font-weight: 600; }
#SessionMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }

/* ---------------- 当前上下文 ---------------- */
/* 2026-10-06 改版：各节装进一张浅底分组卡片（原来只是裸标题 + 行，显得散）。
   2026-10-11（UI 同步批）：工作流右栏节点配置（InspectorCard）与它同款同值 ——
   两张卡共用一条规则（唯一真相源），要调观感两处一起变。 */
#ContextCard, #InspectorCard {
    background: $bg_subtle;
    border-radius: ${radius_lg}px;
}
#ContextSectionTitle {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}

/* AI 权限：默认只列分类，点开才展开详细能力 */
#CapabilityGroupRow {
    background: transparent;
    border-radius: ${radius_md}px;
}
#CapabilityGroupRow:hover { background: $bg_hover; }
#CapabilityGroupRow:focus,
#CapabilityGroupRow[expanded="true"] { background: $primary_soft; }
#CapabilityGroupCount {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#CapabilityDetail {
    background: $bg_surface;
    border-radius: ${radius_md}px;
}
#ContextRow { border-radius: ${radius_md}px; background: transparent; }
/* hover 用比 $bg_hover 更深一档的 $bg_muted_hover —— 卡片底已是 $bg_subtle，
   原来那档 hover 在卡片上几乎看不出变化（实测色差极小）。 */
#ContextRow:hover { background: $bg_muted_hover; }
#ContextLabel { color: $text_secondary; font-size: ${fs_caption}px; background: transparent; }
#ContextValue { color: $text_primary; font-size: ${fs_caption}px; font-weight: 600;
                background: transparent; }
#ContextMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }
#ContextPanel { background: $bg_surface; }

/* 2026-10-06（方案 B · 浮起模式）：三栏变成三块**分开的圆角面板**，缝里露出页面底色。
   2026-10-11（UI 同步批，所有者拍板）：工作流设计页三栏（节点库 / 画布 / 节点配置）
   也启用浮起 —— 与 AI 助手页同一观感；选择器跟着扩成五块面板。
   缝由 QSplitter 的 handleWidth 撑出来，handle 自己透明。 */
#ThreeColumnSplitter[floating="true"] { background: transparent; }
#ThreeColumnSplitter[floating="true"]::handle { background: transparent; }
#ChatPanel[floating="true"], #ContextPanel[floating="true"],
#NodeLibPanel[floating="true"], #InspectorPanel[floating="true"],
#CanvasPanel[floating="true"] {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}

#CollapsedRailLeft {
    background: $bg_surface;
    border-right: 1px solid $border;
}
#CollapsedRailRight {
    background: $bg_surface;
    border-left: 1px solid $border;
}
/* 2026-10-06（浮起模式收尾）：收起条也走浮起 —— 圆角 + 四边同宽描边。
   ⚠️ `[floating="true"]` 比光写 id 更具体，才盖得住上面那条 border-right/left；
   否则收起后是"贴边平条 + 一根硬直线"紧顶着一块圆角卡片。 */
#CollapsedRailLeft[floating="true"], #CollapsedRailRight[floating="true"] {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}

/* ==================================================================
   25.8 工作流设计器
   ================================================================== */
#CanvasPanel { background: $bg_surface; }
/* 2026-10-11（UI 同步批）：头部底色改透明 —— 浮起模式下白面板自己上底色，
   头部若再铺不透明底，方角会把卡片的圆角上缘盖掉；非浮起时面板本就是
   bg_surface，透明后渲染与原先逐像素一致。分隔线保留。 */
#CanvasHeader { background: transparent; border-bottom: 1px solid $border; }
#CanvasScroll { border: none; background: $bg_app; }
/* 浮起模式：滚动区透明（底色改由底板自绘圆角卡），白面板的描边从它身上透出来。 */
#CanvasScroll[floating="true"] { background: transparent; }
#CanvasScroll > QWidget > QWidget { background: transparent; }

#NodeLibPanel, #InspectorPanel { background: $bg_surface; }
#NodeLibHint { color: $text_tertiary; font-size: ${fs_small}px; background: transparent; }
#NodeLibGroup {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#NodeLibItem { border-radius: ${radius_md}px; background: transparent; }
#NodeLibItem:hover { background: $primary_soft; }
#NodeLibName { color: $text_primary; font-size: ${fs_caption}px; background: transparent; }
/* 未实现的节点类型：**不装成能用的样子** —— hover 不亮、文字灰掉。
   点它时的「尚未实现」提示在 `pages/workflow/node_library.py`（这里只管视觉）。 */
#NodeLibItem[implemented="false"]:hover { background: transparent; }
#NodeLibName[implemented="false"] { color: $text_disabled; }
#InspectorNodeName {
    color: $text_primary;
    font-size: ${fs_body_lg}px;
    font-weight: 600;
    background: transparent;
}
#InspectorSectionHeader {
    background: transparent;
    border-radius: ${radius_md}px;
}
#InspectorSectionHeader:hover { background: $bg_hover; }

#FlowNode {
    background: $bg_surface;
    border: 1px solid $primary_border;
    border-radius: ${radius_xl}px;
}
#FlowNode:hover { border-color: $primary; }
#FlowNode[selected="true"] {
    border: 2px solid $primary;
    background: $primary_soft_hover;
}
#FlowNodeTitle {
    color: $text_primary;
    font-size: ${fs_body}px;
    font-weight: 600;
    background: transparent;
}
#FlowNodeMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }

#TaskProgressValue {
    color: $text_primary;
    font-size: 18px;
    font-weight: 600;
    background: transparent;
}

/* ==================================================================
   28. 流程步骤条 / 提示条
   ================================================================== */
#PipelineStep {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_lg}px;
}
#PipelineStep[state="done"] {
    background: $primary_soft;
    border-color: $primary_border;
}
#PipelineStep[state="active"] {
    background: $primary;
    border-color: $primary;
}
#PipelineStepLabel {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#PipelineStepMeta {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#PipelineStep[state="done"] #PipelineStepLabel { color: $primary; }
#PipelineStep[state="active"] #PipelineStepLabel { color: $primary_fg; }
#PipelineStep[state="active"] #PipelineStepMeta { color: $primary_fg; }
#PipelineStep[state="todo"] #PipelineStepLabel { color: $text_tertiary; }

#Banner {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#Banner[tone="info"], #Banner[tone="primary"] {
    background: $info_soft;
    border-color: transparent;
}
#Banner[tone="warning"] {
    background: $warning_soft;
    border-color: transparent;
}
#Banner[tone="danger"] {
    background: $danger_soft;
    border-color: transparent;
}
#Banner[tone="success"] {
    background: $success_soft;
    border-color: transparent;
}
#Banner[tone="neutral"] {
    background: $bg_subtle;
    border-color: $border;
}
#BannerText {
    color: $text_primary;
    font-size: ${fs_caption}px;
    background: transparent;
}
/* 2026-10-06（方案 A）：紧凑版提示条 —— 左侧一道语义色竖条 + 更小字号。
   给"在页面里长期挂着"的提示用（整条满色横幅会一直抢注意力，把正文压下去）。
   ⚠️ 选择器带两个属性（[slim][tone]）比只带 [tone] 更具体 —— 才盖得住上面的
   `border-color: transparent`，否则左侧那道竖条会被抹掉。 */
#Banner[slim="true"] { border-radius: ${radius_sm}px; }
#Banner[slim="true"][tone="warning"] {
    background: $warning_soft;
    border-left: 3px solid $warning;
}
#Banner[slim="true"][tone="info"], #Banner[slim="true"][tone="primary"] {
    background: $info_soft;
    border-left: 3px solid $info;
}
#Banner[slim="true"][tone="danger"] {
    background: $danger_soft;
    border-left: 3px solid $danger;
}
#Banner[slim="true"][tone="success"] {
    background: $success_soft;
    border-left: 3px solid $success;
}
#Banner[slim="true"][tone="neutral"] {
    background: $bg_subtle;
    border-left: 3px solid $border_strong;
}
#Banner[slim="true"] #BannerText {
    color: $text_secondary;
    font-size: ${fs_small}px;
}

/* ==================================================================
   29. 知识库
   ================================================================== */
#KbResult {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#KbResult:hover {
    border-color: $primary_border;
    background: $primary_soft_hover;
}
#KbResultTitle {
    color: $text_primary;
    font-size: ${fs_body}px;
    font-weight: 600;
    background: transparent;
}
#KbResultSnippet {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    background: transparent;
}
#KbResultMeta {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#KbResultScore {
    color: $primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#KbScoreLabel {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#KbStatValue {
    color: $text_primary;
    font-size: ${fs_body_lg}px;
    font-weight: 600;
    background: transparent;
}
#KbStatLabel { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }

/* ==================================================================
   30. 智能体
   ================================================================== */
#AgentListPanel { background: $bg_surface; }
#AgentListItem {
    background: transparent;
    border: 1px solid transparent;
    border-radius: ${radius_lg}px;
}
#AgentListItem:hover { background: $bg_hover; }
#AgentListItem[active="true"] {
    background: $primary_soft;
    border-color: $primary_border;
}
#AgentItemName {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#AgentListItem[active="true"] #AgentItemName { color: $primary; }
#AgentItemDesc { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }
#AgentItemMeta { color: $text_tertiary; font-size: ${fs_tiny}px; background: transparent; }

#CapabilityCard {
    background: $bg_subtle;
    border: 1px solid $divider;
    border-radius: ${radius_lg}px;
}
#CapabilityTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#CapabilityItem { color: $text_secondary; font-size: ${fs_small}px; background: transparent; }
#CapabilityEmpty { color: $text_disabled; font-size: ${fs_small}px; background: transparent; }

/* ==================================================================
   25.9 分段控件（SegmentedControl）
   ================================================================== */
#Segmented {
    background: $bg_muted;
    border: 1px solid $border;
    border-radius: ${radius_md}px;
}
#Segment { border-radius: ${radius_sm}px; background: transparent; }
#Segment:hover { background: $bg_hover; }
#Segment[active="true"] { background: $segment_active_bg; }
#Segment[disabled="true"] { background: transparent; }
#SegmentText {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    background: transparent;
}
#Segment:hover #SegmentText { color: $text_primary; }
#Segment[active="true"] #SegmentText { color: $text_primary; font-weight: 600; }
#Segment[disabled="true"] #SegmentText { color: $text_disabled; }

/* ==================================================================
   26. 页面级 Tab 容器
   ================================================================== */
#TabStack { background: transparent; }
#TabPane { background: transparent; }

/* ==================================================================
   27. 项目上下文分层：侧栏 / 顶栏 / 项目中心
   ================================================================== */
#ScopeSummary {
    background: $primary_soft;
    border: 1px solid $primary_border;
    border-radius: ${radius_2xl}px;
}
#ScopeSummaryTitle {
    color: $text_primary;
    font-size: ${fs_body}px;
    font-weight: 600;
    background: transparent;
}
#ScopeSummaryNote {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}
#SidebarGuide {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}
#SidebarGuideTitle {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#SidebarGuideText {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#CurrentProjectCard {
    background: $primary_soft;
    border: 1px solid $primary_border;
    border-radius: ${radius_2xl}px;
}
#CurrentProjectCard:hover { background: $primary_soft_hover; }
#ProjectAvatar {
    background: $primary;
    color: $primary_fg;
    border-radius: ${radius_lg}px;
    font-size: ${fs_body_lg}px;
    font-weight: 700;
}
#ProjectSwitchKicker {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    font-weight: 600;
    background: transparent;
}
#ProjectSwitchName {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#ProjectSwitchState {
    color: $text_secondary;
    font-size: ${fs_tiny}px;
    background: transparent;
}
#ProjectSwitchDot {
    background: $success;
    border-radius: 2px;
}
#NavSeparator { background: $divider; border: none; }

#PlatformBadge {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#PlatformBadgeText {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}

#ProjectScroll, #ProjectScroll > QWidget > QWidget { background: transparent; }
#ProjectScroll { border: none; }

#ProjectEmptyHero {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}
#HeroEyebrow {
    background: $primary_soft;
    border: 1px solid $primary_border;
    border-radius: ${radius_pill}px;
}
#HeroEyebrowText {
    color: $primary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#HeroTitle {
    color: $text_primary;
    font-size: ${fs_display}px;
    font-weight: 700;
    background: transparent;
}
#HeroDesc {
    color: $text_secondary;
    font-size: ${fs_body}px;
    background: transparent;
}
#HeroTrust {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#JourneyStepNum {
    background: $primary_soft;
    color: $primary;
    border-radius: ${radius_lg}px;
    font-size: ${fs_small}px;
    font-weight: 700;
}
#JourneyStepTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#JourneyStepDesc {
    color: $text_tertiary;
    font-size: ${fs_caption}px;
    background: transparent;
}
#HeroVisual {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 $bg_subtle, stop:1 $primary_soft);
    border-left: 1px solid $border;
    border-top-right-radius: ${radius_2xl}px;
    border-bottom-right-radius: ${radius_2xl}px;
}
#DemoWorkspaceCard {
    background: $bg_surface;
    border: 1px solid $primary_border;
    border-radius: ${radius_xl}px;
}
#DemoFolder {
    background: $primary;
    border-radius: ${radius_lg}px;
}
#DemoTitle {
    color: $text_primary;
    font-size: ${fs_body}px;
    font-weight: 700;
    background: transparent;
}
#DemoSub {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#DemoModule {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#DemoModuleText {
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 500;
    background: transparent;
}
#DemoBoundary {
    background: $primary_soft;
    border-radius: ${radius_lg}px;
}
#DemoBoundaryText {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}
#FloatChip {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#FloatChipText {
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#HeroGhostCard {
    background: $bg_subtle;
    border: 1px dashed $border_strong;
    border-radius: ${radius_xl}px;
}
#HeroGhostText {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#HeroGhostLine {
    background: $border;
    border-radius: 2px;
}
#BoundaryNote {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}

#WorkspaceNotice {
    background: $primary_soft;
    border: 1px solid $primary_border;
    border-radius: ${radius_2xl}px;
}
#NoticeIcon {
    background: $bg_surface;
    border: 1px solid $primary_border;
    border-radius: ${radius_lg}px;
}
#NoticeTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#NoticeDesc {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}

#ListTitle {
    color: $text_primary;
    font-size: ${fs_body_lg}px;
    font-weight: 600;
}
#ProjectCountPill {
    background: $bg_muted;
    color: $text_secondary;
    border-radius: ${radius_pill}px;
    padding: 2px 8px;
    font-size: ${fs_small}px;
    font-weight: 600;
}
#ProjectTabs {
    background: $bg_muted;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
QPushButton[role="project-tab"] {
    background: transparent;
    border: 1px solid transparent;
    border-radius: ${radius_md}px;
    min-height: 24px;
    padding: 0 10px;
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 500;
}
QPushButton[role="project-tab"]:hover {
    background: $bg_hover;
    color: $text_primary;
}
QPushButton[role="project-tab"][active="true"] {
    background: $segment_active_bg;
    border-color: $border;
    color: $text_primary;
    font-weight: 600;
}
#BatchBar {
    background: $bg_subtle;
    border: 1px solid $border;
    border-radius: ${radius_lg}px;
}
#BatchCount {
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 500;
    background: transparent;
}
#ProjectCard {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}
#ProjectCard:hover { border-color: $primary_border; }
#ProjectCard[archived="true"] { background: $bg_subtle; }
#ProjectCardIcon {
    background: $primary_soft;
    border-radius: ${radius_lg}px;
}
#ProjectCardTitle {
    color: $text_primary;
    font-size: ${fs_body_lg}px;
    font-weight: 600;
    background: transparent;
}
#ProjectCardDesc {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}
#ProjectCardUpdated {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#ArchivedToggle {
    border-top: 1px solid $border;
    background: transparent;
}
#ArchivedToggle:hover { background: $bg_hover; border-radius: ${radius_md}px; }
#ArchivedTitle {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 500;
    background: transparent;
}
#ArchivedNote {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#ArchivedAction {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}

/* ==================================================================
   28. 项目工作空间仪表盘
   ================================================================== */
#ScopeKicker {
    color: $primary;
    font-size: ${fs_small}px;
    font-weight: 600;
    background: transparent;
}
#WorkspacePageTitle {
    color: $text_primary;
    font-size: ${fs_display}px;
    font-weight: 700;
    background: transparent;
}
#MetricCard {
    background: $bg_surface;
    border: 1px solid $border;
    border-radius: ${radius_2xl}px;
}
#MetricIcon {
    background: $bg_subtle;
    border-radius: ${radius_lg}px;
}
#MetricIcon[tone="primary"] { background: $primary_soft; }
#MetricIcon[tone="danger"] { background: $danger_soft; }
#MetricIcon[tone="success"] { background: $success_soft; }
#MetricIcon[tone="purple"] { background: $purple_soft; }
#MetricIcon[tone="warning"] { background: $warning_soft; }
#MetricLabel {
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 500;
    background: transparent;
}
#MetricValue {
    color: $text_primary;
    font-size: ${fs_display}px;
    font-weight: 700;
    background: transparent;
}
#MetricHint {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#TaskTableHeader {
    background: $bg_subtle;
    border-radius: ${radius_md}px;
}
#TaskHeaderLabel {
    color: $text_tertiary;
    font-size: ${fs_tiny}px;
    font-weight: 500;
    background: transparent;
}
#TaskRow {
    border-bottom: 1px solid $divider;
    background: transparent;
}
#TaskRow:hover { background: $bg_subtle; }
#TaskRowTitle {
    color: $text_primary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#TaskRowSub {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#TaskCell {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}
#PanelFooterText {
    color: $text_tertiary;
    font-size: ${fs_small}px;
    background: transparent;
}
#ScopePanel {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 $bg_subtle, stop:1 $primary_soft);
    border: 1px solid $primary_border;
    border-radius: ${radius_2xl}px;
}
#ScopePanelHead {
    color: $text_secondary;
    font-size: ${fs_caption}px;
    font-weight: 600;
    background: transparent;
}
#ScopePanelTitle {
    color: $text_primary;
    font-size: ${fs_h2}px;
    font-weight: 600;
    background: transparent;
}
#ScopePanelText {
    color: $text_secondary;
    font-size: ${fs_small}px;
    background: transparent;
}
#ScopeTag {
    background: $bg_surface;
    border: 1px solid $primary_border;
    border-radius: ${radius_sm}px;
    padding: 3px 7px;
    color: $text_secondary;
    font-size: ${fs_small}px;
    font-weight: 500;
}
"""
)


def build_qss() -> str:
    """生成完整 QSS 字符串。"""
    values = dict(PALETTE)
    values.update(
        {
            "font_stack": font_qss_stack(),
            "font_mono_stack": mono_qss_stack(),
            "fs_tiny": FONT_SIZE["tiny"],
            "fs_small": FONT_SIZE["small"],
            "fs_caption": FONT_SIZE["caption"],
            "fs_body": FONT_SIZE["body"],
            "fs_body_lg": FONT_SIZE["body_lg"],
            "fs_h3": FONT_SIZE["h3"],
            "fs_h2": FONT_SIZE["h2"],
            "fs_h1": FONT_SIZE["h1"],
            "fs_display": FONT_SIZE["display"],
            "radius_xs": RADIUS["xs"],
            "radius_sm": RADIUS["sm"],
            "radius_md": RADIUS["md"],
            "radius_lg": RADIUS["lg"],
            "radius_xl": RADIUS["xl"],
            "radius_2xl": RADIUS["2xl"],
            "radius_pill": RADIUS["pill"],
            "ctrl_input": CONTROL["input"],
            "ctrl_button": CONTROL["button"],
            "ctrl_button_sm": CONTROL["button_sm"],
            # ⚠️ QSS 的 min-height 是**内容盒**口径（不含边框）。带 1px 边框的控件
            # 若直接写 ${ctrl_input}px（32），polish 时 minimumHeight 会被顶到 34，
            # 而 TextInput/Select 的 setFixedHeight(32) 把 maximumHeight 锁在 32 ——
            # minimumHeight > maximumHeight 的非法几何会让 QBoxLayout 把控件推出
            # 父容器下缘 1px，底边框被裁掉（2026-09-21 真机像素级实测）。
            # 因此带边框控件一律用「总高 − 2」的内容盒口径，与 setFixedHeight 严格对齐。
            "ctrl_input_content": CONTROL["input"] - 2,
            "ctrl_button_content": CONTROL["button"] - 2,
            "ctrl_button_sm_content": CONTROL["button_sm"] - 2,
            "ctrl_tab": CONTROL["tab"],
            "ctrl_table_header": CONTROL["table_header"],
            # QSS 图标资源
            "icon_check_white": assets.asset("check", "#FFFFFF", 12),
            "icon_minus_white": assets.asset("minus", "#FFFFFF", 12),
            "icon_dot_white": assets.asset("dot", "#FFFFFF", 8),
            "icon_arrow_up": assets.asset("arrow-up", PALETTE["text_tertiary"], 12),
            "icon_arrow_down": assets.asset("arrow-down", PALETTE["text_tertiary"], 12),
        }
    )
    return _TEMPLATE.substitute(values)
