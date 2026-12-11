"""OpenAI 兼容协议的翻译（主路）。

## 为什么它是主路

设计方案 §2753 的明文约束：**"统一使用 OpenAI 兼容接口，不绑定任何服务商"**。
现实也支持这条 —— DeepSeek / 通义 / 智谱 / 月之暗面 / 硅基流动 / 火山方舟
都提供 OpenAI 兼容端点，换服务商只改配置里的 `base_url` 与 `model`。

## 请求形状（三个容易踩的点）

1. **`base_url` 要写到版本段为止**（如 `https://api.deepseek.com/v1`），
   本实现只在它后面拼 `/chat/completions`。不做"自动补 /v1"这种猜测 ——
   有的服务商版本段是 `/api/paas/v4`，猜错比不猜更难查。
2. **不发 `stream_options`**。它是 OpenAI 的扩展字段，开了才能在流式下拿到
   真实 token 用量，但**不是所有兼容实现都支持**，不支持时直接 400。
   为了"换一家就能用"这个更重要的目标，这里不发 —— 代价是流式下用量常常缺失，
   由 `Usage` 的注释说明、上层按估算处理。
3. **`tool_calls` 在流式下是分片的**，按 `index` 归并，不要按到达顺序拼。

## 思考增量（第十一批）

各家对"答前思考"的字段名没统一：DeepSeek / 智谱 / 硅基流动用
`reasoning_content`，OpenRouter 等用 `reasoning`。这里两个都认（同帧不会
两个都出现，认到哪个算哪个）—— 但**请求层面不发任何私有参数**：
未知字段在严格的兼容实现上直接 400。思考是否出现取决于模型本身
（DeepSeek-R1 等天然吐），通道开关只保证"吐了就解析、解析了就显示"。
`reasoning_content` **不回传**进历史（各家文档同口径），所以这里不把它
塞进消息 —— 它只走显示与落账。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from ai.core.errors import ProtocolError
from ai.llm.base import ChatProvider, safe_int
from ai.llm.types import ChatChunk, ChatRequest, Message, ToolCallDelta, Usage


class OpenAICompatProvider(ChatProvider):
    """走 `/chat/completions` 的一次调用。"""

    provider_name = "openai_compat"

    def chat_stream(self, request: ChatRequest) -> Iterator[ChatChunk]:
        url = f"{self.endpoint.base_url}/chat/completions"
        payload = self._build_payload(request)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        connect_timeout, read_timeout = self._timeouts()
        what_i_was_doing = f"调用模型 {self._resolve_model(request)} 回答这一轮问题"

        saw_frame = False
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
            if data == "[DONE]":
                return

            try:
                parsed = json.loads(data)
            except json.JSONDecodeError:
                # 有的服务商会往流里插非 JSON 的心跳行。跳过而不是中断整轮对话 ——
                # 心跳不代表出错，中断会把一次本来正常的回答变成失败。
                continue

            if not isinstance(parsed, dict):
                continue
            saw_frame = True
            yield from self._parse_frame(parsed)

        if not saw_frame:
            raise ProtocolError(
                f"模型服务一个数据帧都没返回。请确认 base_url 是 API 地址"
                f"（多数要写到版本段，如 https://api.deepseek.com/v1），"
                f"而不是网页地址。当前配置：{self.endpoint.base_url}",
                what_i_was_doing=what_i_was_doing,
            )

    # ------------------------------------------------------------------

    def _build_payload(self, request: ChatRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._resolve_model(request),
            "messages": [self._to_message(m) for m in request.messages],
            "stream": True,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in request.tools
            ]
        return payload

    @staticmethod
    def _to_message(message: Message) -> dict[str, Any]:
        if message.role == "assistant" and message.tool_calls:
            return {
                "role": "assistant",
                # 只调工具不说话的回复，content 为 null 才是合规形状
                "content": message.content or None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in message.tool_calls
                ],
            }
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id,
                "content": message.content,
            }
        return {"role": message.role, "content": message.content}

    @staticmethod
    def _parse_usage(raw: Any) -> Usage | None:
        if not isinstance(raw, dict):
            return None
        prompt = safe_int(raw.get("prompt_tokens"))
        completion = safe_int(raw.get("completion_tokens"))
        total = safe_int(raw.get("total_tokens")) or (prompt + completion)
        return Usage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        )

    @classmethod
    def _parse_frame(cls, parsed: dict[str, Any]) -> list[ChatChunk]:
        """把一帧 JSON 翻译成 0..N 个 `ChatChunk`。

        为什么返回列表：一帧里可能同时带文本与多个工具调用分片，
        压成一个会丢信息。
        """
        chunks: list[ChatChunk] = []
        usage = cls._parse_usage(parsed.get("usage"))

        choices = parsed.get("choices") or []
        if not choices:
            # 服务商在流末尾补的"用量帧"：没有 choices，只有 usage
            if usage is not None:
                chunks.append(ChatChunk(usage=usage))
            return chunks

        choice = choices[0]
        if not isinstance(choice, dict):
            return chunks

        delta = choice.get("delta") or {}
        if isinstance(delta, dict):
            text = delta.get("content")
            if text:
                chunks.append(ChatChunk(delta=str(text)))

            # 思考增量：reasoning_content（DeepSeek 系）优先，reasoning
            # （OpenRouter 系）兜底 —— 同帧只认一个，都是"答前思考"
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            if thought:
                chunks.append(ChatChunk(thinking_delta=str(thought)))

            raw_calls = delta.get("tool_calls") or []
            if isinstance(raw_calls, list):
                for raw_call in raw_calls:
                    if not isinstance(raw_call, dict):
                        continue
                    function = raw_call.get("function") or {}
                    chunks.append(
                        ChatChunk(
                            tool_call_delta=ToolCallDelta(
                                index=safe_int(raw_call.get("index")),
                                id=str(raw_call.get("id") or ""),
                                name=str(function.get("name") or ""),
                                arguments_delta=str(function.get("arguments") or ""),
                            )
                        )
                    )

        finish_reason = choice.get("finish_reason")
        if finish_reason:
            chunks.append(ChatChunk(finish_reason=str(finish_reason), usage=usage))

        return chunks
