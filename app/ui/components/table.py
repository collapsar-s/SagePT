"""表格体系 —— Model/View 架构 + 自绘 Delegate。

复杂列表一律使用 QTableView + QAbstractTableModel，避免把表格硬编码成一堆 QLabel。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from PyQt6.QtCore import (
    QAbstractTableModel,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QSizePolicy,
    QStyledItemDelegate,
    QTableView,
    QWidget,
)

from ..theme import icons, tokens
from ..widgets.badge import BadgeSpec
from ...core import prefs

#: 多选列的内部键 —— 勾选状态挂在**行字典**上。
#: 为什么挂在行上而不是单独存一份 set：`set_rows()` 重建行时状态自然清空，
#: 不会出现"筛完之后第 3 行的勾跑到了另一条记录上"。用双下划线前缀避开业务字段
#: （业务 key 都是 name / cve / status 这类单词，不会撞）。
CHECK_KEY = "__checked__"

#: 多选列的列 key（表头标题留空，只画一个"全选"方框）
CHECK_COLUMN_KEY = "__check__"

# ---------------------------------------------------------------------
# 列定义
# ---------------------------------------------------------------------


@dataclass
class Column:
    """表格列定义。

    kind:
        text      —— 普通文本
        strong    —— 加粗主文本
        muted     —— 次级灰色文本
        icon_text —— 图标 + 文本
        badge     —— 状态徽标（BadgeSpec）
        progress  —— 进度条（0~100 或 {"value":..,"tone":..}）
        tags      —— 一组标签（list[BadgeSpec]）
        actions   —— 行内操作链接
        check     —— 多选框（多选列专用，见 `DataTable(multi_select=True)`）
    """

    key: str
    title: str
    width: int | None = None
    stretch: bool = False
    align: str = "left"
    kind: str = "text"
    actions: list[str] = field(default_factory=list)
    mono: bool = False
    #: 列宽的**本列**上下限（2026-10-27 列宽可拖批）。不填 = 用全局默认
    #: （`DataTable.MIN_SECTION_WIDTH` / `MAX_SECTION_WIDTH`）。
    #: `stretch` 列声明 `min_width` 时，会作为主列最小宽参与自适应，窗口
    #: 不足时出现横向滚动条而不是把主列继续压扁。
    min_width: int | None = None
    max_width: int | None = None
    #: 单元格悬停提示取自行里的哪个字段；不填则走值本身的文本。
    tooltip_key: str | None = None

    def qt_align(self) -> Qt.AlignmentFlag:
        base = {
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
        }.get(self.align, Qt.AlignmentFlag.AlignLeft)
        return base | Qt.AlignmentFlag.AlignVCenter


# ---------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------
class DictTableModel(QAbstractTableModel):
    """以 dict 列表为数据源的表模型。"""

    def __init__(self, columns: list[Column], rows: list[dict[str, Any]] | None = None, parent=None):
        super().__init__(parent)
        self._columns = columns
        self._rows: list[dict[str, Any]] = rows or []

    # --- Qt 接口 ---
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._columns)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = self._columns[index.column()]
        # 多选列的取值来自行上的 `CHECK_KEY`，不是列 key（多选列的 key 只是个占位符）
        value = row.get(CHECK_KEY) if col.kind == "check" else row.get(col.key)

        if role == Qt.ItemDataRole.DisplayRole:
            if col.kind in ("badge", "icon_text", "tags"):
                return value.get("text", "") if isinstance(value, dict) else (value or "")
            return "" if value is None else str(value)

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return int(col.qt_align())

        if role == Qt.ItemDataRole.UserRole:
            return value

        if role == Qt.ItemDataRole.FontRole and col.kind == "strong":
            f = QFont(tokens.font_family())
            f.setPixelSize(tokens.FONT_SIZE["body"])
            f.setWeight(QFont.Weight(tokens.FONT_WEIGHT["semibold"]))
            return f

        if role == Qt.ItemDataRole.ForegroundRole and col.kind == "muted":
            return QColor(tokens.PALETTE["text_secondary"])

        if role == Qt.ItemDataRole.ToolTipRole:
            if col.tooltip_key and row.get(col.tooltip_key) not in (None, ""):
                return str(row.get(col.tooltip_key))
            if isinstance(value, BadgeSpec):
                return value.tooltip or value.text
            if isinstance(value, dict):
                return value.get("tooltip") or value.get("text")
            return None if value is None else str(value)

        return None

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self._columns[section].title
        return None

    # --- 业务接口 ---
    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rows(self) -> list[dict[str, Any]]:
        return self._rows

    def row_at(self, index: int) -> dict[str, Any] | None:
        if 0 <= index < len(self._rows):
            return self._rows[index]
        return None

    def columns(self) -> list[Column]:
        return self._columns


# ---------------------------------------------------------------------
# Delegate
# ---------------------------------------------------------------------
def _paint_text(painter: QPainter, rect: QRect, text: str, font: QFont, color: str) -> None:
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(
        rect,
        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
        text,
    )


def _paint_checkbox(painter: QPainter, rect: QRect, state: str, size: int = 15) -> None:
    """在 rect 里居中画一个方框。

    state：
        none  —— 空框（未勾）
        all   —— 实心 + 打勾（已勾 / 表头全选）
        some  —— 实心 + 一道横线（表头的"部分勾选"）
    """
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    side = size
    x = rect.left() + (rect.width() - side) // 2
    y = rect.top() + (rect.height() - side) // 2
    box = QRect(x, y, side, side)

    if state == "none":
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(tokens.PALETTE["border_strong"]), 1.2))
        painter.drawRoundedRect(box, 4, 4)
        return

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(tokens.PALETTE["primary"]))
    painter.drawRoundedRect(box, 4, 4)

    if state == "all":
        mark = icons.pixmap("check", tokens.PALETTE["text_inverse"], side - 4, 2.4)
        painter.drawPixmap(x + 2, y + 2, mark)
    else:
        painter.setPen(QPen(QColor(tokens.PALETTE["text_inverse"]), 2.0))
        painter.drawLine(x + 4, y + side // 2, x + side - 4, y + side // 2)


class CheckDelegate(QStyledItemDelegate):
    """多选列：画一个方框，勾上时打勾。

    为什么不用 Qt 原生的 `ItemIsUserCheckable`：`DataTable` 的
    `editTriggers = NoEditTriggers`，原生勾选走 `delegate.editorEvent`，在这里不可靠
    （本文件下面 `mouseReleaseEvent` 那段注释记过同一个坑）。自己画、自己在
    `DataTable.mouseReleaseEvent` 里处理点击 —— 行为确定，也才断言得动。
    """

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: D102
        painter.save()
        checked = bool(index.data(Qt.ItemDataRole.UserRole))
        _paint_checkbox(painter, option.rect, "all" if checked else "none")
        painter.restore()


class _CheckHeader(QHeaderView):
    """表头里那一格：画一个"全选"方框。

    点击不在这里处理 —— 走 `QHeaderView.sectionClicked`（见 `DataTable`），
    免得再写一套坐标命中判断。
    """

    def __init__(self, check_column: int, state_of, parent: QWidget | None = None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._check_column = check_column
        self._state_of = state_of

    def paintSection(self, painter: QPainter, rect: QRect, logicalIndex: int) -> None:  # noqa: N802
        super().paintSection(painter, rect, logicalIndex)
        if logicalIndex != self._check_column:
            return
        painter.save()
        _paint_checkbox(painter, rect, self._state_of())
        painter.restore()


def _elided(metrics, text: str, width: int) -> str:
    """单行省略：自绘文本的共同出口，避免在窄列里被硬裁一半。"""
    return metrics.elidedText(
        str(text), Qt.TextElideMode.ElideRight, max(0, int(width))
    )


class BadgeDelegate(QStyledItemDelegate):
    """把 BadgeSpec 画成圆角状态徽标。"""

    def __init__(self, parent: QObject | None = None, *, font_size: int | None = None,
                 height: int | None = None):
        super().__init__(parent)
        self._font_size = font_size or tokens.FONT_SIZE["small"]
        self._height = height or 22

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: D102
        spec: BadgeSpec | None = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(spec, BadgeSpec):
            super().paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        font = QFont(tokens.font_family())
        font.setPixelSize(self._font_size)
        font.setWeight(QFont.Weight(tokens.FONT_WEIGHT["medium"]))
        painter.setFont(font)
        metrics = painter.fontMetrics()

        pad_x, height = 9, self._height
        rect = option.rect
        x = rect.left() + 10
        y = rect.top() + (rect.height() - height) // 2
        available = max(0, rect.width() - (x - rect.left()) - 4)
        if available <= 0:
            painter.restore()
            return

        shown = spec.text
        text_w = metrics.horizontalAdvance(shown)
        if text_w + pad_x * 2 > available:
            shown = _elided(metrics, spec.text, available - pad_x * 2)
            text_w = metrics.horizontalAdvance(shown)
        box_w = min(available, text_w + pad_x * 2)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(spec.bg))
        painter.drawRoundedRect(QRect(x, y, box_w, height), 4, 4)

        painter.setPen(QColor(spec.fg))
        painter.drawText(
            QRect(x, y, box_w, height),
            int(Qt.AlignmentFlag.AlignCenter),
            shown,
        )
        painter.restore()


class IconTextDelegate(QStyledItemDelegate):
    """图标 + 主文本（项目名 / 资产名 / 漏洞名）。"""

    def __init__(self, parent: QObject | None = None, *, font_size: int | None = None,
                 icon_size: int = 15):
        super().__init__(parent)
        self._font_size = font_size or tokens.FONT_SIZE["body"]
        self._icon_size = icon_size

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: D102
        value = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(value, dict):
            super().paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect
        x = rect.left() + 10
        icon_name = value.get("icon")
        icon_color = value.get("color", tokens.PALETTE["text_secondary"])
        icon_size = self._icon_size

        if icon_name:
            pm = icons.pixmap(icon_name, icon_color, icon_size)
            painter.drawPixmap(x, rect.top() + (rect.height() - icon_size) // 2, pm)
            x += icon_size + 8

        font = QFont(tokens.font_family())
        font.setPixelSize(self._font_size)
        font.setWeight(QFont.Weight(tokens.FONT_WEIGHT["medium"]))
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_rect = QRect(
            x,
            rect.top(),
            max(0, rect.width() - (x - rect.left()) - 10),
            rect.height(),
        )
        shown = _elided(metrics, str(value.get("text", "")), text_rect.width())
        painter.setPen(QColor(value.get("text_color", tokens.PALETTE["text_primary"])))
        painter.drawText(
            text_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            shown,
        )
        painter.restore()


class ActionDelegate(QStyledItemDelegate):
    """行内操作链接（详情 / 更多...）。

    注意：QTableView 在 editTriggers = NoEditTriggers 时**不会**调用 delegate 的
    editorEvent，所以点击不能只依赖 editorEvent —— DataTable 会在
    mouseReleaseEvent 里调用 action_at() 做命中判定。
    """

    clicked = pyqtSignal(int, str)  # (row, action_text)

    def __init__(self, parent: QObject | None = None, *, font_size: int | None = None):
        super().__init__(parent)
        self._font_size = font_size or tokens.FONT_SIZE["body"]
        self._hit_rects: dict[int, list[tuple[QRect, str]]] = {}

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: D102
        actions = index.data(Qt.ItemDataRole.UserRole) or []
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        font = QFont(tokens.font_family())
        font.setPixelSize(self._font_size)
        painter.setFont(font)
        metrics = painter.fontMetrics()

        rect = option.rect
        x = rect.left() + 10
        spans: list[tuple[QRect, str]] = []
        for i, action in enumerate(actions):
            label = action if isinstance(action, str) else action.get("label", "")
            color = tokens.PALETTE["primary"]
            width = metrics.horizontalAdvance(label)
            hit = QRect(x, rect.top(), width, rect.height())
            painter.setPen(QColor(color))
            painter.drawText(
                hit, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), label
            )
            spans.append((hit, label))
            x += width + 6
            if i < len(actions) - 1:
                sep = QRect(x, rect.top(), 10, rect.height())
                painter.setPen(QColor(tokens.PALETTE["text_disabled"]))
                painter.drawText(sep, int(Qt.AlignmentFlag.AlignCenter), "|")
                x += 12

        self._hit_rects[index.row()] = spans
        painter.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(120, tokens.CONTROL["table_row"])

    # -----------------------------------------------------------------
    def action_at(self, row: int, pos) -> str | None:
        """命中测试：返回该位置对应的操作名，未命中返回 None。"""
        for rect, label in self._hit_rects.get(row, []):
            if rect.contains(pos):
                return label
        return None

    def action_rect(self, row: int, label: str) -> QRect | None:
        """某行某个操作链接的命中矩形（视口坐标），找不到返回 None。

        与 `action_at` 用的是同一份数据（paint 时记录），所以返回的矩形
        一定就是使用者点击的那个词所在的位置。
        """
        for rect, text in self._hit_rects.get(row, []):
            if text == label:
                return rect
        return None

    def editorEvent(self, event, model, option, index) -> bool:  # noqa: N802
        from PyQt6.QtCore import QEvent

        if event.type() != QEvent.Type.MouseButtonRelease:
            return False
        label = self.action_at(index.row(), event.position().toPoint())
        if label is None:
            return False
        self.clicked.emit(index.row(), label)
        return True


class ProgressDelegate(QStyledItemDelegate):
    """把 0~100 的进度画成细进度条 + 百分比。

    单元格数据可以是数字，也可以是 ``{"value": 62, "tone": "danger"}``。
    """

    def __init__(self, parent: QObject | None = None, *, font_size: int | None = None,
                 bar_width: int = 72):
        super().__init__(parent)
        self._font_size = font_size or tokens.FONT_SIZE["caption"]
        self._bar_width = bar_width

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: D102
        value = index.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, dict):
            percent = float(value.get("value", 0))
            tone_name = value.get("tone", "primary")
        else:
            percent = float(value or 0)
            tone_name = "primary"
        percent = max(0.0, min(100.0, percent))

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect

        font = QFont(tokens.font_family())
        font.setPixelSize(self._font_size)
        painter.setFont(font)
        text = f"{int(round(percent))}%"
        text_width = painter.fontMetrics().horizontalAdvance(text) + 10

        available = max(24, rect.width() - 20 - text_width)
        bar_width = min(self._bar_width, available)
        x = rect.left() + 10
        y = rect.top() + (rect.height() - 6) // 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.PALETTE["bg_muted"]))
        painter.drawRoundedRect(QRect(x, y, bar_width, 6), 3, 3)

        if percent > 0:
            fill = QRect(x, y, max(3, int(bar_width * percent / 100)), 6)
            fg, _bg = tokens.tone(tone_name)
            painter.setBrush(QColor(fg))
            painter.drawRoundedRect(fill, 3, 3)

        painter.setPen(QColor(tokens.PALETTE["text_secondary"]))
        painter.drawText(
            QRect(x + bar_width + 8, rect.top(), text_width, rect.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text,
        )
        painter.restore()


# ---------------------------------------------------------------------
# 表格
# ---------------------------------------------------------------------
class DataTable(QTableView):
    """统一风格的业务表格。"""

    rowActivated = pyqtSignal(int)  # 双击 / 回车
    actionTriggered = pyqtSignal(int, str)  # 行内操作点击

    #: 列宽的全局上下限（2026-10-27「列宽可拖」批，登记簿口径见交付说明）：
    #: 拖到太窄内容看不清、太宽把别的列挤没 —— 在**公共件**统一夹住，
    #: 单列要更严的限制用 `Column.min_width / max_width` 声明。
    MIN_SECTION_WIDTH = 60
    MAX_SECTION_WIDTH = 600
    #: 记忆列宽的防抖间隔（毫秒）：拖拽过程中 `sectionResized` 连续触发，
    #: 不能每次都写偏好文件 —— 停手后统一落一次盘。
    _PERSIST_DELAY_MS = 500

    def __init__(
        self,
        columns: list[Column],
        rows: list[dict[str, Any]] | None = None,
        *,
        row_height: int | None = None,
        header_height: int | None = None,
        font_size: int | None = None,
        multi_select: bool = False,
        table_id: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        # 记忆列宽的表格标识（如「资产台账」）：None = 只可拖、不记忆
        # （没报上名字的表格没法在偏好里和其他表格区分开）。
        self._table_id = (table_id or "").strip() or None
        # 多选：在最前面插一列方框。**必须在算任何列索引之前插** ——
        # 这样 delegate 安装、表头宽度模式、行内操作列号全都照旧，不用到处 +1。
        self._multi_select = multi_select
        if multi_select:
            columns = [
                Column(CHECK_COLUMN_KEY, "", width=44, kind="check", align="center"),
                *columns,
            ]
        self._columns = columns
        self._syncing_stretch = False
        self._stretch_timer = QTimer(self)
        self._stretch_timer.setSingleShot(True)
        self._stretch_timer.setInterval(0)
        self._stretch_timer.timeout.connect(self._finish_stretch_update)
        # 用户按住表头拖列宽期间暂缓主列重算：拖拽中改 section 宽度/切换
        # stretchLastSection 会打断 QHeaderView 的拖拽，松手后再统一收口。
        self._header_pressed = False
        self._pending_stretch_widths: dict[int, int] = {}
        self._stretch_overrides: dict[int, int] = {}
        self._drag_resized_nonstretch = False
        # 「系统设置 → 基础设置 → 界面密度」在这里生效：行高与表头高按密度缩放。
        # ⚠️ 各页传的行高是**显式**的（46/48/50/52…），所以缩放必须发生在这里 ——
        #    只改 `tokens.CONTROL["table_row"]` 的默认值等于什么也没做
        #    （绝大多数表格都显式传值）。标准档 = 1.0，与改版前逐点一致。
        self._row_height = prefs.scale(row_height or tokens.CONTROL["table_row"])
        self._header_height = prefs.scale(header_height or tokens.CONTROL["table_header"])
        self._font_size = font_size or tokens.FONT_SIZE["body"]
        # 字号由 QSS 的 density 动态属性控制（`QTableView[density=…]`）。
        # **不要在这里 setFont** —— 全局 QSS 的 `QWidget { font-family }` 规则
        # 会把它盖掉，写了等于没写，还会让人误以为字号是这里定的。
        self.setProperty(
            "density",
            "compact" if self._font_size <= tokens.FONT_SIZE["caption"] else "normal",
        )

        self._model = DictTableModel(columns, rows, self)
        self.setModel(self._model)

        # 多选时换一个会画"全选"方框的表头（必须在下面配置 hh 之前换掉）
        if multi_select:
            self.setHorizontalHeader(_CheckHeader(0, self._check_state, self))

        self.setShowGrid(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(False)
        self.setWordWrap(False)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.viewport().installEventFilter(self)

        vh = self.verticalHeader()
        vh.setVisible(False)
        vh.setDefaultSectionSize(self._row_height)
        vh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)

        hh = self.horizontalHeader()
        hh.setFixedHeight(self._header_height)
        hh.setHighlightSections(False)
        hh.setStretchLastSection(False)
        hh.setSectionsMovable(False)
        hh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._header_viewport = hh.viewport()
        self._header_viewport.installEventFilter(self)
        if multi_select:
            # 表头点一下 = 全选 / 取消全选（点别的列不做任何事）
            hh.setSectionsClickable(True)
            hh.sectionClicked.connect(self._on_header_clicked)

        self._delegates: dict[int, QStyledItemDelegate] = {}
        self._install_delegates()
        self._apply_header_modes()

        self.doubleClicked.connect(lambda idx: self.rowActivated.emit(idx.row()))

    # ---------------------------------------------------------------
    def _install_delegates(self) -> None:
        compact = self._font_size <= tokens.FONT_SIZE["caption"]
        for i, col in enumerate(self._columns):
            if col.kind == "badge":
                self._delegates[i] = BadgeDelegate(
                    self,
                    font_size=tokens.FONT_SIZE["tiny"] if compact else tokens.FONT_SIZE["small"],
                    height=19 if compact else 22,
                )
            elif col.kind == "icon_text":
                self._delegates[i] = IconTextDelegate(
                    self, font_size=self._font_size, icon_size=14 if compact else 15
                )
            elif col.kind == "progress":
                self._delegates[i] = ProgressDelegate(
                    self, font_size=self._font_size, bar_width=64 if compact else 76
                )
            elif col.kind == "actions":
                delegate = ActionDelegate(self, font_size=self._font_size)
                delegate.clicked.connect(self.actionTriggered.emit)
                self._delegates[i] = delegate
            elif col.kind == "check":
                self._delegates[i] = CheckDelegate(self)
            if i in self._delegates:
                self.setItemDelegateForColumn(i, self._delegates[i])

    def _apply_header_modes(self) -> None:
        hh = self.horizontalHeader()
        # 恢复上一次拖过的宽度（按「表格标识 + 列 key」；列结构变了自动作废——
        # 只认当前还在定义里的 key，没认出的记录直接忽略）。
        saved = prefs.table_column_widths(self._table_id) if self._table_id else {}
        self._dirty_widths: dict[str, int] = {}  # 本轮拖动待落盘的列（防抖批量写）
        self._persist_timer: QTimer | None = (
            QTimer(self) if self._table_id else None
        )
        self._apply_column_widths(saved)
        self._sync_stretch_columns()
        # ⚠️ 拖拽的宽窄限制**不能**用 `hh.setMinimum/MaximumSectionSize`：
        #    那两个是**全表所有列**的钳子 —— 最大值会把「自动撑满剩余空间」的
        #    弹性大列也压到 600，全站布局当场变形（2026-10-27 快照 14 页全红
        #    咬出来的）。上下限只在 `_on_section_resized`（拖拽事件）里夹，
        #    初始渲染一个像素都不动。
        # ⚠️ 拖拽事件接线放在**初始 setColumnWidth 全部完成之后**：
        #    setColumnWidth 本身也会触发 sectionResized —— 接早了，构造期的
        #    初始设置会被当成"使用者拖过"记进偏好，还会把 44px 的全选框列
        #    误夹到 60（两次都是真机会炸的错）。
        if self._persist_timer is not None:
            self._persist_timer.setSingleShot(True)
            self._persist_timer.setInterval(self._PERSIST_DELAY_MS)
            self._persist_timer.timeout.connect(self._flush_widths)
            hh.sectionResized.connect(self._on_section_resized)

    def _apply_column_widths(self, saved: dict[str, int]) -> None:
        hh = self.horizontalHeader()
        for i, col in enumerate(self._columns):
            if col.kind == "check":
                # 全选框列恒固定：拖宽它没有意义，拖窄了会把方框裁掉。
                hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Fixed)
                self.setColumnWidth(i, col.width or 44)
            elif col.stretch and col.min_width is not None:
                # 主列声明了最小宽：别再用原生 Stretch（空间不够时会停在
                # 上一帧宽度附近并只留几像素横向滚动），改为按视口精确分配。
                hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
                self.setColumnWidth(i, max(1, int(col.min_width)))
            elif col.width is not None or col.key in saved:
                # 原来是 Fixed 锁死 → 改 Interactive：**初始宽度一个不变**
                # （记忆值优先，没有记忆回落定义值）——「界面零变化」基线不漂，
                # 变的只是"现在能拖了"。
                hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
                initial = saved.get(col.key) or col.width or 130
                self.setColumnWidth(i, initial)
            elif col.stretch:
                hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
            else:
                hh.setSectionResizeMode(i, QHeaderView.ResizeMode.Interactive)
                self.setColumnWidth(i, saved.get(col.key) or 130)

    def _schedule_stretch_sync(self) -> None:
        if getattr(self, "_header_pressed", False):
            return
        if self._managed_stretch_sections() and not self._stretch_timer.isActive():
            self._stretch_timer.start()

    def _finish_stretch_update(self) -> None:
        self._commit_pending_stretch_widths()
        self._sync_stretch_columns()

    def _commit_pending_stretch_widths(self) -> None:
        pending = self._pending_stretch_widths
        self._pending_stretch_widths = {}
        dragged_nonstretch = self._drag_resized_nonstretch
        self._drag_resized_nonstretch = False
        if dragged_nonstretch:
            # 用户扩的是固定列：主列回到纯自适应，不保留之前的手动拉宽。
            self._stretch_overrides.clear()
        if not pending:
            return
        auto = self._auto_stretch_targets()
        for section, width in pending.items():
            if section not in auto:
                continue
            col = self._columns[section]
            lo = max(1, int(col.min_width or 1))
            hi = int(col.max_width) if col.max_width is not None else max(
                self.viewport().width() * 2, lo
            )
            clamped = max(lo, min(hi, int(width)))
            if clamped > auto[section]:
                self._stretch_overrides[section] = clamped
            else:
                self._stretch_overrides.pop(section, None)

    def _managed_stretch_sections(self) -> list[tuple[int, int]]:
        return [
            (i, max(1, int(col.min_width or 0)))
            for i, col in enumerate(self._columns)
            if col.stretch and col.min_width is not None
        ]

    def _auto_stretch_targets(self) -> dict[int, int]:
        managed = self._managed_stretch_sections()
        if not managed:
            return {}
        fixed_ids = {section for section, _min_w in managed}
        others = sum(
            self.columnWidth(section)
            for section in range(len(self._columns))
            if section not in fixed_ids and not self.isColumnHidden(section)
        )
        visible = [
            (section, min_w)
            for section, min_w in managed
            if not self.isColumnHidden(section)
        ]
        if not visible:
            return {}
        available = max(0, self.viewport().width() - others)
        total_min = sum(min_w for _section, min_w in visible)
        if available <= total_min:
            return {section: min_w for section, min_w in visible}
        extra = available - total_min
        targets: dict[int, int] = {}
        for idx, (section, min_w) in enumerate(visible):
            share = extra // len(visible)
            if idx == 0:
                share += extra % len(visible)
            targets[section] = min_w + share
        return targets

    def _sync_stretch_columns(self) -> None:
        """按视口剩余宽度分配主列：够则撑满，不足则保底并出现横向滚动条。"""
        if (
            getattr(self, "_syncing_stretch", False)
            or getattr(self, "_header_pressed", False)
        ):
            return
        targets = self._auto_stretch_targets()
        if not targets:
            return
        for section in list(self._stretch_overrides):
            if section not in targets:
                self._stretch_overrides.pop(section, None)
                continue
            manual = self._stretch_overrides[section]
            if manual > targets[section]:
                targets[section] = manual
            else:
                self._stretch_overrides.pop(section, None)
        hh = self.horizontalHeader()
        self._syncing_stretch = True
        changed = False
        try:
            for section, width in targets.items():
                if self.columnWidth(section) != width:
                    self.setColumnWidth(section, width)
                    changed = True
            if changed:
                # QHeaderView 在隐藏列 + 批量改 section 宽后偶尔不重算总长，
                # 表现为内容已撑满但横向滚动条仍停在旧范围。切换一次
                # stretchLastSection 强制它重算几何。
                hh.setStretchLastSection(True)
                hh.setStretchLastSection(False)
        finally:
            self._syncing_stretch = False

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.viewport() and event.type() == QEvent.Type.Resize:
            self._schedule_stretch_sync()
        elif obj is getattr(self, "_header_viewport", None):
            if (
                event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._header_pressed = True
                self._pending_stretch_widths.clear()
                self._drag_resized_nonstretch = False
                self._stretch_timer.stop()
            elif (
                event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.LeftButton
            ):
                self._header_pressed = False
                self._schedule_stretch_sync()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._schedule_stretch_sync()

    def setColumnHidden(self, column: int, hide: bool) -> None:  # noqa: N802
        super().setColumnHidden(column, hide)
        if getattr(self, "_columns", None) is not None:
            self._schedule_stretch_sync()

    def _column_index(self, key: str) -> int:
        for index, col in enumerate(self._columns):
            if col.key == key:
                return index
        return -1

    def set_column_visible(self, key: str, visible: bool) -> bool:
        """按列 key 显示/隐藏列；未知 key 返回 False。"""
        index = self._column_index(key)
        if index < 0:
            return False
        self.setColumnHidden(index, not visible)
        return True

    def is_column_visible(self, key: str) -> bool:
        index = self._column_index(key)
        return index >= 0 and not self.isColumnHidden(index)

    def reset_column_widths(self) -> None:
        """清掉本表已记住的列宽，并把所有列恢复到定义默认宽度。"""
        if self._table_id:
            prefs.clear_table_column_widths(self._table_id)
        self._dirty_widths.clear()
        if self._persist_timer is not None:
            self._persist_timer.stop()
        self._pending_stretch_widths.clear()
        self._stretch_overrides.clear()
        self._drag_resized_nonstretch = False
        self._syncing_stretch = True
        try:
            self._apply_column_widths({})
        finally:
            self._syncing_stretch = False
        self._sync_stretch_columns()

    def _clamp_width(self, section: int, width: int) -> int:
        """按「本列声明 → 全局默认」的顺序把宽度夹进上下限。"""
        col = self._columns[section]
        lo = max(col.min_width or 0, self.MIN_SECTION_WIDTH)
        hi = min(col.max_width or self.MAX_SECTION_WIDTH, self.MAX_SECTION_WIDTH)
        return max(lo, min(hi, width))

    def _on_section_resized(self, section: int, _old: int, new: int) -> None:
        """拖拽实时跟随 + 夹取 + 防抖记忆。

        ⚠️ Qt 的 Interactive 模式拖拽时**自己会**实时改宽 —— 这里只做两件事：
        ①单列声明越界时夹回（blockSignals 防递归）；②把新宽记进待落盘表，
        停手 0.5 秒后一次写盘（拖拽热路径上绝不碰文件）。
        ⚠️ **先看模式再动手**：弹性列的宽度变化是**窗口缩放**驱动的（每缩一次
        都触发本事件），不是使用者拖的 —— 不夹也不记，否则窗口一大弹性列就被
        按上限压死；固定列同理根本不该进这里。
        """
        if section < 0 or section >= len(self._columns):
            return
        if self._syncing_stretch:
            return
        hh = self.horizontalHeader()
        if hh.sectionResizeMode(section) != QHeaderView.ResizeMode.Interactive:
            return
        col = self._columns[section]
        if col.stretch and col.min_width is not None:
            # 主列允许手动拉宽（事件循环空闲后生效），拖窄回自动宽度即恢复自适应。
            if self._header_pressed:
                self._pending_stretch_widths[section] = new
            else:
                self._schedule_stretch_sync()
            return
        clamped = self._clamp_width(section, new)
        if clamped != new:
            hh.blockSignals(True)
            try:
                self.setColumnWidth(section, clamped)
            finally:
                hh.blockSignals(False)
        if self._persist_timer is not None:
            self._dirty_widths[col.key] = clamped
            self._persist_timer.start()
        if self._header_pressed:
            self._drag_resized_nonstretch = True
        self._schedule_stretch_sync()

    def _flush_widths(self) -> None:
        """把拖过的宽度一次写入偏好（失败不抛 —— 存不下偏好不该影响界面）。"""
        if self._table_id and self._dirty_widths:
            prefs.set_table_column_widths(self._table_id, dict(self._dirty_widths))
        self._dirty_widths.clear()

    # ---------------------------------------------------------------
    def model(self) -> DictTableModel:  # type: ignore[override]
        return self._model

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self._model.set_rows(rows)

    def set_row_height(self, height: int) -> None:
        self._row_height = height
        self.verticalHeader().setDefaultSectionSize(height)

    def selected_row_data(self) -> dict[str, Any] | None:
        indexes = self.selectionModel().selectedRows()
        if not indexes:
            return None
        return self._model.row_at(indexes[0].row())

    # -----------------------------------------------------------------
    # 多选（multi_select=True 时可用）
    #
    # ⚠️ 勾选状态挂在**行字典**的 `CHECK_KEY` 上，不是单独一份 set：
    #    `set_rows()` 重建行时状态自然清空，不会"筛完之后勾错行"。
    #    翻页同理 —— `TablePage` 各页共用同一批 dict 对象，勾了第 1 页再翻回来还在。
    # -----------------------------------------------------------------
    def checked_rows(self) -> list[dict[str, Any]]:
        """当前勾选的行（按表格顺序）。"""
        if not self._multi_select:
            return []
        return [r for r in self._model.rows() if r.get(CHECK_KEY)]

    def checked_count(self) -> int:
        return len(self.checked_rows())

    def set_all_checked(self, checked: bool) -> None:
        """全选 / 取消全选（作用于**表格当前装载的行**）。"""
        if not self._multi_select:
            return
        rows = self._model.rows()
        for row in rows:
            row[CHECK_KEY] = bool(checked)
        if rows:
            self._model.dataChanged.emit(
                self._model.index(0, 0),
                self._model.index(len(rows) - 1, 0),
            )
        self.horizontalHeader().updateSection(0)

    def _check_state(self) -> str:
        """表头方框该画成什么样：none / some / all。"""
        total = len(self._model.rows())
        if total == 0:
            return "none"
        picked = self.checked_count()
        if picked == 0:
            return "none"
        return "all" if picked == total else "some"

    def _on_header_clicked(self, section: int) -> None:
        """表头点方框那格 = 全选 / 取消全选；点别的列不做任何事。"""
        if not self._multi_select or section != 0:
            return
        # 已经全勾了就整体取消，否则整体勾上（"some" 也走勾上，符合直觉）
        self.set_all_checked(self._check_state() != "all")

    def _toggle_check(self, row: int) -> None:
        if not (0 <= row < len(self._model.rows())):
            return
        target = self._model.rows()[row]
        target[CHECK_KEY] = not target.get(CHECK_KEY)
        idx = self._model.index(row, 0)
        self._model.dataChanged.emit(idx, idx)
        self.horizontalHeader().updateSection(0)

    # -----------------------------------------------------------------
    # 行内操作点击
    #
    # QTableView 在 editTriggers = NoEditTriggers 时不会调用 delegate.editorEvent，
    # 因此这里自己把鼠标事件转成 actionTriggered。
    # -----------------------------------------------------------------
    def action_menu_pos(self, row: int, label: str) -> QPoint:
        """行内操作菜单的弹出点（全局坐标）：被点链接的正下方、左缘对齐。

        定位数据与点击判定是同一份（`ActionDelegate.paint` 记录的命中矩形），
        菜单因此贴着使用者刚点的那个词出现，而不是表格左上角。
        取不到时逐级回退：操作列单元格视觉矩形 → 视口左上角，
        保证菜单至少出现在表格附近。
        """
        for column, delegate in self._delegates.items():
            if not isinstance(delegate, ActionDelegate):
                continue
            rect = delegate.action_rect(row, label)
            if rect is not None:
                return self.viewport().mapToGlobal(QPoint(rect.left(), rect.bottom() + 4))
            cell = self.visualRect(self._model.index(row, column))
            if cell.isValid():
                return self.viewport().mapToGlobal(QPoint(cell.left() + 10, cell.bottom() + 4))
        return self.viewport().mapToGlobal(QPoint(0, 0))

    def _action_delegate_at(self, pos) -> tuple[ActionDelegate, int] | None:
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        delegate = self._delegates.get(index.column())
        if isinstance(delegate, ActionDelegate):
            return delegate, index.row()
        return None

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            # 多选列：点方框就切换勾选，并且**不再往下走** ——
            # 否则还会顺带选中那一行，看起来像点了两下。
            if self._multi_select:
                index = self.indexAt(pos)
                if index.isValid() and index.column() == 0:
                    self._toggle_check(index.row())
                    return
            hit = self._action_delegate_at(pos)
            if hit is not None:
                delegate, row = hit
                label = delegate.action_at(row, pos)
                if label is not None:
                    self.actionTriggered.emit(row, label)
                    return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        # 悬停在行内操作上时给出手型光标反馈
        hit = self._action_delegate_at(event.position().toPoint())
        hovering = (
            hit is not None
            and hit[0].action_at(hit[1], event.position().toPoint()) is not None
        )
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if hovering else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)


class EmptyTableHint(QWidget):
    """表格空数据时覆盖显示的提示。"""

    def __init__(self, text: str = "暂无数据", parent: QWidget | None = None):
        super().__init__(parent)
        from PyQt6.QtWidgets import QLabel, QVBoxLayout

        from ..widgets.base import IconLabel

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 28, 0, 28)
        lay.setSpacing(8)
        lay.addWidget(IconLabel("inbox", tokens.PALETTE["text_disabled"], 26), 0, Qt.AlignmentFlag.AlignCenter)
        label = QLabel(text)
        label.setObjectName("EmptyDesc")
        lay.addWidget(label, 0, Qt.AlignmentFlag.AlignCenter)
