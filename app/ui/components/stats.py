"""统计块 —— 卡片内的高信息密度指标单元。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..theme import tokens
from ..widgets.base import IconLabel
from .card import Card


class StatTile(QFrame):
    """单个指标：图标 + 名称 / 数值 / 环比。

    对应参考设计图中"项目概览""安全数据概览"里的最小单元。
    """

    def __init__(
        self,
        label: str,
        value: str,
        *,
        icon: str | None = None,
        tone_name: str = "primary",
        delta: str | None = None,
        delta_label: str | None = None,
        trend: str | None = None,
        tile: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("StatTile")
        if not tile:
            self.setProperty("flat", "true")
        self.setMinimumWidth(56)

        fg, _bg = tokens.tone(tone_name)

        pad_h = tokens.SPACE["sm"] + 2 if tile else 0
        pad_v = tokens.SPACE["sm"] if tile else 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(pad_h, pad_v, pad_h, pad_v)
        lay.setSpacing(5)

        # 第一行：图标 + 名称
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        if icon:
            top.addWidget(IconLabel(icon, fg, 13), 0, Qt.AlignmentFlag.AlignVCenter)
        name = QLabel(label)
        name.setObjectName("StatLabel")
        top.addWidget(name, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        lay.addLayout(top)

        # 第二行：数值
        val = QLabel(value)
        val.setObjectName("StatValue")
        lay.addWidget(val)

        # 第三行：环比
        if delta:
            bottom = QHBoxLayout()
            bottom.setContentsMargins(0, 0, 0, 0)
            bottom.setSpacing(3)
            arrow_color = (
                tokens.PALETTE["success"]
                if trend != "down"
                else tokens.PALETTE["danger"]
            )
            if trend in ("up", "down"):
                bottom.addWidget(
                    IconLabel("arrow-up" if trend == "up" else "arrow-down", arrow_color, 11),
                    0,
                    Qt.AlignmentFlag.AlignVCenter,
                )
            delta_lbl = QLabel(delta)
            delta_lbl.setStyleSheet(
                f"color: {arrow_color}; font-size: {tokens.FONT_SIZE['tiny']}px;"
                " font-weight: 600;"
            )
            bottom.addWidget(delta_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            if delta_label:
                tail = QLabel(delta_label)
                tail.setStyleSheet(
                    f"color: {tokens.PALETTE['text_tertiary']};"
                    f" font-size: {tokens.FONT_SIZE['tiny']}px;"
                )
                bottom.addWidget(tail, 0, Qt.AlignmentFlag.AlignVCenter)
            bottom.addStretch(1)
            lay.addLayout(bottom)
        else:
            lay.addStretch(1)

        self._value_label = val

    def set_value(self, value: str) -> None:
        self._value_label.setText(value)


class StatGrid(QWidget):
    """把若干 StatTile 排成网格。

    列数会随可用宽度自适应收缩（例如卡片变窄时 4 列 → 3 列），
    保证任何窗口尺寸下都不会出现标签被裁切。
    """

    #: 单个指标块舒适宽度（低于该值就减少列数）
    _TILE_COMFORT = 79

    def __init__(
        self,
        tiles: list[StatTile],
        *,
        columns: int = 4,
        h_spacing: int = tokens.SPACE["sm"],
        v_spacing: int = tokens.SPACE["sm"],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._tiles = list(tiles)
        self._max_columns = max(1, columns)
        self._columns = 0
        self._h_spacing = h_spacing

        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(h_spacing)
        self._grid.setVerticalSpacing(v_spacing)
        self._apply(self._max_columns)

    def _apply(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        for tile in self._tiles:
            self._grid.removeWidget(tile)
        for col in range(8):
            self._grid.setColumnStretch(col, 0)
        for index, tile in enumerate(self._tiles):
            self._grid.addWidget(tile, index // columns, index % columns)
            tile.show()
        for col in range(columns):
            self._grid.setColumnStretch(col, 1)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if not self._tiles:
            return
        self._apply(self._fit_columns(self.width()))

    def _fit_columns(self, width: int) -> int:
        for count in range(self._max_columns, 0, -1):
            tile_width = (width - (count - 1) * self._h_spacing) / count
            if tile_width >= self._TILE_COMFORT:
                return count
        return 1

    def columns(self) -> int:
        return self._columns

    def set_values(self, values: list[str]) -> None:
        """**就地**更新各指标的数值（不重建控件）。

        用于"回到某个页面时把数字重取一遍"（首页 T-12）：**只改标签文字**，
        控件树与布局参数一个不动 —— 重建卡片会闪、会丢滚动位置，
        而设计 §6.1.3 明确要求「**绝不整页刷新**」。

        ⚠️ **个数对不上就报错，不静默少更新。** 指标个数由数据层决定，
        两边不一致说明契约变了（那时列数与三卡对称也该跟着改）——
        这种时候宁可当场炸，也不要"更新了前三个、第四个留着旧数"，
        那正是本项目最忌讳的"看起来有数据、其实是旧的"。
        """
        if len(values) != len(self._tiles):
            raise ValueError(
                f"指标个数对不上：控件 {len(self._tiles)} 个，数据 {len(values)} 个 —— "
                "数据层改了指标个数就该同时改这里的列数，别只改一边"
            )
        for tile, value in zip(self._tiles, values):
            tile.set_value(value)


def build_stat_grid(
    specs: list[dict],
    *,
    columns: int = 4,
    tile: bool = True,
) -> StatGrid:
    """由 dict 列表批量生成统计网格。"""
    tiles = [
        StatTile(
            spec["label"],
            str(spec["value"]),
            icon=spec.get("icon"),
            tone_name=spec.get("tone", "primary"),
            delta=spec.get("delta"),
            delta_label=spec.get("delta_label", "较上周"),
            trend=spec.get("trend"),
            tile=tile,
        )
        for spec in specs
    ]
    return StatGrid(tiles, columns=columns)


class StatCard(Card):
    """独立成卡的单个指标（列表页顶部的统计条）。"""

    def __init__(
        self,
        label: str,
        value: str,
        *,
        icon: str | None = None,
        tone_name: str = "primary",
        delta: str | None = None,
        delta_label: str | None = None,
        trend: str | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(padding=tokens.SPACE["lg"], spacing=0, parent=parent)
        self.setMinimumHeight(84)
        self.tile = StatTile(
            label,
            value,
            icon=icon,
            tone_name=tone_name,
            delta=delta,
            delta_label=delta_label,
            trend=trend,
            tile=False,
        )
        self.add(self.tile, 1)


def build_stat_cards(specs: list[dict]) -> list[StatCard]:
    return [
        StatCard(
            spec["label"],
            str(spec["value"]),
            icon=spec.get("icon"),
            tone_name=spec.get("tone", "primary"),
            delta=spec.get("delta"),
            delta_label=spec.get("delta_label", "较上月"),
            trend=spec.get("trend"),
        )
        for spec in specs
    ]
