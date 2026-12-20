"""速查台视图模型 —— 界面层数据形状的唯一声明处。

字段名兼容现有 RPC dict（services.knowledge.payload_detail / payload_items
的键，extra 里的 prerequisites / analysis / opsec_tips 随详情上屏）。
转换唯一入口在 adapter.py；**本模块不做任何取数**。

缺哪段数据显哪段的诚实空态，不造占位假内容。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class StepVM:
    """一个执行步骤（payload 的 execution / tool 的 commands 同形）。"""

    order: int
    title: str
    command: str
    description: str = ""
    platform: str = ""
    platform_display: str = ""


@dataclass(slots=True)
class WafVariantVM(StepVM):
    """WAF 绕过变体（I-6：与普通步骤同形，标题前缀在渲染层加）。"""


@dataclass(slots=True)
class ChainStepVM:
    """攻击链步骤（无命令体：命令正文在 Payload 列表页签）。"""

    order: int
    title: str
    description: str = ""


@dataclass(slots=True)
class TutorialVM:
    """教程四段：overview/principle/usage/defense。

    上游数据的 vulnerability/exploitation/mitigation 由 adapter 映射过来；
    缺段渲染时整段跳过，全缺显诚实空态。
    """

    overview: str = ""
    principle: str = ""
    usage: str = ""
    defense: str = ""

    def has_content(self) -> bool:
        return any((self.overview, self.principle, self.usage, self.defense))


@dataclass(slots=True)
class PayloadVM:
    """详情聚合（payload / tool 两种 kind 共用，用 kind 区分渲染分支）。"""

    kind: str
    id: str
    title: str
    category: str = ""
    subcategory: str = ""
    tags: list[str] = field(default_factory=list)
    platform_display: str = ""
    difficulty_display: str = ""
    #: payload = extra.description（散文说明）；缺了回落 content 正文。
    content: str = ""
    #: 使用前确认（extra.prerequisites，成功语义浅底卡）。
    prerequisites: list[str] = field(default_factory=list)
    steps: list[StepVM] = field(default_factory=list)
    waf_variants: list[WafVariantVM] = field(default_factory=list)
    chain: list[ChainStepVM] = field(default_factory=list)
    #: 分析详解（extra.analysis + extra.opsec_tips）。
    analysis: str = ""
    opsec_tips: list[str] = field(default_factory=list)
    tutorial: TutorialVM = field(default_factory=TutorialVM)
    install: str = ""
    default_target: str = ""
    refs: list[tuple[str, str]] = field(default_factory=list)
    source: str = ""
    license: str = ""
    upstream_url: str = ""
    sync_status: str = ""
    sync_display: str = ""
    updated: str = ""
