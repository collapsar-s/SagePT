"""通道连通性探测 —— 界面「测试」按钮与 `selftest --live` 共用的最小真实请求。

## 为什么探测走"真对话"而不是"列模型列表"

两条路都能验"连没连上"，但验到的东西不一样：

- `GET /models`：免费，但**验不到模型名对不对** —— base_url、密钥、模型名
  三处错一处，列表照样返回 200，用户点了"测试"显示成功，一对话就失败。
- 发一次极小的真对话：多花几十个 token，但**整条链路**（地址 → 密钥 → 模型名 →
  参数）都过了才叫成功 —— 和"用户真的开始对话"是同一条路。

配置中心要给用户的是"点完测试就敢去对话"的把握，所以走后者。
代价写在这里也写进界面提示：每次测试消耗一次极小额的真实请求。

## 为什么在这里而不在 `transport.py`

transport 是**唯一出网点**（A-3 的唯一改动点），管"怎么发"；
本模块管"发什么、怎么算成功"，复用 provider 的协议翻译 ——
探测与真实对话走同一条代码路径，不存在"测试通过但对话协议不同"的分叉。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from ai.core.config import LLMEndpoint
from ai.core.errors import AIError
from ai.llm.base import Transport, collect
from ai.llm.registry import build_provider
from ai.llm.types import ChatRequest, Message

#: 探测用的固定问题。要一个**确定的短答案**：长回答既费额度又难判断通没通。
_PROBE_PROMPT = "请只回复两个字：收到"

#: 探测的 max_tokens 上限。够回答"收到"两个字即可，防止模型长篇大论。
PROBE_MAX_TOKENS = 32


@dataclass(frozen=True)
class ProbeOutcome:
    """一次探测的结果。失败时 `detail` 是**给人看的**完整原因（含"想做什么"）。"""

    ok: bool
    detail: str
    elapsed_seconds: float
    error_code: str = ""
    #: 服务端给了用量就带上（流式下常为 None，见 `Usage` 的说明）。
    total_tokens: int | None = None


def probe_channel(
    endpoint: LLMEndpoint,
    api_key: str,
    *,
    transport: Transport | None = None,
) -> ProbeOutcome:
    """对单个通道发一次极小的真实对话，回答"这条通道现在通不通"。

    ⚠️ 会发真实请求、消耗额度（几十个 token 量级）。
    `transport` 只在测试里传（喂假帧，不联网）。
    """
    provider = build_provider(endpoint, api_key, transport=transport)
    request = ChatRequest(
        messages=(Message(role="user", content=_PROBE_PROMPT),),
        model=endpoint.model,
        temperature=0.0,
        max_tokens=PROBE_MAX_TOKENS,
    )

    started = time.monotonic()
    try:
        reply = collect(provider.chat_stream(request))
    except AIError as exc:
        elapsed = time.monotonic() - started
        return ProbeOutcome(
            ok=False,
            detail=str(exc),
            elapsed_seconds=elapsed,
            error_code=exc.code,
        )

    elapsed = time.monotonic() - started
    text = reply.text.strip()
    total = reply.usage.total_tokens if reply.usage is not None else None
    detail = f"模型回复「{text[:40] or '（空）'}」"
    if total is not None:
        detail += f"，本次用量 {total} tokens"
    return ProbeOutcome(ok=True, detail=detail, elapsed_seconds=elapsed, total_tokens=total)
