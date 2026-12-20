"""ai.guard · AI 安全防护（设计方案 §3.7.3 / §5.10.2）。

本包只放"提示注入防护"这一类逻辑；越权拦截在核心侧闸门
（工具登记校验 + 白名单），输出过滤属对话编排的收尾责任。
"""

from .injection import (
    UNTRUSTED_CLOSE,
    UNTRUSTED_OPEN,
    contains_injection,
    mark_untrusted,
    strip_instructions,
)

__all__ = [
    "UNTRUSTED_OPEN",
    "UNTRUSTED_CLOSE",
    "contains_injection",
    "mark_untrusted",
    "strip_instructions",
]
