"""向量建索引状态机 —— 「排队 → 切片 → 向量化 → 写入 → 完成」（A6，已定口径）。

## 这一层做什么

驱动向量批的主流水线（批次③）：

    问核心要活（pending）→ 逐文档：登记 in_progress → 取切片 → 编码 →
    清旧向量 → 写向量库 → 登记 done/failed → 向量侧对账（清孤儿）→ finished

**它不是常驻循环**：一轮 run_cycle 处理完当前所有待处理文档就返回。
触发入口有两个（都在 `ai/__main__.py`）：
启动自检（模型就绪后自动跑一轮，覆盖 A6「首次建索引」）与 `vector.rebuild`
handler（后续批的设置页按钮会经核心调它）。

## 幂等（验收④，P0 已定）

- **状态表是唯一进度真相**：只处理核心报的 pending / in_progress 文档；
  崩溃遗留的 in_progress 下轮**重新接手**（每份文档 = 先删旧向量再写新向量，
  重跑安全），绝不留半截也绝不产生重复。
- **单飞**：同进程同时只允许一轮（锁内检查，第二个调用者得到"已在运行"）。

## 与 B3 对账的协同（批次③清单第 3 条）

核心侧对账删孤儿投影 / 重写投影（SQLite）；向量库这边的孤儿（doc_id 已不存在
的向量）由 `store.delete_orphan_vectors` 清 —— **未完成（protect）的绝不碰**。

## 一致性边界（如实）

向量写入不进 SQLite 事务（设计已接受的降级）：中途崩溃可能出现
「状态说 in_progress、向量库里没有/有部分」—— 下轮重跑自动收敛到一致；
期间语义检索可能查不到这份文档的向量（或查到旧的），关键词检索不受影响。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ai.embedding.encoder import Encoder, ModelNotAvailable
from ai.embedding.store import VectorStore

logger = logging.getLogger(__name__)

ProgressFn = Callable[[str, dict], None]


class VectorIndexer:
    """一轮 = 把"当前所有待向量化文档"收敛到与库一致。

    单飞锁是**类级**的：一个 AI 进程里无论建几个实例（启动自检的/watch 的、
    vector.rebuild handler 每次新建的），同一时刻全进程只有一轮在跑。
    """

    _flight = threading.Lock()

    def __init__(self, data_root: Path | str, peer: Any, *,
                 encoder: Encoder | None = None, store: VectorStore | None = None,
                 batch_size: int = 16):
        self._data_root = Path(data_root)
        self._peer = peer
        self._encoder = encoder
        self._store = store
        self._batch_size = batch_size

    @property
    def is_running(self) -> bool:
        return VectorIndexer._flight.locked()

    # ------------------------------------------------------------------ 上报

    def _report(self, event: str, **params: Any) -> Any:
        return self._peer.call("knowledge.vector_report", {"event": event, **params},
                               timeout=15.0)

    # ------------------------------------------------------------------ 主流程

    def run_cycle(self, *, progress: ProgressFn | None = None) -> dict[str, Any]:
        """跑一轮。返回人话摘要；模型不可用返回 model_unavailable（**不抛** ——
        语义检索未启用是如实状态，关键词检索照常，这是已定的降级口径）。"""
        say: ProgressFn = progress or (lambda stage, info: logger.info(
            "建索引·%s %s", stage, info if isinstance(info, str) else ""))
        if not VectorIndexer._flight.acquire(blocking=False):
            return {"status": "already_running"}
        try:
            return self._run_locked(say)
        finally:
            # 收工就**立刻**把"在算"标记清掉 —— 界面据此把进度条换成结果
            # （哪怕中途抛异常也要清，否则进度条永远停在那儿）。
            _end_run()
            VectorIndexer._flight.release()

    def reconcile(self) -> dict[str, Any]:
        """只做对账、不做索引：清掉向量库里「核心已无此文档」的孤儿向量。

        未完成项天然受保护 —— 对账判据是"核心库里还有没有这份文档"，
        pending / in_progress 的文档仍在核心库里，本来就不是孤儿；
        与 run_cycle 共用**类级单飞锁**（建索引在跑时不并发对账）。
        **不需要模型**：对账只比对 id 集合，不碰编码器。
        """
        if not VectorIndexer._flight.acquire(blocking=False):
            return {"removed": 0, "detail": "建索引正在运行，请稍后再对账"}
        try:
            pending = self._report("pending")
            all_ids = set(pending.get("all_doc_ids") or [])
            if self._store is None:
                self._store = VectorStore(self._data_root)
            removed = self._store.delete_orphan_vectors(all_ids)
            detail = f"对账完成，清理孤儿向量 {removed} 条"
            if not all_ids:
                detail += "（核心库里当前没有文档，向量库已清空）"
            return {"removed": removed, "detail": detail}
        finally:
            VectorIndexer._flight.release()

    def _run_locked(self, say: ProgressFn) -> dict[str, Any]:
        # ① 问核心要活。模型不可用就如实收工 —— 不装作"没有活干"。
        pending = self._report("pending")
        docs = list(pending.get("docs") or [])
        all_ids = set(pending.get("all_doc_ids") or [])
        total = int(pending.get("total_docs") or 0)
        if self._encoder is None:
            self._encoder = Encoder(self._data_root, batch_size=self._batch_size)
        try:
            self._encoder.load()
        except ModelNotAvailable as exc:
            reason = str(exc).splitlines()[0]
            logger.info("语义检索未启用（关键词检索与 AI 引用出处照常）：%s", reason)
            return {"status": "model_unavailable", "pending_docs": len(docs),
                    "reason": reason}
        if self._store is None:
            self._store = VectorStore(self._data_root)
        if not docs:
            # 空轮：没活干。只做一次孤儿对账（核心侧删掉的文档，向量不能留尾巴），
            # 不发 finished、不刷 vector_collections —— 空转不该制造"刚索引过"的假象。
            removed = self._store.delete_orphan_vectors(all_ids) if all_ids else 0
            if removed:
                say("reconcile", f"清理孤儿向量 {removed} 条")
            return {"status": "idle", "total_docs": total, "orphans_removed": removed}
        say("start", f"待处理 {len(docs)} 份 / 全库 {total} 份")
        # 本轮的事实从这里开始对外可见（界面据此画进度条）。
        # ⚠️ 分母是**本轮要处理的份数**（len(docs)），不是全库份数（total）——
        #    增量重建时全库 42 篇里 39 篇早就好了，用全库数字一上来就 93%。
        _begin_run(len(docs))

        # ② 逐文档：in_progress → 取切片 → 编码 → 清旧写新 → done/failed
        done = failed = chunk_total = 0
        processed_ids: set[str] = set()
        fingerprint = self._encoder.fingerprint
        for doc in docs:
            doc_id = str(doc.get("id") or "")
            if not doc_id:
                continue
            processed_ids.add(doc_id)
            # "现在在算哪一篇"——42 篇这个量级，看到标题比看百分比更让人踏实。
            _note_current(str(doc.get("title") or doc_id))
            self._report("doc_in_progress", doc_id=doc_id)
            try:
                n = self._index_one(doc_id, fingerprint)
                chunk_total += n
                done += 1
                # 先记账再上报：这一份**处理完的那一刻**进度就该动，
                # 不是等下一份开始才算。
                _note_progress(done + failed)
                self._report("doc_done", doc_id=doc_id, chunk_count=n,
                             model_id=fingerprint.model_id, dim=fingerprint.dim)
                say("doc_done", f"{doc.get('title') or doc_id}（{n} 片）")
            except Exception as exc:  # noqa: BLE001 —— 单份失败不拖垮整轮，状态如实记 failed
                failed += 1
                # **失败也算"处理过"**：卡在失败的那篇不能让进度永远差一格。
                _note_progress(done + failed)
                self._report("doc_failed", doc_id=doc_id, error=str(exc))
                logger.warning("文档向量化失败（%s）：%s", doc.get("title") or doc_id, exc)

        # ③ 向量侧对账：核心库里已经没有的 doc_id，向量库里的也要清；
        #    本轮在飞的不许碰（防把"还没算完的"当垃圾清掉）。
        if all_ids:
            removed = self._store.delete_orphan_vectors(all_ids, protect=processed_ids)
            if removed:
                say("reconcile", f"清理孤儿向量 {removed} 条")
        elif processed_ids:
            # 空库（全删光了）的极端情形：全量文档 id 为空但向量库有货 → 全清。
            # protect 兜底防竞态 —— 本轮刚写完的文档如果恰好同时被删，下一轮再收。
            removed = self._store.delete_orphan_vectors(set(), protect=processed_ids)
            if removed:
                say("reconcile", f"清理孤儿向量 {removed} 条（全库已空）")

        # ④ 收工：模型指纹进 vector_collections（核心侧 D-27 第①道校验在这里发生）。
        self._report("finished", model_id=fingerprint.model_id, dim=fingerprint.dim,
                     doc_count=total, chunk_count=chunk_total, failed_count=failed)
        say("finished", f"完成 {done} / 失败 {failed} / 共 {chunk_total} 片")
        return {"status": "finished", "done": done, "failed": failed,
                "chunks": chunk_total, "total_docs": total}

    def _index_one(self, doc_id: str, fingerprint: Any) -> int:
        """单份文档：取切片 → 编码 → 清旧向量 → 写新向量。返回切片数。"""
        got = self._peer.call("knowledge.chunks", {"doc_id": doc_id}, timeout=60.0)
        doc = got.get("doc") or {}
        chunks = list(got.get("chunks") or [])
        if not chunks:
            raise ValueError(f"文档「{doc.get('title') or doc_id}」没有切片，无法向量化")
        texts = [str(c.get("text") or "") for c in chunks]
        vectors = self._encoder.embed(texts)
        # 先删后写：重写/缩水的文档不留孤儿切片向量（幂等的另一半）
        self._store.delete_doc_vectors(doc_id)
        self._store.upsert(
            ids=[str(c.get("chunk_id") or f"{doc.get('collection')}:{doc_id}:{i}")
                 for i, c in enumerate(chunks)],
            vectors=vectors,
            metadatas=[{"collection": doc.get("collection") or "",
                        "doc_id": doc_id, "chunk_index": int(c.get("chunk_index") or i)}
                       for i, c in enumerate(chunks)])
        return len(chunks)


# ── 「这一轮跑到哪了」（2026-10-05 所有者裁定「重建索引也要进度条」）────────────
#
# 与模型下载那条**同口径**：AI 只报事实（在不在算 / 共几篇 / 已算几篇 / 静默多久），
# **不报百分比** —— 比例是显示层的事，两处各算一份"多少算 100%"就是两个真相源。
#
# ⚠️ 为什么必须单独记"本轮"，不能直接拿状态表的全库分布：
#    `knowledge_docs` 的 done/pending 是**全库**分布。增量重建只处理 pending，
#    全库 42 篇里 39 篇早就好了 → 用全库数字画条，一上来就 93%。
#
# ⚠️ `active` 是**进程内**标记，只在本轮真的开跑（有活）时置位，`run_cycle` 的
#    `finally` 里清掉。`reconcile()` 不置位 —— 对账不是建索引，不该让界面长出
#    一条进度条。进程重启即清零，这与下载那边的 `_DOWNLOAD_ACTIVE` 同一口径。
_RUN_LOCK = threading.Lock()
_RUN: dict[str, Any] = {
    "active": False,          # 本轮是否真的在跑（有活才算）
    "total": 0,               # 本轮要处理几篇
    "done": 0,                # 本轮已处理几篇（成功 + 失败都算）
    "title": "",              # 正在处理哪一篇（人话）
    "progress_at": 0.0,       # 上一次"有进展"的时刻（算"静默多久"的基准）
}


def _begin_run(total: int) -> None:
    """一轮开跑：记下本轮要处理几篇。

    ⚠️ `progress_at` 以**开跑时刻**为基准，不是 0：第一篇特别大时，不该一上来
    就被判成"已经 N 分钟没有新进展"。
    """
    now = time.time()
    with _RUN_LOCK:
        _RUN["active"] = True
        _RUN["total"] = int(total)
        _RUN["done"] = 0
        _RUN["title"] = ""
        _RUN["progress_at"] = now


def _end_run() -> None:
    """一轮收工（成功 / 失败 / 抛异常都走这里）：清掉"在算"标记。

    数字一并清零 —— 留着上一轮的 42/42 会让界面在**下一轮刚开跑、还没记数**的
    那一瞬间显示陈旧进度。宁可空，不可假。
    """
    with _RUN_LOCK:
        _RUN["active"] = False
        _RUN["total"] = 0
        _RUN["done"] = 0
        _RUN["title"] = ""
        _RUN["progress_at"] = 0.0


def _note_current(title: str) -> None:
    """记下正在处理哪一篇。"""
    with _RUN_LOCK:
        _RUN["title"] = title


def _note_progress(done: int) -> None:
    """记下"已经处理完几篇"（只在增长时刷新基准时刻）。

    重复报同一个数**不算进展** —— 否则静默计时会被自己刷成 0，"卡住了"永远报不出来。
    """
    with _RUN_LOCK:
        if int(done) > int(_RUN["done"]):
            _RUN["done"] = int(done)
            _RUN["progress_at"] = time.time()


def current_run() -> dict[str, Any]:
    """本轮建索引的事实（只读、零出网）。界面据此画进度条。

    没在算时全部报空 / 0 —— 界面据此**整块不显示**，绝不拿上一轮的数字冒充
    "现在算到这儿了"。
    ⚠️ 所有数字都给 **int**：跨语言回执里 `0.0` 与 `0` 是两种东西，
    核心那边是 int64，回 float 会让**整条状态解析失败**（2026-10-04 踩过）。
    """
    with _RUN_LOCK:
        active = bool(_RUN["active"])
        total = int(_RUN["total"])
        done = int(_RUN["done"])
        title = str(_RUN["title"])
        progress_at = float(_RUN["progress_at"])
    if not active:
        return {"index_running": False, "index_run_total": 0, "index_run_done": 0,
                "index_stalled_seconds": 0, "index_current_title": ""}
    stalled = int(max(0.0, time.time() - progress_at)) if progress_at > 0 else 0
    return {"index_running": True, "index_run_total": total, "index_run_done": done,
            "index_stalled_seconds": stalled, "index_current_title": title}
