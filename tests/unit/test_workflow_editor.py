"""工作流编辑器（节点库、稳定字段键、条件/分支、请求头、字段插入）单测。"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QTextCursor  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QWidget,
)

from app.infrastructure.providers.specs import workflows as wf_spec  # noqa: E402
from app.services import services  # noqa: E402
from app.services.skill import SkillService  # noqa: E402
from app.services.workflow import build_definition  # noqa: E402
from app.ui.pages.workflow import condition_editor as condition_mod  # noqa: E402
from app.ui.pages.workflow import inspector as inspector_mod  # noqa: E402
from app.ui.pages.workflow import node_library as node_library_mod  # noqa: E402
from app.ui.pages.workflow.canvas import WorkflowCanvas  # noqa: E402
from app.ui.pages.workflow.condition_editor import ConditionEditor  # noqa: E402
from app.ui.pages.workflow.design_view import WorkflowDesignView  # noqa: E402
from app.ui.pages.workflow.editor_support import (  # noqa: E402
    build_ref_catalog,
    generate_simple_condition,
    headers_are_flat_object,
    insert_reference,
    is_sensitive_header,
    normalize_field_type,
    parse_headers,
    parse_simple_condition,
    ref_picker_choices,
    serialize_headers,
)
from app.ui.pages.workflow.inspector import (  # noqa: E402
    NodeInspector,
    _HeadersEditor,
    _TransformEditor,
)
from app.ui.pages.workflow.node_library import NodeLibrary  # noqa: E402
from app.ui.pages.workflow.pickers import ChoicePickerDialog  # noqa: E402
from app.ui.pages.workflow.template_editor import TemplateEditor  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _Window:
    def __init__(self) -> None:
        self.toasts: list[str] = []

    def show_toast(self, text: str) -> None:
        self.toasts.append(str(text))


def _schema_refs() -> list[dict]:
    return build_ref_catalog(
        input_schema=[
            {"name": "host", "type": "string", "description": "目标主机"},
            {"name": "limit", "type": "number", "description": "数量上限"},
            {"name": "enabled", "type": "boolean", "description": "是否启用"},
            {"name": "ports", "type": "string_list", "description": "端口列表"},
        ],
        inputs_declared=True,
        output_fields=[
            {"node_id": "n2", "name": "count", "type": "number", "desc": "开放端口数"},
            {"node_id": "n2", "name": "ok", "type": "bool", "desc": "是否成功"},
            {"node_id": "n2", "name": "ports", "type": "list", "desc": "端口清单"},
            {"node_id": "n2", "name": "raw", "type": "", "desc": "未登记类型"},
        ],
        nodes=[{"id": "n2", "title": "端口扫描", "type": "tool"}],
    )


class NodeLibraryTest(unittest.TestCase):
    def test_groups_and_skill_display_name(self) -> None:
        lib = NodeLibrary(None)
        self.assertEqual(
            [(group, types) for group, types in wf_spec.NODE_CATEGORIES],
            [
                ("流程控制", ["start", "condition", "loop", "end"]),
                ("执行与集成", ["tool", "skill", "http"]),
                ("数据处理", ["transform"]),
            ],
        )
        self.assertEqual(wf_spec.NODE_TYPES["skill"]["name"], "技能")
        group_labels = [
            container.findChild(QLabel, "NodeLibGroup").text()
            for container, _types in lib._group_widgets
        ]
        self.assertEqual(group_labels, ["流程控制", "执行与集成", "数据处理"])
        self.assertIn("并行", " ".join(
            label.text() for label in lib.findChildren(QLabel)))
        lib.deleteLater()

    def test_search_by_name_purpose_and_alias_with_empty_state(self) -> None:
        lib = NodeLibrary(None)
        lib.search_box.set_text("判断")
        self.assertEqual(lib.visible_node_types(), ["condition"])
        lib.search_box.set_text("扫描")
        self.assertIn("tool", lib.visible_node_types())
        lib.search_box.set_text("if")
        self.assertEqual(lib.visible_node_types(), ["condition"])
        lib.search_box.set_text("HTTP")
        self.assertEqual(lib.visible_node_types(), ["http"])
        lib.search_box.set_text("完全不存在的关键词")
        self.assertEqual(lib.visible_node_types(), [])
        self.assertFalse(lib._empty.isHidden(), "无匹配时必须显示空状态")
        lib.search_box.set_text("")
        self.assertEqual(len(lib.visible_node_types()), 8)
        self.assertTrue(lib._empty.isHidden())
        lib.deleteLater()

    def test_tool_picker_emits_initial_config_and_canvas_keeps_it(self) -> None:
        win = _Window()
        lib = NodeLibrary(win)
        picked: list[tuple[str, object]] = []
        lib.nodePicked.connect(lambda t, c: picked.append((t, c)))
        with mock.patch.object(node_library_mod, "ask_choose_tool",
                               return_value="内置 portscan"):
            lib._on_item_activated("tool")
        self.assertEqual(picked, [("tool", {"tool": "内置 portscan"})])

        canvas = WorkflowCanvas(win)
        canvas.add_node(picked[0][0], initial_config=picked[0][1])
        node = canvas._nodes[0]
        self.assertEqual(node["config"]["tool"], "内置 portscan")
        tool_prop = next(p for p in node["props"] if p["key"] == "tool")
        self.assertEqual(tool_prop["value"], "内置 portscan")
        self.assertFalse(tool_prop["unavailable"])
        canvas.deleteLater()
        lib.deleteLater()

    def test_skill_picker_and_empty_skills_never_create_fake_node(self) -> None:
        win = _Window()
        lib = NodeLibrary(win)
        picked: list[tuple[str, object]] = []
        lib.nodePicked.connect(lambda t, c: picked.append((t, c)))
        choices = [{"value": "sk-1", "label": "端口探测",
                    "description": "绑定能力：端口", "available": True}]
        with mock.patch.object(node_library_mod, "_skill_choices", return_value=choices), \
                mock.patch.object(node_library_mod, "ask_choose_skill",
                                  return_value="sk-1"):
            lib._on_item_activated("skill")
        self.assertEqual(picked, [("skill", {"skill": "sk-1"})])

        picked.clear()
        with mock.patch.object(node_library_mod, "_skill_choices", return_value=[]):
            lib._on_item_activated("skill")
        self.assertEqual(picked, [])
        self.assertTrue(any("已启用技能" in text for text in win.toasts))
        lib.deleteLater()

    def test_tool_picker_groups_by_existing_capability_kind(self) -> None:
        choices = wf_spec.tool_choices()
        self.assertTrue(any(item["group"] == "端口扫描" for item in choices))
        dialog = ChoicePickerDialog(None, title="选择工具", choices=choices)
        groups = [container.findChild(QLabel, "NodeLibGroup").text()
                  for container, _rows in dialog._group_widgets]
        self.assertIn("端口扫描", groups)
        self.assertFalse(dialog.submit_button().isEnabled())
        dialog.select_value("内置 portscan")
        self.assertTrue(dialog.submit_button().isEnabled())
        self.assertEqual(dialog.selected_value(), "内置 portscan")
        dialog.deleteLater()


class StableKeyInspectorTest(unittest.TestCase):
    def _tool_node(self, config: dict | None = None) -> dict:
        cfg = dict(config or {"tool": "内置 portscan"})
        return {
            "id": "n1", "type": "tool", "title": "扫描",
            "config": cfg,
            "props": wf_spec.node_props("tool", title="扫描", config=cfg),
        }

    def test_changed_signal_uses_stable_keys_not_labels(self) -> None:
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        node = self._tool_node()
        insp.show_node(node)
        insp.title_input.setText("新标题")
        self.assertEqual(changes[-1], ("n1", "title", "新标题"))
        self.assertEqual(insp.title_input.text(), "新标题")
        # 必填/空值不会在构造期误发 changed
        self.assertEqual(len(changes), 1)
        insp.deleteLater()

    def test_switch_kind_renders_and_emits_bool(self) -> None:
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        insp.show_node({
            "id": "n1", "type": "tool", "title": "工具", "config": {},
            "props": [{"key": "flag", "label": "开关", "kind": "switch",
                       "value": False, "section": "main"}],
        })
        switch = insp.findChild(inspector_mod.Switch)
        self.assertIsNotNone(switch)
        switch.setChecked(True)
        self.assertEqual(changes, [("n1", "flag", True)])
        insp.deleteLater()

    def test_sections_default_collapsed_and_title_in_header(self) -> None:
        cfg = {"expression": "{{input.host}} != \"\"", "join_strategy": "last"}
        props = wf_spec.node_props("condition", title="条件判断", config=cfg)
        props.append(wf_spec.make_join_strategy_prop(cfg))
        props.append({
            "key": "output_fields", "label": "可引用结果", "kind": "fields",
            "section": "fields", "fields": [
                {"node_id": "n2", "name": "count", "type": "number", "desc": "数量"},
            ],
        })
        insp = NodeInspector(None)
        insp.show_node(
            {"id": "n3", "type": "condition", "title": "条件判断",
             "props": props, "config": cfg},
            nodes=[{"id": "n2", "title": "端口扫描", "type": "tool"}],
            input_schema=[{"name": "host", "type": "string"}],
            inputs_declared=True,
        )
        self.assertIsNotNone(insp.advanced_section)
        self.assertFalse(insp.advanced_section.is_expanded())
        self.assertFalse(insp.usage_section.is_expanded())
        self.assertFalse(insp.results_section.is_expanded())
        self.assertIsNotNone(insp.title_input)
        labels = [label.text() for label in insp.findChildren(QLabel)]
        self.assertNotIn("节点类型", labels)
        insp.advanced_section.set_expanded(True)
        self.assertTrue(insp.advanced_section.is_expanded())
        insp.deleteLater()

    def test_delete_button_emits_existing_delete_request(self) -> None:
        insp = NodeInspector(None)
        deleted: list[str] = []
        insp.deleteRequested.connect(deleted.append)
        insp.show_node(self._tool_node())
        button = next(b for b in insp.findChildren(QPushButton)
                      if b.text() == "删除节点")
        button.click()
        self.assertEqual(deleted, ["n1"])
        insp.deleteLater()

    def test_unavailable_tool_is_preserved_not_auto_replaced(self) -> None:
        cfg = {"tool": "内置 gone"}
        node = {
            "id": "n1", "type": "tool", "title": "旧工具", "config": cfg,
            "props": wf_spec.node_props("tool", title="旧工具", config=cfg),
        }
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        insp.show_node(node)
        labels = [label.text() for label in insp.findChildren(QLabel)]
        self.assertIn("内置 gone", labels)
        self.assertIn("不可用", labels)
        self.assertEqual(changes, [], "构造/展示不能自动替换不可用引用")

        with mock.patch.object(inspector_mod, "ask_choose_tool",
                               return_value="内置 subdomain"):
            button = next(b for b in insp.findChildren(QPushButton)
                          if b.text() == "更换工具")
            button.click()
        self.assertEqual(changes, [("n1", "tool", "内置 subdomain")])
        insp.deleteLater()

    def test_save_and_run_signals_still_exist(self) -> None:
        canvas = WorkflowCanvas(_Window())
        events: list[str] = []
        canvas.runRequested.connect(lambda: events.append("run"))
        canvas.dryRunRequested.connect(lambda: events.append("dry"))
        buttons = {b.text(): b for b in canvas.findChildren(QPushButton)}
        for name in ("保存", "试运行", "运行"):
            self.assertIn(name, buttons)
        buttons["试运行"].click()
        buttons["运行"].click()
        self.assertEqual(events, ["dry", "run"])
        canvas.deleteLater()


class FieldInsertionTest(unittest.TestCase):
    def test_ref_catalog_types_and_unknown_label(self) -> None:
        refs = _schema_refs()
        by_ref = {item["ref"]: item for item in refs}
        self.assertEqual(by_ref["{{input.host}}"]["type"], "string")
        self.assertEqual(by_ref["{{input.limit}}"]["type"], "number")
        self.assertEqual(by_ref["{{input.enabled}}"]["type"], "boolean")
        self.assertEqual(by_ref["{{input.ports}}"]["type"], "list")
        self.assertEqual(by_ref["{{n2.output.count}}"]["type"], "number")
        self.assertEqual(by_ref["{{n2.output.ok}}"]["type"], "boolean")
        self.assertEqual(by_ref["{{n2.output.raw}}"]["type"], "unknown")
        self.assertEqual(by_ref["{{n2.output.raw}}"]["type_label"], "类型未知")
        self.assertEqual(by_ref["{{n2.output.count}}"]["source"], "端口扫描")

    def test_legacy_inputs_only_when_not_declared(self) -> None:
        declared = build_ref_catalog(input_schema=[], inputs_declared=True)
        self.assertEqual(declared, [])
        legacy = build_ref_catalog(input_schema=[], inputs_declared=False)
        self.assertEqual(
            [item["path"] for item in legacy],
            ["input.target", "input.ports"],
        )

    def test_picker_choices_show_source_type_desc_and_path(self) -> None:
        choices = ref_picker_choices(_schema_refs())
        unknown = next(c for c in choices if c["value"] == "{{n2.output.raw}}")
        self.assertEqual(unknown["group"], "端口扫描")
        self.assertEqual(unknown["label"], "raw")
        self.assertEqual(unknown["badge"], "类型未知")
        self.assertEqual(unknown["description"], "未登记类型")
        self.assertEqual(unknown["meta"], "{{n2.output.raw}}")
        dialog = ChoicePickerDialog(None, title="插入数据", choices=choices)
        dialog.search_input.set_text("类型未知")
        visible_rows = [
            row for row, _choice in dialog._rows if not row.isHidden()
        ]
        self.assertEqual(len(visible_rows), 1)
        dialog.deleteLater()

    def test_insert_at_cursor_replaces_only_selection(self) -> None:
        line = QLineEdit()
        line.setText("hello world")
        line.setCursorPosition(5)
        line.deselect()
        insert_reference(line, "{{input.host}}")
        self.assertEqual(line.text(), "hello{{input.host}} world")
        line.setText("hello world")
        line.setSelection(0, 5)
        insert_reference(line, "{{input.host}}")
        self.assertEqual(line.text(), "{{input.host}} world")

        plain = QPlainTextEdit()
        plain.setPlainText("abc def")
        cursor = plain.textCursor()
        cursor.setPosition(3)
        plain.setTextCursor(cursor)
        insert_reference(plain, "{{input.host}}")
        self.assertEqual(plain.toPlainText(), "abc{{input.host}} def")

        plain.setPlainText("abc def")
        cursor = plain.textCursor()
        cursor.setPosition(4)
        cursor.setPosition(7, QTextCursor.MoveMode.KeepAnchor)
        plain.setTextCursor(cursor)
        insert_reference(plain, "{{n2.output.count}}")
        self.assertEqual(plain.toPlainText(), "abc {{n2.output.count}}")

    def test_inspector_insert_button_inserts_into_target_not_placeholder(self) -> None:
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        cfg = {"tool": "内置 portscan", "target": "old", "ports": ""}
        node = {
            "id": "n1", "type": "tool", "title": "扫描", "config": cfg,
            "props": wf_spec.node_props("tool", title="扫描", config=cfg),
        }
        insp.show_node(
            node,
            input_schema=[{"name": "host", "type": "string"}],
            inputs_declared=True,
        )
        with mock.patch.object(inspector_mod, "ask_choose_field",
                               return_value="{{input.host}}"):
            buttons = [b for b in insp.findChildren(QPushButton)
                       if b.text() == "插入变量"]
            buttons[0].click()
        self.assertEqual(changes[-1][1], "target")
        self.assertIn("{{input.host}}", str(changes[-1][2]))
        self.assertIn("old", str(changes[-1][2]))
        editors = insp.findChildren(TemplateEditor)
        self.assertTrue(editors)
        self.assertTrue(all("{{" not in editor.display_text() for editor in editors))
        insp.deleteLater()


class VariableTemplateEditorTest(unittest.TestCase):
    def test_template_shows_readable_labels_but_keeps_canonical_text(self) -> None:
        host = QWidget()
        host.resize(420, 160)
        host.show()
        _APP.processEvents()
        self.addCleanup(host.close)
        self.addCleanup(host.deleteLater)
        editor = TemplateEditor(refs=_schema_refs(), height=36, single_line=True)
        editor.setParent(host)
        editor.setGeometry(10, 10, 360, 36)
        editor.show()
        _APP.processEvents()

        changes: list[str] = []
        editor.textChanged.connect(lambda: changes.append(editor.toPlainText()))
        editor.setPlainText("http://{{input.host}}/api")
        self.assertEqual(editor.toPlainText(), "http://{{input.host}}/api")
        self.assertEqual(editor.display_text(), "http://运行输入 · 目标主机/api")
        self.assertNotIn("{{", editor.display_text())
        self.assertEqual(changes, ["http://{{input.host}}/api"])

        editor.setPlainText("http://")
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        editor.setTextCursor(cursor)
        editor.insert_template_reference("{{input.host}}")
        QTest.keyClicks(editor, "/api")
        _APP.processEvents()
        self.assertEqual(editor.toPlainText(), "http://{{input.host}}/api")
        self.assertIn("运行输入 · 目标主机", editor.display_text())
        self.assertEqual(changes[-1], "http://{{input.host}}/api")

        editor.setPlainText("x{{input.host}}y")
        cursor = editor.textCursor()
        cursor.setPosition(2)
        editor.setTextCursor(cursor)
        QTest.keyClick(editor, Qt.Key.Key_Backspace)
        _APP.processEvents()
        self.assertEqual(editor.toPlainText(), "xy")
        self.assertEqual(editor.display_text(), "xy")

        editor.setPlainText("{{input.host}}")
        cursor = editor.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(2, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        QTest.keyClicks(editor, "z")
        _APP.processEvents()
        self.assertEqual(editor.toPlainText(), "z")

        editor.setPlainText("{{input.host}}")
        editor.selectAll()
        self.assertEqual(
            editor.createMimeDataFromSelection().text(),
            "{{input.host}}",
        )


class SimpleConditionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.refs = _schema_refs()
        self.nodes = [
            {"id": "n3", "title": "条件判断", "type": "condition"},
            {"id": "n4", "title": "扫描分支", "type": "tool"},
            {"id": "n5", "title": "结束分支", "type": "end"},
        ]

    def _editor(self, expression: str, edges: list[dict] | None = None) -> ConditionEditor:
        props = wf_spec.node_props(
            "condition", title="条件判断", config={"expression": expression})
        prop = next(p for p in props if p["key"] == "expression")
        return ConditionEditor(
            {"id": "n3", "type": "condition", "title": "条件判断"},
            prop, refs=self.refs, nodes=self.nodes, edges=edges or [])

    def test_generate_and_parse_integer_string_boolean_and_connectors(self) -> None:
        self.assertEqual(
            generate_simple_condition([{
                "path": "n2.output.count", "type": "number", "op": ">", "value": 0,
            }]),
            "{{n2.output.count}} > 0",
        )
        self.assertEqual(
            generate_simple_condition([{
                "path": "input.host", "type": "string", "op": "!=", "value": "",
            }]),
            '{{input.host}} != ""',
        )
        self.assertEqual(
            generate_simple_condition([{
                "path": "input.enabled", "type": "boolean", "op": "==", "value": False,
            }]),
            "{{input.enabled}} == false",
        )
        expr = generate_simple_condition([
            {"path": "n2.output.count", "type": "number", "op": ">=", "value": 1},
            {"path": "input.host", "type": "string", "op": "==", "value": "a.example"},
        ], "any")
        self.assertEqual(
            expr, '{{n2.output.count}} >= 1 || {{input.host}} == "a.example"')
        parsed = parse_simple_condition(expr, self.refs)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["mode"], "any")
        self.assertEqual(len(parsed["rows"]), 2)

    def test_list_and_unknown_fields_are_not_simple_comparable(self) -> None:
        self.assertIsNone(parse_simple_condition(
            '{{input.ports}} != ""', self.refs))
        self.assertIsNone(parse_simple_condition(
            '{{n2.output.raw}} == "x"', self.refs))
        ce = self._editor("")
        row_fields = ce._simple_refs
        self.assertFalse(any(item["type"] == "list" for item in row_fields))
        self.assertFalse(any(item["type"] == "unknown" for item in row_fields))
        self.assertEqual(ce.mode(), "simple")
        self.assertEqual(len(ce._rows), 1)
        self.assertEqual(ce._rows[0]["path"], "")
        self.assertIn("列表", ce._scope_note.text())
        self.assertNotIn("高级表达式", ce._scope_note.text())

        only_list = ConditionEditor(
            {"id": "c", "type": "condition", "title": "条件"},
            wf_spec.node_props(
                "condition", title="条件", config={"expression": ""})[1],
            refs=[{
                "path": "input.ports", "ref": "{{input.ports}}",
                "source": "运行输入", "field": "ports",
                "type": "list", "type_label": "列表",
                "description": "端口列表",
            }],
        )
        self.assertIn("还没有可用于句式判断的字段", only_list._simple_hint.text())
        self.assertFalse(only_list.add_row_btn.isEnabled())
        ce.deleteLater()
        only_list.deleteLater()

    def test_new_condition_shows_first_sentence_row_and_hides_code(self) -> None:
        ce = self._editor("")
        ce.show()
        _APP.processEvents()
        self.assertEqual(ce.mode(), "simple")
        self.assertEqual(len(ce._rows), 1)
        self.assertTrue(ce._advanced_body.isHidden())
        self.assertFalse(ce.advanced_link.isHidden())
        self.assertIn("直接写条件", ce.advanced_link.text())
        self.assertNotIn("高级表达式", ce.advanced_link.text())
        self.assertFalse(ce._branch_widget.isHidden())

        changes: list[str] = []
        ce.expressionChanged.connect(changes.append)
        row = ce._rows_lay.itemAt(0).widget()
        self.assertEqual(row.field_select.itemText(0), "请选择要判断的字段")
        self.assertFalse(row.operator_select.isEnabled())
        labels = [
            row.field_select.itemText(index)
            for index in range(row.field_select.count())
        ]
        self.assertIn("端口扫描 · 开放端口数", labels)
        count_index = labels.index("端口扫描 · 开放端口数")
        self.assertIn(
            "n2.output.count",
            row.field_select.itemData(
                count_index, Qt.ItemDataRole.ToolTipRole),
        )

        row.field_select.setCurrentIndex(count_index)
        _APP.processEvents()
        self.assertEqual(changes, ["{{n2.output.count}} == 0"])
        row.operator_select.setCurrentIndex(2)  # 大于
        _APP.processEvents()
        self.assertEqual(changes[-1], "{{n2.output.count}} > 0")
        self.assertEqual(
            ce._preview_label.text(),
            "判断条件：端口扫描 · 开放端口数 大于 0",
        )
        self.assertNotIn("{{", ce._preview_label.text())
        self.assertTrue(ce.advanced_input.display_text().strip())
        self.assertNotIn("{{", ce.advanced_input.display_text())
        self.assertNotIn("高级表达式", " ".join(
            label.text() for label in ce.findChildren(QLabel)))
        ce.deleteLater()

    def test_condition_connector_preview_and_advanced_fold(self) -> None:
        ce = self._editor("{{n2.output.count}} > 0")
        ce.show()
        _APP.processEvents()
        changes: list[str] = []
        ce.expressionChanged.connect(changes.append)
        ce._on_add_row()
        self.assertEqual(changes[-1], "")
        row2 = ce._rows_lay.itemAt(1).widget()
        row2.field_select.setCurrentIndex(3)  # 布尔输入 input.enabled
        _APP.processEvents()
        self.assertEqual(
            changes[-1],
            "{{n2.output.count}} > 0 && {{input.enabled}} == true",
        )
        self.assertFalse(ce._connector_row.isHidden())
        self.assertEqual(
            ce._preview_label.text(),
            "判断条件：端口扫描 · 开放端口数 大于 0，并且 运行输入 · 是否启用 为真",
        )
        ce.connector_select.setCurrentIndex(1)
        self.assertEqual(
            ce._preview_label.text(),
            "判断条件：端口扫描 · 开放端口数 大于 0，或者 运行输入 · 是否启用 为真",
        )

        ce._on_mode_changed("advanced")
        _APP.processEvents()
        self.assertEqual(ce.mode(), "advanced")
        self.assertTrue(ce._simple_body.isHidden())
        self.assertFalse(ce._advanced_body.isHidden())
        self.assertTrue(ce.advanced_link.isHidden())
        self.assertFalse(ce._branch_widget.isHidden())
        self.assertIn("&&", ce._syntax_help.text())
        self.assertIn("不支持加减乘除", ce._syntax_help.text())
        self.assertNotIn("{{", ce.advanced_input.display_text())
        ce._on_mode_changed("simple")
        self.assertEqual(ce.mode(), "simple")
        ce.deleteLater()

    def test_complex_expression_stays_advanced_and_is_not_rewritten(self) -> None:
        complex_expr = "({{n2.output.count}} > 0 && {{input.enabled}} == true) || {{input.host}} == \"x\""
        self.assertIsNone(parse_simple_condition(complex_expr, self.refs))
        ce = self._editor(complex_expr)
        changes: list[str] = []
        ce.expressionChanged.connect(changes.append)
        self.assertEqual(ce.mode(), "advanced")
        self.assertEqual(changes, [])
        self.assertEqual(ce.advanced_input.toPlainText(), complex_expr)
        ce._on_mode_changed("simple")
        self.assertEqual(ce.mode(), "advanced")
        self.assertEqual(ce.advanced_input.toPlainText(), complex_expr)
        self.assertIn("不能用简单表单表示", ce._advanced_hint.text())

    def test_simple_editor_restores_mode_and_builds_all_any(self) -> None:
        ce = self._editor("{{n2.output.count}} > 0")
        self.assertEqual(ce.mode(), "simple")
        self.assertEqual(len(ce._rows), 1)
        changes: list[str] = []
        ce.expressionChanged.connect(changes.append)
        ce._on_add_row()
        self.assertEqual(changes[-1], "")
        row2 = ce._rows_lay.itemAt(1).widget()
        row2.field_select.setCurrentIndex(4)  # n2.output.count
        self.assertEqual(changes[-1].count("&&"), 1)
        self.assertIn("{{n2.output.count}} > 0", changes[-1])
        ce.connector_select.setCurrentIndex(1)
        self.assertEqual(changes[-1].count("||"), 1)

    def test_boolean_and_number_row_controls_emit_core_syntax(self) -> None:
        ce = self._editor("{{input.enabled}} == true")
        changes: list[str] = []
        ce.expressionChanged.connect(changes.append)
        row_widget = ce._rows_lay.itemAt(0).widget()
        row_widget.operator_select.setCurrentIndex(1)  # 为假
        self.assertEqual(changes[-1], "{{input.enabled}} == false")

        ce2 = self._editor("{{n2.output.count}} > 0")
        changes2: list[str] = []
        ce2.expressionChanged.connect(changes2.append)
        row2 = ce2._rows_lay.itemAt(0).widget()
        spin = row2.findChild(condition_mod._NumberSpinBox)
        spin.setValue(5)
        self.assertEqual(changes2[-1], "{{n2.output.count}} > 5")
        row2.operator_select.setCurrentIndex(5)  # 小于等于
        self.assertEqual(changes2[-1], "{{n2.output.count}} <= 5")

    def test_advanced_mode_insert_data_at_cursor(self) -> None:
        ce = self._editor("")
        ce._on_mode_changed("advanced")
        ce.advanced_input.setPlainText("{{input.host}} != \"\"")
        cursor = ce.advanced_input.textCursor()
        cursor.setPosition(0)
        ce.advanced_input.setTextCursor(cursor)
        with mock.patch.object(condition_mod, "ask_choose_field",
                               return_value="{{n2.output.count}} "):
            ce._insert_data_clicked()
        self.assertTrue(ce.advanced_input.toPlainText().startswith(
            "{{n2.output.count}} {{input.host}}"))

    def test_legacy_gate_is_not_changed_until_explicit(self) -> None:
        ce = self._editor("{{n2.output.count}} > 0", edges=[
            {"from": "n3", "to": "n4", "label": ""},
        ])
        emitted: list[tuple[str, str]] = []
        ce.branchTargetRequested.connect(lambda l, t: emitted.append((l, t)))
        self.assertEqual(emitted, [])
        self.assertFalse(ce.no_select.isEnabled())
        self.assertIn("旧式单线", ce._branch_hint.text())
        ce._convert_legacy_branch()
        self.assertEqual(emitted, [("是", "n4")])

    def test_abnormal_edges_disable_simple_branch_selection(self) -> None:
        ce = self._editor("{{n2.output.count}} > 0", edges=[
            {"from": "n3", "to": "n4", "label": ""},
            {"from": "n3", "to": "n5", "label": ""},
        ])
        self.assertFalse(ce.yes_select.isEnabled())
        self.assertFalse(ce.no_select.isEnabled())
        self.assertIn("无法用简单分支表示", ce._branch_hint.text())


class BranchTargetIntegrationTest(unittest.TestCase):
    def _view_with(self, edges: list[list[str]]) -> WorkflowDesignView:
        with mock.patch.object(services.workflow, "list", return_value=[]):
            view = WorkflowDesignView(None)
        definition = json.dumps({
            "nodes": [
                {"id": "n3", "type": "condition", "title": "条件", "config": {}},
                {"id": "n4", "type": "end", "title": "成功", "config": {}},
                {"id": "n5", "type": "end", "title": "失败", "config": {}},
            ],
            "edges": edges,
        }, ensure_ascii=False)
        view.canvas.load_definition(definition)
        view.canvas.select("n3")
        return view

    def _condition_editor(self, view: WorkflowDesignView) -> ConditionEditor:
        editor = view.inspector.findChild(ConditionEditor)
        self.assertIsNotNone(editor)
        return editor

    def test_select_replace_clear_yes_no_and_refresh_on_edge_changes(self) -> None:
        view = self._view_with([])
        editor = self._condition_editor(view)
        yes_index = editor._target_ids.index("n4")
        editor.yes_select.setCurrentIndex(yes_index)
        self.assertEqual(view.canvas.edges(),
                         [{"from": "n3", "to": "n4", "label": "是"}])

        editor = self._condition_editor(view)
        no_index = editor._target_ids.index("n5")
        editor.no_select.setCurrentIndex(no_index)
        self.assertEqual(
            sorted(view.canvas.edges(), key=lambda e: e["label"]),
            [{"from": "n3", "to": "n5", "label": "否"},
             {"from": "n3", "to": "n4", "label": "是"}],
        )

        # 替换「是」目标
        editor = self._condition_editor(view)
        yes_n5 = editor._target_ids.index("n5")
        editor.yes_select.setCurrentIndex(yes_n5)
        # 旧目标节点仍被「否」占用，画布拒绝重复目标，edges 不应被破坏
        self.assertEqual(
            sorted(view.canvas.edges(), key=lambda e: e["label"]),
            [{"from": "n3", "to": "n5", "label": "否"},
             {"from": "n3", "to": "n4", "label": "是"}],
        )

        # 清空「是」目标 → 只删除「是」边
        editor = self._condition_editor(view)
        editor.yes_select.setCurrentIndex(0)
        self.assertEqual(view.canvas.edges(),
                         [{"from": "n3", "to": "n5", "label": "否"}])

        # 画布直接删边后，inspector 刷新目标显示
        view.canvas.remove_edge("n3", "n5")
        self.assertEqual(view.canvas.edges(), [])
        self.assertEqual(self._condition_editor(view).yes_select.currentIndex(), 0)
        self.assertEqual(self._condition_editor(view).no_select.currentIndex(), 0)
        view.deleteLater()

    def test_legacy_gate_conversion_and_deleted_target_has_no_stale_display(self) -> None:
        view = self._view_with([["n3", "n4"]])
        self.assertEqual(view.canvas.edges(),
                         [{"from": "n3", "to": "n4", "label": ""}],
                         "打开旧式单线不得静默改写")
        editor = self._condition_editor(view)
        self.assertFalse(editor.no_select.isEnabled())
        editor._convert_legacy_branch()
        self.assertEqual(view.canvas.edges(),
                         [{"from": "n3", "to": "n4", "label": "是"}])

        view.canvas.delete_node("n4")
        self.assertEqual(view.canvas.edges(), [])
        editor = self._condition_editor(view)
        self.assertEqual(editor.yes_select.currentIndex(), 0)
        labels = [l.text() for l in view.inspector.findChildren(QLabel)]
        self.assertFalse(any("成功" in text for text in labels),
                         "删除目标节点后不得残留悬空显示")
        view.deleteLater()

    def test_replacing_yes_target_removes_old_edge(self) -> None:
        canvas = WorkflowCanvas(None)
        definition = json.dumps({
            "nodes": [
                {"id": "c", "type": "condition", "title": "条件", "config": {}},
                {"id": "a", "type": "end", "title": "A", "config": {}},
                {"id": "b", "type": "end", "title": "B", "config": {}},
            ],
            "edges": [["c", "a", "是"]],
        }, ensure_ascii=False)
        self.assertTrue(canvas.load_definition(definition))
        self.assertTrue(canvas.set_condition_branch_target("c", "是", "b"))
        self.assertEqual(canvas.edges(), [{"from": "c", "to": "b", "label": "是"}])
        canvas.deleteLater()


class HeadersAndTransformTest(unittest.TestCase):
    def test_flat_headers_use_kv_table_and_preserve_semantics(self) -> None:
        parsed = parse_headers('{"X-A": "1", "X-B": "2"}')
        self.assertEqual(parsed["mode"], "kv")
        self.assertEqual(parsed["rows"], [["X-A", "1"], ["X-B", "2"]])
        serialized, error = serialize_headers(parsed["rows"])
        self.assertEqual(error, "")
        self.assertEqual(json.loads(serialized), {"X-A": "1", "X-B": "2"})
        self.assertTrue(headers_are_flat_object(serialized))

    def test_nested_json_is_never_flattened_or_lost(self) -> None:
        raw = '{"Nested": {"a": 1}, "List": [1, 2]}'
        parsed = parse_headers(raw)
        self.assertEqual(parsed["mode"], "raw")
        self.assertEqual(parsed["raw"], raw)
        editor = _HeadersEditor(raw)
        self.assertEqual(editor.mode(), "raw")
        self.assertEqual(editor.raw_input.toPlainText(), raw)
        self.assertFalse(editor.switch_to_kv())
        self.assertEqual(editor.mode(), "raw")
        self.assertEqual(editor.raw_input.toPlainText(), raw)
        self.assertIn("已保留原始 JSON", editor.hint.text())
        editor.deleteLater()

    def test_kv_raw_kv_round_trip_keeps_fields_and_sensitive_values_hidden(self) -> None:
        editor = _HeadersEditor('{"Authorization": "secret-token", "X-A": "1"}')
        emitted: list[str] = []
        editor.valueChanged.connect(emitted.append)
        self.assertEqual(editor.mode(), "kv")
        self.assertNotIn("secret-token", editor._summary.text())
        edits = editor.findChildren(QLineEdit, "HeaderValueInput")
        modes = {e.text(): e.echoMode() for e in edits}
        self.assertEqual(modes["secret-token"], QLineEdit.EchoMode.Password)
        self.assertEqual(modes["1"], QLineEdit.EchoMode.Normal)
        self.assertTrue(editor.switch_to_raw())
        self.assertEqual(
            json.loads(editor.raw_input.toPlainText()),
            {"Authorization": "secret-token", "X-A": "1"},
        )
        self.assertTrue(editor.switch_to_kv())
        self.assertEqual(editor.header_rows(), [
            ("Authorization", "secret-token"), ("X-A", "1")])
        # 键值编辑仍只写 JSON 字符串
        key_edits = editor.findChildren(QLineEdit, "HeaderKeyInput")
        value_edits = editor.findChildren(QLineEdit, "HeaderValueInput")
        key_edits[1].setText("X-B")
        value_edits[1].setText("2")
        self.assertEqual(json.loads(emitted[-1]),
                         {"Authorization": "secret-token", "X-B": "2"})
        editor.deleteLater()

    def test_invalid_json_hint_and_duplicate_header_serialization(self) -> None:
        _, error = serialize_headers([("A", "1"), ("A", "2")])
        self.assertIn("重复", error)
        self.assertTrue(is_sensitive_header("X-API-Key"))
        self.assertFalse(is_sensitive_header("Accept"))
        editor = _HeadersEditor("")
        editor.switch_to_raw()
        editor.raw_input.setPlainText("{bad")
        self.assertIn("JSON 格式不合法", editor.hint.text())
        editor.deleteLater()

    def test_transform_two_modes_both_write_expression(self) -> None:
        refs = _schema_refs()
        cfg = {"expression": "{{input.host}}", "key": "host"}
        props = wf_spec.node_props("transform", title="转换", config=cfg)
        node = {"id": "n6", "type": "transform", "title": "转换",
                "props": props, "config": cfg}
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        insp.show_node(node, input_schema=[
            {"name": "host", "type": "string"},
            {"name": "limit", "type": "number"},
        ], inputs_declared=True)
        editor = insp.findChild(_TransformEditor)
        self.assertEqual(editor.mode(), "field")
        index = editor._field_refs.index("{{input.limit}}")
        editor.field_select.setCurrentIndex(index)
        self.assertEqual(changes[-1], ("n6", "expression", "{{input.limit}}"))

        editor._on_mode_changed("template")
        self.assertEqual(
            [segment._text.text() for segment in editor.mode_control.segments()],
            ["选择一个字段", "拼接文本"],
        )
        editor.template_input.setPlainText("http://{{input.host}}")
        self.assertEqual(changes[-1], ("n6", "expression", "http://{{input.host}}"))
        self.assertNotIn("{{", editor.template_input.display_text())
        editor._on_mode_changed("field")
        self.assertEqual(editor.mode(), "template",
                         "组合模板不自动转为单字段")
        self.assertEqual(editor.expression(), "http://{{input.host}}")
        insp.deleteLater()


class OtherNodeConfigTest(unittest.TestCase):
    def test_loop_number_control_and_list_field_picker(self) -> None:
        cfg = {"over": "{{n2.output.ports}}", "tool": "内置 portscan",
               "max_iterations": 3, "truncate_policy": "sample",
               "target": "", "ports": ""}
        props = wf_spec.node_props("loop", title="循环", config=cfg)
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        insp.show_node(
            {"id": "n4", "type": "loop", "title": "循环",
             "props": props, "config": cfg},
            nodes=[{"id": "n2", "title": "扫描", "type": "tool"}],
            input_schema=[{"name": "host", "type": "string"}],
            inputs_declared=True,
        )
        spin = insp.findChild(QSpinBox)
        self.assertEqual(spin.value(), 3)
        spin.setValue(7)
        self.assertEqual(changes[-1], ("n4", "max_iterations", 7))
        spin.setValue(0)
        self.assertEqual(changes[-1], ("n4", "max_iterations", None))

        # 循环变量可供目标/端口插入
        refs = {item["path"] for item in insp._refs}
        self.assertIn("loop.item", refs)
        self.assertIn("loop.index", refs)

        # 遍历清单选择器只接收列表字段；输出字段来自节点 props 时会进入 refs
        list_prop = next(p for p in props if p["key"] == "over")
        captured: dict = {}

        def fake_pick(*_args, **kwargs):
            captured.update(kwargs)
            return "{{input.ports}}"

        insp.show_node(
            {"id": "n4", "type": "loop", "title": "循环",
             "props": props, "config": cfg},
            nodes=[{"id": "n2", "title": "扫描", "type": "tool"}],
            input_schema=[{"name": "ports", "type": "string_list"}],
            inputs_declared=True,
        )
        with mock.patch.object(inspector_mod, "ask_choose_field", side_effect=fake_pick):
            btn = next(b for b in insp.findChildren(QPushButton)
                       if b.text() == "选择字段")
            btn.click()
        self.assertEqual(captured["accept_types"], ["list"])
        self.assertTrue(all(item["type"] == "list" for item in captured["refs"]))
        self.assertEqual(changes[-1], ("n4", "over", "{{input.ports}}"))
        self.assertEqual(list_prop["key"], "over")
        changes.clear()
        with mock.patch.object(inspector_mod, "ask_choose_tool",
                               return_value="内置 subdomain"):
            tool_btn = next(b for b in insp.findChildren(QPushButton)
                            if b.text() == "更换工具")
            tool_btn.click()
        self.assertEqual(changes[-1], ("n4", "tool", "内置 subdomain"))
        insp.deleteLater()

    def test_invalid_legacy_max_iterations_value_is_preserved(self) -> None:
        cfg = {"max_iterations": "好多个", "truncate_policy": "first"}
        props = wf_spec.node_props("loop", title="循环", config=cfg)
        insp = NodeInspector(None)
        changes: list[tuple] = []
        insp.changed.connect(lambda *args: changes.append(args))
        insp.show_node({"id": "n4", "type": "loop", "title": "循环",
                        "props": props, "config": cfg})
        self.assertEqual(changes, [])
        max_prop = next(p for p in props if p["key"] == "max_iterations")
        self.assertEqual(max_prop["value"], "好多个")
        labels = [l.text() for l in insp.findChildren(QLabel)]
        self.assertTrue(any("好多个" in text for text in labels))
        insp.deleteLater()

    def test_start_and_end_only_have_title_and_readonly_stats(self) -> None:
        start_props = wf_spec.node_props("start", title="开始")
        start_keys = [p["key"] for p in start_props]
        self.assertEqual(start_keys, ["title", "info", "usage"])
        info = next(p for p in start_props if p["key"] == "info")
        self.assertEqual(info["kind"], "readonly")
        self.assertTrue(any("手动触发" in line for line in info["lines"]))
        end_props = wf_spec.node_props("end", title="结束")
        info_end = next(p for p in end_props if p["key"] == "info")
        self.assertIn("当前执行分支在此结束", info_end["lines"])
        self.assertNotIn("trigger", [p["key"] for p in start_props])


class CompatibilityRegressionTest(unittest.TestCase):
    def test_old_definition_loads_complete_config_and_preserves_unknown_keys(self) -> None:
        definition = json.dumps({
            "nodes": [
                {"id": "n1", "type": "http", "title": "HTTP", "config": {
                    "url": "http://127.0.0.1/x", "method": "PUT",
                    "headers": '{"X-Token": "abc"}', "body": '{"a":1}',
                    "legacy_unused": {"keep": True},
                }},
                {"id": "n2", "type": "loop", "title": "循环", "config": {
                    "over": "{{n1.output.count}}", "tool": "内置 portscan",
                    "target": "10.0.0.1", "ports": "80,443",
                    "max_iterations": 2, "truncate_policy": "sample",
                }},
                {"id": "n3", "type": "tool", "title": "扫描",
                 "config": {"tool": "内置 gone", "keep_this": 9}},
            ],
            "edges": [],
        }, ensure_ascii=False)
        canvas = WorkflowCanvas(None)
        self.assertTrue(canvas.load_definition(definition))
        http_node = canvas._nodes[0]
        by_key = {p["key"]: p for p in http_node["props"]}
        self.assertEqual(by_key["url"]["value"], "http://127.0.0.1/x")
        self.assertEqual(by_key["method"]["value"], "PUT")
        self.assertEqual(by_key["headers"]["value"], '{"X-Token": "abc"}')
        self.assertEqual(by_key["body"]["value"], '{"a":1}')
        loop_node = canvas._nodes[1]
        loop_by_key = {p["key"]: p for p in loop_node["props"]}
        self.assertEqual(loop_by_key["max_iterations"]["value"], 2)
        self.assertEqual(loop_by_key["truncate_policy"]["value"], "sample")
        self.assertEqual(loop_by_key["tool"]["value"], "内置 portscan")
        tool_node = canvas._nodes[2]
        tool_prop = next(p for p in tool_node["props"] if p["key"] == "tool")
        self.assertTrue(tool_prop["unavailable"])
        self.assertEqual(tool_prop["value"], "内置 gone")

        saved = json.loads(build_definition(canvas._nodes, canvas.edges()))
        saved_http = next(n for n in saved["nodes"] if n["id"] == "n1")
        self.assertEqual(saved_http["config"]["legacy_unused"], {"keep": True})
        saved_tool = next(n for n in saved["nodes"] if n["id"] == "n3")
        self.assertEqual(saved_tool["config"]["tool"], "内置 gone")
        self.assertEqual(saved_tool["config"]["keep_this"], 9)
        canvas.deleteLater()


class ChoicePickerBehaviorTest(unittest.TestCase):
    def _host(self, width: int = 900, height: int = 700) -> QWidget:
        host = QWidget()
        host.resize(width, height)
        host.move(0, 0)
        host.show()
        _APP.processEvents()
        self.addCleanup(host.close)
        self.addCleanup(host.deleteLater)
        return host

    def _show_picker(self, parent, choices, *, title: str = "选择"):
        dialog = ChoicePickerDialog(parent, title=title, choices=choices)
        dialog._apply_modal_geometry(center=True)
        dialog.show()
        _APP.processEvents()
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_list_scrolls_independently_and_rows_stay_compact(self) -> None:
        host = self._host()
        dialog = self._show_picker(
            host, wf_spec.tool_choices(), title="选择工具")

        self.assertIs(dialog.parentWidget(), host)
        self.assertEqual(
            dialog._scroll.verticalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.assertIsInstance(dialog._list_scroll, QScrollArea)
        self.assertEqual(
            dialog._list_scroll.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self.assertEqual(
            dialog._list_scroll.verticalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAsNeeded,
        )
        self.assertFalse(dialog._list_scroll.isAncestorOf(dialog.search_input))
        self.assertTrue(dialog._list_scroll.isAncestorOf(dialog._empty))
        self.assertFalse(
            dialog._list_scroll.isAncestorOf(dialog._selection_summary))
        self.assertFalse(dialog._scroll.isAncestorOf(dialog.submit_button()))

        rows = [row for row, _choice in dialog._rows]
        self.assertTrue(rows)
        self.assertTrue(all(44 <= row.height() <= 58 for row in rows))
        self.assertEqual(dialog._scroll.verticalScrollBar().maximum(), 0)
        list_bar = dialog._list_scroll.verticalScrollBar()
        self.assertGreater(list_bar.maximum(), 0)
        list_bar.setValue(list_bar.maximum())
        _APP.processEvents()
        self.assertEqual(dialog._scroll.verticalScrollBar().value(), 0)

        subdomain = next(
            (row, choice) for row, choice in dialog._rows
            if choice["value"] == "内置 subdomain"
        )
        self.assertEqual(
            subdomain[0].description_label.full_text(),
            "DNS 字典枚举子域名",
        )
        self.assertIn("不与目标建连", subdomain[0].description_label.toolTip())
        self.assertIn("不与目标建连", subdomain[0].toolTip())

    def test_adaptive_geometry_fits_narrow_host_and_long_text(self) -> None:
        host = self._host(420, 560)
        panel = QWidget(host)
        panel.setGeometry(340, 30, 70, 500)
        panel.show()
        _APP.processEvents()
        self.addCleanup(panel.deleteLater)

        long_label = "超长字段名称" * 30
        long_choice = {
            "value": "long",
            "label": long_label,
            "description": "说明" * 160,
            "detail": "完整说明" * 100,
            "meta": "{{input." + "x" * 120 + "}}",
            "group": "很长的来源名称" * 20,
            "badge": "类型未知",
        }
        dialog = self._show_picker(panel, [long_choice, {
            "value": "short", "label": "短字段", "description": "短说明"}])

        self.assertIs(dialog.parentWidget(), host)
        bounds = dialog._available_bounds()
        self.assertTrue(bounds.contains(dialog.geometry()))
        self.assertLessEqual(dialog.width(), host.width() - 32)
        self.assertLessEqual(dialog.height(), int(host.height() * 0.80) + 2)

        row = dialog._rows[0][0]
        self.assertLessEqual(row.height(), 58)
        self.assertEqual(row.title_label.full_text(), long_label)
        self.assertEqual(row.title_label.toolTip(), long_label)
        self.assertIn("…", row.title_label.text())

    def test_single_click_keyboard_filter_and_double_click(self) -> None:
        host = self._host(800, 650)
        choices = [
            {"value": "apple", "label": "apple"},
            {"value": "banana", "label": "banana"},
            {"value": "apricot", "label": "apricot"},
        ]
        dialog = self._show_picker(host, choices)
        search_edit = dialog.search_input.line_edit()

        self.assertTrue(search_edit.hasFocus())
        self.assertFalse(dialog.submit_button().isEnabled())
        self.assertEqual(dialog._selection_summary.full_text(), "请选择一项")

        dialog.search_input.set_text("ap")
        _APP.processEvents()
        self.assertEqual(
            [choice["value"] for _row, choice in dialog._visible_rows],
            ["apple", "apricot"],
        )
        QTest.keyClick(search_edit, Qt.Key.Key_Return)
        _APP.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertNotEqual(dialog.result(), QDialog.DialogCode.Accepted)

        QTest.keyClick(search_edit, Qt.Key.Key_Down)
        self.assertEqual(dialog.selected_value(), "apple")
        QTest.keyClick(search_edit, Qt.Key.Key_Down)
        self.assertEqual(dialog.selected_value(), "apricot")
        QTest.keyClick(search_edit, Qt.Key.Key_Up)
        self.assertEqual(dialog.selected_value(), "apple")

        dialog.search_input.set_text("apri")
        _APP.processEvents()
        self.assertEqual(dialog.selected_value(), "")
        self.assertFalse(dialog.submit_button().isEnabled())
        self.assertEqual(dialog._selection_summary.full_text(), "请选择一项")
        self.assertFalse(any(
            row.property("checked") == "true" for row, _choice in dialog._rows))

        dialog.search_input.set_text("zzzz")
        _APP.processEvents()
        self.assertFalse(dialog._empty.isHidden())
        self.assertTrue(dialog._list_host.isHidden())
        self.assertEqual(dialog._scroll.verticalScrollBar().maximum(), 0)

        dialog.search_input.set_text("")
        _APP.processEvents()
        apple_row = next(
            row for row, choice in dialog._rows if choice["value"] == "apple")
        QTest.mouseClick(apple_row, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.selected_value(), "apple")
        self.assertEqual(dialog._selection_summary.full_text(), "已选：apple")
        self.assertTrue(dialog.submit_button().isEnabled())
        self.assertEqual(apple_row.property("checked"), "true")

        banana_row = next(
            row for row, choice in dialog._rows if choice["value"] == "banana")
        QTest.mouseDClick(banana_row, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.selected_value(), "banana")

    def test_field_and_skill_rows_show_required_information(self) -> None:
        host = self._host(900, 700)
        dialog = self._show_picker(
            host, ref_picker_choices(_schema_refs()), title="插入数据")
        row, _choice = next(
            (row, choice) for row, choice in dialog._rows
            if choice["value"] == "{{n2.output.raw}}"
        )
        self.assertEqual(row.title_label.full_text(), "raw")
        self.assertEqual(row.badge_label.text(), "类型未知")
        self.assertEqual(row.description_label.full_text(), "未登记类型")
        self.assertEqual(row.meta_label.full_text(), "{{n2.output.raw}}")
        groups = [
            container.findChild(QLabel, "NodeLibGroup").full_text()
            for container, _rows in dialog._group_widgets
        ]
        self.assertIn("端口扫描", groups)
        self.assertIn("运行输入", groups)

        class _SkillProvider:
            def skills(self, **_kwargs):
                return [{
                    "id": "sk-1",
                    "name": "端口探测",
                    "tool_display": "端口",
                    "description": "扫描常用端口并识别服务。",
                    "category": "探测",
                    "tool_resolved": True,
                }]

        choices = SkillService(_SkillProvider()).enabled_choices()
        self.assertEqual(choices[0]["description"], "绑定能力：端口")
        self.assertEqual(choices[0]["detail"], "扫描常用端口并识别服务。")
        skill_dialog = self._show_picker(host, choices, title="选择技能")
        skill_row = skill_dialog._rows[0][0]
        self.assertEqual(
            skill_row.description_label.full_text(), "绑定能力：端口")
        self.assertIn(
            "扫描常用端口并识别服务", skill_row.description_label.toolTip())

    def test_inspector_library_and_editors_pass_top_level_window(self) -> None:
        host = self._host(900, 700)
        panel = QWidget(host)
        panel.setGeometry(560, 60, 300, 600)
        panel.show()
        _APP.processEvents()
        self.addCleanup(panel.deleteLater)

        cfg = {"tool": "内置 portscan"}
        node = {
            "id": "n1", "type": "tool", "title": "扫描", "config": cfg,
            "props": wf_spec.node_props("tool", title="扫描", config=cfg),
        }
        inspector = NodeInspector(host, parent=panel)
        inspector.show_node(node)
        inspector.show()
        _APP.processEvents()
        seen: list[object] = []
        with mock.patch.object(
            inspector_mod, "ask_choose_tool",
            side_effect=lambda parent, **_kwargs: seen.append(parent) or None,
        ):
            next(
                button for button in inspector.findChildren(QPushButton)
                if button.text() == "更换工具"
            ).click()
        self.assertIs(seen[0], host)

        transform = _TransformEditor(
            "{{input.host}}", refs=_schema_refs(), parent=panel)
        seen.clear()
        with mock.patch.object(
            inspector_mod, "ask_choose_field",
            side_effect=lambda parent, **_kwargs: seen.append(parent) or None,
        ):
            transform._insert_data_clicked()
        self.assertIs(seen[0], host)

        condition_props = wf_spec.node_props(
            "condition", title="条件", config={"expression": ""})
        condition_prop = next(
            prop for prop in condition_props if prop["key"] == "expression")
        condition = ConditionEditor(
            {"id": "n3", "type": "condition", "title": "条件"},
            condition_prop,
            refs=_schema_refs(),
            nodes=[{"id": "n3", "title": "条件", "type": "condition"}],
            edges=[],
            parent=panel,
        )
        seen.clear()
        with mock.patch.object(
            condition_mod, "ask_choose_field",
            side_effect=lambda parent, **_kwargs: seen.append(parent) or None,
        ):
            condition._insert_data_clicked()
        self.assertIs(seen[0], host)

        library = NodeLibrary(host, parent=panel)
        seen.clear()
        with mock.patch.object(
            node_library_mod, "ask_choose_tool",
            side_effect=lambda parent, **_kwargs: seen.append(parent) or None,
        ):
            library._on_item_activated("tool")
        self.assertIs(seen[0], host)


if __name__ == "__main__":
    unittest.main()
