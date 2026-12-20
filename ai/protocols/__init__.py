"""ai.protocols · stdio JSON-RPC 2.0 的 Python 侧实现（设计方案 §8.2）。

对端是 Go 核心（`core/internal/aibridge/`）。一条管道双向复用：

    Go → Python   请求：health.ping（现在）、llm.chat / llm.cancel（对话批次）
    Python → Go   请求：tool.invoke（工具批次）；**出站白名单在本包强制**（fail-closed）
    双方          通知帧：流式增量（merge 方案 §3.2.3 定的语义）

帧格式：4 字节大端长度前缀 + UTF-8 JSON 载荷。两侧实现独立对齐同一份约定，
任何一侧不遵守帧边界，线就断了 —— 这是**故意的**：协议故障必须立刻可见，
不能靠"跳过坏帧"苟着（有状态的 id 关联撑不起苟）。
"""

from .framing import MAX_FRAME_SIZE, FrameEOF, FrameError, read_frame, write_frame
from .messages import (
    JSONRPC_VERSION,
    CODE_INTERNAL_ERROR,
    CODE_INVALID_PARAMS,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_FOUND,
    CODE_PARSE_ERROR,
    RPCError,
    error_response,
    notification,
    parse_message,
    request,
    result_response,
)
from .server import PeerCaller, RequestCancelled, RequestPeer, serve

__all__ = [
    "MAX_FRAME_SIZE",
    "FrameEOF",
    "FrameError",
    "read_frame",
    "write_frame",
    "JSONRPC_VERSION",
    "CODE_PARSE_ERROR",
    "CODE_INVALID_REQUEST",
    "CODE_METHOD_NOT_FOUND",
    "CODE_INVALID_PARAMS",
    "CODE_INTERNAL_ERROR",
    "RPCError",
    "parse_message",
    "request",
    "notification",
    "result_response",
    "error_response",
    "PeerCaller",
    "RequestPeer",
    "RequestCancelled",
    "serve",
]
