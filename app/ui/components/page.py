"""页面骨架元素：页面头、区块、滚动容器。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..theme import tokens
from ..theme.effects import apply_shadow
from ..widgets.base import stretch_spacer


class PageHeader(QWidget):
    """页面标题区：标题 + 说明 + 右侧操作区。"""

    def __init__(
        self,
        title: str,
        *,
        description: str | None = None,
        actions: list[QWidget] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("PageHeader")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(6)

        self._title = QLabel(title)
        self._title.setObjectName("PageTitle")
        text_box.addWidget(self._title)

        self._desc: QLabel | None = None
        if description:
            self._desc = QLabel(description)
            self._desc.setObjectName("PageDescription")
            self._desc.setWordWrap(True)
            text_box.addWidget(self._desc)

        lay.addLayout(text_box, 1)
        lay.addWidget(stretch_spacer())

        self._actions = QWidget()
        self._actions_lay = QHBoxLayout(self._actions)
        self._actions_lay.setContentsMargins(0, 0, 0, 0)
        self._actions_lay.setSpacing(8)
        for widget in actions or []:
            self._actions_lay.addWidget(widget)
        lay.addWidget(self._actions, 0, Qt.AlignmentFlag.AlignTop)

    def title_label(self) -> QLabel:
        return self._title

    def set_title(self, text: str) -> None:
        self._title.setText(text)

    def set_description(self, text: str) -> None:
        if self._desc is not None:
            self._desc.setText(text)

    def add_action(self, widget: QWidget) -> None:
        self._actions_lay.addWidget(widget)


class SectionTitle(QWidget):
    """区块小标题（卡片外的分组标题）。"""

    def __init__(self, text: str, *, description: str | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        lay.addWidget(label)
        if description:
            sub = QLabel(description)
            sub.setObjectName("PageDescription")
            lay.addWidget(sub)


class PageScroll(QScrollArea):
    """内容区滚动容器（背景透明，跟随 ContentArea 底色）。

    ## 滚动时先把卡片阴影摘掉（★ 2026-10-24，性能）

    实测（系统设置 → 日志，4 张卡 + 200 行日志）：

    | 状态 | 滚一屏 |
    |---|---|
    | 有阴影（改造前） | **26.6 ms** |
    | 摘掉阴影 | **5.5 ms** |

    **阴影占了 79%**。原因在 Qt 一侧：`QGraphicsDropShadowEffect` 会把控件先渲染到
    离屏 pixmap 再做高斯模糊，**每次重绘都重算一遍**；滚动时每帧都要重绘，于是每帧都在
    重算这几张卡的模糊。

    所以这里做一件事：**滚动的当帧把阴影摘掉，停手 220 ms 后恢复**。
    看内容的时候（静止）阴影一直都在，只有"正在滑"的那几百毫秒没有 ——
    浅色主题下阴影 alpha 只有 22（不到 9% 不透明度），滑动时基本看不出来；
    深色主题（alpha 90）会明显一点，但那几帧人的注意力在追内容，不在卡片边缘。

    ⚠️ 这是**全应用所有长页面**都受益/都受影响的一处（`PageScroll` 是最外层的滚动容器）。
    如果哪天觉得"滚动时阴影闪一下"很别扭，正确的退路是给 `Card` 做阴影 pixmap 缓存
    （一次渲染、之后每帧只贴图），那是另一个量级的改动。
    """

    #: 停手多久之后把阴影装回去。太短会在慢速滚动时反复摘/装（闪），太长会让人
    #: 觉得"停下来之后阴影才慢慢出现"。220 ms 大约是一次滚轮停顿的节奏。
    _SHADOW_RESTORE_MS = 220

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("PageScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # 已摘掉阴影的卡片（None = 当前是有阴影的状态）
        self._dropped: list[QWidget] | None = None
        # 上一次找到的"有阴影的卡片"。**必须缓存**：实测不缓存时，每次"滚动开始"
        # 都要 `findChildren` 遍历整个内容区（日志页有几百个控件），
        # 那一次要 200 ms 以上 —— 14 次滚动的平均值会被它拉到 26 ms，
        # 也就是说"刚一动就卡一下"。内容变了（`set_content`）才需要重新找。
        self._cards: list[QWidget] | None = None
        self._restore_timer = QTimer(self)
        self._restore_timer.setSingleShot(True)
        self._restore_timer.setInterval(self._SHADOW_RESTORE_MS)
        self._restore_timer.timeout.connect(self._restore_shadows)
        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)

    def set_content(self, widget: QWidget) -> None:
        self.setWidget(widget)
        self._cards = None  # 换了内容 → 卡片列表作废（下次滚动重新找一次）

    # -----------------------------------------------------------------
    def _shadowed_cards(self) -> list[QWidget]:
        """内容区里**当前挂着阴影**的卡片。

        按 `graphicsEffect()` 判而不是按类型判：这样不依赖 `Card` 的 import
        （避免 `page.py` ↔ `card.py` 形成环），也不会误伤那种"故意带 effect"的装饰件
        —— 只认真的有阴影的控件。
        """
        try:
            root = self.widget()
            if root is None:
                return []
            return [w for w in root.findChildren(QWidget) if w.graphicsEffect() is not None]
        except RuntimeError:
            # 内容控件已被销毁（页面重建那一瞬间）—— 回空表即可，
            # 下一次 resize/滚动会重新找。**绝不能让它抛出去**：调用链在 Qt
            # 事件处理里，未捕获异常 = 进程 abort。
            return []

    def _on_scrolled(self, _value: int) -> None:
        self._drop_shadows()
        self._restore_timer.start()

    def resizeEvent(self, event):  # noqa: N802
        """窗口尺寸变化时同样摘阴影（★ 2026-10-25）。

        实测首页拖窗口：**有阴影 69.5 ms/次、摘掉后 20.7 ms/次** —— 阴影占 70%
        （同一页里那两个自绘图表几乎不占：把它们藏起来只从 65 降到 65）。
        所以"拖窗口卡"和"滚动卡"是**同一个根因**，同一招就治。

        ⚠️ 与滚动的区别：resize 会在**布局过程中**被调用很多次，所以
            `_drop_shadows()` 必须幂等（第一次真摘，之后 `_dropped` 非 None 就直接返回），
            否则每次 resize 都遍历一遍控件，反而更慢。
        """
        super().resizeEvent(event)
        self._drop_shadows()
        self._restore_timer.start()

    def _drop_shadows(self) -> None:
        """摘掉内容区里有阴影的控件（**幂等**：已经摘过就什么都不做）。

        ⚠️ 缓存判据用 `not self._cards`（而不是 `is None`）：**构造期**的第一次
        resize 早于卡片被 add 进来，那次 `findChildren` 会得到空列表 ——
        若把空列表当成"已经找过了"，后面就再也摘不到东西（优化原地失效，
        而且不会报任何错）。空列表一律视为"还没找到"，重找一次。

        ⚠️⚠️ **每个控件都必须 try/except**（2026-10-25 实测崩过一次）：
        页面重建（切项目、重渲染）会销毁旧 Card，而缓存里还留着它们的引用。
        这里直接 `setGraphicsEffect` 会抛 `RuntimeError: wrapped C/C++ object
        ... has been deleted` —— 而这个方法是从 **`resizeEvent`** 里调的，
        Qt 事件处理中的未捕获异常不是"打印一条错误"，而是 **`abort()` 把整个进程崩掉**
        （实测退出码 134 / SIGABRT，端到端跑到 ⑪-d 就没了）。
        所以这里顺手把销毁的控件从缓存里剔掉，越跑越干净。
        """
        if self._dropped is not None:
            return
        if not self._cards:
            self._cards = self._shadowed_cards()

        alive: list[QWidget] = []
        for card in self._cards:
            try:
                card.setGraphicsEffect(None)
                card.update()
            except RuntimeError:
                continue  # 已销毁：跳过，并从缓存里剔除
            alive.append(card)

        self._cards = alive
        self._dropped = alive or None

    def _restore_shadows(self) -> None:
        dropped = self._dropped
        self._dropped = None
        if not dropped:
            return
        # 这里**必须**用同一个 apply_shadow，别自己造一个 QGraphicsDropShadowEffect ——
        # 阴影参数（模糊半径 / 偏移 / 透明度 / 深浅主题）的唯一出处是 `theme.effects`。
        alive: list[QWidget] = []
        for card in dropped:
            try:
                # 页面重建时旧卡片会被销毁；访问已销毁的 QWidget 会抛 RuntimeError，
                # 顺手把它从缓存里剔掉（否则每滚一次都要白跑一遍异常）。
                card.setGraphicsEffect(None)  # 只为探活：能访问就说明还活着
            except RuntimeError:
                continue
            apply_shadow(card)
            card.update()
            alive.append(card)
        self._cards = alive or None


class ScrollPane(QWidget):
    """内容面板：统一留白，可选是否可滚动。

    - ``scroll=True``（默认）：整页滚动 —— 适合详情页这类内容天然很长的页面。
    - ``scroll=False``：内容自适应窗口高度 —— 适合带分页的列表页，
      让表格内部滚动、分页条始终固定在卡片底部，而不是被挤到屏幕外。
    """

    def __init__(
        self,
        *,
        margins: tuple[int, int, int, int] = (20, 18, 20, 20),
        spacing: int = 16,
        scroll: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        if scroll:
            self.scroll = PageScroll()
            root.addWidget(self.scroll)
            content = QWidget()
            self._lay = QVBoxLayout(content)
            self.scroll.set_content(content)
        else:
            self.scroll = None
            self._lay = root

        self._lay.setContentsMargins(*margins)
        self._lay.setSpacing(spacing)

    def content(self) -> QVBoxLayout:
        return self._lay

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._lay.addWidget(widget, stretch)
        return widget

    def add_row(
        self,
        widgets: list[QWidget],
        stretches: list[int] | None = None,
        spacing: int = 16,
    ) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(spacing)
        for index, widget in enumerate(widgets):
            lay.addWidget(widget, stretches[index] if stretches else 0)
        return self.add(box)

    def scroll_to_top(self) -> None:
        if self.scroll is not None:
            self.scroll.verticalScrollBar().setValue(0)


class AutoSizeStack(QStackedWidget):
    """只按当前页计算尺寸的堆叠容器。

    QStackedWidget 默认取所有页 sizeHint 的最大值，放进 QScrollArea 后会让
    矮页面也被撑成最高页面的高度。这里改为只看当前页。
    """

    def sizeHint(self):  # noqa: N802
        current = self.currentWidget()
        return current.sizeHint() if current is not None else super().sizeHint()

    def minimumSizeHint(self):  # noqa: N802
        current = self.currentWidget()
        if current is not None:
            return current.minimumSizeHint()
        return super().minimumSizeHint()


def v_divider(height: int | None = None) -> QFrame:
    line = QFrame()
    line.setObjectName("TopBarDivider")
    line.setFixedWidth(1)
    if height:
        line.setFixedHeight(height)
    return line


def subtle_panel(widget: QWidget, *, radius: int | None = None) -> QFrame:
    """把任意控件包进一个浅色面板。"""
    panel = QFrame()
    panel.setObjectName("Card")
    panel.setProperty("flat", "true")
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(
        tokens.SPACE["md"], tokens.SPACE["md"], tokens.SPACE["md"], tokens.SPACE["md"]
    )
    lay.addWidget(widget)
    return panel
