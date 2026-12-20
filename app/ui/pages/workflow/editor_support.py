"""工作流编辑器辅助逻辑（纯 Python，不依赖 Qt）。

这里放三类**可独立测试**的转换：

1. 可引用字段目录：把运行输入声明与核心产出的 ``output_fields`` 统一成
   选择器与表达式提示使用的形状；
2. 条件判断的简单模式：只识别当前可视化编辑器能够稳定生成/还原的
   扁平比较；其余一律返回 ``None``，由界面保守地留在手写条件；
3. HTTP 请求头：平坦 ``字符串 → 字符串`` JSON 与键值行互转，以及敏感头判断。

⚠️ 这里**不做**完整表达式校验、工具可用性或连线合法性判断 —— 最终判据在
Go Core。简单模式只生成核心已经支持的比较与 ``&&`` / ``||``，不发明新语法。
"""

from __future__ import annotations

import json
import math
import re
from typing import Any


TYPE_LABELS: dict[str, str] = {
    "string": "字符串",
    "number": "数字",
    "boolean": "布尔",
    "list": "列表",
    "unknown": "类型未知",
}

SIMPLE_FIELD_TYPES = ("string", "number", "boolean")

STRING_OPERATORS: list[tuple[str, str]] = [
    ("等于", "=="),
    ("不等于", "!="),
]

NUMBER_OPERATORS: list[tuple[str, str]] = [
    ("等于", "=="),
    ("不等于", "!="),
    ("大于", ">"),
    ("大于等于", ">="),
    ("小于", "<"),
    ("小于等于", "<="),
]

BOOLEAN_OPERATORS: list[tuple[str, bool]] = [
    ("为真", True),
    ("为假", False),
]


def normalize_field_type(raw: Any) -> str:
    """把核心 / 输入声明里的类型词归一到界面四种 + unknown。"""
    text = str(raw or "").strip().lower()
    if text in ("string", "str", "text"):
        return "string"
    if text in ("number", "int", "integer", "float"):
        return "number"
    if text in ("bool", "boolean"):
        return "boolean"
    if text in ("list", "array", "string_list", "[]"):
        return "list"
    return "unknown"


def type_label(raw: Any) -> str:
    return TYPE_LABELS.get(normalize_field_type(raw), "类型未知")


def operators_for_type(field_type: str) -> list[tuple[str, Any]]:
    normalized = normalize_field_type(field_type)
    if normalized == "string":
        return list(STRING_OPERATORS)
    if normalized == "number":
        return list(NUMBER_OPERATORS)
    if normalized == "boolean":
        return list(BOOLEAN_OPERATORS)
    return []


def short_field_label(ref: dict[str, Any]) -> str:
    """字段的中文短名；优先用说明的首句，没有说明才退回原始字段名。"""
    description = str(ref.get("description", "") or "").strip()
    for separator in ("（", "("):
        if separator in description:
            head = description.split(separator, 1)[0].strip()
            if head:
                description = head
                break
    label = description or str(
        ref.get("field", "") or ref.get("path", "") or ""
    ).strip()
    if len(label) > 20:
        label = label[:19] + "…"
    return label


def reference_label(ref: dict[str, Any]) -> str:
    """给变量标签 / 字段下拉使用的人话名称，例如「端口扫描 · 开放端口数」。"""
    source = str(ref.get("source", "") or "").strip()
    field_name = short_field_label(ref)
    if source and field_name and source != field_name:
        return f"{source} · {field_name}"
    return source or field_name


def _make_ref(
    *,
    path: str,
    source: str,
    field: str,
    raw_type: Any,
    description: str = "",
    source_id: str = "",
    group: str = "",
) -> dict[str, Any]:
    normalized = normalize_field_type(raw_type)
    return {
        "ref": "{{" + path + "}}",
        "path": path,
        "source": source,
        "source_id": source_id,
        "field": field,
        "type": normalized,
        "type_label": TYPE_LABELS[normalized],
        "description": str(description or ""),
        "group": group or source,
    }


def build_ref_catalog(
    *,
    input_schema: list[dict[str, Any]] | None = None,
    inputs_declared: bool | None = None,
    output_fields: list[dict[str, Any]] | None = None,
    nodes: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """构造当前节点可引用的输入与上游字段目录。

    ``inputs_declared is False`` 表示旧流程兼容模式：Core 仍接受
    ``input.target`` / ``input.ports``，这里如实体现在选择器里，不伪造更多输入。
    """
    catalog: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(item: dict[str, Any]) -> None:
        if item["path"] in seen:
            return
        seen.add(item["path"])
        catalog.append(item)

    if inputs_declared is False and not input_schema:
        add(_make_ref(path="input.target", source="运行输入", field="target",
                      raw_type="string", description="运行时的目标"))
        add(_make_ref(path="input.ports", source="运行输入", field="ports",
                      raw_type="list", description="运行时的端口列表"))

    for item in input_schema or []:
        name = str(item.get("name", "") or "").strip()
        if not name:
            continue
        add(_make_ref(
            path=f"input.{name}",
            source="运行输入",
            field=name,
            raw_type=item.get("type", "string"),
            description=str(item.get("description", "") or ""),
        ))

    titles = {
        str(node.get("id", "") or ""): str(node.get("title", "") or node.get("id", "") or "")
        for node in (nodes or [])
    }
    for field in output_fields or []:
        node_id = str(field.get("node_id", "") or "").strip()
        name = str(field.get("name", "") or "").strip()
        if not node_id or not name:
            continue
        source = titles.get(node_id) or node_id
        add(_make_ref(
            path=f"{node_id}.output.{name}",
            source=source,
            source_id=node_id,
            field=name,
            raw_type=field.get("type", ""),
            description=str(field.get("desc", "") or ""),
            group=source,
        ))
    return catalog


def ref_picker_choices(refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """引用目录 → 通用选择器选项。"""
    return [{
        "value": str(item.get("ref", "")),
        "label": str(item.get("field", "")),
        "description": str(item.get("description", "") or ""),
        "group": str(item.get("group", "") or item.get("source", "") or "可引用字段"),
        "badge": str(item.get("type_label", "") or type_label(item.get("type"))),
        "meta": str(item.get("ref", "")),
    } for item in refs]


def insert_reference(control: Any, reference: str) -> None:
    """在输入控件当前光标处插入引用；有选区时替换选区，否则不动其他文字。

    不依赖 Qt 类型：``QPlainTextEdit`` / ``QTextEdit`` 提供 ``textCursor``，
    ``QLineEdit`` 提供 ``insert``。两者都遵循"有选区替换、无选区插入"。
    """
    text = str(reference or "")
    if not text or control is None:
        return
    if hasattr(control, "insert_template_reference"):
        control.insert_template_reference(text)
        return
    if hasattr(control, "textCursor") and hasattr(control, "setTextCursor"):
        cursor = control.textCursor()
        cursor.insertText(text)
        control.setTextCursor(cursor)
        return
    if hasattr(control, "insert"):
        control.insert(text)
        return
    raise TypeError(f"不支持插入引用的控件：{type(control).__name__}")


class SimpleConditionError(ValueError):
    """简单条件无法生成合法表达式时的人话原因。"""


def _word_boundary(text: str, index: int) -> bool:
    if index >= len(text):
        return True
    ch = text[index]
    return not (ch.isalnum() or ch == "_")


def _tokenize_condition(expression: str) -> list[tuple[str, str]] | None:
    """仅识别简单模式规范语法；带括号 / ! / 混合符号一律返回 None。"""
    tokens: list[tuple[str, str]] = []
    index = 0
    length = len(expression)
    while index < length:
        ch = expression[index]
        if ch.isspace():
            index += 1
            continue
        if expression.startswith("{{", index):
            end = expression.find("}}", index + 2)
            if end < 0:
                return None
            path = expression[index + 2:end].strip()
            if not path or "{" in path or "}" in path:
                return None
            tokens.append(("ref", path))
            index = end + 2
            continue
        if ch in ('"', "'"):
            end = expression.find(ch, index + 1)
            if end < 0:
                return None
            tokens.append(("string", expression[index + 1:end]))
            index = end + 1
            continue
        if ch == "-" or ch.isdigit():
            match = re.match(r"-?\d+(?:\.\d+)?", expression[index:])
            if not match:
                return None
            end = index + len(match.group(0))
            if end < length and (expression[end].isalnum() or expression[end] == "_"):
                return None
            tokens.append(("number", match.group(0)))
            index = end
            continue
        if expression.startswith("true", index) and _word_boundary(expression, index + 4):
            tokens.append(("bool", "true"))
            index += 4
            continue
        if expression.startswith("false", index) and _word_boundary(expression, index + 5):
            tokens.append(("bool", "false"))
            index += 5
            continue
        two = expression[index:index + 2]
        if two in ("==", "!=", ">=", "<="):
            tokens.append(("op", two))
            index += 2
            continue
        if two in ("&&", "||"):
            tokens.append(("logic", two))
            index += 2
            continue
        if ch in (">", "<"):
            tokens.append(("op", ch))
            index += 1
            continue
        return None
    return tokens


def parse_simple_condition(
    expression: str,
    refs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """把简单模式规范表达式还原成行数据；无法稳定识别时返回 None。

    保守规则：
      - 只接受 ``{{引用}} 运符 字面量``，不允许字面量在左、括号、``!``、
        函数调用、混合 ``&&`` / ``||``；
      - 引用必须出现在当前引用目录中，且类型必须是 string / number / boolean；
      - boolean 只接受 ``== true`` / ``== false``。
    """
    source = str(expression or "").strip()
    if not source:
        return {"mode": "all", "rows": []}
    tokens = _tokenize_condition(source)
    if not tokens:
        return None

    by_path = {str(item.get("path", "")): item for item in refs}
    rows: list[dict[str, Any]] = []
    connectors: set[str] = set()
    index = 0
    while True:
        if index + 2 >= len(tokens):
            return None
        ref_token, op_token, literal_token = tokens[index], tokens[index + 1], tokens[index + 2]
        if ref_token[0] != "ref" or op_token[0] != "op":
            return None
        ref = by_path.get(ref_token[1])
        if ref is None:
            return None
        field_type = normalize_field_type(ref.get("type"))
        op = op_token[1]
        if field_type == "string":
            if op not in ("==", "!=") or literal_token[0] != "string":
                return None
            rows.append({"path": ref_token[1], "type": "string", "op": op,
                         "value": literal_token[1]})
        elif field_type == "number":
            if op not in ("==", "!=", ">", ">=", "<", "<=") or literal_token[0] != "number":
                return None
            try:
                normalized = normalize_number_text(literal_token[1])
            except SimpleConditionError:
                return None
            rows.append({"path": ref_token[1], "type": "number", "op": op,
                         "value": normalized})
        elif field_type == "boolean":
            if op != "==" or literal_token[0] != "bool":
                return None
            rows.append({"path": ref_token[1], "type": "boolean", "op": "==",
                         "value": literal_token[1] == "true"})
        else:
            return None
        index += 3
        if index == len(tokens):
            break
        if tokens[index][0] != "logic":
            return None
        connectors.add(tokens[index][1])
        index += 1
    if len(connectors) > 1:
        return None
    mode = "all"
    if connectors:
        mode = "any" if next(iter(connectors)) == "||" else "all"
    return {"mode": mode, "rows": rows}


def normalize_number_text(value: Any) -> str:
    if isinstance(value, bool):
        raise SimpleConditionError("布尔值不能当数字")
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        raise SimpleConditionError("请输入合法数字") from None
    if not math.isfinite(number):
        raise SimpleConditionError("数字必须是有限值")
    if number == 0:
        return "0"
    if number.is_integer():
        return str(int(number))
    return format(number, ".15g")


def quote_string_literal(value: str) -> str:
    """按 Core 词法（没有转义）选择合法引号；无法表示时如实报错。"""
    text = str(value)
    if "\n" in text or "\r" in text:
        raise SimpleConditionError("字符串不能包含换行")
    if '"' not in text:
        return f'"{text}"'
    if "'" not in text:
        return f"'{text}'"
    raise SimpleConditionError("字符串不能同时包含单引号和双引号（Core 表达式不支持转义）")


def generate_simple_condition(rows: list[dict[str, Any]], mode: str = "all") -> str:
    """把简单条件行生成 Core 现有的比较表达式。"""
    clauses: list[str] = []
    for row in rows:
        path = str(row.get("path", "") or "").strip()
        if not path:
            raise SimpleConditionError("请选择要比较的字段")
        field_type = normalize_field_type(row.get("type"))
        op = str(row.get("op", "") or "")
        value = row.get("value")
        reference = "{{" + path + "}}"
        if field_type == "string":
            if op not in ("==", "!="):
                raise SimpleConditionError("文本字段只支持等于 / 不等于")
            clauses.append(f"{reference} {op} {quote_string_literal(str(value or ''))}")
        elif field_type == "number":
            if op not in ("==", "!=", ">", ">=", "<", "<="):
                raise SimpleConditionError("数字字段不支持这个比较符")
            clauses.append(f"{reference} {op} {normalize_number_text(value)}")
        elif field_type == "boolean":
            if op not in ("==", "!="):
                raise SimpleConditionError("布尔字段只支持为真 / 为假")
            if isinstance(value, str):
                truth = value.strip().lower() in ("true", "1", "是")
            else:
                truth = bool(value)
            clauses.append(f"{reference} == {'true' if truth else 'false'}")
        else:
            raise SimpleConditionError("列表或类型未知的字段暂不支持句式条件")
    if not clauses:
        return ""
    return (" && " if mode == "all" else " || ").join(clauses)


_CONDITION_OPERATOR_LABELS: dict[str, str] = {
    "==": "等于",
    "!=": "不等于",
    ">": "大于",
    ">=": "大于等于",
    "<": "小于",
    "<=": "小于等于",
}


def describe_simple_condition(
    rows: list[dict[str, Any]],
    refs: list[dict[str, Any]],
    mode: str = "all",
) -> str:
    """把句式条件的行数据写成一句人话，仅供界面展示，不参与判断。"""
    if not rows or any(not str(row.get("path", "") or "").strip() for row in rows):
        return ""
    by_path = {
        str(item.get("path", "") or ""): item
        for item in refs
    }
    clauses: list[str] = []
    for row in rows:
        path = str(row.get("path", "") or "").strip()
        ref = by_path.get(path)
        if ref is None:
            return ""
        field_type = normalize_field_type(
            row.get("type") or ref.get("type"))
        operator = str(row.get("op", "") or "")
        value = row.get("value")
        field_label = reference_label(ref)
        if field_type == "boolean":
            if isinstance(value, str):
                truth = value.strip().lower() in ("true", "1", "是")
            else:
                truth = bool(value)
            clauses.append(f"{field_label} {'为真' if truth else '为假'}")
        elif field_type == "number":
            try:
                rendered = normalize_number_text(value)
            except SimpleConditionError:
                rendered = str(value if value is not None else "")
            op_label = _CONDITION_OPERATOR_LABELS.get(operator, "等于")
            clauses.append(f"{field_label} {op_label} {rendered}")
        elif field_type == "string":
            text = "" if value is None else str(value)
            if text == "" and operator == "==":
                clauses.append(f"{field_label} 为空")
            elif text == "" and operator == "!=":
                clauses.append(f"{field_label} 不为空")
            else:
                op_label = _CONDITION_OPERATOR_LABELS.get(operator, "等于")
                clauses.append(f"{field_label} {op_label} “{text}”")
        else:
            return ""
    if not clauses:
        return ""
    if len(clauses) == 1:
        return f"判断条件：{clauses[0]}"
    connector = "并且" if mode == "all" else "或者"
    return "判断条件：" + f"，{connector} ".join(clauses)


def is_sensitive_header(name: str) -> bool:
    normalized = str(name or "").strip().lower()
    if not normalized:
        return False
    hints = ("authorization", "cookie", "token", "api-key", "apikey", "secret", "password")
    return any(hint in normalized for hint in hints)


def parse_headers(raw: Any) -> dict[str, Any]:
    """解析 headers 文本 → 键值模式或原始 JSON 模式。

    只有**平坦的 字符串 → 字符串 对象**才进入键值表；其余保留原始文本，
    绝不压平或丢弃嵌套字段。
    """
    text = "" if raw is None else str(raw)
    stripped = text.strip()
    if not stripped:
        return {"mode": "kv", "rows": [], "raw": text, "message": ""}
    try:
        data = json.loads(stripped)
    except ValueError:
        return {"mode": "raw", "rows": [], "raw": text,
                "message": "当前请求头不是合法 JSON，已保留原始内容"}
    if isinstance(data, dict) and all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in data.items()
    ):
        return {"mode": "kv", "rows": [[key, value] for key, value in data.items()],
                "raw": text, "message": ""}
    return {"mode": "raw", "rows": [], "raw": text,
            "message": "请求头包含嵌套结构或非文本值，已保留原始 JSON"}


def serialize_headers(
    rows: list[list[str] | tuple[str, str]],
    *,
    allow_empty_keys: bool = False,
) -> tuple[str | None, str]:
    """键值行 → JSON 文本；返回 ``(json, error)``。

    ``allow_empty_keys`` 只用于切换到高级 JSON 时保留用户尚未填完的行；
    普通编辑提交要求名称非空，避免把明显不合法的头写进配置。
    """
    data: dict[str, str] = {}
    for key, value in rows:
        key_text = str(key or "")
        value_text = str(value or "")
        if key_text in data:
            return None, f"请求头名称「{key_text}」重复，无法安全转换为 JSON"
        if not key_text and not allow_empty_keys:
            return None, "请求头名称不能为空"
        data[key_text] = value_text
    return json.dumps(data, ensure_ascii=False), ""


def headers_are_flat_object(text: str) -> bool:
    """给高级 JSON 编辑的即时提示用。"""
    stripped = (text or "").strip()
    if not stripped:
        return True
    try:
        data = json.loads(stripped)
    except ValueError:
        return False
    return isinstance(data, dict) and all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in data.items()
    )
