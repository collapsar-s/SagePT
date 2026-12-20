"""Anthropic 原生协议的翻译（例外的一条）。

## 为什么不能只用 OpenAI 兼容端点糊过去

Claude 确实提供了一个"OpenAI 兼容层"，但走它会丢掉一部分形状：
system 提示词的位置、工具定义字段名、工具结果的回填结构都不一样。
既然设计 §2753 说的是"不绑定任何服务商"，那"为了少写一个文件而让 Claude
走一条能力更弱的通道"就是本末倒置。两条并存，由配置里的 `provider` 选。

## 与 OpenAI 兼容协议的三处关键差异（写错就 400）

| 差异 | Anthropic | OpenAI 兼容 |
|---|---|---|
| system 提示词 | **顶层 `system` 字段**，不放在 `messages` 里 | 作为 `messages[0]` 的一条 `system` 消息 |
| 工具定义 | `{"name", "description", "input_schema"}` | `{"type":"function","function":{...,"parameters"}}` |
| 工具结果回填 | `role="user"` + `content:[{"type":"tool_result",...}]` | 一条 `role="tool"` + `tool_call_id` |

另外 `max_tokens` 在 Anthropic 是**必填**字段，不给直接 400。

## `base_url` 的容错

Anthropic 的惯例是 base_url **不含版本段**（`https://api.anthropic.com`），
但用惯了 OpenAI 的人会顺手写成带 `/v1` 的。所以这里做一个**明确的**容错：
末尾的 `/v1` 去掉再拼 —— 两种填法都对，且不猜别的东西。

## 思考模式（第十一批）

通道开了 `thinking` 且 `max_tokens` 允许时，请求带 `thinking` 参数 ——
Claude 的思考不是默认行为，不带参数就永远不会想。三条硬约束都在这里消化：

- `budget_tokens` 必须 ≥1024 且 **< max_tokens**：预算取 `max(1024, max_tokens//2)`；
  `max_tokens` ≤1024 时开不了思考，**不发参数也不报错**（与通道配置注释
  "不支持的模型上开了也不报错"同一口径）。
- 思考模式下 temperature 只接受 1 —— 直接**不发** temperature（默认即 1）。
- **思考块要原样回传**：带着 tool_use 的最后一条 assistant 消息必须以思考块
  开头（含签名），丢了 400。所以思考文本/签名按块攒齐，经
  `ChatChunk.thinking_block` 整块交给上层，再经 `Message.thinking_blocks`
  在工具循环里折回请求（见 types 的说明）。`redacted_thinking`（服务端
  判定不安全而加密的思考）同样原样回传 —— 它没有可显示的文本，只走回传。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from ai.core.errors import (
    AIError,
    AuthError,
    ProviderError,
    ProtocolError,
    RateLimitError,
    ServerError,
)
from ai.llm.base import ChatProvider, safe_int
from ai.llm.types import ChatChunk, ChatRequest, Message, ToolCallDelta, Usage

#: Anthropic 要求带版本头。`2023-06-01` 是当前稳定版。
ANTHROPIC_VERSION = "2023-06-01"

#: 流中途的 `error` 事件 → 本层错误类型。
#:
#: 为什么要分类：Anthropic 的 `overloaded_error`（服务端过载）**值得重试**，
#: 而 `invalid_request_error`（参数不合法）重试一万次也没用。
#: 把它们都塞进一个 ProtocolError，上层就只能无差别重试或干脆不重试 —— 两头都错。
#: 认不得的类型落回 `ProtocolError`（"格式不符合预期"），这是最保守的归类。
_STREAM_ERROR_MAP: dict[str, type[AIError]] = {
    "authentication_error": AuthError,
    "permission_error": AuthError,
    "rate_limit_error": RateLimitError,
    "overloaded_error": ServerError,
    "api_error": ServerError,
    "invalid_request_error": ProviderError,
}

#: Anthropic 的 `stop_reason` → 与 OpenAI `finish_reason` 对齐的口径。
#: ⚠️ 认不得的取值**原样透出**（项目约定：不猜、不吞），
#: 这样界面显示一个陌生英文词，至少能看出"服务端有了新取值、界面还没跟上"。
_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
}


def _parse_tool_input(arguments: str) -> dict[str, Any]:
    """把工具调用参数解析成对象 —— Anthropic 的 `input` 字段必须是对象。

    解析失败时给空对象，**不抛异常**：这时对话还能继续（模型会看到
    "参数是空的"并自己纠正），抛异常则整轮对话直接失败。
    """
    if not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class AnthropicProvider(ChatProvider):
    """走 `/v1/messages` 的一次调用。"""

    provider_name = "anthropic"

    def chat_stream(self, request: ChatRequest) -> Iterator[ChatChunk]:
        base = self.endpoint.base_url
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        url = f"{base}/v1/messages"

        system_text, messages = self._split_messages(request.messages)
        payload: dict[str, Any] = {
            "model": self._resolve_model(request),
            # Anthropic 必填；缺了直接 400
            "max_tokens": request.max_tokens,
            "messages": messages,
            "stream": True,
            "temperature": request.temperature,
        }
        if system_text:
            payload["system"] = system_text
        if request.tools:
            payload["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.parameters,
                }
                for tool in request.tools
            ]
        if request.thinking and request.max_tokens > 1024:
            # 思考模式：预算 ≥1024 且 < max_tokens；temperature 只接受 1，
            # 发了反而不合规 —— 直接不发（默认即 1）
            payload["thinking"] = {
                "type": "enabled",
                "budget_tokens": max(1024, request.max_tokens // 2),
            }
            payload.pop("temperature", None)

        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        connect_timeout, read_timeout = self._timeouts()
        what_i_was_doing = f"调用模型 {self._resolve_model(request)} 回答这一轮问题"

        # `message_start` 给的输入用量，要留到 `message_delta` 才能拼出完整用量
        prompt_tokens = 0
        saw_frame = False
        # 思考块按 `index` 攒：文本增量与签名增量分开到达，content_block_stop
        # 时才凑成一块完整证据（含签名）交给上层回传
        thinking_slots: dict[int, dict[str, str]] = {}

        for event in self._transport.post_sse(
            url,
            headers=headers,
            payload=payload,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            what_i_was_doing=what_i_was_doing,
        ):
            data = event.data.strip()
            if not data:
                continue
            try:
                parsed = json.loads(data)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue

            saw_frame = True
            kind = parsed.get("type")

            if kind == "message_start":
                message = parsed.get("message") or {}
                usage = message.get("usage") or {}
                prompt_tokens = safe_int(usage.get("input_tokens"))

            elif kind == "content_block_start":
                block = parsed.get("content_block") or {}
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    yield ChatChunk(
                        tool_call_delta=ToolCallDelta(
                            index=safe_int(parsed.get("index")),
                            id=str(block.get("id") or ""),
                            name=str(block.get("name") or ""),
                        )
                    )
                elif isinstance(block, dict) and block.get("type") == "redacted_thinking":
                    # 服务端加密的思考块：没有可显示文本，攒着原样回传
                    thinking_slots[safe_int(parsed.get("index"))] = {
                        "type": "redacted_thinking",
                        "data": str(block.get("data") or ""),
                    }

            elif kind == "content_block_delta":
                delta = parsed.get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                delta_type = delta.get("type")
                if delta_type == "text_delta":
                    text = delta.get("text") or ""
                    if text:
                        yield ChatChunk(delta=str(text))
                elif delta_type == "thinking_delta":
                    thought = delta.get("thinking") or ""
                    if thought:
                        slot = thinking_slots.setdefault(safe_int(parsed.get("index")),
                                                         {"type": "thinking",
                                                          "thinking": "", "signature": ""})
                        slot["thinking"] += str(thought)
                        yield ChatChunk(thinking_delta=str(thought))
                elif delta_type == "signature_delta":
                    slot = thinking_slots.setdefault(safe_int(parsed.get("index")),
                                                     {"type": "thinking",
                                                      "thinking": "", "signature": ""})
                    slot["signature"] += str(delta.get("signature") or "")
                elif delta_type == "input_json_delta":
                    yield ChatChunk(
                        tool_call_delta=ToolCallDelta(
                            index=safe_int(parsed.get("index")),
                            arguments_delta=str(delta.get("partial_json") or ""),
                        )
                    )

            elif kind == "content_block_stop":
                slot = thinking_slots.get(safe_int(parsed.get("index")))
                if slot:
                    block_out = dict(slot)
                    if block_out["type"] == "thinking" and not block_out.get("signature"):
                        # 没签名的思考块回传会被 API 拒 —— 不凑数，
                        # 只显示不回传（工具循环里宁可没有也不能带坏的）
                        block_out = {}
                    if block_out:
                        yield ChatChunk(thinking_block=block_out)
                    thinking_slots.pop(safe_int(parsed.get("index")), None)

            elif kind == "message_delta":
                delta = parsed.get("delta") or {}
                usage = parsed.get("usage") or {}
                completion_tokens = safe_int(
                    usage.get("output_tokens") if isinstance(usage, dict) else 0
                )
                raw_stop = delta.get("stop_reason") if isinstance(delta, dict) else None
                yield ChatChunk(
                    finish_reason=_STOP_REASON_MAP.get(str(raw_stop), str(raw_stop))
                    if raw_stop
                    else None,
                    usage=Usage(
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        total_tokens=prompt_tokens + completion_tokens,
                    ),
                )

            elif kind == "error":
                error = parsed.get("error") or {}
                detail = ""
                error_type = ""
                if isinstance(error, dict):
                    error_type = str(error.get("type") or "")
                    detail = f"{error_type} {error.get('message', '')}".strip()
                error_class = _STREAM_ERROR_MAP.get(error_type, ProtocolError)
                raise error_class(
                    f"模型服务在流中途报错：{detail or '（服务端没给细节）'}",
                    what_i_was_doing=what_i_was_doing,
                )

            elif kind == "message_stop":
                return

            # `ping` 及其它未知事件：忽略 —— 认不得的事件不该中断一轮对话

        if not saw_frame:
            raise ProtocolError(
                f"模型服务一个数据帧都没返回。请确认 base_url 是 API 地址"
                f"（Anthropic 惯例是 https://api.anthropic.com，不带 /v1）。"
                f"当前配置：{self.endpoint.base_url}",
                what_i_was_doing=what_i_was_doing,
            )

    # ------------------------------------------------------------------

    @staticmethod
    def _split_messages(
        messages: tuple[Message, ...],
    ) -> tuple[str, list[dict[str, Any]]]:
        """把统一词汇表翻译成 Anthropic 的 `(system, messages)`。

        system 抽出来放顶层；工具结果包成 `role="user"` 的 `tool_result` 块。
        """
        system_parts: list[str] = []
        converted: list[dict[str, Any]] = []

        for message in messages:
            if message.role == "system":
                if message.content:
                    system_parts.append(message.content)
                continue

            if message.role == "assistant" and message.tool_calls:
                blocks: list[dict[str, Any]] = []
                # 思考块在最前（API 硬要求：带 tool_use 的最后一条 assistant
                # 消息必须以思考块开头，含签名）—— 原样回传上一次调用攒下的
                # 证据，不重建不篡改
                blocks.extend(dict(b) for b in message.thinking_blocks)
                if message.content:
                    blocks.append({"type": "text", "text": message.content})
                for call in message.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.id,
                            "name": call.name,
                            "input": _parse_tool_input(call.arguments),
                        }
                    )
                converted.append({"role": "assistant", "content": blocks})
                continue

            if message.role == "tool":
                converted.append(
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "tool_result",
                                "tool_use_id": message.tool_call_id,
                                "content": message.content,
                            }
                        ],
                    }
                )
                continue

            converted.append({"role": message.role, "content": message.content})

        return "\n\n".join(system_parts), converted
