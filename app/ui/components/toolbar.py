"""列表工具栏 —— 搜索 + 筛选 + 操作，表格页面的统一顶栏。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QWidget

from ..theme import tokens
from ..widgets.base import stretch_spacer
from ..widgets.button import GhostButton, IconButton
from ..widgets.inputs import SearchBox, Select


class Toolbar(QWidget):
    """通用工具栏：左侧搜索，中间下拉筛选，右侧操作按钮。"""

    searchChanged = pyqtSignal(str)
    filterChanged = pyqtSignal(str, str)  # (filter_key, value)

    def __init__(
        self,
        *,
        placeholder: str = "搜索...",
        search_width: int | None = None,
        filters: list[tuple[str, list[str]]] | None = None,
        # ⚠️ 默认 None = 每个筛选下拉**按自己的内容**自适应（Select.fit_to_content）。
        # 此前默认 118、各页再猜 124/132/140 —— 「全部触发方式」在 132 里被
        # chevron 压住最后一截（2026-10-08 真机截图）。猜数字全部下岗：
        # 长选项的下拉自动变宽，短选项的不占冤枉地方。
        filter_width: int | None = None,
        buttons: list[QWidget] | None = None,
        show_refresh: bool = True,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(tokens.SPACE["sm"])

        self.search = SearchBox(placeholder, width=search_width or 260)
        self.search.textChanged.connect(self.searchChanged.emit)
        lay.addWidget(self.search)

        self._selects: dict[str, Select] = {}
        for key, options in filters or []:
            select = Select(options, width=filter_width, variant="filled")
            select.currentTextChanged.connect(
                lambda value, k=key: self.filterChanged.emit(k, value)
            )
            self._selects[key] = select
            lay.addWidget(select)

        lay.addWidget(stretch_spacer())

        for widget in buttons or []:
            lay.addWidget(widget)

        if show_refresh:
            refresh = IconButton("refresh", size=32, icon_size=16, tooltip="刷新")
            lay.addWidget(refresh)

    def select(self, key: str) -> Select | None:
        return self._selects.get(key)

    def add_right(self, widget: QWidget) -> None:
        self.layout().addWidget(widget)  # type: ignore[union-attr]
