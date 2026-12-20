"""ai.llm · 模型适配层（多 Provider 统一接口）。

依据：设计方案 V6.2 §2753 的明文约束 ——
**"统一使用 OpenAI 兼容接口，不绑定任何服务商"**。

所以这里的主路只有一条：`openai_compat`。绝大多数云服务商
（DeepSeek / 通义 / 智谱 / 月之暗面 / 硅基流动 / 火山方舟 …）都提供
OpenAI 兼容端点，换服务商只需要改配置里的 `base_url` 与 `model`，代码一行不动。

`anthropic` 是**例外补的一条** —— Claude 的原生协议与 OpenAI 不兼容，
硬要用它的兼容端点会丢掉一部分能力（工具调用格式、system 的位置都不一样）。
两条并存，由配置里的 `provider` 字段选。

## 目录里各文件的分工

| 文件 | 管什么 |
|---|---|
| `types.py` | 本项目自己的最小词汇表（Message / ToolSpec / ChatChunk …） |
| `transport.py` | **唯一的出网点** —— 待裁定项 A-3 的唯一改动点 |
| `base.py` | Provider 抽象 + 把流折叠成整段的 `collect()` |
| `openai_compat.py` | OpenAI 兼容协议的翻译 |
| `anthropic.py` | Anthropic 原生协议的翻译 |
| `registry.py` | 按配置挑一个 provider 出来 |
"""

from __future__ import annotations

from ai.llm.base import ChatProvider, collect
from ai.llm.registry import PROVIDER_NAMES, build_provider
from ai.llm.types import (
    ChatChunk,
    ChatReply,
    ChatRequest,
    Message,
    ToolCall,
    ToolCallDelta,
    ToolSpec,
    Usage,
)

__all__ = [
    "ChatChunk",
    "ChatProvider",
    "ChatReply",
    "ChatRequest",
    "Message",
    "PROVIDER_NAMES",
    "ToolCall",
    "ToolCallDelta",
    "ToolSpec",
    "Usage",
    "build_provider",
    "collect",
]
