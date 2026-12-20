"""对话出网的唯一出口 —— 出网口选项②的"老口子"（2026-10-03 所有者拍板）。

## 这个文件为什么单独存在

设计方案 §8.2 铁律 2 要求"Python 不自行出网"，而调用模型 API **必然**是一次对外请求。
方案 §3.5.3 把这个矛盾登记为待裁定项 **A-3**，两个选项：

- **A**：模型出站走 Go 的 `outbound.DialChecked`（一致性最好，但需扩授权语义 ——
  `DialChecked` 的授权集是"按任务声明的目标与端口"发的，而"模型 API 端点"
  不是扫描目标，语义不匹配）
- **B**：Python 侧 `httpx` 直连（简单，但要设计里明确豁免）

## 本批次（P0-1）暂按 B 实现，理由

1. P0-1 的验收判据是"**能连上模型服务**"。走 A 要先改 Go 出站层 + 扩授权语义，
   那是另一批工作量，会把"接通模型"这件事拖到好几个批次之后。
2. A-3 至今未裁定。既然如此，就把出网**收敛到唯一一个文件** ——
   无论最后裁定走哪条，改动范围都只有这一个文件，`ai/llm/` 其余部分不用动。
3. 设计 §8.2 铁律 2 的原文是"不得自行发起对**目标**的网络请求"。
   模型 API 端点不是扫描目标 —— 这句话**字面上**没有禁止这件事，
   但也没有明确豁免它，所以它仍然是一条待裁定项，不是一条已解决项。

⚠️ **A-3 裁定后，只需要替换本模块的两个函数**（`post_sse` / `post_json`）。

## 出网铁律（2026-10-03 起按选项② 改写，交接文档 §六.1）

**`ai/` 下只有两个文件允许直接出网**：

- **对话出网唯一出口 = 本文件**（`ai/llm/transport.py`）；
- **模型下载唯一出口 = `ai/embedding/download.py`**（向量批新建；
  `huggingface_hub` 拉模型 + sha256 校验 + 出网台账都在那一处）。

除这两个文件外，`ai/` 下**不允许**出现任何 `httpx` / `requests` / `socket` /
`urllib` 的直接使用。这条有静态检查盯着（`tests/unit/test_ai_llm.py` 的
`TestBoundaries`，放行**且仅放行**这两个文件），不是靠自觉。

## 为什么要把 HTTP 错误翻译成本层错误

`httpx` 的异常类型是"传输层的词汇"，上层不该认识它。
翻译之后，上层只需要问一句 `err.retryable` 就知道该不该重试 ——
这正是 `ai/core/errors.py` 里那套分类存在的意义。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, NamedTuple

import httpx

from ai.core.errors import (
    AIError,
    AuthError,
    ProviderError,
    RateLimitError,
    ServerError,
    TransportError,
)

#: 服务端错误正文回显的长度上限。
#: 为什么截断：错误正文可能很长（有的服务商回一大段 HTML），
#: 而它最终会进日志、进界面提示条 —— 不截断会把提示条撑爆。
_BODY_SNIPPET_LIMIT = 300


class SSEEvent(NamedTuple):
    """一帧 SSE 事件。`event` 缺省时按规范取 `"message"`。"""

    event: str
    data: str


def _classify(status: int, body: str, what_i_was_doing: str) -> AIError:
    """把 HTTP 状态码翻译成本层错误类型。"""
    snippet = body.strip().replace("\n", " ")[:_BODY_SNIPPET_LIMIT]

    if status in (401, 403):
        return AuthError(
            f"模型服务拒绝了密钥（HTTP {status}）。"
            f"请确认密钥正确、且对该模型有权限。服务端原话：{snippet or '（无）'}",
            what_i_was_doing=what_i_was_doing,
        )
    if status == 429:
        return RateLimitError(
            f"模型服务限流（HTTP 429），稍后重试可能就好了。"
            f"服务端原话：{snippet or '（无）'}",
            what_i_was_doing=what_i_was_doing,
        )
    if status >= 500:
        return ServerError(
            f"模型服务自己出错了（HTTP {status}），稍后重试可能就好了。"
            f"服务端原话：{snippet or '（无）'}",
            what_i_was_doing=what_i_was_doing,
        )
    return ProviderError(
        f"模型服务认为这次请求不合法（HTTP {status}）。"
        f"常见原因：模型名写错、base_url 少了版本段（如 /v1）、参数超出该模型范围。"
        f"服务端原话：{snippet or '（无）'}",
        what_i_was_doing=what_i_was_doing,
    )


def _wrap_httpx_error(exc: httpx.HTTPError, what_i_was_doing: str) -> AIError:
    """把 httpx 的异常翻译成本层错误。"""
    if isinstance(exc, httpx.TimeoutException):
        return TransportError(
            f"连接模型服务超时（{type(exc).__name__}）。"
            f"可能是网络慢、代理干扰，或 base_url 指到了不通的地址",
            what_i_was_doing=what_i_was_doing,
        )
    if isinstance(exc, httpx.ConnectError):
        return TransportError(
            "连不上模型服务。可能是断网、DNS 解析失败，或 base_url 写错了地址",
            what_i_was_doing=what_i_was_doing,
        )
    return TransportError(
        f"调用模型服务时网络层出错：{exc}",
        what_i_was_doing=what_i_was_doing,
    )


def _iter_sse(lines: Iterator[str]) -> Iterator[SSEEvent]:
    """把行流解析成 SSE 事件流（按 WHATWG 规范简化实现）。

    规则来自规范，只取用得上的部分：
    - 空行 = 一帧结束，派发
    - 以 `:` 开头 = 注释（有些服务商拿它当心跳），忽略
    - `field: value`，冒号后**最多**去掉一个空格（不是 strip）
    - 多行 `data:` 用 `\\n` 连接
    - `id` / `retry` 本层用不到，忽略
    """
    event_name = ""
    data_lines: list[str] = []

    for line in lines:
        if line == "":
            if data_lines:
                yield SSEEvent(event_name or "message", "\n".join(data_lines))
            event_name = ""
            data_lines = []
            continue

        if line.startswith(":"):
            continue

        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]

        if field == "event":
            event_name = value
        elif field == "data":
            data_lines.append(value)

    # 流没有以空行收尾时，别把最后一帧丢掉 —— 有的服务商就是这么发的。
    if data_lines:
        yield SSEEvent(event_name or "message", "\n".join(data_lines))


def post_sse(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    connect_timeout: float,
    read_timeout: float,
    what_i_was_doing: str,
) -> Iterator[SSEEvent]:
    """发一次流式请求，逐帧吐 SSE 事件。

    ⚠️ 这是 A-3 的改动点之一。若裁定走 Go 出口，本函数的实现要换成
    "把请求交给 Go、从 stdio 读回帧"，但**函数签名与语义不变** ——
    这正是把出网收敛到本模块的意义。
    """
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    try:
        with httpx.Client(timeout=timeout) as client:
            with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", errors="replace")
                    raise _classify(response.status_code, body, what_i_was_doing)
                yield from _iter_sse(response.iter_lines())
    except httpx.HTTPError as exc:
        raise _wrap_httpx_error(exc, what_i_was_doing) from exc


def post_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    connect_timeout: float,
    read_timeout: float,
    what_i_was_doing: str,
) -> dict[str, Any]:
    """发一次普通（非流式）请求，返回解析后的 JSON。

    当前 `ai/llm/` 的 provider 只走流式（见 `base.py` 的说明），
    这个函数是给"不想自己解析 SSE 的一次性探测"用的 ——
    例如 `ai/selftest.py --live` 想拿到确定的 usage。

    ⚠️ 这也是 A-3 的改动点之一，规则同 `post_sse`。
    """
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(url, headers=headers, json=payload)
            if response.status_code >= 400:
                raise _classify(response.status_code, response.text, what_i_was_doing)
            try:
                parsed = response.json()
            except json.JSONDecodeError as exc:
                raise ProviderError(
                    f"模型服务返回的不是 JSON（{exc}）—— "
                    f"多半是 base_url 指到了网页而不是 API 端点",
                    what_i_was_doing=what_i_was_doing,
                ) from exc
    except httpx.HTTPError as exc:
        raise _wrap_httpx_error(exc, what_i_was_doing) from exc

    if not isinstance(parsed, dict):
        raise ProviderError(
            f"模型服务返回的 JSON 顶层不是对象，而是 {type(parsed).__name__}",
            what_i_was_doing=what_i_was_doing,
        )
    return parsed
