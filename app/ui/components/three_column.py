"""三栏布局 —— 左右两栏可独立收起 / 展开，默认展开。

AI 助手与工作流设计器共用同一套折叠行为，避免各写一遍。

关键约束：面板收起后必须留下**常驻窄条**（CollapsedRail），
否则唯一的展开按钮会跟着面板一起消失，用户再也打不开。
所以窄条放在 QSplitter **之外**。

⚠️ **收起 / 展开不做过渡动画，一步到位**（2026-10-06 定，有实测依据）：
几何动画会让 Qt **每帧重绘整块内容区**（三块浮动圆角卡片 + 对话内容）。真机实测
（cocoa，DPR=2，窗口 1512×800）每帧 **16 ms**（空对话）~ **31 ms**（60 条消息），
而 60fps 的预算是 **16.7 ms/帧** —— **空页就已经贴在上限上**，对话一长必然掉帧，
使用者两次报"过渡卡顿明显"。改尺寸本身几乎不耗时（`setSizes` 首帧 7 ms、其后 0 ms），
**成本全在重绘** —— 所以没有"优化动画写法"的空间：要么瞬时（一次重绘），要么掉帧。
**取瞬时。** 详见 `docs/development/AI助手会话操作改版_设计方案与计划书_V1.0.md` §14.13。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QSplitter, QWidget

from ..widgets.rail import CollapsedRail

#: 浮起模式下"缝"的统一宽度：卡片与卡片之间（handleWidth）、卡片与窗口边、
#: 收起条与卡片之间，全部同宽 —— 这是 2026-10-06 浮起改版定下的观感口径。
FLOATING_GAP = 10


class ThreeColumn(QWidget):
    """左 / 中 / 右三栏，左右可折叠。"""

    def __init__(
        self,
        left: QWidget,
        center: QWidget,
        right: QWidget,
        *,
        left_title: str,
        right_title: str,
        sizes: tuple[int, int, int] = (262, 660, 300),
        min_widths: tuple[int, int, int] = (200, 380, 220),
        left_icon: str = "chevron-right",
        right_icon: str = "chevron-left",
        floating: bool = False,
        outer_margin: int = FLOATING_GAP,
        right_fixed: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._panels = {"left": left, "right": right}
        self._center = center
        self._center_min = min_widths[1]
        self._min = {"left": min_widths[0], "right": min_widths[2]}
        self._remembered = {"left": sizes[0], "right": sizes[2]}
        self._collapsed = {"left": False, "right": False}
        # 右栏**固定宽**（2026-10-11 所有者要求"不要做移动的，正常固定"）：
        # 工作流设计页的「节点配置」不开拖动改宽 —— 拖了立刻弹回固定宽。
        # ⚠️ 不用 setFixedWidth：收起（set_collapsed）靠把 splitter 尺寸归 0，
        # 钉死宽度会把收起一起弄坏；这里的做法是"拖动→弹回"。
        self._right_fixed = right_fixed
        self._right_fixed_width = sizes[2]

        self.left_rail = CollapsedRail(left_title, side="left", icon=left_icon)
        self.right_rail = CollapsedRail(right_title, side="right", icon=right_icon)
        self.left_rail.setVisible(False)
        self.right_rail.setVisible(False)
        if floating:
            # 2026-10-06（浮起模式收尾）：收起条也走"浮起"这一套 ——
            # 否则收起后是"一条贴边的平白条 + 1px 硬直线"，紧顶着一块圆角卡片
            # （实测条右缘 46 = 面板左缘 46，间距 0px，看着像拼错了）。
            for rail in (self.left_rail, self.right_rail):
                rail.setProperty("floating", "true")

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("ThreeColumnSplitter")
        self.splitter.setChildrenCollapsible(False)
        # 2026-10-06（方案 B）：**浮起模式** —— 三栏变成三块分开的圆角面板，
        # 中间那条缝由 handleWidth 撑出来（缝里露出页面底色，见 qss.py 浮起模式段）。
        # ⚠️ 默认关：本组件与**工作流设计页共用**，默认开会连带把那一页也改掉
        # （"改一处、动两页"就是事故）。
        self.splitter.setHandleWidth(FLOATING_GAP if floating else 1)
        self.splitter.setProperty("floating", "true" if floating else "false")

        for panel, minimum in (
            (left, min_widths[0]),
            (center, min_widths[1]),
            (right, min_widths[2]),
        ):
            panel.setMinimumWidth(minimum)
            if floating:
                # QSS 靠这个属性给面板上圆角与描边
                panel.setProperty("floating", "true")
            self.splitter.addWidget(panel)

        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes(list(sizes))

        row = QHBoxLayout(self)
        if floating:
            # 浮起模式下四周也留缝，别让面板贴着窗口边。
            # `outer_margin` 给**自带页面留白的宿主**用（工作流设计页：页头文字
            # 与卡片左缘要对齐，页边距已是 20px，这里再留缝就错位 10px）——
            # 传 0 表示"缝交给页边距"，AI 助手满幅页保持默认 10。
            inset = max(0, int(outer_margin))
            row.setContentsMargins(inset, inset, inset, inset)
            # 收起条与面板之间也要有缝（与卡片之间的缝同宽）——
            # 不然平条直接顶着圆角边（2026-10-06 实测：间距 0 看着像拼错了）。
            row.setSpacing(FLOATING_GAP)
        else:
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(0)
        row.addWidget(self.left_rail)
        row.addWidget(self.splitter, 1)
        row.addWidget(self.right_rail)

        self.splitter.splitterMoved.connect(self._remember_sizes)
        if right_fixed:
            self.splitter.splitterMoved.connect(self._enforce_fixed_right)
        self._connect_panel(left, "left")
        self._connect_panel(right, "right")
        self.left_rail.expandRequested.connect(
            lambda: self.set_collapsed("left", False))
        self.right_rail.expandRequested.connect(
            lambda: self.set_collapsed("right", False))

    def _enforce_fixed_right(self, _pos: int, index: int) -> None:
        """右栏固定宽的守卫：谁拖第 2 条分割线，谁看着它弹回去。

        splitterMoved 只在**用户拖动**时发（程序化 setSizes 不发），
        所以在这里 setSizes 不会递归打架。收起状态不守卫 —— 收起本来
        就要把这一栏归 0（set_collapsed 走 setSizes，不经这里）。
        """
        if not self._right_fixed or self._collapsed["right"] or index != 2:
            return
        sizes = self.splitter.sizes()
        if len(sizes) != 3 or sizes[2] == self._right_fixed_width:
            return
        total = sum(sizes)
        center = max(self._center_min, total - sizes[0] - self._right_fixed_width)
        self.splitter.setSizes([sizes[0], center, self._right_fixed_width])
        # ⚠️ 弹回之后把"记住的宽度"也刷新：_remember_sizes 先于本守卫连到
        # splitterMoved，记下的是**拖动中**的值 —— 不刷新的话，收起再展开
        # 会还原成被拖宽的值，固定宽就成了摆设。
        self._remember_sizes()

    # -----------------------------------------------------------------
    def _connect_panel(self, panel: QWidget, side: str) -> None:
        signal = getattr(panel, "collapseRequested", None)
        if signal is not None:
            signal.connect(lambda s=side: self.set_collapsed(s, True))

    @staticmethod
    def _index(side: str) -> int:
        return 0 if side == "left" else 2

    def _remember_sizes(self, *_args) -> None:
        sizes = self.splitter.sizes()
        if len(sizes) != 3:
            return
        for side in ("left", "right"):
            if not self._collapsed[side]:
                self._remembered[side] = max(sizes[self._index(side)], self._min[side])

    def set_collapsed(self, side: str, collapsed: bool) -> None:
        """收起 / 展开某一侧 —— **一步到位**，不做逐帧过渡（原因见模块 docstring）。

        收起时把该栏尺寸归 0，展开时从中间栏借回它记住的宽度（整体宽度不变）。
        """
        if self._collapsed[side] == collapsed:
            return
        self._remember_sizes()
        self._collapsed[side] = collapsed

        sizes = self.splitter.sizes()
        index = self._index(side)
        if collapsed:
            sizes[index] = 0
        else:
            width = self._remembered[side]
            # 从中间栏借空间，保持整体宽度不变
            sizes[1] = max(self._center_min, sizes[1] - width)
            sizes[index] = width
        self._settle(side, sizes)

    def _rail(self, side: str) -> CollapsedRail:
        return self.left_rail if side == "left" else self.right_rail

    def _settle(self, side: str, target: list[int]) -> None:
        """把**终态**落到位（顺序有讲究）：还原最小宽 → 两侧显隐 → 精确尺寸。

        - 先还原最小宽：万一有人临时放开过它（历史上的过渡动画会这么干），这里兜住。
        - 再切显隐：隐藏会让 QSplitter **立刻**把该栏归零，所以要排在落尺寸之前。
        - 最后落尺寸。

        ⚠️ 显隐一律按 `self._collapsed`（权威状态）**两侧一起重算**，不能只改刚操作的
        那一侧。2026-10-06 真机事故：先收左（左面板已隐藏）、再收右时，过渡起手为了
        "让面板能缩到 0"把**两块面板一起显形**，收尾却只还原了右面板 → 左面板被复活，
        又被 QSplitter 夹到自己的 sizeHint（实测 200px）→ 使用者看到"两边都收起了，
        AI 助手却还留在左边"。这条不变量与"有没有动画"无关，**留着**。
        """
        self._panels[side].setMinimumWidth(self._min[side])
        for key in ("left", "right"):
            self._panels[key].setVisible(not self._collapsed[key])
            self._rail(key).setVisible(self._collapsed[key])
        self.splitter.setSizes(target)

    def toggle_collapsed(self, side: str) -> None:
        self.set_collapsed(side, not self._collapsed[side])

    def is_collapsed(self, side: str) -> bool:
        return self._collapsed[side]

    def panel(self, side: str) -> QWidget:
        return self._panels[side]
