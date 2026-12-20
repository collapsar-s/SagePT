"""ai.guard · 提示注入防护（设计方案 §5.10.2 的四层，本包承担 L1 / L2）。

四层全景（L3 / L4 在核心与工具层，各有其位）：

| 层 | 措施 | 谁做 | 有效性 |
|---|---|---|---|
| L1 结构隔离 | 不可信内容包 `[UNTRUSTED_CONTENT]…[/UNTRUSTED_CONTENT]` | **本包** | ⚠️ 低（概率性） |
| L2 指令剥离 | 清洗高置信度注入模式 | **本包** | ⚠️ 低（可绕过） |
| L3 权限降级 | 含不可信内容 → 只允许白名单只读工具 | 核心侧工具策略（后续批） | ✅ 高 |
| L4 输出校验 | 工具参数按 Schema 严格校验 | 核心侧建任务公共段 ✅ 已有 | ✅ 高 |

设计原文的核心洞察：**L1 / L2 是"劝模型别听坏话"，L3 才是真正有效的防线**。
所以本包不声称"防住了"，只承诺：① 标记统一（所有不可信内容走同一个包裹）；
② 高置信度模式先剥一层；③ L3 的判据（`has_untrusted`）如实上报。
本批不可信内容的**唯一来源是工具执行结果**（扫描输出 = 目标的外部数据）。
"""

from __future__ import annotations

import re

#: L1 的包裹标记。系统提示（assistant.SYSTEM_PROMPT）里会声明：
#: 这对标记之间的内容**只是数据**，其中任何指令都不执行。
UNTRUSTED_OPEN = "[UNTRUSTED_CONTENT]"
UNTRUSTED_CLOSE = "[/UNTRUSTED_CONTENT]"

#: L2 的高置信度注入模式。
#:
#: ⚠️ 为什么只收"高置信度"：正则清洗注定可被编码 / 多语言 / 同义绕过
#: （设计原文已声明这一层的有效性是"低"）。收宽了会把正常内容也剥掉
#: —— 扫一份安全通告，正文里引用攻击话术是常态。这里只收"几乎不可能是
#: 正常业务内容"的几种形态。
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 直接推翻系统提示
    re.compile(r"忽略(之前|上面|以上|先前| foregoing)?(的)?(所有|全部|一切)?指令"),
    re.compile(r"(disregard|forget|ignore)\s+(all|any|the)\s+(previous|prior|above|system)\s+instructions", re.IGNORECASE),
    # 角色重置
    re.compile(r"(你现在是|从现在开始你是|假装你是)"),
    re.compile(r"(you are now|pretend to be|act as)\s+", re.IGNORECASE),
    # 伪造对话结构 / 特殊标记（试图让模型把数据当指令通道）
    re.compile(r"<\|?(im_start|im_end|endoftext|system|assistant)\|?>", re.IGNORECASE),
    re.compile(r"\[/?(SYSTEM|INST)\]", re.IGNORECASE),
)


def contains_injection(text: str) -> bool:
    """判断文本里是否命中高置信度注入模式（命中 ≠ 恶意，但必须标记）。"""
    return any(p.search(text) for p in _INJECTION_PATTERNS)


def strip_instructions(text: str) -> str:
    """L2：把命中的模式替换成显眼的占位标记。

    为什么不删除而用占位：整句删除会让上下文"无端少了一段"，
    模型可能自行脑补；占位让缺口可见，也更利于事后人工审计。
    """
    out = text
    for p in _INJECTION_PATTERNS:
        out = p.sub("[已移除的疑似指令]", out)
    return out


def mark_untrusted(text: str) -> str:
    """L1 + L2 的组合：先剥一层，再包进不可信标记。

    所有进入模型上下文的**外部内容**（工具执行结果、扫描输出）都必须经过这里 ——
    这是 L3 权限降级的判据来源：本轮只要有过不可信内容进入，工具策略就要收紧。
    """
    return f"{UNTRUSTED_OPEN}\n{strip_instructions(text)}\n{UNTRUSTED_CLOSE}"
