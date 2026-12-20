"""输入控件：搜索框、下拉选择、普通输入框。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSizePolicy,
    QStyle,
    QStyleOptionComboBox,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from ..theme import icons, tokens
from .base import IconLabel


class SearchBox(QWidget):
    """带前置放大镜的搜索输入框（表格工具栏 / TopBar 通用）。"""

    textChanged = pyqtSignal(str)
    submitted = pyqtSignal(str)

    def __init__(
        self,
        placeholder: str = "搜索...",
        *,
        width: int | None = None,
        height: int | None = None,
        fill: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._height = height or tokens.CONTROL["input"]

        self.setFixedHeight(self._height)
        if width:
            self.setFixedWidth(width)
        elif fill:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._icon = IconLabel("search", tokens.PALETTE["text_tertiary"], 15)
        self._edit = QLineEdit()
        self._edit.setPlaceholderText(placeholder)
        self._edit.setProperty("search", "true")
        self._edit.setFixedHeight(self._height)
        self._edit.textChanged.connect(self.textChanged.emit)
        self._edit.returnPressed.connect(lambda: self.submitted.emit(self._edit.text()))

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        wrap = QWidget()
        wrap.setObjectName("TopBarSearch")
        wrap.setFixedHeight(self._height)
        inner = QHBoxLayout(wrap)
        inner.setContentsMargins(12, 0, 12, 0)
        inner.setSpacing(7)
        inner.addWidget(self._icon)
        inner.addWidget(self._edit, 1)
        # 让内部输入框透明，视觉上合为一个控件
        self._edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; padding: 0; min-height: 0; }"
        )
        lay.addWidget(wrap)

    def line_edit(self) -> QLineEdit:
        return self._edit

    def text(self) -> str:
        return self._edit.text()

    def set_text(self, value: str) -> None:
        self._edit.setText(value)

    def set_placeholder(self, value: str) -> None:
        self._edit.setPlaceholderText(value)


class _RoundItemDelegate(QStyledItemDelegate):
    """把下拉项的**选中背景**画成圆角块（与弹出面板的圆角同一档）。

    ⚠️ 为什么必须自绘（2026-10-03 实测，**勿删**）：
    Qt 把 QComboBox 弹出层的选中背景交给**调色板 Highlight** 画，那是个
    **方角矩形**，QSS 管不到这一步。实测把
    `QComboBox QAbstractItemView::item` 的背景涂成纯红，渲染结果与不涂
    **逐字节相同**（`md5` 一致）；再换 `QAbstractItemView::item` /
    `QListView::item` / `QComboBox QListView::item` / `::item:selected`
    四种写法，**五种全部一致** —— 这条规则对弹出层根本不参与绘制。
    于是弹出面板（QSS 管 → 圆角）与里面的高亮块（调色板管 → 方角）
    **同时存在**，使用者看到的就是"外圆内方"。

    做法：左右各内缩 `_INSET_X` px、圆角取 `RADIUS["md"]`（与外框同档）。
    内缩是必须的 —— 高亮块贴着面板边框时，4px 圆角看上去仍然是方的。

    ⚠️ 画完必须把 `State_Selected` 从 option 里**摘掉**再交给基类，
    否则基类会照调色板**再盖一层方角底**，圆角就白画了。
    """

    #: 左右内缩（px）：与弹出面板边框留出间隙，圆角才看得出来
    _INSET_X: int = 2
    #: 「当前项」对勾的**右侧勾位**（px）：对勾画在文字收笔 +4px 处、14px 宽，
    #: 间隙由弹出宽度公式兜住（showPopup 按 `最长项 + _CHECK_LANE + _WIDTH_SLACK`
    #: 放宽）—— 长项目名既不会被勾压住，也不会出省略号。
    #: ⚠️ 演变史（勿回退）：对勾原本在文字**左侧**、文字缩进 _CHECK_GUTTER=12 让位
    #: —— 实测验出 PyQt6 的 opt.rect **活动引用**坑（缩进赋值把锚点矩形连带改写，
    #: 对勾叠到文字上，「✓5」挤作一团）；2026-10-04 所有者拍板勾挪**右侧**，
    #: 左缩进连同那个坑一起消失，常量随之改名 _CHECK_LANE。
    _CHECK_LANE: int = 24
    #: 弹出宽度公式的余量（px）：`最长项 + 对勾勾位 + _WIDTH_SLACK`。
    #: ⚠️ 曾是 28，实测不够（2026-10-04）：文字实际还要被 QSS `::item` 的
    #: 左右 padding（8×2）和样式自身的文本框内边距（~10-18）扣掉一截，
    #: 170 宽的控件装 112px 的「真机验收-临时项目」刚好被省略号截尾。
    #: 48 = 消耗 ~34 + 缓冲，实测最长项完整放下；弹出层比控件宽是下拉框常态。
    _WIDTH_SLACK: int = 48

    def __init__(self, combo: QComboBox) -> None:
        super().__init__(combo)
        self._combo = combo

    def paint(self, painter, option, index):  # noqa: ANN001 - 对齐 Qt 签名
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        # ⚠️ **必须显式拷贝**（2026-10-04 实测，勿简化回 `full = opt.rect`）：
        #    PyQt6 里 opt.rect 读出来是**活动引用**不是拷贝 —— 对 opt.rect 的
        #    任何赋值都会把先前取出的"副本"连带改写（当时对勾因此叠到文字上，
        #    离屏分阶段渲染钉死）。这行拷贝是防线，与下面的赋值解耦。
        full = QRect(opt.rect)
        # ⚠️「当前项」判据是 combo 的 currentIndex，**不是** selectionModel ——
        #    弹出层的高亮从来不用 selection：实测 select() 之后 viewport 里什么都不画。
        is_current = index.row() == self._combo.currentIndex()
        # ⚠️ **悬停项也必须自己画**（2026-10-03 补，所有者实测"还是方的"）：
        #    上一版只接管了"当前项"，而**鼠标划过的那一项**由 Qt 走调色板画
        #    **方角矩形**（与选中底同一套路，QSS 同样管不到）→ 鼠标一移过去就看见方角。
        #    接管后两种状态**都是圆角**，与弹出面板的圆角一致。
        is_hover = bool(opt.state & QStyle.StateFlag.State_MouseOver)
        if is_current or is_hover:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            path = QPainterPath()
            path.addRoundedRect(
                QRectF(full.adjusted(self._INSET_X, 1, -self._INSET_X, -1)),
                tokens.RADIUS["md"], tokens.RADIUS["md"],
            )
            painter.fillPath(path, QColor(tokens.PALETTE["primary_soft"]))
            painter.restore()
        # 摘掉 Selected / MouseOver：两者都会让基类照调色板再盖一层**方角**底，
        # 圆角就白画了（selected 与 hover 都要摘，不能只摘一个）。
        opt.state &= ~QStyle.StateFlag.State_Selected
        opt.state &= ~QStyle.StateFlag.State_MouseOver
        # 对勾在**文字后面**（2026-10-04 所有者拍板）：文字不再缩进，整行给它。
        super().paint(painter, opt, index)
        # ⚠️ 必须**自己画对勾**：原来那个勾是 Qt 在 delegate 之外画的，
        #    我们的不透明圆角底会把它整个盖住（实测：盖子一上，勾就没了）。
        #    位置 = 文字框左缘 + 文本宽 + 4px（样式各自的文本边距用
        #    subElementRect 问出来，不靠猜）；再往右 _CHECK_LANE 的余量
        #    由弹出宽度公式保证，长项目名不会把勾挤出面板。
        if is_current:
            widget = option.widget
            style = widget.style() if widget is not None else QApplication.style()
            text_rect = style.subElementRect(
                QStyle.SubElement.SE_ItemViewItemText, opt, widget)
            fm = opt.fontMetrics
            x = min(text_rect.left() + fm.horizontalAdvance(
                        self._combo.itemText(index.row())) + 4,
                    full.right() - 16)
            pm = icons.pixmap("check", tokens.PALETTE["text_primary"], 14)
            painter.drawPixmap(x, full.center().y() - 7, pm)


class Select(QComboBox):
    """统一样式的下拉框（自绘 chevron，避免依赖图片资源）。

    variant:
        "filled"   —— 浅灰填充、无描边。用于工具条 / 顶栏这类控件并排的场景，
                      与 SearchBox 视觉一致，不会出现"白底 + 极浅描边"的空框感。
        "outlined" —— 白底 + 描边。用于弹窗表单等需要明确输入框边界的场景。
    """

    def __init__(
        self,
        items: list[str] | None = None,
        *,
        width: int | None = None,
        placeholder: str | None = None,
        variant: str = "outlined",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._placeholder = placeholder
        self.setProperty("variant", variant)
        self.setFixedHeight(tokens.CONTROL["input"])
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 字体与全局 QSS **同源**（见 tokens.qss_font）：QSS 声明的字体不会回写进
        # widget.font()，构造期量宽用的是默认字体、渲染却是 QSS 那套 —— 真机两轮
        # 截图的「文字被 chevron 压住」就是这两套字体差出来的。量宽前先把字体对齐。
        self.setFont(tokens.qss_font())
        # 弹出列表的选中背景自绘成圆角（QSS 管不到那一步，见 _RoundItemDelegate）。
        # 在这一处收口 → 全站所有下拉（顶栏项目切换 / 工具条筛选 / 弹窗表单）表现一致。
        self.setItemDelegate(_RoundItemDelegate(self))
        # 没给 width 就**按内容自适应**（见 fit_to_content）——
        # 调用方再猜一个固定数字，迟早又被「全部触发方式」这类长选项咬到。
        self._auto_width = width is None
        self._pending_width = 0
        if width:
            self.setFixedWidth(width)
        if items:
            self.addItems(items)
            if self._auto_width:
                self.fit_to_content()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # ── 渲染期自纠偏 ────────────────────────────────────────────────
        # 构造期 fit_to_content 量的是 **polish 之前**的字体；QSS 字体 polish
        # 之后才生效，真机（缺 Inter、CJK 逐字回退）渲染比它宽 —— 差出来的
        # 那截就是「最后一字被 chevron 压住」（2026-10-08 两轮真机截图，
        # 离屏复现不出：离屏没有那个字体环境）。绘制这一刻 painter 手里的
        # 字体才是**这一次真画的字体**，拿它复核：不够宽就排队加宽、
        # 下一帧重画。只放不收（宽了不缩），不会抖。
        # ⚠️ 消耗也必须**现算**（`_chrome()`）：写常量的话，这条复核会跟构造期
        #    犯同一个错 —— 算出来永远"够"、从不触发（2026-10-08 实测坐实）。
        need = (QFontMetrics(p.font()).horizontalAdvance(self.currentText())
                + self._chrome() + self._FIT_SLACK)
        grew = need > self.width()
        if grew:
            self._grow_to(need)
        size = 14
        pm = icons.pixmap("chevron-down", tokens.PALETTE["text_tertiary"], size)
        x = self.width() - size - 9
        y = (self.height() - size) // 2
        p.drawPixmap(x, y, pm)
        p.end()
        if grew:
            self.update()  # 本帧还是旧几何 —— 排队一帧按新宽度重画

    def _grow_to(self, need: int) -> None:
        """渲染期发现不够宽 → 排队加宽（**只放不收**，防宽窄来回抖）。"""
        self._pending_width = max(need, self._pending_width, self.width())
        QTimer.singleShot(0, self._apply_pending_width)

    def _apply_pending_width(self) -> None:
        if self._pending_width > self.width():
            self._apply_fit(self._pending_width)

    def set_options(self, options: list[str]) -> None:
        """整体替换选项，并**尽量保住当前选中项**。

        ⚠️ 为什么需要它：顶栏的项目下拉只在构造时取一次名单 —— 归档 / 恢复项目后
        不主动换的话，刚归档的项目会**一直留在下拉里**，看起来像没生效。
        ⚠️ 替换期间**屏蔽信号**：`clear()` 会触发一次 `currentTextChanged("")`，
        那会把"当前项目"清成空串（服务层对空串静默忽略，但会多一次无谓广播，
        而且别的订阅者会看到一次瞬时空值）。
        ⚠️ 结束时**恢复调用前的屏蔽状态**（不是无条件解除）：调用方可能本来就在
        一段 blockSignals 里（如 `TablePage.set_filter_value` 的"程序性改值"）——
        无条件解除会把外层的屏蔽一起解掉，于是替换动作**中途**就开始发信号，
        调用方的"值变了才刷新"判断跟着失真（2026-10-09 实查并修）。
        """
        already_blocked = self.blockSignals(True)
        try:
            current = self.currentText()
            self.clear()
            self.addItems(options)
            if current in options:
                self.setCurrentIndex(options.index(current))
        finally:
            self.blockSignals(already_blocked)
        if self._auto_width:
            self.fit_to_content()

    #: 文字区之外**额外**留的呼吸量，防字体渲染边缘吃字。
    #: ⚠️ 这不是"控件内消耗"——消耗由 `_chrome()` 现算，见那里的长注释。
    _FIT_SLACK: int = 8
    #: 没有内容时的地板宽（空下拉不塌成一条缝）。
    _FIT_FLOOR: int = 104

    def _text_area_width(self) -> int:
        """Qt **实际**给文字画的矩形宽。

        这是唯一可信的判据：QComboBox 的文字区由样式（QSS 的 padding +
        `::drop-down` 的宽度 + 边框）共同决定，**自己推算必然算漏**（本项目就漏过）。
        """
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        return self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            opt,
            QStyle.SubControl.SC_ComboBoxEditField,
            self,
        ).width()

    def _chrome(self) -> int:
        """控件宽 − 文字矩形宽 = 左内边距 + 右内边距 + 下拉箭头区 + 边框。

        ⚠️⚠️ 为什么**绝不能**再写成一个常量（2026-10-08 所有者六页截图：
        漏洞中心 / 资产中心 / 信息探测 / 项目管理 / 任务中心 / 技能中心 ——
        **全站每一个筛选下拉都少了最后一个字**）：

        上一版在这里写死 `_FIT_CHROME = 46`，注释里算的是
        「QSS `padding: 0 24px 0 10px` + 左右各 1px 边框 = 36，再留 10 呼吸量」——
        **它把 QSS 的 `padding-right: 24` 当成了"给自绘 chevron 的让位区"，
        没看见 QSS 里还有一条 `QComboBox::drop-down { width: 24px }`。
        Qt 把这两块是【叠加】的**：真实消耗是 60（左 10 + 右 24 + 箭头 24 + 边框 2），
        不是 46 —— **每个下拉恒定少 14 点，正好一个汉字**。

        更糟的是渲染期自纠偏用的也是同一个常量，它算出来永远"够"，
        **从来不会触发** —— 于是"两处都写了宽度逻辑"却谁也没兜住。

        改成问 Qt 自己：QSS 里 padding / 箭头宽度怎么改，这里自动跟上，
        不会再出现"抄 QSS 抄漏一条"。
        """
        if self.width() < 120 and not self.isVisible():
            # 构造期还没几何（宽度是 Qt 的默认值）：临时撑开量一次。
            # 紧接着 `fit_to_content()` 就会定下最终宽，这一步不留痕。
            self.resize(400, self.height())
        return max(self.width() - self._text_area_width(), 0)

    def fit_to_content(self) -> None:
        """把控件宽度放到"最长选项放得下"。

        为什么在控件里做：工具条筛选此前各自猜一个固定宽（118/124/132/140…），
        「全部触发方式」六个字在 132 里被 chevron 压住最后一截
        （2026-10-08 真机截图，执行记录页）。猜数字是病，这里是药：
        宽度由**内容**算出来（最长选项的文本宽 + `_chrome()` 现算 + 呼吸量），
        各下拉各按各的内容，不再共用一个猜出来的数。

        ⚠️ **Expanding 策略的只设地板**（minimum）不钉天花板：AI 助手输入区的
        模型下拉要**跟着面板一起变宽**（2026-10-06 所有者裁定），给它
        setFixedWidth 等于把"撑满整行"钉死成一小截 —— 内容宽是它的**下限**。
        """
        fm = QFontMetrics(self.font())
        longest = max(
            (fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
            default=0,
        )
        need = longest + self._chrome() + self._FIT_SLACK
        self._apply_fit(max(need, self._FIT_FLOOR))

    def _apply_fit(self, need: int) -> None:
        """把"装得下"落成几何：普通控件定死，Expanding 控件只抬地板。"""
        if self.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding:
            self.setMinimumWidth(need)
        else:
            self.setFixedWidth(need)

    def showPopup(self) -> None:  # noqa: N802
        """弹出前把列表宽度放到"最长一项放得下"，并把弹层挪到控件**正下方**。

        ⚠️ 宽度：QComboBox 默认把弹出层宽度**锁成控件宽度**，比控件长的选项会被
        省略号截断（真机实测：给当前项画上对勾后，「真机验收-临时项目」
        显示成「真机验…时项目」）。这里按最长选项的实际文本宽度 + 对勾让位量
        放出去 —— 弹出列表比控件宽是下拉框的常规做法，好过把名字切掉一半。

        ⚠️ 位置（2026-10-04）：Qt 6.11 把弹层定位成「**当前项那一行盖住控件**」
        （菜单式）。当前项是第一项时看着像正常下弹（顶栏项目切换一直如此），
        一旦当前项不在第一行，列表就会**向上冒出控件上沿**，视觉上像浮错位置
        （知识检索页检索条数=5 时贴图确认）。这里统一改成控件下沿 +4px 弹出，
        与全站下拉观感一致；屏幕下方放不下时保留 Qt 的定位兜底
        （当前项对齐控件，所有项仍可达）。
        """
        fm = self.view().fontMetrics()
        longest = max(
            (fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())),
            default=0,
        )
        # _WIDTH_SLACK（见其注释：QSS padding + 样式内边距的真实消耗）
        self.view().setMinimumWidth(
            max(longest + _RoundItemDelegate._CHECK_LANE
                + _RoundItemDelegate._WIDTH_SLACK, self.width())
        )
        super().showPopup()
        popup = self.view().window()
        want_y = self.mapToGlobal(QPoint(0, self.height())).y() + 4
        screen = self.screen().availableGeometry()
        if want_y + popup.height() <= screen.bottom():
            popup.move(popup.x(), want_y)

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        return QSize(max(hint.width() + 8, 108), tokens.CONTROL["input"])


class TextInput(QLineEdit):
    def __init__(
        self,
        placeholder: str = "",
        *,
        width: int | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setFixedHeight(tokens.CONTROL["input"])
        if width:
            self.setFixedWidth(width)


class TextArea(QPlainTextEdit):
    """多行文本输入（System Prompt / 命令模板 / 说明）。

    QSS 已给 QPlainTextEdit 定义样式，这里只负责默认高度与占位文案。
    """

    def __init__(
        self,
        placeholder: str = "",
        *,
        height: int = 120,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setFixedHeight(height)
        self.setTabChangesFocus(True)


class FieldLabel(QLabel):
    """表单字段名。"""

    def __init__(self, text: str, *, required: bool = False, parent: QWidget | None = None):
        super().__init__(f"{text} *" if required else text, parent)
        self.setStyleSheet(
            f"color: {tokens.PALETTE['text_secondary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px; font-weight: 500;"
        )
