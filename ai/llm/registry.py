"""按配置挑一个 provider 出来。

## 为什么用注册表而不是 if/elif

"加一家服务商要改几个地方"是这类代码最容易失控的地方 —— 改漏一处不会报错，
只会在用户真的选了那家时才发现。

注册表把"有哪些 provider"收敛成**一处事实**：
`PROVIDER_NAMES` 与 `ai/core/config.py` 的 `SUPPORTED_PROVIDERS`
是同一个清单的两个视图，有单测盯着它们不许分叉。
"""

from __future__ import annotations

from ai.core.config import LLMEndpoint
from ai.core.errors import ConfigError
from ai.llm.anthropic import AnthropicProvider
from ai.llm.base import ChatProvider, Transport
from ai.llm.openai_compat import OpenAICompatProvider

#: provider 名 → 实现类。加一家只需在这里加一行。
_REGISTRY: dict[str, type[ChatProvider]] = {
    OpenAICompatProvider.provider_name: OpenAICompatProvider,
    AnthropicProvider.provider_name: AnthropicProvider,
}

#: 支持的 provider 名（给报错信息与自检用）
PROVIDER_NAMES: tuple[str, ...] = tuple(sorted(_REGISTRY))


def build_provider(
    endpoint: LLMEndpoint,
    api_key: str,
    *,
    transport: Transport | None = None,
) -> ChatProvider:
    """按 `endpoint.provider` 造一个 provider。

    `transport` 只在测试里传（喂假帧，不联网）。
    """
    implementation = _REGISTRY.get(endpoint.provider)
    if implementation is None:
        raise ConfigError(
            f"不认识的 provider：{endpoint.provider!r}。可选值：" + " / ".join(PROVIDER_NAMES),
            what_i_was_doing="按配置挑选模型适配器",
        )
    return implementation(endpoint, api_key, transport=transport)
