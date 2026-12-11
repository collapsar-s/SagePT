"""混合检索编排：关键词路 + 语义路 + RRF 融合 + 富化。

## 语义路的门（D-27 第②③道，缺一道就是"静默返回错误结果"）

每次查询**都**核对（不是启动时查一次就完 —— 运行中模型/库被换不会触发启动校验）：

- **第②道（检索时指纹校验）**：向量库登记的 `model_id`（collection metadata，
  批次②写入）与当前编码器指纹不符 → **立即降级纯关键词 + 返回原因**。
  维度恰好相同时向量会"能查但结果是错的"—— 这是设计点名的静默失效，绝不允许。
- **第③道（维度硬校验）**：登记的 `embed_dim` 与编码器维度不一致 → 同样降级
  并显式报因（向量比对在维度不符时本就该报错，但"恰好相同"的坐标系错配
  只有指纹这道闸能拦 —— 两道互相兜底）。

降级**不是错误**：关键词检索永远可用，界面/对话照常工作 —— 这就是已定的
"功能降级"口径。但降级必须**带原因**（`semantic_note`），绝不静默。

## 与谁共用

`rag.search` 专线 handler（界面检索经核心转发到这里）与 AI 对话路径
（`ai/retrieval/knowledge.py`）共用本函数 —— 全产品只有这一条融合路。
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from ai.embedding.encoder import Encoder, ModelNotAvailable
from ai.embedding.store import VectorStore
from ai.rag.fuse import query_weights, rrf_fuse
from ai.retrieval.knowledge import search_bm25

logger = logging.getLogger(__name__)

#: 融合候选池：每路一次取多宽（2026-10-05 真机验收后收紧：500/200 → 120/60）。
#: 池是"相关候选窗口"，不是越大越好 —— 窗口按 Payloader 全量库（9129 切片）
#: 定的话，小库会被语义路一次捞进大半（真机 42 篇=342 切片，200/342≈58%），
#: 融合又没有相关性截断（C-20 取消分数阈值）→ 整库都被排出名次，翻出 20 页
#: 噪声尾。收紧后 total_hits = 两路池内候选的去重数（"相关候选总数"），仍是
#: 如实口径：宁少报不虚报（proto total_hits 注释同源）。
#: - 关键词路 120：FTS 命中自带相关性，窗口只截"超宽命中"的大库；
#: - 语义路 60 且**按库规模自适应**（sem_n = min(60, 库内向量数)，小库有多少取多少）。
BM25_POOL = 120
SEMANTIC_POOL = 60

#: 按 data_root 缓存编码器与向量库 —— 查询路径每次都要用，重复构造会带来
#: 两个代价：每次查询重算 570MB 模型文件的 sha256（≈1s），以及 ChromaDB
#: 客户端反复建实例。缓存键是数据根（不同数据根互不串）。
_SHARED: dict[str, dict[str, Any]] = {}
_SHARED_LOCK = threading.Lock()


def _shared(data_root: Path) -> dict[str, Any]:
    key = str(data_root)
    with _SHARED_LOCK:
        if key not in _SHARED:
            _SHARED[key] = {"encoder": None, "store": None}
        return _SHARED[key]


def invalidate_cache(data_root: Path | str) -> None:
    """丢掉某个数据根的编码器 / 向量库缓存（「删除模型」后调用，2026-10-04）。

    不丢的话，内存里那个已加载的编码器会话还能继续用 —— 模型文件已经删了，
    检索却"看起来还在工作"，直到进程重启才现形。缓存一丢，下一次查询会
    重新验证模型（missing → 如实降级带原因），**所见即所得**。
    """
    with _SHARED_LOCK:
        _SHARED.pop(str(Path(data_root)), None)


class ModelMismatch(Exception):
    """向量库登记的模型指纹与当前编码器不符（D-27 第②道触发）。"""


def _default_data_root() -> Path:
    """数据根解析（与 `ai/__main__.py::_data_root` 同一口径的"环境变量 > 仓库"半边）。

    核心拉起本进程时会设 SAGEPT_DATA_ROOT（supervisor.buildCmd），所以对话路径
    不用显式传 data_root 也能落在正确的数据目录 —— 口径分叉就是各看各的库。
    """
    env = os.environ.get("SAGEPT_DATA_ROOT", "").strip()
    if env:
        return Path(env).resolve()
    from ai.core.config import repo_root

    return repo_root() / "data"


def hybrid_search(peer: Any, data_root: Any, query: str, *, top_k: int = 5,
                  offset: int = 0,
                  encoder: Encoder | None = None,
                  store: VectorStore | None = None) -> dict[str, Any]:
    """跑一次混合检索，返回 {semantic_used, semantic_note, hits, total_hits}。

    分页口径（2026-10-04 检索分页批；2026-10-05 池收紧）：`top_k` = 每页条数
    （≤50）、`offset` = 页偏移。融合在两路**池内候选**（BM25_POOL / SEMANTIC_POOL，
    语义路按库规模自适应）上排序，`total_hits` = 池内候选去重数 =「相关候选总数」
    ——不是全库条数，超过窗口的命中按窗口上限如实报（宁少报不虚报）。
    取 `[offset, offset+top_k)` 一页返回，富化也只做这一页 —— 翻多少页都
    不会多富化。降级时 total = 关键词路候选池长度。

    `data_root` 传 None 时按环境变量解析（对话路径就是这么用的；
    `rag.search` handler 会显式传进程的真实数据根）。

    **绝不抛错**：任何一路失败都降级为可用路（关键词路失败返回空 ——
    与既有 search_knowledge 的"0 条是合法结果"同口径）。
    """
    query = (query or "").strip()
    if not query:
        return {"semantic_used": False, "semantic_note": "查询为空",
                "hits": [], "total_hits": 0}
    top_k = max(1, min(50, int(top_k or 5)))
    offset = max(0, int(offset or 0))

    # ① 关键词路：永远参与（降级时的全部，融合时的一半）
    bm25 = list(search_bm25(peer, query, top_k=BM25_POOL))

    # ② 语义路：逐道开门，任何一道不过 → 如实降级
    sem: list[dict[str, Any]] = []
    note = ""
    try:
        root = Path(data_root) if data_root is not None else _default_data_root()
        shared = _shared(root)
        encoder = encoder or shared.get("encoder")
        if encoder is None:
            encoder = Encoder(root)
            shared["encoder"] = encoder
        # ⚠️ 顺序：先验模型（零副作用、快速失败），再碰向量库 ——
        # 没建模型时连 ChromaDB 客户端都不该建（建了就是副作用）。
        encoder.load()
        store = store or shared.get("store")
        if store is None:
            store = VectorStore(root)
            shared["store"] = store
        fp = encoder.fingerprint
        # D-27 第②道：指纹核对（向量库自己登记的"哪个模型算的"）
        info = store.model_info()
        if info is None:
            raise ModelNotAvailable("向量库为空（还没有建过索引）")
        if info.get("model_id") != fp.model_id:
            raise ModelMismatch(
                f"向量库登记的模型是 {info.get('model_id')}，当前是 {fp.model_id}")
        # D-27 第③道：维度硬校验
        if info.get("embed_dim") != fp.dim:
            raise ModelMismatch(
                f"向量库维度 {info.get('embed_dim')} 与编码器维度 {fp.dim} 不一致")
        encoder.load()
        qvec = encoder.embed([query])[0]
        # n_results 超过库内总量时旧版 ChromaDB 会报错 —— 按现有量收口
        sem_n = max(1, min(SEMANTIC_POOL, store.count()))
        for hit in store.query(qvec, top_k=sem_n):
            meta = hit.metadata or {}
            sem.append({
                "chunk_id": hit.id,
                "doc_id": meta.get("doc_id") or "",
                "collection": meta.get("collection") or "",
                "chunk_index": meta.get("chunk_index"),
            })
    except (ModelNotAvailable, ModelMismatch) as exc:
        return {"semantic_used": False, "semantic_note": str(exc),
                "hits": bm25[offset:offset + top_k], "total_hits": len(bm25)}
    except Exception as exc:  # noqa: BLE001 —— 语义路任何意外都降级，不拖垮检索
        logger.warning("语义检索失败（已降级关键词）：%s", exc)
        return {"semantic_used": False, "semantic_note": f"语义检索失败：{exc}",
                "hits": bm25[offset:offset + top_k], "total_hits": len(bm25)}

    # ③ 融合（两路**池内候选**上排序 → 「相关候选总数」）→ 切出一页 → 只富化这一页。
    # top_k 传"候选总和+1"= 不设上限，rrf_fuse 返回池内完整有序清单（纯函数
    # 口径不变：top_k 是上限，min_results 保底在这里天然满足 —— 有多少给多少）。
    weights = query_weights(query)
    fused_all = rrf_fuse(bm25, sem, top_k=len(bm25) + len(sem) + 1,
                         min_results=0, weights=weights)
    total = len(fused_all)
    page = fused_all[offset:offset + top_k]
    _enrich(peer, page)
    return {"semantic_used": True, "semantic_note": "", "hits": page,
            "total_hits": total}


def _enrich(peer: Any, hits: list[dict[str, Any]]) -> None:
    """把语义路命中缺的正文/出处补齐（复用 knowledge.chunks，按文档一次取全）。

    关键词路命中自带全部字段；语义路命中只有 id/位置 —— 富化后两路形状一致，
    消费方（界面 / 参考资料块）不需要分叉处理。
    """
    need: dict[str, list[dict[str, Any]]] = {}
    for hit in hits:
        if not hit.get("text"):
            need.setdefault(str(hit.get("doc_id") or ""), []).append(hit)
    for doc_id, group in need.items():
        try:
            got = peer.call("knowledge.chunks", {"doc_id": doc_id}, timeout=15.0)
        except Exception as exc:  # noqa: BLE001 —— 富化失败只影响这一条的字段
            logger.warning("命中富化失败（doc_id=%s）：%s", doc_id, exc)
            continue
        doc = got.get("doc") or {}
        by_index = {int(c.get("chunk_index")): c for c in (got.get("chunks") or [])}
        for hit in group:
            try:
                chunk = by_index[int(hit.get("chunk_index"))]
            except (TypeError, ValueError, KeyError):
                continue
            hit["text"] = chunk.get("text")
            hit["doc_title"] = doc.get("title")
            hit["source_type"] = doc.get("source_type")
            hit["source_id"] = doc.get("source_id")
            hit["meta"] = doc.get("meta")
