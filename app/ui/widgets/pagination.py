"""分页控件。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ..theme import tokens
from .base import stretch_spacer
from .button import IconButton


class _PageButton(QPushButton):
    def __init__(self, text: str, *, active: bool = False, parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setProperty("role", "page")
        self.setProperty("active", "true" if active else "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(28)


class Pagination(QWidget):
    """共 N 条 + 上一页 / 页码 / 下一页 + 每页条数。"""

    pageChanged = pyqtSignal(int)
    # `pageSizeChanged = pyqtSignal(int)` 于 2026-10-02 删除（清尾批 **T6-3**）：
    # 它声明了"每页条数变了"，但**全仓没有任何 `.emit()` 与 `.connect()`**
    # （核实过 `app/` `tests/` `scripts/` 三处）—— 换每页条数时不会有人收到通知，
    # 是个**哑信号**，留着会让下一个人以为"这里已经支持换页长后重新取数"。
    # ⚠️ 别把它捡回来：要真支持，得先让「每页条数」那个下拉在变化时 `.emit()`，
    #    再接一个真的重新取数处理 —— 只补一行声明等于给下一个人一个假接口。

    def __init__(
        self,
        *,
        total: int = 0,
        page: int = 1,
        page_size: int = 10,
        page_size_options: list[int] | None = None,
        max_buttons: int = 5,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("PaginationBar")
        self._total = total
        self._page = page
        self._page_size = page_size
        self._page_size_options = page_size_options or [10, 20, 50, 100]
        self._max_buttons = max_buttons

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 0)
        lay.setSpacing(6)

        self._total_label = QLabel()
        self._total_label.setObjectName("PaginationTotal")
        lay.addWidget(self._total_label, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())

        self._prev = IconButton("chevron-left", size=28, icon_size=14, tooltip="上一页")
        self._prev.clicked.connect(lambda: self.go_to(self._page - 1))
        lay.addWidget(self._prev, 0, Qt.AlignmentFlag.AlignVCenter)

        self._numbers_box = QWidget()
        self._numbers_lay = QHBoxLayout(self._numbers_box)
        self._numbers_lay.setContentsMargins(0, 0, 0, 0)
        self._numbers_lay.setSpacing(4)
        lay.addWidget(self._numbers_box, 0, Qt.AlignmentFlag.AlignVCenter)

        self._next = IconButton("chevron-right", size=28, icon_size=14, tooltip="下一页")
        self._next.clicked.connect(lambda: self.go_to(self._page + 1))
        lay.addWidget(self._next, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addSpacing(8)
        self._size_select = None  # 由外部按需注入（避免组件循环依赖）
        self._tail = QWidget()
        self._tail_lay = QHBoxLayout(self._tail)
        self._tail_lay.setContentsMargins(0, 0, 0, 0)
        self._tail_lay.setSpacing(6)
        lay.addWidget(self._tail, 0, Qt.AlignmentFlag.AlignVCenter)

        self._rebuild()

    # -----------------------------------------------------------------
    def page_count(self) -> int:
        if self._page_size <= 0:
            return 1
        return max(1, (self._total + self._page_size - 1) // self._page_size)

    def current_page(self) -> int:
        return self._page

    def set_total(self, total: int) -> None:
        self._total = max(0, total)
        self._page = min(self._page, self.page_count())
        self._rebuild()

    def set_page_size(self, page_size: int) -> None:
        if page_size <= 0 or page_size == self._page_size:
            return
        self._page_size = page_size
        self._page = 1
        self._rebuild()

    def go_to(self, page: int) -> None:
        page = max(1, min(self.page_count(), page))
        if page == self._page:
            return
        self._page = page
        self._rebuild()
        self.pageChanged.emit(page)

    # -----------------------------------------------------------------
    def add_tail_widget(self, widget: QWidget) -> None:
        """在分页右侧追加控件（例如"每页 20 条"选择器）。"""
        self._tail_lay.addWidget(widget)

    def _clear_numbers(self) -> None:
        while self._numbers_lay.count():
            item = self._numbers_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _page_sequence(self) -> list[int | None]:
        """返回要展示的页码序列，None 表示省略号。"""
        total = self.page_count()
        if total <= self._max_buttons:
            return list(range(1, total + 1))

        pages: list[int | None] = [1]
        start = max(2, self._page - 1)
        end = min(total - 1, self._page + 1)

        if start > 2:
            pages.append(None)
        pages.extend(range(start, end + 1))
        if end < total - 1:
            pages.append(None)
        pages.append(total)
        return pages

    def _rebuild(self) -> None:
        self._total_label.setText(f"共 {self._total} 条")
        self._clear_numbers()

        for value in self._page_sequence():
            if value is None:
                dots = QLabel("···")
                dots.setObjectName("PaginationEllipsis")
                dots.setAlignment(Qt.AlignmentFlag.AlignCenter)
                dots.setFixedWidth(20)
                self._numbers_lay.addWidget(dots)
                continue
            button = _PageButton(str(value), active=value == self._page)
            button.clicked.connect(lambda _=False, p=value: self.go_to(p))
            self._numbers_lay.addWidget(button)

        self._prev.setEnabled(self._page > 1)
        self._next.setEnabled(self._page < self.page_count())
