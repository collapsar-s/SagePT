"""模型 Provider 的统一接口。

## 为什么只有 `chat_stream`，没有 `chat`

待裁定项 **P0-2**（"要不要打字机效果"）还没定。如果流式与非流式两套都实现，
provider 里就有两条解析路径要同步维护 —— 而它们的结果本可以互相推导，
同步维护就是纯粹的风险。

所以接口只要求实现流式；**非流式 = 把流折叠起来**（`collect()`）。
P0-2 若裁定"不要流式"，上层调一次 `collect()` 即可，provider 一行不用改。

## 为什么 transport 是可注入的

因为测试要能在**不联网**的前提下验协议翻译 —— 喂几帧假的 SSE 进去，
看翻译出来的 `ChatChunk` 对不对。把出网点做成可替换的参数，
是"协议翻译"能被单测覆盖的前提。
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from typing import Any, ClassVar, Protocol

from ai.core.config import LLMEndpoint
from ai.llm.types import ChatChunk, ChatReply, ChatRequest, ToolCall


class Transport(Protocol):
    """出网口的形状（由 `ai/llm/transport.py` 提供实现）。"""

    def post_sse(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, Any],
        connect_timeout: float,
        read_timeout: float,
        what_i_was_doing: str,
    ) -> Iterator[Any]: ...


def safe_int(value: Any, default: int = 0) -> int:
    """尽力把服务端给的值转成整数。

    为什么不用 `int()`：服务端偶尔会把数字当字符串给（`"123"`），
    偶尔给 `null`，偶尔给一个认不得的东西。为了一个计数字段把整轮对话
    搞崩不值得 —— 用量算不准是小事，对话直接失败是大事。

    `bool` 要单独挡掉：Python 里 `True` 也是 `int`，`int(True)` 会静默变成 1。
    """
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


class ChatProvider(ABC):
    """一次模型调用的执行者。

    构造时就把"去哪儿、用哪把钥匙"定死 —— 见 `ChatRequest` 的说明。
    """

    #: 与配置里 `provider` 字段的取值一致
    provider_name: ClassVar[str] = ""

    def __init__(
        self,
        endpoint: LLMEndpoint,
        api_key: str,
        *,
        transport: Transport | None = None,
    ) -> None:
        self.endpoint = endpoint
        self._api_key = api_key
        if transport is None:
            from ai.llm import transport as _default_transport

            transport = _default_transport  # type: ignore[assignment]
        self._transport = transport

    @abstractmethod
    def chat_stream(self, request: ChatRequest) -> Iterator[ChatChunk]:
        """发一次流式对话，逐帧吐增量。

        实现方要负责：请求体翻译、SSE 解析、错误翻译。
        **不要**在这里做重试 —— 重试上限属于上层（`Limits.MaxRetries`）。
        """

    def chat(self, request: ChatRequest) -> ChatReply:
        """非流式的一次调用：内部就是 `collect(chat_stream(...))`。"""
        return collect(self.chat_stream(request))

    # ------------------------------------------------------------------
    # 给子类用的共用小工具
    # ------------------------------------------------------------------

    def _timeouts(self) -> tuple[float, float]:
        return (
            self.endpoint.connect_timeout_seconds,
            self.endpoint.read_timeout_seconds,
        )

    def _resolve_model(self, request: ChatRequest) -> str:
        """这一轮到底用哪个模型名。

        请求里没写就回落到配置里的 —— 上层（会话编排）会显式填，
        但"填漏了"不该变成一次带着空模型名的请求（那会得到一句
        看不懂的服务端报错，而根因在本地）。
        """
        return request.model or self.endpoint.model


def _abort_stream(chunks: Iterator[ChatChunk]) -> None:
    """主动关掉流生成器：GeneratorExit 一路传到 transport 的 with 块，
    HTTP 连接当场关闭（不 close 的话要等 GC，token 继续烧）。"""
    closer = getattr(chunks, "close", None)
    if closer is not None:
        try:
            closer()
        except Exception:  # noqa: BLE001 —— 关流失败不影响"停止读取"的本意
            pass


def collect(chunks: Iterator[ChatChunk], *, should_stop: Callable[[], bool] | None = None,
            deadline: float | None = None) -> ChatReply:
    """把流折叠成一条完整回复。

    折叠规则：
    - 文本：按到达顺序拼接
    - 思考：文本增量按到达顺序拼接；完整块证据按到达顺序收集
      （第十一批，`Message.thinking_blocks` 的回传通道同源）
    - 工具调用：按 `index` 归并分片（`id` / `name` 取第一次出现的非空值，
      `arguments` 逐段拼接）
    - `finish_reason`：取最后一次非空值
    - `usage`：取最后一次非空值（流式下常常一直是 `None`，见 `Usage` 的说明）

    中止检查（10-27 bug 审查 #7）：`should_stop`（对端已放弃 —— 取消帧）
    或 `deadline`（time.monotonic() 时刻，硬期限兜底 —— 老核心不发取消帧）
    触发时**立刻停止读取**并主动 close 生成器 —— GeneratorExit 会关到
    HTTP 连接，模型侧的产出当场断流，不再为一段没人等的回复继续烧
    token。已收到的增量照常折叠返回（拿不拿半截话，调用方自己决定）。
    """
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    thinking_blocks: list[dict[str, Any]] = []
    slots: dict[int, dict[str, str]] = {}
    finish_reason = ""
    usage = None

    for chunk in chunks:
        if should_stop is not None and should_stop():
            _abort_stream(chunks)
            break
        if deadline is not None and time.monotonic() > deadline:
            _abort_stream(chunks)
            break
        if chunk.delta:
            text_parts.append(chunk.delta)
        if chunk.thinking_delta:
            thinking_parts.append(chunk.thinking_delta)
        if chunk.thinking_block is not None:
            thinking_blocks.append(chunk.thinking_block)

        delta = chunk.tool_call_delta
        if delta is not None:
            slot = slots.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
            if delta.id:
                slot["id"] = delta.id
            if delta.name:
                slot["name"] = delta.name
            if delta.arguments_delta:
                slot["arguments"] += delta.arguments_delta

        if chunk.finish_reason:
            finish_reason = chunk.finish_reason
        if chunk.usage is not None:
            usage = chunk.usage

    tool_calls = tuple(
        ToolCall(id=slot["id"], name=slot["name"], arguments=slot["arguments"])
        for _, slot in sorted(slots.items())
    )

    return ChatReply(
        text="".join(text_parts),
        thinking="".join(thinking_parts),
        thinking_blocks=tuple(thinking_blocks),
        tool_calls=tool_calls,
        finish_reason=finish_reason or "stop",
        usage=usage,
    )
