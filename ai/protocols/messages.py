"""JSON-RPC 2.0 消息的构造与解析（与 Go 侧 `aibridge/protocol.go` 同一套约定）。

一条消息靠字段组合区分身份，不另发明子协议：

    method 非空 + id 缺失   → 通知（流式增量）
    method 非空 + id 在     → 对端发来的请求（必须应答）
    method 缺失 + id 在     → 对我方请求的响应
    其余                    → 协议故障
"""

from __future__ import annotations

import json
from typing import Any

JSONRPC_VERSION = "2.0"

# 标准 JSON-RPC 错误码（与 Go 侧同名常量一致；私码等于要求两端永远同步一张表）
CODE_PARSE_ERROR = -32700
CODE_INVALID_REQUEST = -32600
CODE_METHOD_NOT_FOUND = -32601
CODE_INVALID_PARAMS = -32602
CODE_INTERNAL_ERROR = -32603


class RPCError(Exception):
    """可跨线传输的错误：code 给程序，message 给人（中文、说清发生了什么）。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_message(raw: bytes) -> dict[str, Any]:
    """把一帧载荷解析成带 `kind` 的消息字典。

    合法 JSON 但形状不对（缺 jsonrpc / 缺 id 与 result 之外的组合）按协议故障抛
    RPCError —— 解析层替读循环把"能不能继续跑"的判断做了：这里抛出的都该断线。
    """
    try:
        msg = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RPCError(CODE_PARSE_ERROR, f"一帧载荷不是合法 JSON: {exc}") from exc
    if not isinstance(msg, dict) or msg.get("jsonrpc") != JSONRPC_VERSION:
        raise RPCError(CODE_INVALID_REQUEST, "消息缺 jsonrpc 字段或不是 2.0")

    has_method = isinstance(msg.get("method"), str) and msg["method"] != ""
    has_id = "id" in msg

    if has_method and not has_id:
        msg["kind"] = "notification"
    elif has_method and has_id:
        msg["kind"] = "request"
    elif not has_method and has_id:
        msg["kind"] = "response"
    else:
        raise RPCError(CODE_INVALID_REQUEST, "消息既没有 method 也没有 id，无法分类")
    return msg


def request(msg_id: int, method: str, params: dict[str, Any] | None = None) -> bytes:
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg, ensure_ascii=False).encode("utf-8")


def notification(method: str, params: dict[str, Any] | None = None) -> bytes:
    """通知帧：**没有 id** —— 一个 id 对应一次完整请求，通知不占 id 空间，
    收尾的 response 靠 id 严格配对，天然防止两次请求的增量串台。"""
    msg: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "method": method}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg, ensure_ascii=False).encode("utf-8")


def result_response(msg_id: int, result: Any) -> bytes:
    return json.dumps(
        {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": result},
        ensure_ascii=False,
    ).encode("utf-8")


def error_response(msg_id: int, code: int, message: str) -> bytes:
    return json.dumps(
        {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "error": {"code": code, "message": message}},
        ensure_ascii=False,
    ).encode("utf-8")
