"""工作流 · 条件判断编辑器（句式条件 + 可选手写条件 + 分支目标）。"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...widgets.button import IconButton, LinkButton, SecondaryButton
from ...widgets.inputs import Select, TextInput
from ....infrastructure.providers.specs.workflows import node_type_name
from .editor_support import (
    BOOLEAN_OPERATORS,
    SIMPLE_FIELD_TYPES,
    SimpleConditionError,
    describe_simple_condition,
    generate_simple_condition,
    insert_reference,
    normalize_field_type,
    normalize_number_text,
    operators_for_type,
    parse_simple_condition,
    reference_label,
)
from .pickers import ask_choose_field, top_level_parent
from .template_editor import TemplateEditor


class _NumberSpinBox(QDoubleSpinBox):
    """显示紧凑数字（去掉多余小数零），仍是标准数字控件。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setDecimals(6)
        self.setRange(-1_000_000_000_000.0, 1_000_000_000_000.0)
        self.setSingleStep(1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(90, super().minimumSizeHint().height())

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, super().sizeHint().height())

    def textFromValue(self, value: float) -> str:  # noqa: N802
        try:
            return normalize_number_text(value)
        except SimpleConditionError:
            return "0"


def _default_literal(field_type: str) -> Any:
    normalized = normalize_field_type(field_type)
    if normalized == "number":
        return "0"
    if normalized == "boolean":
        return True
    return ""


def _default_operator(field_type: str) -> Any:
    operators = operators_for_type(field_type)
    return operators[0][1] if operators else ""


def _make_select(items: list[str]) -> Select:
    control = Select(variant="filled")
    control.setSizeAdjustPolicy(
        QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    control.setMinimumContentsLength(8)
    control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    control.addItems([str(item) for item in items])
    return control


class _ConditionRowWidget(QFrame):
    changed = pyqtSignal()
    removeRequested = pyqtSignal()

    def __init__(
        self,
        row: dict[str, Any],
        simple_refs: list[dict[str, Any]],
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._simple_refs = simple_refs
        self._row = dict(row)
        self.setObjectName("InspectorCard")
        self._updating = True

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(6)

        field_row = QHBoxLayout()
        field_row.setContentsMargins(0, 0, 0, 0)
        field_row.setSpacing(6)
        field_row.addWidget(
            QLabel("当"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.field_select = Select(variant="filled")
        self.field_select.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.field_select.setMinimumContentsLength(8)
        self.field_select.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.field_select.addItem("请选择要判断的字段", "")
        for item in simple_refs:
            index = self.field_select.count()
            self.field_select.addItem(reference_label(item), str(item.get("path", "")))
            self.field_select.setItemData(
                index,
                f"{item.get('ref', '')} · {item.get('description', '')}"
                f"（{item.get('type_label', '')}）",
                Qt.ItemDataRole.ToolTipRole,
            )
        self._set_field_from_row()
        self.field_select.currentIndexChanged.connect(self._on_field_changed)
        field_row.addWidget(self.field_select, 1)
        remove_btn = IconButton("trash", size=26, icon_size=13, tooltip="移除条件")
        remove_btn.clicked.connect(self.removeRequested.emit)
        field_row.addWidget(remove_btn)
        lay.addLayout(field_row)

        self.operator_select = Select(variant="filled")
        self.operator_select.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.operator_select.setMinimumContentsLength(6)
        self.operator_select.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._operator_values: list[Any] = []
        self._literal_host = QWidget()
        self._literal_lay = QHBoxLayout(self._literal_host)
        self._literal_lay.setContentsMargins(0, 0, 0, 0)
        self._literal_lay.setSpacing(0)
        self._literal_control: QWidget | None = None
        self._op_row = QHBoxLayout()
        self._op_row.setContentsMargins(0, 0, 0, 0)
        self._op_row.setSpacing(6)
        self._op_row.addWidget(self.operator_select, 0)
        self._op_row.addWidget(self._literal_host, 1)
        lay.addLayout(self._op_row)

        self._rebuild_operator_and_literal()
        self.operator_select.currentIndexChanged.connect(self._on_operator_changed)
        self._updating = False

    # -----------------------------------------------------------------
    def _current_ref(self) -> dict[str, Any] | None:
        path = str(self.field_select.currentData() or "")
        return next(
            (item for item in self._simple_refs if str(item.get("path", "")) == path),
            None,
        )

    def _set_field_from_row(self) -> None:
        target = str(self._row.get("path", "") or "")
        index = self.field_select.findData(target) if target else 0
        if index >= 0:
            self.field_select.setCurrentIndex(index)
        self._sync_row_path()
        self._update_field_tooltip()

    def _sync_row_path(self) -> None:
        ref = self._current_ref()
        if ref is None:
            self._row["path"] = ""
            self._row["type"] = ""
            self._row["op"] = ""
            self._row["value"] = ""
            return
        self._row["path"] = str(ref.get("path", ""))
        self._row["type"] = normalize_field_type(ref.get("type"))

    def _update_field_tooltip(self) -> None:
        ref = self._current_ref()
        if ref is None:
            self.field_select.setToolTip("选择要判断的字段")
            return
        self.field_select.setToolTip(
            f"{ref.get('ref', '')} · {ref.get('description', '')}"
            f"（{ref.get('type_label', '')}）"
        )

    def _rebuild_operator_and_literal(self) -> None:
        ref = self._current_ref()
        if ref is None:
            self.operator_select.blockSignals(True)
            self.operator_select.clear()
            self.operator_select.addItem("选择字段后设置比较方式")
            self.operator_select.setEnabled(False)
            self.operator_select.blockSignals(False)
            self._operator_values = []
            self._set_literal_widget(None)
            return
        self.operator_select.setEnabled(True)
        field_type = normalize_field_type(ref.get("type"))
        operators = operators_for_type(field_type)
        op_value = self._row.get("op")
        if field_type == "boolean":
            desired = bool(self._row.get("value", True))
            labels = [label for label, _ in BOOLEAN_OPERATORS]
            values = [True, False]
            self._operator_values = values
            self.operator_select.set_options(labels)
            self.operator_select.setMinimumWidth(0)
            self.operator_select.setCurrentIndex(0 if desired else 1)
            self._set_literal_widget(None)
            self._row["op"] = "=="
            self._row["value"] = desired
            return

        labels = [label for label, _ in operators]
        values = [value for _, value in operators]
        self._operator_values = values
        self.operator_select.set_options(labels)
        self.operator_select.setMinimumWidth(0)
        try:
            index = values.index(op_value)
        except ValueError:
            index = 0
        self.operator_select.setCurrentIndex(index)
        self._row["op"] = values[index] if values else ""

        if field_type == "number":
            widget = _NumberSpinBox()
            try:
                numeric = float(self._row.get("value", 0) or 0)
            except (TypeError, ValueError):
                numeric = 0.0
            widget.setValue(numeric)
            widget.valueChanged.connect(self._on_literal_changed)
            self._set_literal_widget(widget)
            self._row["value"] = normalize_number_text(numeric)
        else:
            widget = TextInput()
            widget.setPlaceholderText("输入要比较的文字")
            widget.setText(str(self._row.get("value", "") or ""))
            widget.textChanged.connect(self._on_literal_changed)
            self._set_literal_widget(widget)
            self._row["value"] = widget.text()

    def _set_literal_widget(self, widget: QWidget | None) -> None:
        if self._literal_control is not None:
            self._literal_lay.removeWidget(self._literal_control)
            self._literal_control.setParent(None)
            self._literal_control.deleteLater()
            self._literal_control = None
        if widget is not None:
            self._literal_control = widget
            self._literal_lay.addWidget(widget, 1)
            widget.setVisible(True)
        self._literal_host.setVisible(widget is not None)
        self._op_row.setStretch(0, 0 if widget is not None else 1)
        self._op_row.setStretch(1, 1 if widget is not None else 0)

    def _on_field_changed(self, _index: int) -> None:
        if self._updating:
            return
        previous_path = str(self._row.get("path", "") or "")
        previous_type = self._row.get("type")
        self._sync_row_path()
        current_path = str(self._row.get("path", "") or "")
        if not current_path:
            self._updating = True
            self._rebuild_operator_and_literal()
            self._updating = False
            self._update_field_tooltip()
            self.changed.emit()
            return
        new_type = normalize_field_type(self._row.get("type"))
        if new_type != previous_type or current_path != previous_path:
            self._row["op"] = _default_operator(new_type)
            self._row["value"] = _default_literal(new_type)
        self._updating = True
        self._rebuild_operator_and_literal()
        self._updating = False
        self._update_field_tooltip()
        self.changed.emit()

    def _on_operator_changed(self, index: int) -> None:
        if self._updating or index < 0 or index >= len(self._operator_values):
            return
        ref = self._current_ref()
        field_type = normalize_field_type(ref.get("type") if ref else "")
        if field_type == "boolean":
            self._row["op"] = "=="
            self._row["value"] = bool(self._operator_values[index])
        else:
            self._row["op"] = str(self._operator_values[index])
        self.changed.emit()

    def _on_literal_changed(self, *args: Any) -> None:
        if self._updating:
            return
        if isinstance(self._literal_control, _NumberSpinBox):
            self._row["value"] = normalize_number_text(args[0])
        elif isinstance(self._literal_control, TextInput):
            self._row["value"] = self._literal_control.text()
        self.changed.emit()

    def data(self) -> dict[str, Any]:
        return dict(self._row)


class ConditionEditor(QWidget):
    """条件判断节点的可视化编辑区。"""

    expressionChanged = pyqtSignal(str)
    branchTargetRequested = pyqtSignal(str, str)  # label, target node id

    def __init__(
        self,
        node: dict[str, Any],
        prop: dict[str, Any],
        *,
        refs: list[dict[str, Any]],
        nodes: list[dict[str, Any]] | None = None,
        edges: list[dict[str, str]] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._node_id = str(node.get("id", "") or "")
        self._refs = [dict(item) for item in refs]
        self._simple_refs = [
            item for item in self._refs
            if normalize_field_type(item.get("type")) in SIMPLE_FIELD_TYPES
        ]
        self._nodes = [dict(item) for item in (nodes or [])]
        self._edges = [dict(item) for item in (edges or [])]
        self._current_expression = str(prop.get("value", "") or "")
        self._condition_mode = "all"
        self._rows: list[dict[str, Any]] = []
        self._updating = False

        parsed = parse_simple_condition(self._current_expression, self._refs)
        if parsed is not None:
            self._mode = "simple"
            self._condition_mode = str(parsed.get("mode", "all") or "all")
            self._rows = [dict(row) for row in parsed.get("rows", [])]
        else:
            self._mode = "advanced"
        if self._mode == "simple" and not self._rows and self._simple_refs:
            self._rows = [self._draft_row()]

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self._simple_body = QWidget()
        simple_lay = QVBoxLayout(self._simple_body)
        simple_lay.setContentsMargins(0, 0, 0, 0)
        simple_lay.setSpacing(8)

        self._simple_hint = QLabel("")
        self._simple_hint.setObjectName("FormHint")
        self._simple_hint.setWordWrap(True)
        self._simple_hint.setVisible(False)
        simple_lay.addWidget(self._simple_hint)

        self._connector_row = QWidget()
        connector_lay = QHBoxLayout(self._connector_row)
        connector_lay.setContentsMargins(0, 0, 0, 0)
        connector_lay.setSpacing(8)
        connector_label = QLabel("条件之间")
        connector_label.setObjectName("FormLabel")
        connector_lay.addWidget(connector_label)
        self.connector_select = _make_select(
            ["全部条件都成立", "任意一个条件成立"])
        self.connector_select.setCurrentIndex(0 if self._condition_mode == "all" else 1)
        self.connector_select.currentIndexChanged.connect(self._on_connector_changed)
        connector_lay.addWidget(self.connector_select, 1)
        simple_lay.addWidget(self._connector_row)

        self._rows_host = QWidget()
        self._rows_lay = QVBoxLayout(self._rows_host)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(7)
        simple_lay.addWidget(self._rows_host)

        self.add_row_btn = SecondaryButton("添加条件", icon="plus", size="sm")
        self.add_row_btn.clicked.connect(self._on_add_row)
        simple_lay.addWidget(self.add_row_btn, 0, Qt.AlignmentFlag.AlignLeft)

        self._scope_note = QLabel(self._scope_note_text())
        self._scope_note.setObjectName("FormHint")
        self._scope_note.setWordWrap(True)
        self._scope_note.setVisible(bool(self._scope_note.text()))
        simple_lay.addWidget(self._scope_note)

        self._preview_label = QLabel("")
        self._preview_label.setObjectName("ConditionPreview")
        self._preview_label.setWordWrap(True)
        self._preview_label.setProperty("ready", "false")
        simple_lay.addWidget(self._preview_label)
        lay.addWidget(self._simple_body)

        self._advanced_body = QWidget()
        advanced_lay = QVBoxLayout(self._advanced_body)
        advanced_lay.setContentsMargins(0, 0, 0, 0)
        advanced_lay.setSpacing(6)
        advanced_top = QHBoxLayout()
        advanced_top.setContentsMargins(0, 0, 0, 0)
        advanced_top.setSpacing(8)
        self._advanced_hint = QLabel(
            "可直接手写判断条件。")
        self._advanced_hint.setObjectName("FormHint")
        self._advanced_hint.setWordWrap(True)
        advanced_top.addWidget(self._advanced_hint, 1)
        self.back_to_simple_btn = LinkButton("返回句式编辑", icon="chevron-left")
        self.back_to_simple_btn.setToolTip("回到句子式条件编辑")
        self.back_to_simple_btn.clicked.connect(
            lambda: self._on_mode_changed("simple"))
        advanced_top.addWidget(
            self.back_to_simple_btn, 0, Qt.AlignmentFlag.AlignTop)
        advanced_lay.addLayout(advanced_top)

        self.advanced_input = TemplateEditor(
            refs=self._refs,
            placeholder="输入判断条件；可用下方按钮插入字段标签",
            height=96,
        )
        self.advanced_input.setPlainText(self._current_expression)
        self.advanced_input.textChanged.connect(self._on_advanced_changed)
        advanced_lay.addWidget(self.advanced_input)
        insert_row = QHBoxLayout()
        insert_row.setContentsMargins(0, 0, 0, 0)
        insert_row.addStretch(1)
        self.insert_btn = SecondaryButton("插入字段", icon="plus", size="sm")
        self.insert_btn.setToolTip("选择字段并插入到当前条件表达式中")
        self.insert_btn.clicked.connect(self._insert_data_clicked)
        insert_row.addWidget(self.insert_btn)
        advanced_lay.addLayout(insert_row)

        self._syntax_help = QLabel(
            "比较：== != > >= < <=　组合：&&（并且） ||（或者） !（不是） ( )\n"
            '文本加引号（如 "example.com"），数字直接写，布尔写 true / false；'
            "不支持加减乘除、函数、正则或字符串拼接。")
        self._syntax_help.setObjectName("FormHint")
        self._syntax_help.setWordWrap(True)
        advanced_lay.addWidget(self._syntax_help)
        lay.addWidget(self._advanced_body)

        self._branch_widget = self._build_branch_widget()
        lay.addWidget(self._branch_widget)

        self.advanced_link = LinkButton("高级：直接写条件", icon="code")
        self.advanced_link.setToolTip(
            "普通判断不需要打开；仅用于句式条件无法表达的手写表达式")
        self.advanced_link.clicked.connect(
            lambda: self._on_mode_changed("advanced"))
        lay.addWidget(self.advanced_link, 0, Qt.AlignmentFlag.AlignLeft)

        if self._mode == "advanced":
            self._advanced_hint.setText(
                "当前为手写条件，已保留原内容。")

        self._rebuild_rows()
        self._apply_mode_visibility()

    # -----------------------------------------------------------------
    # 模式切换
    # -----------------------------------------------------------------
    def mode(self) -> str:
        return self._mode

    def expression(self) -> str:
        return self._current_expression

    def _dialog_parent(self) -> QWidget | None:
        return top_level_parent(self)

    def _apply_mode_visibility(self) -> None:
        is_simple = self._mode == "simple"
        self._simple_body.setVisible(is_simple)
        self._advanced_body.setVisible(not is_simple)
        self.advanced_link.setVisible(is_simple)

    def _on_mode_changed(self, mode: str) -> None:
        if mode == "advanced":
            if self._mode == "advanced":
                return
            self._mode = "advanced"
            self.advanced_input.blockSignals(True)
            self.advanced_input.setPlainText(self._current_expression)
            self.advanced_input.blockSignals(False)
            self._advanced_hint.setText(
                "可直接手写判断条件。")
            self._apply_mode_visibility()
            return

        candidate = self.advanced_input.toPlainText()
        parsed = parse_simple_condition(candidate, self._refs)
        if parsed is None:
            self._mode = "advanced"
            self._advanced_hint.setText(
                "当前表达式包含高级写法，不能用简单表单表示；已保留原表达式。")
            self._apply_mode_visibility()
            return
        self._current_expression = candidate
        self._condition_mode = str(parsed.get("mode", "all") or "all")
        self._rows = [dict(row) for row in parsed.get("rows", [])]
        self._mode = "simple"
        if not self._rows and self._simple_refs:
            self._rows = [self._draft_row()]
        self.connector_select.blockSignals(True)
        self.connector_select.setCurrentIndex(0 if self._condition_mode == "all" else 1)
        self.connector_select.blockSignals(False)
        self._rebuild_rows()
        self._apply_mode_visibility()

    # -----------------------------------------------------------------
    # 简单条件
    # -----------------------------------------------------------------
    @staticmethod
    def _draft_row() -> dict[str, Any]:
        return {"path": "", "type": "", "op": "", "value": ""}

    def _scope_note_text(self) -> str:
        if not self._simple_refs:
            return ""
        excluded = {
            normalize_field_type(item.get("type"))
            for item in self._refs
        } - set(SIMPLE_FIELD_TYPES)
        if not excluded:
            return ""
        if "list" in excluded and "unknown" in excluded:
            return "列表和类型未知字段暂不在简单选项中。"
        if "list" in excluded:
            return "列表字段暂不在简单选项中；可改用对应节点的数量字段。"
        return "类型未知字段暂不在简单选项中。"

    def _set_simple_hint(self, text: str) -> None:
        self._simple_hint.setText(text)
        self._simple_hint.setVisible(bool(text))

    def _rebuild_rows(self) -> None:
        while self._rows_lay.count():
            item = self._rows_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._updating = True
        for index, row in enumerate(self._rows):
            widget = _ConditionRowWidget(row, self._simple_refs, self._rows_host)
            widget.changed.connect(
                lambda idx=index, w=widget: self._on_row_changed(idx, w))
            widget.removeRequested.connect(lambda idx=index: self._on_remove_row(idx))
            self._rows_lay.addWidget(widget)
        self._updating = False

        self._connector_row.setVisible(len(self._rows) > 1)
        self.add_row_btn.setText(
            "再添加一个条件" if self._rows else "添加条件")
        if not self._simple_refs:
            self.add_row_btn.setEnabled(False)
        else:
            self.add_row_btn.setEnabled(True)
        self._set_simple_hint(self._base_simple_hint())
        self._update_preview()

    def _base_simple_hint(self) -> str:
        if not self._simple_refs:
            return "还没有可用于句式判断的字段（文本、数字或布尔），请先连接上游节点。"
        return ""

    def _update_preview(self) -> None:
        if self._mode != "simple":
            return
        if not self._simple_refs:
            text = "连接上游节点后，可以直接在这里点选字段和比较方式。"
            ready = False
        elif not self._rows or any(
            not str(row.get("path", "") or "").strip() for row in self._rows
        ):
            text = "选好字段和比较值后，这里会用一句话说明判断条件。"
            ready = False
        else:
            described = describe_simple_condition(
                self._rows, self._refs, self._condition_mode)
            text = described or "填好条件后，这里会显示判断说明。"
            ready = bool(described)
        self._preview_label.setText(text)
        state = "true" if ready else "false"
        if self._preview_label.property("ready") != state:
            self._preview_label.setProperty("ready", state)
            self._preview_label.style().unpolish(self._preview_label)
            self._preview_label.style().polish(self._preview_label)

    def _on_connector_changed(self, index: int) -> None:
        if self._updating:
            return
        self._condition_mode = "any" if index == 1 else "all"
        self._emit_simple_expression()

    def _on_add_row(self) -> None:
        if not self._simple_refs:
            self._set_simple_hint(
                "还没有可用于句式判断的字段（文本、数字或布尔），请先连接上游节点。")
            return
        self._rows.append(self._draft_row())
        self._rebuild_rows()
        self._emit_simple_expression()

    def _on_row_changed(self, index: int, widget: _ConditionRowWidget) -> None:
        if self._updating or not (0 <= index < len(self._rows)):
            return
        self._rows[index] = widget.data()
        self._emit_simple_expression()

    def _on_remove_row(self, index: int) -> None:
        if not (0 <= index < len(self._rows)):
            return
        self._rows.pop(index)
        self._rebuild_rows()
        self._emit_simple_expression()

    def _emit_simple_expression(self) -> None:
        incomplete = (
            not self._rows
            or any(
                not str(row.get("path", "") or "").strip()
                for row in self._rows
            )
        )
        if incomplete:
            self._set_simple_hint(self._base_simple_hint())
            self._set_expression_value("")
            self._update_preview()
            return
        try:
            expression = generate_simple_condition(self._rows, self._condition_mode)
        except SimpleConditionError as exc:
            self._set_simple_hint(str(exc))
            self._update_preview()
            return
        self._set_simple_hint(self._base_simple_hint())
        self._set_expression_value(expression)
        self._update_preview()

    def _set_expression_value(self, expression: str) -> None:
        changed = expression != self._current_expression
        self._current_expression = expression
        self.advanced_input.blockSignals(True)
        self.advanced_input.setPlainText(expression)
        self.advanced_input.blockSignals(False)
        if changed:
            self.expressionChanged.emit(expression)

    # -----------------------------------------------------------------
    # 手写条件
    # -----------------------------------------------------------------
    def _on_advanced_changed(self) -> None:
        text = self.advanced_input.toPlainText()
        self._current_expression = text
        self.expressionChanged.emit(text)

    def _insert_data_clicked(self) -> None:
        reference = ask_choose_field(
            self._dialog_parent(),
            refs=self._refs,
            title="插入字段",
            subtitle="选择要放进条件中的字段，插入到当前光标位置。",
        )
        if reference:
            insert_reference(self.advanced_input, reference)

    # -----------------------------------------------------------------
    # 分支目标（句式条件与手写条件共用）
    # -----------------------------------------------------------------
    def _build_branch_widget(self) -> QWidget:
        box = QFrame()
        box.setObjectName("InspectorCard")
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 9, 10, 9)
        lay.setSpacing(7)
        heading = QLabel("分支目标")
        heading.setObjectName("NodeLibGroup")
        lay.addWidget(heading)
        self._branch_hint = QLabel("")
        self._branch_hint.setObjectName("FormHint")
        self._branch_hint.setWordWrap(True)
        lay.addWidget(self._branch_hint)

        state = self._branch_state()
        self._branch_abnormal = bool(state["abnormal"])
        self._branch_legacy = str(state.get("legacy_gate", "") or "")
        self._branch_yes_current = str(state.get("yes", "") or "")
        self._branch_no_current = str(state.get("no", "") or "")

        self._target_ids: list[str] = [""]
        target_labels: list[str] = ["未设置"]
        title_counts: dict[str, int] = {}
        for item in self._nodes:
            title = str(item.get("title", "") or item.get("id", "") or "")
            title_counts[title] = title_counts.get(title, 0) + 1
        for item in self._nodes:
            node_id = str(item.get("id", "") or "")
            if not node_id or node_id == self._node_id:
                continue
            title = str(item.get("title", "") or node_id)
            label = f"{title}（{node_type_name(str(item.get('type', '')))}）"
            if title_counts.get(title, 0) > 1:
                label = f"{label} · {node_id}"
            self._target_ids.append(node_id)
            target_labels.append(label)

        self.yes_select = _make_select(target_labels)
        self.no_select = _make_select(target_labels)
        self._branch_yes_select = self.yes_select
        self._branch_no_select = self.no_select
        self._branch_convert_btn: SecondaryButton | None = None

        target_empty = len(self._target_ids) <= 1
        if self._branch_abnormal:
            self._branch_hint.setText(
                "当前条件连线无法用简单分支表示（存在多条无标注、异常边或目标节点已不存在）。"
                "请使用高级模式或在画布上整理连线。")
            self.yes_select.setEnabled(False)
            self.no_select.setEnabled(False)
        elif target_empty:
            self._branch_hint.setText("画布上还没有其他节点可作为分支目标；先添加节点再连线。")
            self.yes_select.setEnabled(False)
            self.no_select.setEnabled(False)
        else:
            yes_index = self._target_ids.index(self._branch_yes_current) \
                if self._branch_yes_current in self._target_ids else 0
            no_index = self._target_ids.index(self._branch_no_current) \
                if self._branch_no_current in self._target_ids else 0
            self.yes_select.setCurrentIndex(yes_index)
            self.no_select.setCurrentIndex(no_index)
            self.yes_select.currentIndexChanged.connect(
                lambda idx: self._on_target_changed("是", idx))
            self.no_select.currentIndexChanged.connect(
                lambda idx: self._on_target_changed("否", idx))
            if self._branch_legacy:
                self.no_select.setEnabled(False)
                self._branch_hint.setText(
                    "当前是旧式单线（成立才继续）。修改「成立时执行」或点「转为显式分支」"
                    "后，会保存为显式「是」连线。")
                self._branch_convert_btn = SecondaryButton(
                    "转为显式分支", size="sm")
                self._branch_convert_btn.clicked.connect(self._convert_legacy_branch)
            elif not self._branch_yes_current and not self._branch_no_current:
                self._branch_hint.setText("选择成立 / 不成立时分别执行的节点；留空表示不连这条分支。")
            else:
                self._branch_hint.setText("修改目标会替换对应分支的「是」/「否」连线。")

        yes_row = self._field_row("成立时执行", self.yes_select)
        no_row = self._field_row("不成立时执行", self.no_select)
        if self._branch_abnormal or target_empty:
            yes_row.setVisible(False)
            no_row.setVisible(False)
        lay.addWidget(yes_row)
        lay.addWidget(no_row)
        if self._branch_convert_btn is not None:
            lay.addWidget(self._branch_convert_btn, 0, Qt.AlignmentFlag.AlignLeft)
        return box

    @staticmethod
    def _field_row(label_text: str, control: QWidget) -> QWidget:
        row = QWidget()
        lay = QVBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        label = QLabel(label_text)
        label.setObjectName("FormLabel")
        lay.addWidget(label)
        lay.addWidget(control)
        return row

    def _branch_state(self) -> dict[str, Any]:
        outs = [edge for edge in self._edges if edge.get("from") == self._node_id]
        known_ids = {str(item.get("id", "") or "") for item in self._nodes}
        labeled_yes = [e for e in outs if e.get("label") == "是"]
        labeled_no = [e for e in outs if e.get("label") == "否"]
        unlabeled = [e for e in outs if not e.get("label")]
        other = [e for e in outs if e.get("label") not in ("", "是", "否")]
        targets_valid = all(str(e.get("to", "")) in known_ids for e in outs)
        abnormal = bool(
            other
            or len(unlabeled) > 1
            or (unlabeled and (labeled_yes or labeled_no))
            or len(labeled_yes) > 1
            or len(labeled_no) > 1
            or len(outs) > 2
            or not targets_valid
        )
        legacy_gate = (
            str(unlabeled[0].get("to", "") or "")
            if not abnormal and len(unlabeled) == 1 else ""
        )
        yes_target = (
            str(labeled_yes[0].get("to", "") or "") if len(labeled_yes) == 1
            else legacy_gate
        )
        no_target = str(labeled_no[0].get("to", "") or "") if len(labeled_no) == 1 else ""
        return {
            "abnormal": abnormal,
            "legacy_gate": legacy_gate,
            "yes": yes_target,
            "no": no_target,
        }

    def _on_target_changed(self, label: str, index: int) -> None:
        if self._updating or self._branch_abnormal:
            return
        if index < 0 or index >= len(self._target_ids):
            return
        target_id = self._target_ids[index]
        current = self._branch_yes_current if label == "是" else self._branch_no_current
        if target_id == current and not (label == "是" and self._branch_legacy):
            return
        self.branchTargetRequested.emit(label, target_id)

    def _convert_legacy_branch(self) -> None:
        if self._branch_legacy:
            self.branchTargetRequested.emit("是", self._branch_legacy)
