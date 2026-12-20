"""RRF 融合（Reciprocal Rank Fusion）—— 纯函数，不碰网络、不碰库。

## 口径（已定，引用不重议）

- **分数阈值取消**（设计 C-20）：不再按相似度分数截断 —— 分数没有跨查询可比性，
  阈值只会制造"有时多几条、有时全没有"的不可预期。改用 **排名** 融合 +
  `min_results`（保底条数）+ `top_k`（上限）。
- **动态权重**：两路的权重按查询形态调整 —— 这是"一句话 vs 精确标识符"的
  两种典型查询的折中：
  - 查询像 **精确标识符 / 命令**（`CVE-2021-44228`、`nmap -sT 1.2.3.4`、含
    `-`/`/`/`=` 这类命令符号）→ 关键词路为主：BM25 对字面命中天然准；
  - 查询是 **自然语言**（含中文、或 ≥3 个词的句子）→ 语义路为主：字面对不上
    也要按"意思"命中；
  - 其余（单个短词）→ 均衡。
  权重是启发式、可调的（在这一个函数里，有单测钉行为），不是玄学。

## 融合公式

    score(chunk) = Σ  w_route / (RRF_K + rank_in_route)

`RRF_K = 60` 是标准经验常数（排名越靠前贡献越大、且不同路之间量级可比）。
两路的命中按 `chunk_id` 对齐去重 —— 两路同时看好的，融合分最高。
"""

from __future__ import annotations

import re
from typing import Any

#: RRF 常数（标准经验值：平滑排名差距，让两路量级可比）。
RRF_K = 60

#: 查询形态启发式：标识符 / 命令特征。
_IDENTIFIER_LIKE = re.compile(
    r"CVE-\d{4}-\d{4,}"          # CVE 编号
    r"|(?:^|\s)-{1,2}[A-Za-z]"   # 命令行参数（-sT / --tamper）
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"  # IPv4
)
_CJK = re.compile(r"[\u4e00-\u9fff]")


def query_weights(query: str) -> tuple[float, float]:
    """按查询形态给两路权重，返回 (w_bm25, w_semantic)。和恒为 1。"""
    q = (query or "").strip()
    if not q:
        return (0.5, 0.5)
    if _IDENTIFIER_LIKE.search(q) or "/" in q or "=" in q:
        return (0.7, 0.3)
    if _CJK.search(q) or len(q.split()) >= 3:
        return (0.4, 0.6)
    return (0.5, 0.5)


def rrf_fuse(bm25: list[dict[str, Any]], semantic: list[dict[str, Any]], *,
             top_k: int = 5, min_results: int = 3,
             weights: tuple[float, float] | None = None) -> list[dict[str, Any]]:
    """把两路命中融合成一个有序清单。

    两路输入都按相关度**从高到低**排列（bm25 的 rank 分越小越相关，调用方
    传进来的顺序已经排好 —— 这里只看位置）。命中字典按引用返回、附 `rank`
    （融合分，越大越相关）与 `via`（命中来源：bm25 / semantic / both）。

    条数：`top_k` 是上限；候选不足时以 `min_results` 为保底（有多少给多少，
    **绝不填充假结果**）。
    """
    w_bm25, w_sem = weights if weights is not None else (0.5, 0.5)
    scores: dict[str, float] = {}
    best: dict[str, dict[str, Any]] = {}
    via: dict[str, set[str]] = {}

    for route, weight, hits in (("bm25", w_bm25, bm25), ("semantic", w_sem, semantic)):
        for pos, hit in enumerate(hits, start=1):
            cid = str(hit.get("chunk_id") or "")
            if not cid:
                continue
            scores[cid] = scores.get(cid, 0.0) + weight / (RRF_K + pos)
            via.setdefault(cid, set()).add(route)
            # 同 id 两路都有时，保留信息更全的那份（字段多的赢 —— 语义路富化后更全）
            cur = best.get(cid)
            if cur is None or len(hit) > len(cur):
                base = dict(cur or {})
                base.update(hit)
                best[cid] = base

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    out: list[dict[str, Any]] = []
    for cid, score in ordered:
        if len(out) >= top_k:
            break
        hit = dict(best[cid])
        hit["rank"] = score
        routes = via[cid]
        hit["via"] = "both" if len(routes) > 1 else next(iter(routes))
        out.append(hit)

    # min_results 保底：候选还在（没进 top_k 窗口）就继续按融合序给足；
    # top_k 是硬上限 —— 保底不许突破它；候选不足时有多少给多少，绝不填假结果。
    taken = {str(h.get("chunk_id")) for h in out}
    while len(out) < min_results and len(out) < top_k:
        candidate = next(((cid, score) for cid, score in ordered
                          if cid not in taken), None)
        if candidate is None:
            break
        cid, score = candidate
        hit = dict(best[cid])
        hit["rank"] = score
        routes = via[cid]
        hit["via"] = "both" if len(routes) > 1 else next(iter(routes))
        out.append(hit)
        taken.add(cid)
    return out
