"""作用域向量检索与索引：只查询/写入核心显式给出的作用域集合。

安全契约（P4/P5）：
  - 缺少 collections 或 allowed_doc_ids 时 fail-closed；
  - 只查/写传入的作用域集合，绝不回退到旧全局集合；
  - 语义检索只返回候选 chunk_id/doc_id/distance，不返回正文；正文由核心
    按允许集合回查 SQLite 后再交付界面或模型；
  - 建索引使用同步的 ``index_scoped_documents``（核心逐文档推送已解析作用域）。
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from ai.embedding import indexer as run_state
from ai.embedding.encoder import Encoder, ModelNotAvailable
from ai.embedding.store import VectorStore

logger = logging.getLogger(__name__)

#: 按 data_root 缓存编码器与向量库（不同数据根互不串）。
_SHARED: dict[str, dict[str, Any]] = {}
_SHARED_LOCK = threading.Lock()


def _shared(data_root: Path) -> dict[str, Any]:
    key = str(data_root)
    with _SHARED_LOCK:
        if key not in _SHARED:
            _SHARED[key] = {"encoder": None, "store": None}
        return _SHARED[key]


def invalidate_cache(data_root: Path | str) -> None:
    """丢掉某个数据根的编码器 / 向量库缓存（删除模型后调用）。"""
    with _SHARED_LOCK:
        _SHARED.pop(str(Path(data_root)), None)


def _default_data_root() -> Path:
    env = os.environ.get("SAGEPT_DATA_ROOT", "").strip()
    if env:
        return Path(env).resolve()
    from ai.core.config import repo_root

    return repo_root() / "data"


def scoped_semantic_candidates(
    data_root: Any, query: str, *, collections: list[str],
    allowed_doc_ids: set[str] | list[str] | None,
    top_k: int = 60, encoder: Encoder | None = None,
    store: VectorStore | None = None,
) -> dict[str, Any]:
    """按显式作用域集合返回语义候选（仅 chunk_id/doc_id/distance）。"""
    query = (query or "").strip()
    if not query:
        return {"semantic_used": False, "semantic_note": "查询为空", "candidates": []}
    allowed = {str(d) for d in (allowed_doc_ids or []) if str(d)}
    names = [str(c).strip() for c in (collections or []) if str(c).strip()]
    if not allowed or not names:
        return {"semantic_used": False,
                "semantic_note": "缺少作用域允许集合，已拒绝无作用域向量检索",
                "candidates": []}
    top_k = max(1, min(60, int(top_k or 60)))
    try:
        root = Path(data_root) if data_root is not None else _default_data_root()
        shared = _shared(root)
        encoder = encoder or shared.get("encoder")
        if encoder is None:
            encoder = Encoder(root)
            shared["encoder"] = encoder
        encoder.load()
        store = store or shared.get("store")
        if store is None:
            store = VectorStore(root)
            shared["store"] = store
        fp = encoder.fingerprint
        qvec = encoder.embed([query])[0]
        candidates: list[dict[str, Any]] = []
        skipped: list[str] = []
        queried_any = False
        for name in names:
            info = store.model_info_for(name)
            if info is None:
                continue
            if info.get("model_id") != fp.model_id or info.get("embed_dim") != fp.dim:
                skipped.append(name)
                continue
            total = store.count(name)
            if total <= 0:
                continue
            queried_any = True
            n = max(1, min(top_k, total))
            hits = store.query(qvec, top_k=n,
                               where={"doc_id": {"$in": sorted(allowed)}},
                               collection_name=name)
            for hit in hits:
                meta = hit.metadata or {}
                doc_id = str(meta.get("doc_id") or "")
                if doc_id not in allowed:
                    continue
                candidates.append({
                    "chunk_id": hit.id,
                    "doc_id": doc_id,
                    "distance": float(hit.distance),
                })
        dedup: dict[str, dict[str, Any]] = {}
        for c in candidates:
            prev = dedup.get(c["chunk_id"])
            if prev is None or c["distance"] < prev["distance"]:
                dedup[c["chunk_id"]] = c
        ordered = sorted(dedup.values(), key=lambda c: (c["distance"], c["chunk_id"]))[:top_k]
        if not queried_any:
            note = "当前知识范围尚未建立向量索引"
            if skipped:
                note += f"（{len(skipped)} 个集合模型指纹不一致，已跳过）"
            return {"semantic_used": False, "semantic_note": note, "candidates": []}
        note = ""
        if skipped:
            note = f"已跳过 {len(skipped)} 个模型指纹不一致的向量集合"
        return {"semantic_used": True, "semantic_note": note, "candidates": ordered}
    except ModelNotAvailable as exc:
        return {"semantic_used": False, "semantic_note": str(exc), "candidates": []}
    except Exception as exc:  # noqa: BLE001 — semantic failure degrades honestly
        logger.warning("语义检索失败（已降级关键词）：%s", exc)
        return {"semantic_used": False,
                "semantic_note": f"语义检索失败：{exc}", "candidates": []}


def index_scoped_documents(data_root: Any, docs: list[dict[str, Any]],
                           *, encoder: Encoder | None = None,
                           store: VectorStore | None = None) -> dict[str, Any]:
    """按显式作用域集合同步建索引（核心推送已解析作用域的文档）。

    ``docs`` 形状：[{doc_id, collection_name, chunks:[{chunk_id,chunk_index,text}]}]。
    只触碰这些文档及其显式集合，不读写旧全局集合。
    """
    if not isinstance(docs, list):
        return {"ok": False, "reason": "docs 参数不是列表", "results": [], "failed": []}
    root = Path(data_root) if data_root is not None else _default_data_root()
    try:
        if encoder is None:
            encoder = Encoder(root)
        encoder.load()
    except ModelNotAvailable as exc:
        return {"ok": False, "reason": str(exc).splitlines()[0], "results": [], "failed": []}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"编码器不可用：{exc}", "results": [], "failed": []}
    if store is None:
        store = VectorStore(root)
    fp = encoder.fingerprint
    results: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    run_state.begin_run(max(0, len(docs)))
    try:
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            doc_id = str(doc.get("doc_id") or "").strip()
            collection_name = str(doc.get("collection_name") or "").strip()
            if not doc_id or not collection_name:
                failed.append({"doc_id": doc_id, "error": "缺少 doc_id 或 collection_name"})
                continue
            chunks = [c for c in (doc.get("chunks") or []) if isinstance(c, dict)]
            run_state.note_current(str(doc.get("title") or doc_id))
            try:
                if not chunks:
                    raise ValueError("文档没有切片")
                texts = [str(c.get("text") or "") for c in chunks]
                vectors = encoder.embed(texts)
                ids = [str(c.get("chunk_id") or f"{doc.get('collection') or 'user_notes'}:{doc_id}:{i}")
                       for i, c in enumerate(chunks)]
                metadatas = [{"collection": str(doc.get("collection") or ""),
                              "doc_id": doc_id,
                              "chunk_index": int(c.get("chunk_index") or i)}
                             for i, c in enumerate(chunks)]
                store.delete_doc_vectors(doc_id, collection_name)
                store.upsert(ids=ids, vectors=vectors, metadatas=metadatas,
                             collection_name=collection_name)
                results.append({"doc_id": doc_id, "chunk_count": len(chunks),
                                "collection_name": collection_name})
            except Exception as exc:  # noqa: BLE001 — one doc failure does not abort the batch
                failed.append({"doc_id": doc_id, "error": str(exc)})
            run_state.note_progress(len(results) + len(failed))
    finally:
        run_state.end_run()
    return {"ok": True, "model_id": fp.model_id, "dim": fp.dim,
            "results": results, "failed": failed}
