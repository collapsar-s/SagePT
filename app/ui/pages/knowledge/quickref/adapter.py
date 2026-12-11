"""RPC dict → 视图模型 的唯一换数点。

纪律：
    · 只读 dict，逐键 .get() 容错 —— B3 教训：深链打通后任意条目都会被
      渲染到，手写导入的条目可能整段没有 tutorial / attack_chain，
      直取键在这里等于必炸；
    · 不做任何取数、不碰 services（adapter 的输入由调用方喂）；
    · 说明性散文原样透传，不改写不截断。
"""

from __future__ import annotations

from typing import Any

from .....infrastructure.rpc import mapping
from .view_model import (
    ChainStepVM,
    PayloadVM,
    StepVM,
    TutorialVM,
    WafVariantVM,
)


def _step(raw: dict[str, Any], order: int) -> StepVM:
    platform = str(raw.get("platform", "") or "")
    return StepVM(
        order=order,
        title=str(raw.get("title", "") or ""),
        command=str(raw.get("command", "") or ""),
        description=str(raw.get("description", "") or ""),
        platform=platform,
        platform_display=mapping.quickref_platform(platform),
    )


def payload_from_detail(d: dict[str, Any]) -> PayloadVM:
    """payload 详情 → 视图模型。缺字段显缺段，不让详情页炸掉。"""
    extra = d.get("extra") or {}
    steps = [_step(s, i) for i, s in enumerate(d.get("execution") or [], start=1)
             if isinstance(s, dict)]
    variants = []
    for i, v in enumerate(d.get("waf_variants") or [], start=1):
        if not isinstance(v, dict) or not v.get("command"):
            continue
        v_platform = str(v.get("platform", "") or "")
        variants.append(WafVariantVM(
            order=i,
            title=str(v.get("title", "") or ""),
            command=str(v.get("command", "") or ""),
            description=str(v.get("description", "") or ""),
            platform=v_platform,
            platform_display=mapping.quickref_platform(v_platform),
        ))
    chain = []
    for i, a in enumerate(extra.get("attack_chain") or [], start=1):
        if not isinstance(a, dict):
            continue
        chain.append(ChainStepVM(
            order=i,
            title=str(a.get("title", "") or ""),
            description=str(a.get("description", "") or ""),
        ))
    tut_raw = extra.get("tutorial") or {}
    tutorial = TutorialVM(
        overview=str(tut_raw.get("overview", "") or ""),
        principle=str(tut_raw.get("vulnerability", "") or ""),
        usage=str(tut_raw.get("exploitation", "") or ""),
        defense=str(tut_raw.get("mitigation", "") or ""),
    )
    refs = []
    for r in extra.get("refs") or []:
        if isinstance(r, dict):
            refs.append((str(r.get("title", "") or "参考"),
                         str(r.get("url", "") or "")))
    # 说明散文优先 extra.description（上游原文），缺了回落 content 正文。
    content = str(extra.get("description", "") or "").strip() \
        or str(d.get("content", "") or "")
    return PayloadVM(
        kind="payload",
        id=str(d.get("id", "")),
        title=str(d.get("title", "") or ""),
        category=str(d.get("category", "") or ""),
        subcategory=str(d.get("subcategory", "") or ""),
        tags=[str(t) for t in (d.get("tags") or []) if str(t).strip()],
        platform_display=str(d.get("platform_display", "") or ""),
        difficulty_display=str(d.get("difficulty_display", "") or ""),
        content=content,
        prerequisites=[str(x) for x in (extra.get("prerequisites") or [])
                       if str(x).strip()],
        steps=steps,
        waf_variants=variants,
        chain=chain,
        analysis=str(extra.get("analysis", "") or ""),
        opsec_tips=[str(x) for x in (extra.get("opsec_tips") or [])
                    if str(x).strip()],
        tutorial=tutorial,
        default_target=str(d.get("default_target", "") or ""),
        source=str(d.get("source", "") or ""),
        license=str(d.get("license", "") or ""),
        upstream_url=str(d.get("upstream_url", "") or ""),
        sync_status=str(d.get("sync_status", "") or ""),
        sync_display=str(d.get("sync_display", "") or ""),
        updated=str(d.get("updated", "") or ""),
    )


def tool_from_detail(d: dict[str, Any]) -> PayloadVM:
    """tool 详情 → 视图模型（commands 复用 StepVM；install 单独成页签）。"""
    extra = d.get("extra") or {}
    steps = [_step(c, i) for i, c in enumerate(d.get("commands") or [], start=1)
             if isinstance(c, dict)]
    refs = [(str(r.get("title", "") or "参考"), str(r.get("url", "") or ""))
            for r in (d.get("refs") or []) if isinstance(r, dict)]
    return PayloadVM(
        kind="tool",
        id=str(d.get("id", "")),
        title=str(d.get("title", "") or ""),
        category=str(d.get("category", "") or ""),
        tags=[str(t) for t in (extra.get("tags") or []) if str(t).strip()],
        platform_display=str(d.get("platform_display", "") or ""),
        content=str(extra.get("description", "") or ""),
        steps=steps,
        install=str(d.get("install", "") or ""),
        source=str(d.get("source", "") or ""),
        license=str(d.get("license", "") or ""),
        upstream_url=str(d.get("upstream_url", "") or ""),
        refs=refs,
        sync_status=str(d.get("sync_status", "") or ""),
        sync_display=str(d.get("sync_display", "") or ""),
        updated=str(d.get("updated", "") or ""),
    )


def detail_from_rpc(d: dict[str, Any]) -> PayloadVM:
    """按 kind 分派（对外唯一入口）。未知 kind 按 payload 处理（诚实降级）。"""
    if d.get("kind") == "tool":
        return tool_from_detail(d)
    return payload_from_detail(d)


def group_entries(items: list[dict[str, Any]]) -> list[tuple[str, list[dict]]]:
    """列表行按分类分组（保持首现顺序）—— 内网辅助范式的树直接吃它。

    树 = 顶级「分类名（N）」+ 叶子=条目；分类名与条目 id 都来自服务端
    真数据行，这里不做任何加工与去重改名。
    """
    groups: dict[str, list[dict]] = {}
    for it in items:
        cat = str(it.get("category", "") or "") or "未分类"
        groups.setdefault(cat, []).append(it)
    return list(groups.items())
