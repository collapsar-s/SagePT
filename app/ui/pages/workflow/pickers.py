"""工作流 · 可搜索选择器（工具 / 技能 / 可引用字段）。

三类选择共用一套列表与搜索交互：

- 工具：来自现有探测能力清单，按核心能力类别分组；
- 技能：只列已启用技能，展示绑定能力与简短说明；
- 字段：展示来源（运行输入 / 上游节点）、字段名、类型、说明与最终引用路径。

确认后返回被选项的稳定值（工具代号 / 技能 id / 引用字符串）。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QEvent, QSize, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...components.dialog import ModalDialog
from ...theme import tokens
from ...widgets.badge import Tag
from ...widgets.base import IconLabel
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import SearchBox
from ....infrastructure.providers.specs import workflows as workflow_spec
from .editor_support import ref_picker_choices


def top_level_parent(widget: QWidget | None) -> QWidget | None:
    """把任意子控件解析为顶层窗口，避免窄右栏决定弹窗位置。"""
    if not isinstance(widget, QWidget):
        return None
    return widget.window()


def _adaptive_picker_width(parent: QWidget | None) -> int:
    screen = parent.screen() if isinstance(parent, QWidget) else None
    if screen is None and QApplication.instance() is not None:
        screen = QApplication.primaryScreen()
    screen_width = (
        screen.availableGeometry().width() if screen is not None else 1440
    )
    host_width = (
        parent.width()
        if isinstance(parent, QWidget) and parent.width() > 0
        else screen_width
    )
    available_total = min(host_width, screen_width) - 40
    if available_total <= 0:
        available_total = max(200, min(host_width, screen_width))
    max_root = available_total - 36  # ModalDialog 左右各 18 的阴影留白
    if available_total >= 196:
        max_root = max(160, max_root)
    else:
        max_root = max(1, max_root)
    if max_root >= 360:
        return min(560, max_root)
    return max_root


class _ElidedLabel(QLabel):
    """单行标签：保留完整文本，显示时按实际宽度省略并设置 tooltip。"""

    def __init__(
        self,
        text: str = "",
        *,
        object_name: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._full_text = ""
        self._syncing = False
        if object_name:
            self.setObjectName(object_name)
        self.setWordWrap(False)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full_text

    def set_full_text(self, text: str) -> None:
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._sync_text()

    def _sync_text(self) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            width = self.width()
            if width > 0 and self._full_text:
                shown = self.fontMetrics().elidedText(
                    self._full_text,
                    Qt.TextElideMode.ElideRight,
                    max(0, width - 2),
                )
            else:
                shown = self._full_text
            if self.text() != shown:
                self.setText(shown)
        finally:
            self._syncing = False

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def sizeHint(self) -> QSize:  # noqa: N802
        metrics = self.fontMetrics()
        return QSize(
            min(metrics.horizontalAdvance(self._full_text), 360),
            metrics.height(),
        )

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._sync_text()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_text()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
            QEvent.Type.Polish,
        ):
            self._sync_text()


def _choice_tooltip(
    label: str,
    description: str,
    detail: str,
    meta: str,
) -> str:
    parts: list[str] = []
    if label:
        parts.append(label)
    if description:
        parts.append(description)
    if detail and detail != description:
        parts.append(detail)
    if meta:
        parts.append(meta)
    return "\n".join(parts)


class _ChoiceRow(QFrame):
    def __init__(
        self,
        choice: dict[str, Any],
        on_click: Callable[[str], None],
        on_activate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.choice = dict(choice)
        self._on_click = on_click
        self._on_activate = on_activate
        self.setObjectName("CheckTile")
        self.setProperty("checked", "false")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        label = str(choice.get("label", "") or choice.get("value", ""))
        description = str(choice.get("description", "") or "")
        detail = str(choice.get("detail", "") or "")
        meta = str(choice.get("meta", "") or "")
        badge = str(choice.get("badge", "") or "")
        self.setToolTip(_choice_tooltip(label, description, detail, meta))

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)

        self.indicator = IconLabel(
            "circle", tokens.PALETTE["text_disabled"], 16)
        lay.addWidget(self.indicator, 0, Qt.AlignmentFlag.AlignTop)

        text_lay = QVBoxLayout()
        text_lay.setContentsMargins(0, 0, 0, 0)
        text_lay.setSpacing(2)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self.title_label = _ElidedLabel(
            label, object_name="CheckTileTitle")
        self.title_label.setToolTip(label)
        self.title_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        top.addWidget(self.title_label, 1)
        self.badge_label: Tag | None = None
        if badge:
            self.badge_label = Tag(badge, tone_name="neutral")
            self.badge_label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            top.addWidget(
                self.badge_label, 0, Qt.AlignmentFlag.AlignVCenter)
        text_lay.addLayout(top)

        self.description_label: _ElidedLabel | None = None
        self.meta_label: _ElidedLabel | None = None
        if description:
            self.description_label = _ElidedLabel(
                description, object_name="CheckTileDesc")
            self.description_label.setToolTip(detail or description)
            self.description_label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if meta:
            self.meta_label = _ElidedLabel(
                meta, object_name="NodeLibHint")
            self.meta_label.setToolTip(meta)
            self.meta_label.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if self.description_label is not None and self.meta_label is not None:
            detail_row = QHBoxLayout()
            detail_row.setContentsMargins(0, 0, 0, 0)
            detail_row.setSpacing(8)
            detail_row.addWidget(self.description_label, 3)
            detail_row.addWidget(self.meta_label, 2)
            text_lay.addLayout(detail_row)
        elif self.description_label is not None:
            text_lay.addWidget(self.description_label)
        elif self.meta_label is not None:
            text_lay.addWidget(self.meta_label)

        lay.addLayout(text_lay, 1)

    def set_checked(self, checked: bool) -> None:
        value = "true" if checked else "false"
        changed = self.property("checked") != value
        if changed:
            self.setProperty("checked", value)
            self.style().unpolish(self)
            self.style().polish(self)
        color = (
            tokens.PALETTE["primary"]
            if checked else tokens.PALETTE["text_disabled"]
        )
        self.indicator.set_icon(
            "check-circle" if checked else "circle", color)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self._on_click(str(self.choice.get("value", "") or ""))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            value = str(self.choice.get("value", "") or "")
            self._on_click(value)
            if self._on_activate is not None:
                self._on_activate(value)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ChoicePickerDialog(ModalDialog):
    """带搜索、分组与单选高亮的通用选择器。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str,
        subtitle: str = "",
        choices: list[dict[str, Any]] | None = None,
        search_placeholder: str = "搜索...",
        empty_title: str = "没有可选项目",
        empty_description: str = "换个关键词试试。",
        submit_text: str = "选择",
    ):
        parent = top_level_parent(parent)
        width = _adaptive_picker_width(parent)
        super().__init__(
            title,
            subtitle=subtitle or None,
            width=width,
            max_height=520,
            submit_text=submit_text,
            parent=parent,
        )
        self._body.setSpacing(10)
        self._scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._choices = [
            dict(item) for item in (choices or []) if item.get("value")
        ]
        self._selected = ""
        self._confirmed = False
        self._rows: list[tuple[_ChoiceRow, dict[str, Any]]] = []
        self._group_widgets: list[tuple[QWidget, list[_ChoiceRow]]] = []
        self._visible_rows: list[tuple[_ChoiceRow, dict[str, Any]]] = []

        self.search_input = SearchBox(search_placeholder, fill=True)
        self.search_input.textChanged.connect(self._apply_filter)
        self.search_input.submitted.connect(self._confirm_current)
        self.search_input.line_edit().installEventFilter(self)

        self._list_scroll = QScrollArea()
        self._list_scroll.setObjectName("PickerListScroll")
        self._list_scroll.setWidgetResizable(True)
        self._list_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._list_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._list_scroll.setMinimumHeight(0)
        self._list_scroll.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._results_host = QWidget()
        self._results_host.setObjectName("PickerResultsHost")
        self._results_lay = QVBoxLayout(self._results_host)
        self._results_lay.setContentsMargins(0, 0, 0, 0)
        self._results_lay.setSpacing(0)

        self._list_host = QWidget()
        self._list_host.setObjectName("PickerListContent")
        self._list_lay = QVBoxLayout(self._list_host)
        self._list_lay.setContentsMargins(0, 0, 2, 0)
        self._list_lay.setSpacing(10)
        self._results_lay.addWidget(self._list_host)

        self._empty = EmptyState(
            icon="search",
            title=empty_title,
            description=empty_description,
            compact=True,
        )
        self._empty.setMinimumWidth(0)
        self._empty.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._results_lay.addWidget(self._empty)
        self._list_scroll.setWidget(self._results_host)

        self._selection_summary = _ElidedLabel(
            "请选择一项", object_name="PickerSelectionSummary")
        self._selection_summary.setProperty("selected", "false")

        self.add(self.search_input)
        self.add(self._list_scroll)
        self.add(self._selection_summary)

        self._build_rows()
        self._apply_filter("")
        self._update_submit()
        self._update_summary()

    # -----------------------------------------------------------------
    def _build_rows(self) -> None:
        grouped: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for choice in self._choices:
            group = str(choice.get("group", "") or "").strip() or "可选项"
            if group not in grouped:
                grouped[group] = []
                order.append(group)
            grouped[group].append(choice)

        for group in order:
            container = QWidget()
            lay = QVBoxLayout(container)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(5)
            heading = _ElidedLabel(group, object_name="NodeLibGroup")
            lay.addWidget(heading)
            rows: list[_ChoiceRow] = []
            for choice in grouped[group]:
                row = _ChoiceRow(
                    choice, self.select_value, self._activate_value)
                lay.addWidget(row)
                rows.append(row)
                self._rows.append((row, choice))
            self._group_widgets.append((container, rows))
            self._list_lay.addWidget(container)
        self._list_lay.addStretch(1)

    def _apply_filter(self, text: str) -> None:
        query = str(text or "").strip().lower()
        visible_rows: list[tuple[_ChoiceRow, dict[str, Any]]] = []
        for container, rows in self._group_widgets:
            group_has_visible = False
            for row in rows:
                choice = row.choice
                haystack = " ".join(str(choice.get(key, "") or "") for key in (
                    "label", "description", "detail", "group",
                    "meta", "badge", "value",
                )).lower()
                matched = not query or query in haystack
                row.setVisible(matched)
                if matched:
                    visible_rows.append((row, choice))
                    group_has_visible = True
            container.setVisible(group_has_visible)

        self._visible_rows = visible_rows
        visible_values = {
            str(choice.get("value", "") or "")
            for _row, choice in visible_rows
        }
        if self._selected and self._selected not in visible_values:
            self._selected = ""
            for row, _choice in self._rows:
                row.set_checked(False)

        has_results = bool(visible_rows)
        self._empty.setVisible(not has_results)
        self._list_host.setVisible(has_results)
        self._update_submit()
        self._update_summary()
        if self.isVisible():
            self.refit()

    def select_value(self, value: str) -> None:
        target = str(value or "")
        visible_values = {
            str(choice.get("value", "") or "")
            for _row, choice in self._visible_rows
        }
        if target not in visible_values:
            if self._selected:
                self._selected = ""
                for row, _choice in self._rows:
                    row.set_checked(False)
                self._update_submit()
                self._update_summary()
            return
        self._selected = target
        for row, choice in self._rows:
            row.set_checked(choice.get("value") == target)
        self._update_submit()
        self._update_summary()

    def selected_value(self) -> str:
        return self._selected

    def _update_submit(self) -> None:
        button = self.submit_button()
        if button is not None:
            button.setEnabled(bool(self._selected))

    def _update_summary(self) -> None:
        selected_choice = next(
            (choice for _row, choice in self._rows
             if choice.get("value") == self._selected),
            None,
        )
        if selected_choice is None:
            text = "请选择一项"
            selected = False
        else:
            label = str(
                selected_choice.get("label", "")
                or selected_choice.get("value", "")
            )
            text = f"已选：{label}"
            selected = True
        self._selection_summary.set_full_text(text)
        state = "true" if selected else "false"
        if self._selection_summary.property("selected") != state:
            self._selection_summary.setProperty("selected", state)
            self._selection_summary.style().unpolish(self._selection_summary)
            self._selection_summary.style().polish(self._selection_summary)

    def _move_selection(self, delta: int) -> None:
        if not self._visible_rows:
            return
        values = [
            str(choice.get("value", "") or "")
            for _row, choice in self._visible_rows
        ]
        if self._selected in values:
            index = (values.index(self._selected) + delta) % len(values)
        else:
            index = 0 if delta >= 0 else len(values) - 1
        self.select_value(values[index])
        row = self._visible_rows[index][0]
        self._list_scroll.ensureWidgetVisible(row, 0, 12)

    def _handle_navigation_key(self, event) -> bool:
        key = event.key()
        if key == Qt.Key.Key_Down:
            self._move_selection(1)
            event.accept()
            return True
        if key == Qt.Key.Key_Up:
            self._move_selection(-1)
            event.accept()
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._selected:
                self._confirm_current()
            event.accept()
            return True
        return False

    def eventFilter(self, obj, event):  # noqa: N802
        if (
            obj is self.search_input.line_edit()
            and event.type() == QEvent.Type.KeyPress
        ):
            if self._handle_navigation_key(event):
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):  # noqa: N802
        if self._handle_navigation_key(event):
            return
        super().keyPressEvent(event)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.search_input.line_edit().setFocus(
            Qt.FocusReason.ActiveWindowFocusReason)

    def _confirm_current(self, _text: str = "") -> None:
        if not self._selected or self._confirmed:
            return
        visible_values = {
            str(choice.get("value", "") or "")
            for _row, choice in self._visible_rows
        }
        if self._selected not in visible_values:
            return
        self._confirmed = True
        super()._on_submit()

    def _activate_value(self, value: str) -> None:
        self.select_value(value)
        self._confirm_current()

    def _on_submit(self) -> None:
        if not self._selected:
            self.show_error("请先选择一项")
            return
        self._confirm_current()

    # -----------------------------------------------------------------
    # 自适应高度：只有中间列表滚动，搜索和选中摘要保持固定
    # -----------------------------------------------------------------
    def _fit_empty_state(self) -> None:
        desc = getattr(self._empty, "_desc_label", None)
        if desc is None:
            return
        available = max(80, self.root.width() - 76)
        desc.setFixedWidth(min(300, available))

    def _fixed_body_height(self) -> int:
        margins = self._body.contentsMargins()
        spacing = max(0, self._body.spacing())
        visible: list[QWidget] = []
        for index in range(self._body.count()):
            widget = self._body.itemAt(index).widget()
            if widget is not None and not widget.isHidden():
                visible.append(widget)
        height = margins.top() + margins.bottom()
        for widget in visible:
            if widget is self._list_scroll:
                continue
            height += max(
                widget.sizeHint().height(),
                widget.minimumSizeHint().height(),
            )
        height += spacing * max(0, len(visible) - 1)
        return height

    def _content_height_cap(self, bounds) -> int:
        cap = super()._content_height_cap(bounds)
        host = self._host_widget()
        if host is not None and host.height() > 0:
            target_total = min(
                bounds.height(), max(240, int(host.height() * 0.80)))
            cap = min(
                cap,
                max(80, target_total - self._fixed_dialog_height()),
            )
        return cap

    def _prepare_body_height(self, cap: int) -> None:
        self._fit_empty_state()
        if self._list_host.isHidden():
            desired = max(1, self._empty.minimumSizeHint().height())
        else:
            self._list_lay.activate()
            desired = max(1, self._list_lay.sizeHint().height() + 2)
        fixed_body = self._fixed_body_height()
        available = max(1, cap - fixed_body)
        self._list_scroll.setFixedHeight(min(desired, available))
        body_height = fixed_body + self._list_scroll.height()
        self._scroll.setFixedHeight(max(1, min(body_height, cap)))


def ask_choose_tool(
    parent: QWidget | None = None,
    *,
    choices: list[dict[str, Any]] | None = None,
) -> str | None:
    items = list(choices) if choices is not None else workflow_spec.tool_choices()
    items = [
        dict(item) for item in items
        if item.get("value") and not item.get("unavailable") and item.get("available", True)
    ]
    if not items:
        return None
    dialog = ChoicePickerDialog(
        parent,
        title="选择工具",
        subtitle="选择要放进流程的工具；确认后直接创建已配置的节点。",
        choices=items,
        search_placeholder="搜索工具名称、能力类别或说明...",
        empty_title="没有匹配的工具",
        empty_description="换个名称或能力类别试试。",
        submit_text="添加节点",
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_value()


def ask_choose_skill(
    parent: QWidget | None = None,
    *,
    choices: list[dict[str, Any]] | None = None,
) -> str | None:
    items = [
        dict(item) for item in (choices or [])
        if item.get("value") and not item.get("unavailable") and item.get("available", True)
    ]
    if not items:
        return None
    dialog = ChoicePickerDialog(
        parent,
        title="选择技能",
        subtitle="只列出已启用且绑定工具可用的技能；确认后直接创建节点。",
        choices=items,
        search_placeholder="搜索技能名称、绑定能力或说明...",
        empty_title="没有匹配的技能",
        empty_description="换个关键词试试。",
        submit_text="添加节点",
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_value()


def ask_choose_field(
    parent: QWidget | None = None,
    *,
    refs: list[dict[str, Any]],
    title: str = "插入字段",
    subtitle: str = "选择运行输入或上游字段，插入到当前光标位置。",
    submit_text: str = "插入",
    accept_types: tuple[str, ...] | list[str] | None = None,
) -> str | None:
    allowed = set(accept_types or ())
    filtered = [
        item for item in refs
        if not allowed or str(item.get("type", "") or "") in allowed
    ]
    choices = ref_picker_choices(filtered)
    if not choices:
        return None
    dialog = ChoicePickerDialog(
        parent,
        title=title,
        subtitle=subtitle,
        choices=choices,
        search_placeholder="搜索来源、字段、类型或引用路径...",
        empty_title="没有可插入的字段",
        empty_description="当前流程还没有声明运行输入，或上游节点没有可引用字段。",
        submit_text=submit_text,
    )
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    return dialog.selected_value()
