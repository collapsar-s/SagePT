"""工作流 · 右栏节点配置（稳定字段键 + 分节布局 + 专用编辑器）。"""

from __future__ import annotations

import json
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ...theme import tokens
from ...widgets.badge import Tag
from ...widgets.base import IconBox, IconLabel, stretch_spacer
from ...widgets.button import DangerButton, IconButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import Select, TextArea, TextInput
from ...widgets.segmented import SegmentedControl
from ...widgets.switch import Switch
from ....infrastructure.providers.specs.workflows import NODE_TYPES
from .condition_editor import ConditionEditor
from .editor_support import (
    build_ref_catalog,
    headers_are_flat_object,
    insert_reference,
    is_sensitive_header,
    normalize_field_type,
    parse_headers,
    reference_label,
    serialize_headers,
)
from .pickers import (
    ask_choose_field,
    ask_choose_skill,
    ask_choose_tool,
    top_level_parent,
)
from .template_editor import TemplateEditor


class _SectionHeader(QFrame):
    clicked = pyqtSignal()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class _CollapsibleSection(QWidget):
    def __init__(
        self,
        title: str,
        *,
        expanded: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._expanded = bool(expanded)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)

        self._header = _SectionHeader()
        self._header.setObjectName("InspectorSectionHeader")
        self._header.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        header_lay = QHBoxLayout(self._header)
        header_lay.setContentsMargins(4, 4, 4, 4)
        header_lay.setSpacing(5)
        self._chevron = IconLabel(
            "chevron-down" if self._expanded else "chevron-right",
            tokens.PALETTE["text_tertiary"], 13,
        )
        header_lay.addWidget(self._chevron)
        self._title = QLabel(title)
        self._title.setObjectName("FormSectionTitle")
        header_lay.addWidget(self._title)
        header_lay.addWidget(stretch_spacer())
        outer.addWidget(self._header)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 2, 0, 2)
        self._body_lay.setSpacing(8)
        self._body.setVisible(self._expanded)
        outer.addWidget(self._body)

        self._header.clicked.connect(self.toggle)

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self._body.setVisible(self._expanded)
        self._chevron.set_icon(
            "chevron-down" if self._expanded else "chevron-right")

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def body_layout(self) -> QVBoxLayout:
        return self._body_lay


def _option_dicts(raw: list[Any] | None) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    for item in raw or []:
        if isinstance(item, str):
            options.append({
                "value": item, "label": item, "description": "",
                "group": "", "unavailable": False, "available": True,
            })
        elif isinstance(item, dict) and item.get("value") is not None:
            unavailable = bool(item.get("unavailable")) or item.get("available") is False
            value = str(item.get("value", ""))
            options.append({
                "value": value,
                "label": str(item.get("label", "") or value),
                "description": str(item.get("description", "") or ""),
                "detail": str(item.get("detail", "") or ""),
                "group": str(item.get("group", "") or ""),
                "unavailable": unavailable,
                "available": not unavailable,
            })
    return options


def _find_option(options: list[dict[str, Any]], value: str) -> dict[str, Any] | None:
    return next((item for item in options if item.get("value") == value), None)


def _make_select(items: list[str]) -> Select:
    control = Select(variant="filled")
    control.setSizeAdjustPolicy(
        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    control.setMinimumContentsLength(8)
    control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    control.addItems([str(item) for item in items])
    return control


class _HeadersEditor(QWidget):
    """HTTP 请求头：默认键值表，复杂 / 非法 JSON 保守留在原始 JSON 模式。"""

    valueChanged = pyqtSignal(str)

    def __init__(
        self,
        value: str,
        *,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._mode = "kv"
        self._rows: list[dict[str, Any]] = []
        self._updating = True

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        self._summary = QLabel("")
        self._summary.setObjectName("FormHint")
        self._summary.setWordWrap(True)
        top.addWidget(self._summary, 1)
        self.mode_button = SecondaryButton("高级 JSON", size="sm")
        self.mode_button.clicked.connect(self._toggle_mode)
        top.addWidget(self.mode_button, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        self._kv_host = QWidget()
        self._kv_lay = QVBoxLayout(self._kv_host)
        self._kv_lay.setContentsMargins(0, 0, 0, 0)
        self._kv_lay.setSpacing(5)
        self._rows_host = QWidget()
        self._rows_lay = QVBoxLayout(self._rows_host)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(5)
        self._kv_lay.addWidget(self._rows_host)
        self.add_button = SecondaryButton("添加请求头", icon="plus", size="sm")
        self.add_button.clicked.connect(self._add_row)
        self._kv_lay.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self._kv_host)

        self._raw_host = QWidget()
        raw_lay = QVBoxLayout(self._raw_host)
        raw_lay.setContentsMargins(0, 0, 0, 0)
        raw_lay.setSpacing(4)
        self.raw_input = TextArea(height=92)
        self.raw_input.setPlaceholderText('例如 {"X-Token": "abc"}')
        self.raw_input.textChanged.connect(self._on_raw_changed)
        raw_lay.addWidget(self.raw_input)
        lay.addWidget(self._raw_host)

        self.hint = QLabel("")
        self.hint.setObjectName("FormHint")
        self.hint.setWordWrap(True)
        self.hint.setVisible(False)
        lay.addWidget(self.hint)

        parsed = parse_headers(value)
        self._mode = str(parsed.get("mode", "kv"))
        if self._mode == "kv":
            self._rows = [
                {"key": str(key), "value": str(val)}
                for key, val in parsed.get("rows", [])
            ]
        else:
            self.raw_input.blockSignals(True)
            self.raw_input.setPlainText(str(parsed.get("raw", value) or ""))
            self.raw_input.blockSignals(False)
        self._updating = False
        self._refresh_mode_visibility()
        self._render_rows()
        self._refresh_hint()

    # -----------------------------------------------------------------
    def mode(self) -> str:
        return self._mode

    def header_rows(self) -> list[tuple[str, str]]:
        if self._mode == "kv":
            return [
                (str(row.get("key", "")), str(row.get("value", "")))
                for row in self._rows
            ]
        parsed = parse_headers(self.raw_input.toPlainText())
        return [(str(k), str(v)) for k, v in parsed.get("rows", [])]

    def _set_hint(self, text: str, *, error: bool = False) -> None:
        self.hint.setText(text)
        self.hint.setVisible(bool(text))
        self.hint.setStyleSheet(
            f"color: {tokens.PALETTE['danger']};" if error and text else ""
        )

    def _refresh_mode_visibility(self) -> None:
        is_kv = self._mode == "kv"
        self._kv_host.setVisible(is_kv)
        self._raw_host.setVisible(not is_kv)
        self.mode_button.setText("高级 JSON" if is_kv else "键值表")

    def _sensitive_count(self) -> int:
        if self._mode == "kv":
            return sum(1 for row in self._rows if is_sensitive_header(str(row.get("key", ""))))
        return 0

    def _refresh_summary(self) -> None:
        if self._mode == "kv":
            count = len(self._rows)
            text = f"已配置 {count} 个请求头" if count else "还没有请求头"
            sensitive = self._sensitive_count()
            if sensitive:
                text += f" · {sensitive} 个敏感值已隐藏"
            self._summary.setText(text)
        else:
            self._summary.setText("原始 JSON 模式")

    def _refresh_hint(self) -> None:
        if self._mode == "kv":
            if self.hint.styleSheet():
                self._set_hint("")
            return
        text = self.raw_input.toPlainText()
        stripped = text.strip()
        if not stripped:
            self._set_hint("")
            return
        try:
            data = json.loads(stripped)
        except ValueError as exc:
            self._set_hint(f"JSON 格式不合法：{exc}", error=True)
            return
        if headers_are_flat_object(stripped):
            self._set_hint("当前是平坦键值对象，可切回键值表。")
        elif isinstance(data, dict):
            self._set_hint("请求头包含嵌套结构或非文本值，已保留原始 JSON。")
        else:
            self._set_hint("请求头必须是 JSON 对象（键 → 值）。", error=True)

    def _render_rows(self) -> None:
        self._updating = True
        while self._rows_lay.count():
            item = self._rows_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for index, row in enumerate(self._rows):
            container = QFrame()
            container.setObjectName("InspectorFieldsCard")
            vlay = QVBoxLayout(container)
            vlay.setContentsMargins(6, 5, 6, 5)
            vlay.setSpacing(4)
            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(5)
            key_edit = TextInput()
            key_edit.setObjectName("HeaderKeyInput")
            key_edit.setPlaceholderText("名称")
            key_edit.setText(str(row.get("key", "")))
            value_edit = TextInput()
            value_edit.setObjectName("HeaderValueInput")
            value_edit.setPlaceholderText("值")
            value_edit.setText(str(row.get("value", "")))
            value_edit.setEchoMode(
                QLineEdit.EchoMode.Password
                if is_sensitive_header(str(row.get("key", "")))
                else QLineEdit.EchoMode.Normal
            )
            row["key_edit"] = key_edit
            row["value_edit"] = value_edit
            remove_btn = IconButton("trash", size=26, icon_size=13, tooltip="移除请求头")
            key_edit.textChanged.connect(
                lambda text, idx=index: self._on_key_changed(idx, text))
            value_edit.textChanged.connect(
                lambda text, idx=index: self._on_value_changed(idx, text))
            remove_btn.clicked.connect(lambda _=False, idx=index: self._remove_row(idx))
            top_row.addWidget(key_edit, 1)
            top_row.addWidget(remove_btn, 0)
            vlay.addLayout(top_row)
            vlay.addWidget(value_edit)
            self._rows_lay.addWidget(container)
        self._updating = False
        self._refresh_summary()

    def _sync_row(self, index: int) -> None:
        if not (0 <= index < len(self._rows)):
            return
        row = self._rows[index]
        row["key"] = row["key_edit"].text()
        row["value"] = row["value_edit"].text()

    def _on_key_changed(self, index: int, _text: str) -> None:
        if self._updating:
            return
        self._sync_row(index)
        row = self._rows[index]
        value_edit = row["value_edit"]
        sensitive = is_sensitive_header(str(row.get("key", "")))
        target_mode = (
            QLineEdit.EchoMode.Password if sensitive
            else QLineEdit.EchoMode.Normal
        )
        if value_edit.echoMode() != target_mode:
            value_edit.setEchoMode(target_mode)
        self._emit_rows()

    def _on_value_changed(self, index: int, _text: str) -> None:
        if self._updating:
            return
        self._sync_row(index)
        self._emit_rows()

    def _emit_rows(self) -> None:
        serialized, error = serialize_headers([
            (str(row.get("key", "")), str(row.get("value", "")))
            for row in self._rows
        ])
        self._refresh_summary()
        if error:
            self._set_hint(error, error=True)
            return
        self._set_hint("")
        self.valueChanged.emit(str(serialized))

    def _add_row(self) -> None:
        self._rows.append({"key": "", "value": ""})
        self._render_rows()
        self._set_hint("请填写请求头名称和值。")

    def _remove_row(self, index: int) -> None:
        if not (0 <= index < len(self._rows)):
            return
        self._rows.pop(index)
        self._render_rows()
        self._emit_rows()

    def _toggle_mode(self) -> None:
        if self._mode == "kv":
            self.switch_to_raw()
        else:
            self.switch_to_kv()

    def switch_to_raw(self) -> bool:
        rows = [(str(row.get("key", "")), str(row.get("value", "")))
                for row in self._rows]
        serialized, error = serialize_headers(rows, allow_empty_keys=True)
        if error:
            self._set_hint(error, error=True)
            return False
        self._mode = "raw"
        self.raw_input.blockSignals(True)
        self.raw_input.setPlainText(str(serialized))
        self.raw_input.blockSignals(False)
        self._refresh_mode_visibility()
        self._refresh_summary()
        self._refresh_hint()
        return True

    def switch_to_kv(self) -> bool:
        raw = self.raw_input.toPlainText()
        parsed = parse_headers(raw)
        if parsed.get("mode") != "kv":
            self._set_hint(
                "只有平坦的「字符串 → 字符串」对象才能用键值表编辑；已保留原始 JSON。",
                error=True,
            )
            return False
        self._mode = "kv"
        self._rows = [
            {"key": str(key), "value": str(val)}
            for key, val in parsed.get("rows", [])
        ]
        self._refresh_mode_visibility()
        self._render_rows()
        self._set_hint("")
        return True

    def _on_raw_changed(self) -> None:
        if self._updating:
            return
        self._refresh_hint()
        self.valueChanged.emit(self.raw_input.toPlainText())


class _TransformEditor(QWidget):
    """数据转换：单字段选择 / 模板，两种方式都写回现有 expression。"""

    expressionChanged = pyqtSignal(str)

    def __init__(
        self,
        expression: str,
        *,
        refs: list[dict[str, Any]],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._refs = [dict(item) for item in refs]
        self._current = str(expression or "")
        matching = next(
            (item for item in self._refs if item.get("ref") == self._current),
            None,
        )
        if not self._current.strip():
            self._mode = "field"
            self._selected_ref = ""
        elif matching is not None:
            self._mode = "field"
            self._selected_ref = str(matching.get("ref", ""))
        else:
            self._mode = "template"
            self._selected_ref = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(7)

        self.mode_control = SegmentedControl(
            [
                {"value": "field", "label": "选择一个字段"},
                {"value": "template", "label": "拼接文本"},
            ],
            current=self._mode,
        )
        lay.addWidget(self.mode_control)

        self._field_body = QWidget()
        field_lay = QVBoxLayout(self._field_body)
        field_lay.setContentsMargins(0, 0, 0, 0)
        field_lay.setSpacing(5)
        labels = ["未选择字段"]
        self._field_refs = [""]
        for item in self._refs:
            labels.append(reference_label(item))
            self._field_refs.append(str(item.get("ref", "")))
        self.field_select = _make_select(labels)
        for item_index, item in enumerate(self._refs, start=1):
            self.field_select.setItemData(
                item_index,
                f"{item.get('ref', '')} · {item.get('description', '')}",
                Qt.ItemDataRole.ToolTipRole,
            )
        index = (
            self._field_refs.index(self._selected_ref)
            if self._selected_ref in self._field_refs else 0
        )
        self.field_select.setCurrentIndex(index)
        self.field_select.currentIndexChanged.connect(self._on_field_picked)
        field_lay.addWidget(self.field_select)
        lay.addWidget(self._field_body)

        self._template_body = QWidget()
        template_lay = QVBoxLayout(self._template_body)
        template_lay.setContentsMargins(0, 0, 0, 0)
        template_lay.setSpacing(5)
        self.template_input = TemplateEditor(refs=self._refs, height=86)
        self.template_input.setPlainText(self._current)
        self.template_input.textChanged.connect(self._on_template_changed)
        template_lay.addWidget(self.template_input)
        insert_row = QHBoxLayout()
        insert_row.setContentsMargins(0, 0, 0, 0)
        insert_row.addStretch(1)
        self.insert_btn = SecondaryButton("插入变量", icon="plus", size="sm")
        self.insert_btn.setToolTip("从运行输入或上游字段插入可读变量标签")
        self.insert_btn.clicked.connect(self._insert_data_clicked)
        insert_row.addWidget(self.insert_btn)
        template_lay.addLayout(insert_row)
        self._hint = QLabel("整串是单个引用时保留原类型；混入文字时拼接成文本。")
        self._hint.setObjectName("FormHint")
        self._hint.setWordWrap(True)
        template_lay.addWidget(self._hint)
        lay.addWidget(self._template_body)

        self.mode_control.changed.connect(self._on_mode_changed)
        self._apply_visibility()

    def mode(self) -> str:
        return self._mode

    def expression(self) -> str:
        return self._current

    def _dialog_parent(self) -> QWidget | None:
        return top_level_parent(self)

    def _apply_visibility(self) -> None:
        self._field_body.setVisible(self._mode == "field")
        self._template_body.setVisible(self._mode == "template")

    def _on_field_picked(self, index: int) -> None:
        if not (0 <= index < len(self._field_refs)):
            return
        reference = self._field_refs[index]
        self._current = reference
        self.expressionChanged.emit(reference)

    def _on_template_changed(self) -> None:
        self._current = self.template_input.toPlainText()
        self.expressionChanged.emit(self._current)

    def _insert_data_clicked(self) -> None:
        reference = ask_choose_field(
            self._dialog_parent(),
            refs=self._refs,
            title="插入变量",
            subtitle="选择运行输入、上游字段或循环变量，插入到当前光标位置。",
        )
        if reference:
            insert_reference(self.template_input, reference)

    def _on_mode_changed(self, mode: str) -> None:
        candidate = self.template_input.toPlainText()
        if mode == "field":
            matching = next(
                (item for item in self._refs if item.get("ref") == candidate),
                None,
            )
            if candidate.strip() and matching is None:
                self.mode_control.set_value("template", emit=False)
                self._hint.setText(
                    "当前是组合模板或未登记引用，不能转为单字段；已保留模板内容。")
                self._apply_visibility()
                return
            self._mode = "field"
            self._selected_ref = str(matching.get("ref", "")) if matching else ""
            self.field_select.blockSignals(True)
            self.field_select.setCurrentIndex(
                self._field_refs.index(self._selected_ref)
                if self._selected_ref in self._field_refs else 0
            )
            self.field_select.blockSignals(False)
            self._current = self._selected_ref
            self._hint.setText("整串是单个引用时保留原类型；混入文字时拼接成文本。")
            self._apply_visibility()
            return
        self._mode = "template"
        self.template_input.blockSignals(True)
        self.template_input.setPlainText(self._current)
        self.template_input.blockSignals(False)
        self._apply_visibility()


class NodeInspector(QFrame):
    """节点配置：展示当前选中节点的属性表单。"""

    collapseRequested = pyqtSignal()
    changed = pyqtSignal(str, str, object)  # node_id, stable key, value
    branchTargetRequested = pyqtSignal(str, str, str)  # node_id, label, target_id
    deleteRequested = pyqtSignal(str)  # node_id

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("InspectorPanel")
        self.window_ref = window
        self._node: dict[str, Any] | None = None
        self._nodes: list[dict[str, Any]] = []
        self._edges: list[dict[str, str]] = []
        self._input_schema: list[dict[str, Any]] = []
        self._inputs_declared: bool | None = None
        self._refs: list[dict[str, Any]] = []
        self.advanced_section: _CollapsibleSection | None = None
        self.usage_section: _CollapsibleSection | None = None
        self.results_section: _CollapsibleSection | None = None
        self.title_input: TextInput | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head = QWidget()
        head.setObjectName("ChatPanelHeader")
        head.setFixedHeight(58)
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(16, 0, 12, 0)
        head_lay.setSpacing(8)
        title = QLabel("节点配置")
        title.setObjectName("ChatPanelTitle")
        head_lay.addWidget(title)
        head_lay.addWidget(stretch_spacer())
        collapse_btn = IconButton(
            "chevron-right", size=30, icon_size=15, tooltip="收起节点配置")
        collapse_btn.clicked.connect(self.collapseRequested.emit)
        head_lay.addWidget(collapse_btn)
        lay.addWidget(head)

        scroll = QScrollArea()
        scroll.setObjectName("PageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(14, 14, 14, 16)
        self._body_lay.setSpacing(14)
        scroll.setWidget(self._body)
        self._scroll = scroll
        lay.addWidget(scroll, 1)

        self.show_node(None)

    def _dialog_parent(self) -> QWidget | None:
        return top_level_parent(self.window_ref) or top_level_parent(self)

    # -----------------------------------------------------------------
    def show_node(
        self,
        node: dict[str, Any] | None,
        *,
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, str]] | None = None,
        input_schema: list[dict[str, Any]] | None = None,
        inputs_declared: bool | None = None,
    ) -> None:
        self._node = node
        self._nodes = [dict(item) for item in (nodes or [])]
        self._edges = [dict(item) for item in (edges or [])]
        self._input_schema = [dict(item) for item in (input_schema or [])]
        self._inputs_declared = inputs_declared
        self.advanced_section = None
        self.usage_section = None
        self.results_section = None
        self.title_input = None

        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if node is None:
            self._body_lay.addStretch(1)
            self._body_lay.addWidget(EmptyState(
                icon="settings-2",
                title="未选中节点",
                description="在画布中点击任意节点，这里会显示它的配置项。",
                compact=True,
            ))
            self._body_lay.addStretch(2)
            return

        props = [dict(prop) for prop in node.get("props", [])]
        fields_prop = next((p for p in props if p.get("kind") == "fields"), None)
        output_fields = list((fields_prop or {}).get("fields") or [])
        self._refs = build_ref_catalog(
            input_schema=self._input_schema,
            inputs_declared=self._inputs_declared,
            output_fields=output_fields,
            nodes=self._nodes,
        )
        if node.get("type") == "loop":
            self._refs.extend([
                {
                    "ref": "{{loop.item}}", "path": "loop.item",
                    "source": "循环变量", "source_id": "", "field": "当前项",
                    "type": "unknown", "type_label": "类型未知",
                    "description": "当前遍历项", "group": "循环变量",
                },
                {
                    "ref": "{{loop.index}}", "path": "loop.index",
                    "source": "循环变量", "source_id": "", "field": "序号",
                    "type": "number", "type_label": "数字",
                    "description": "当前序号（从 0 起）", "group": "循环变量",
                },
            ])

        meta = NODE_TYPES.get(str(node.get("type", "")), NODE_TYPES["tool"])
        title_prop = next(
            (p for p in props if p.get("key") == "title"),
            {"key": "title", "label": "节点名称", "kind": "text", "value": node.get("title", "")},
        )
        self._body_lay.addWidget(self._build_header_card(node, meta, title_prop))

        main_props = [
            p for p in props
            if p.get("section", "main") == "main"
            and p.get("kind") not in ("note", "fields")
            and p.get("key") != "title"
        ]
        if main_props:
            card = QFrame()
            card.setObjectName("InspectorCard")
            card_lay = QVBoxLayout(card)
            card_lay.setContentsMargins(12, 12, 12, 12)
            card_lay.setSpacing(12)
            for prop in main_props:
                card_lay.addWidget(self._build_prop_widget(node, prop))
            self._body_lay.addWidget(card)

        advanced_props = [
            p for p in props
            if p.get("section") == "advanced"
            and p.get("kind") not in ("note", "fields")
        ]
        if advanced_props:
            section = _CollapsibleSection("高级设置", expanded=False)
            for prop in advanced_props:
                section.body_layout().addWidget(self._build_prop_widget(node, prop))
            self.advanced_section = section
            self._body_lay.addWidget(section)

        note_props = [p for p in props if p.get("kind") == "note"]
        if note_props:
            section = _CollapsibleSection("使用说明", expanded=False)
            for prop in note_props:
                section.body_layout().addWidget(self._build_note_block(prop))
            self.usage_section = section
            self._body_lay.addWidget(section)

        field_props = [p for p in props if p.get("kind") == "fields"]
        if field_props:
            section = _CollapsibleSection("可引用结果", expanded=False)
            for prop in field_props:
                section.body_layout().addWidget(self._build_fields_block(prop))
            self.results_section = section
            self._body_lay.addWidget(section)

        delete_btn = DangerButton("删除节点", icon="trash", size="sm")
        delete_btn.clicked.connect(
            lambda _=False, nid=str(node["id"]): self.deleteRequested.emit(nid))
        self._body_lay.addWidget(delete_btn)
        self._body_lay.addStretch(1)

    # -----------------------------------------------------------------
    # 顶部摘要
    # -----------------------------------------------------------------
    def _build_header_card(
        self,
        node: dict[str, Any],
        meta: dict[str, Any],
        title_prop: dict[str, Any],
    ) -> QWidget:
        card = QFrame()
        card.setObjectName("InspectorCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(12, 10, 12, 10)
        card_lay.setSpacing(7)

        head = QWidget()
        head_lay = QHBoxLayout(head)
        head_lay.setContentsMargins(0, 0, 0, 0)
        head_lay.setSpacing(10)
        fg, bg = tokens.tone(meta["tone"])
        head_lay.addWidget(
            IconBox(meta["icon"], fg, bg, size=30, icon_size=16,
                    radius=tokens.RADIUS["lg"]),
            0, Qt.AlignmentFlag.AlignVCenter,
        )
        self.title_input = TextInput()
        self.title_input.setPlaceholderText("节点名称")
        self.title_input.setText(str(title_prop.get("value", "") or node.get("title", "")))
        title_value = self.title_input.text()
        self.title_input.textChanged.connect(
            lambda text, n=node: self.changed.emit(str(n["id"]), "title", text)
        )
        head_lay.addWidget(self.title_input, 1)
        head_lay.addWidget(Tag(meta["name"], tone_name=meta["tone"]), 0,
                           Qt.AlignmentFlag.AlignVCenter)
        card_lay.addWidget(head)

        brief = QLabel(str(meta.get("desc", "") or ""))
        brief.setObjectName("NodeLibHint")
        brief.setWordWrap(True)
        card_lay.addWidget(brief)
        return card

    # -----------------------------------------------------------------
    # 字段与控件
    # -----------------------------------------------------------------
    def _wrap_field(
        self,
        prop: dict[str, Any],
        control: QWidget,
        *,
        add_insert: bool = False,
        insert_target: QWidget | None = None,
    ) -> tuple[QWidget, QLabel]:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        label_text = str(prop.get("label", "") or "")
        if prop.get("required"):
            label_text += " *"
        label = QLabel(label_text)
        label.setObjectName("FormLabel")
        lay.addWidget(label)

        if add_insert:
            wrapper = QWidget()
            wrapper_lay = QVBoxLayout(wrapper)
            wrapper_lay.setContentsMargins(0, 0, 0, 0)
            wrapper_lay.setSpacing(4)
            wrapper_lay.addWidget(control)
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)
            btn_row.addStretch(1)
            insert_btn = SecondaryButton("插入变量", icon="plus", size="sm")
            insert_btn.setToolTip("从运行输入或上游字段插入可读变量标签")
            insert_btn.clicked.connect(
                lambda _=False, target=insert_target or control: self._insert_ref(target))
            btn_row.addWidget(insert_btn)
            wrapper_lay.addLayout(btn_row)
            lay.addWidget(wrapper)
        else:
            lay.addWidget(control)

        help_text = str(prop.get("help", "") or "")
        if help_text:
            help_label = QLabel(help_text)
            help_label.setObjectName("FormHint")
            help_label.setWordWrap(True)
            lay.addWidget(help_label)

        inline_hint = QLabel("")
        inline_hint.setObjectName("FormHint")
        inline_hint.setWordWrap(True)
        inline_hint.setVisible(False)
        lay.addWidget(inline_hint)
        return box, inline_hint

    def _set_inline_hint(self, label: QLabel, text: str, *, error: bool = False) -> None:
        label.setText(text)
        label.setVisible(bool(text))
        label.setStyleSheet(
            f"color: {tokens.PALETTE['danger']};" if error and text else ""
        )

    def _insert_ref(self, target: QWidget) -> None:
        reference = ask_choose_field(
            self._dialog_parent(),
            refs=self._refs,
            title="插入变量",
            subtitle="选择运行输入、上游字段或循环变量，插入到当前光标位置。",
        )
        if reference:
            insert_reference(target, reference)

    def _build_prop_widget(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        kind = str(prop.get("kind", "text") or "text")
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        value = prop.get("value")

        if kind == "readonly":
            return self._build_readonly_block(prop)
        if kind == "condition":
            editor = ConditionEditor(
                node, prop, refs=self._refs, nodes=self._nodes, edges=self._edges)
            editor.expressionChanged.connect(
                lambda expr, nid=node_id: self.changed.emit(nid, "expression", expr))
            editor.branchTargetRequested.connect(
                lambda label, target, nid=node_id:
                self.branchTargetRequested.emit(nid, label, target))
            box, _hint = self._wrap_field(prop, editor)
            return box
        if kind == "transform":
            editor = _TransformEditor(str(value or ""), refs=self._refs)
            editor.expressionChanged.connect(
                lambda expr, nid=node_id: self.changed.emit(nid, "expression", expr))
            box, _hint = self._wrap_field(prop, editor)
            return box
        if kind == "kv_json":
            editor = _HeadersEditor(str(value or ""))
            editor.valueChanged.connect(
                lambda text, nid=node_id, k=key: self.changed.emit(nid, k, text))
            box, _hint = self._wrap_field(prop, editor)
            return box
        if kind in ("text", "multiline"):
            return self._build_text_prop(node, prop)
        if kind == "number":
            return self._build_number_prop(node, prop)
        if kind == "select":
            return self._build_select_prop(node, prop)
        if kind == "switch":
            return self._build_switch_prop(node, prop)
        if kind == "resource":
            return self._build_resource_prop(node, prop)
        if kind == "field_ref":
            return self._build_field_ref_prop(node, prop)
        # 未知控件类型保守当文本处理，但不丢已有值
        return self._build_text_prop(node, dict(prop, kind="text"))

    def _build_text_prop(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        value = prop.get("value")
        kind = str(prop.get("kind", "text"))
        required = bool(prop.get("required"))
        if prop.get("insert_refs"):
            control = TemplateEditor(
                refs=self._refs,
                placeholder=str(prop.get("placeholder", "") or ""),
                height=86 if kind == "multiline" else 36,
                single_line=kind != "multiline",
            )
            control.setPlainText(str(value or ""))
            control.textChanged.connect(
                lambda nid=node_id, k=key, c=control:
                self._on_text_changed(nid, k, c, required, hint_label))
        elif kind == "multiline":
            control = TextArea(height=86)
            control.setPlaceholderText(str(prop.get("placeholder", "") or ""))
            control.setPlainText(str(value or ""))
            control.textChanged.connect(
                lambda nid=node_id, k=key, c=control:
                self._on_text_changed(nid, k, c, required, hint_label))
        else:
            control = TextInput()
            control.setPlaceholderText(str(prop.get("placeholder", "") or ""))
            control.setText(str(value or ""))
            control.textChanged.connect(
                lambda _text, nid=node_id, k=key, c=control:
                self._on_text_changed(nid, k, c, required, hint_label))
        box, hint_label = self._wrap_field(
            prop, control,
            add_insert=bool(prop.get("insert_refs")),
            insert_target=control,
        )
        self._on_text_changed(node_id, key, control, required, hint_label, emit=False)
        return box

    def _on_text_changed(
        self,
        node_id: str,
        key: str,
        control: Any,
        required: bool,
        hint_label: QLabel,
        *,
        emit: bool = True,
    ) -> None:
        if isinstance(control, (QPlainTextEdit, QTextEdit)):
            text = control.toPlainText()
        elif hasattr(control, "toPlainText"):
            text = control.toPlainText()
        else:
            text = control.text()
        if required:
            self._set_inline_hint(hint_label, "" if text.strip() else "必填")
        if emit:
            self.changed.emit(node_id, key, text)

    def _build_number_prop(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        required = bool(prop.get("required"))
        original = prop.get("value")
        invalid_text = ""
        numeric = 0
        if original is not None and str(original).strip() != "":
            try:
                numeric = int(str(original).strip())
            except ValueError:
                invalid_text = str(original)
                numeric = 0
        spin = QSpinBox()
        spin.setRange(0, 1_000_000_000)
        spin.setSingleStep(1)
        spin.setSpecialValueText("未设置")
        spin.setValue(max(0, numeric))
        box, hint_label = self._wrap_field(prop, spin)
        if invalid_text:
            self._set_inline_hint(
                hint_label,
                f"原值「{invalid_text}」不是整数；未修改时会原样保留，请改为正整数。",
                error=True,
            )
        elif required and spin.value() <= 0:
            self._set_inline_hint(hint_label, "必填")

        def on_changed(value: int) -> None:
            if value <= 0:
                if required:
                    self._set_inline_hint(hint_label, "必填")
                self.changed.emit(node_id, key, None)
            else:
                self._set_inline_hint(hint_label, "")
                self.changed.emit(node_id, key, int(value))

        spin.valueChanged.connect(on_changed)
        return box

    def _build_select_prop(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        required = bool(prop.get("required"))
        value = str(prop.get("value", "") or "")
        options = _option_dicts(prop.get("options"))
        if value and _find_option(options, value) is None:
            options.append({
                "value": value,
                "label": f"{value}（不可用）",
                "description": "",
                "group": "",
                "unavailable": True,
                "available": False,
            })
        control = _make_select([str(item.get("label", "")) for item in options])
        index = next((i for i, item in enumerate(options)
                      if item.get("value") == value), 0)
        if options:
            control.setCurrentIndex(index)
        box, hint_label = self._wrap_field(prop, control)
        if required and not value:
            self._set_inline_hint(hint_label, "必填")

        def on_changed(idx: int) -> None:
            if not (0 <= idx < len(options)):
                return
            selected = str(options[idx].get("value", "") or "")
            if required:
                self._set_inline_hint(hint_label, "" if selected else "必填")
            self.changed.emit(node_id, key, selected)

        control.currentIndexChanged.connect(on_changed)
        return box

    def _build_switch_prop(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        control = Switch(bool(prop.get("value")))
        control.toggled.connect(
            lambda checked, nid=node_id, k=key: self.changed.emit(nid, k, checked))
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        label = QLabel(str(prop.get("label", "") or ""))
        label.setObjectName("FormLabel")
        lay.addWidget(label, 1)
        lay.addWidget(control)
        return row

    def _build_resource_prop(self, node: dict[str, Any], prop: dict[str, Any]) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        is_skill = key == "skill"
        value = str(prop.get("value", "") or "")
        options = _option_dicts(prop.get("options"))

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        label = QLabel(str(prop.get("label", "") or "") + (" *" if prop.get("required") else ""))
        label.setObjectName("FormLabel")
        lay.addWidget(label)

        current_label = QLabel("")
        current_label.setObjectName("SettingLabel")
        current_label.setWordWrap(True)
        lay.addWidget(current_label)
        current_desc = QLabel("")
        current_desc.setObjectName("FormHint")
        current_desc.setWordWrap(True)
        lay.addWidget(current_desc)

        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(6)
        unavailable_tag = Tag("不可用", tone_name="warning")
        badge_row.addWidget(unavailable_tag, 0, Qt.AlignmentFlag.AlignVCenter)
        badge_row.addStretch(1)
        button = SecondaryButton(
            ("选择技能" if not value else "更换技能") if is_skill
            else ("选择工具" if not value else "更换工具"),
            size="sm",
        )
        badge_row.addWidget(button)
        lay.addLayout(badge_row)

        hint = QLabel("")
        hint.setObjectName("FormHint")
        hint.setWordWrap(True)
        hint.setVisible(False)
        lay.addWidget(hint)
        if prop.get("help"):
            help_label = QLabel(str(prop.get("help", "")))
            help_label.setObjectName("FormHint")
            help_label.setWordWrap(True)
            lay.addWidget(help_label)

        def set_display(selected_value: str) -> None:
            choice = _find_option(options, selected_value)
            if not selected_value:
                current_label.setText("未选择技能" if is_skill else "未选择工具")
                current_desc.setText("点击右侧按钮打开可搜索选择器。")
                current_desc.setVisible(True)
                unavailable_tag.setVisible(False)
                button.setText("选择技能" if is_skill else "选择工具")
                self._set_inline_hint(hint, "")
                return
            if choice is None:
                current_label.setText(selected_value)
                current_desc.setText("当前引用的项目不可用，原值已保留。")
                current_desc.setVisible(True)
                unavailable_tag.setVisible(True)
                self._set_inline_hint(
                    hint, "当前引用的项目不可用；保留原值，选择新的才会替换。")
            else:
                current_label.setText(str(choice.get("label", "") or selected_value))
                desc = str(choice.get("description", "") or "")
                current_desc.setText(desc)
                current_desc.setVisible(bool(desc))
                is_unavail = bool(choice.get("unavailable")) or not bool(choice.get("available", True))
                unavailable_tag.setVisible(is_unavail)
                if is_unavail:
                    self._set_inline_hint(
                        hint, "当前引用的项目不可用；保留原值，选择新的才会替换。")
                else:
                    self._set_inline_hint(hint, "")
            button.setText("更换技能" if is_skill else "更换工具")

        set_display(value)
        if prop.get("required") and not value:
            self._set_inline_hint(hint, "必填")

        def choose() -> None:
            available = [
                item for item in options
                if not item.get("unavailable") and item.get("available", True)
            ]
            if not available:
                self._notify(
                    "没有可用的已启用技能，请先在技能中心启用技能或修复绑定工具。"
                    if is_skill else "没有可用的工具。")
                return
            if is_skill:
                picked = ask_choose_skill(
                    self._dialog_parent(), choices=available)
            else:
                picked = ask_choose_tool(
                    self._dialog_parent(), choices=available)
            if not picked or picked == value:
                return
            prop["value"] = picked
            prop["unavailable"] = False
            set_display(picked)
            self.changed.emit(node_id, key, picked)

        button.clicked.connect(choose)
        return box

    def _build_field_ref_prop(
        self,
        node: dict[str, Any],
        prop: dict[str, Any],
    ) -> QWidget:
        key = str(prop.get("key", "") or "")
        node_id = str(node["id"])
        value = str(prop.get("value", "") or "")
        accept_types = list(prop.get("accept_types") or [])
        accepted = [
            item for item in self._refs
            if not accept_types or normalize_field_type(item.get("type")) in accept_types
        ]

        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        label = QLabel(str(prop.get("label", "") or "") + (" *" if prop.get("required") else ""))
        label.setObjectName("FormLabel")
        lay.addWidget(label)

        current_label = QLabel("")
        current_label.setObjectName("SettingLabel")
        current_label.setWordWrap(True)
        lay.addWidget(current_label)
        hint = QLabel("")
        hint.setObjectName("FormHint")
        hint.setWordWrap(True)
        hint.setVisible(False)
        lay.addWidget(hint)
        button = SecondaryButton("选择字段", size="sm")
        lay.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        if prop.get("help"):
            help_label = QLabel(str(prop.get("help", "")))
            help_label.setObjectName("FormHint")
            help_label.setWordWrap(True)
            lay.addWidget(help_label)

        def set_display(current_value: str) -> None:
            if not current_value:
                current_label.setText("未选择列表字段")
                self._set_inline_hint(
                    hint, "必填" if prop.get("required") else "")
                return
            ref = next(
                (item for item in self._refs if item.get("ref") == current_value),
                None,
            )
            if ref is not None:
                current_label.setText(reference_label(ref))
                current_label.setToolTip(str(ref.get("ref", "")))
                self._set_inline_hint(hint, "")
            else:
                current_label.setText(current_value)
                self._set_inline_hint(
                    hint, "当前值不是已识别的列表字段引用；未修改时会保留原值。")

        set_display(value)

        def choose() -> None:
            filtered = [
                item for item in accepted
                if normalize_field_type(item.get("type")) == "list"
            ]
            if not filtered:
                self._notify("没有可用的列表字段，请先连接上游步骤或声明列表输入。")
                return
            picked = ask_choose_field(
                self._dialog_parent(),
                refs=filtered,
                title="选择遍历清单",
                subtitle="只列出列表类型字段。",
                accept_types=["list"],
            )
            if not picked:
                return
            prop["value"] = picked
            set_display(picked)
            self.changed.emit(node_id, key, picked)

        button.clicked.connect(choose)
        return box

    def _build_readonly_block(self, prop: dict[str, Any]) -> QWidget:
        fg, chip_bg = tokens.tone("neutral")
        card = QFrame()
        card.setObjectName("InspectorFieldsCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)
        for line in prop.get("lines", []):
            label = QLabel(str(line))
            label.setObjectName("NodeLibHint")
            label.setWordWrap(True)
            lay.addWidget(label)
        return card

    # -----------------------------------------------------------------
    # 折叠区内容
    # -----------------------------------------------------------------
    def _build_note_block(self, prop: dict[str, Any]) -> QWidget:
        fg, chip_bg = tokens.tone("neutral")
        card = QFrame()
        card.setObjectName("InspectorFieldsCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(7)
        for section in prop.get("sections", []):
            title = QLabel(str(section.get("title", "")))
            title.setFont(tokens.make_font("caption", "semibold"))
            title.setStyleSheet(f"color: {fg};")
            lay.addWidget(title)
            for line in section.get("lines", []):
                text = QLabel(str(line))
                text.setFont(tokens.make_font("small", "regular"))
                text.setWordWrap(True)
                lay.addWidget(text)
            for code in section.get("code", []):
                chip = QLabel(str(code))
                chip.setFont(tokens.make_mono_font("caption"))
                chip.setWordWrap(True)
                chip.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                chip.setStyleSheet(
                    f"background: {chip_bg}; color: {fg};"
                    f"border-radius: 4px; padding: 3px 7px;")
                lay.addWidget(chip)
        return card

    def _build_fields_block(self, prop: dict[str, Any]) -> QWidget:
        type_names = {"string": "字符串", "number": "数字", "bool": "布尔",
                      "boolean": "布尔", "list": "列表"}
        titles = {
            str(item.get("id", "") or ""): str(item.get("title", "") or item.get("id", ""))
            for item in self._nodes
        }
        card = QFrame()
        card.setObjectName("InspectorFieldsCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)
        fields = prop.get("fields", [])
        if not fields:
            empty = QLabel("当前节点及上游没有登记可引用字段。")
            empty.setObjectName("NodeLibHint")
            empty.setWordWrap(True)
            lay.addWidget(empty)
            return card
        for field in fields:
            node_id = str(field.get("node_id", "") or "")
            name = str(field.get("name", "") or "")
            source = titles.get(node_id) or node_id
            path = f"{node_id}.output.{name}" if name else node_id
            tname = type_names.get(str(field.get("type", "")), "类型未知")
            title = QLabel(f"{source} · {name}（{tname}）")
            title.setObjectName("CheckTileTitle")
            title.setWordWrap(True)
            lay.addWidget(title)
            if field.get("desc"):
                desc = QLabel(str(field.get("desc", "")))
                desc.setObjectName("CheckTileDesc")
                desc.setWordWrap(True)
                lay.addWidget(desc)
            ref_label = QLabel("{{" + path + "}}")
            ref_label.setObjectName("NodeLibHint")
            ref_label.setWordWrap(True)
            ref_label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(ref_label)
        return card

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


__all__ = ["NodeInspector"]
