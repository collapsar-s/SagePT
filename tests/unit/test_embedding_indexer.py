"""ai.embedding.indexer 的单测：状态机全流程 / 幂等 / 单飞 / 向量对账防误删。

peer 用**假对端**（记账并按剧本回话），encoder 用替身（确定性向量），
store 用**真 chromadb**（临时目录，零出网）—— 逻辑链全程真实，只有模型是假的。
"""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import indexer as ix
from ai.embedding.encoder import EncoderFingerprint, ModelNotAvailable
from ai.embedding.indexer import VectorIndexer
from ai.embedding.store import VectorStore

FP = EncoderFingerprint(model_id="bge-m3-int8", repo="r", quant="int8", dim=1024,
                        files=("f.onnx",))


class _FakePeer:
    """专线对端替身：记账每次 call，按注册的剧本回话。

    剧本 = method -> callable(params) -> result 或 raise。
    vector_report 的 pending/doc_* 走真状态字典（模拟核心的状态表行为）。
    """

    def __init__(self, docs: list[dict], chunks: dict[str, list[dict]],
                 all_doc_ids: list[str], total: int = 0):
        self.calls: list[tuple[str, dict]] = []
        self.docs = {d["id"]: d for d in docs}
        self.chunks = chunks
        self.all_doc_ids = all_doc_ids
        self.total = total
        self.status: dict[str, str] = {}
        self.finished: dict | None = None
        self._fail: dict[str, Exception] = {}
        self._lock = threading.Lock()

    def fail_next(self, method: str, exc: Exception):
        self._fail[method] = exc

    def call(self, method: str, params: dict | None = None, *, timeout: float = 10.0):
        with self._lock:
            self.calls.append((method, dict(params or {})))
        if method in self._fail:
            raise self._fail.pop(method)
        params = params or {}
        if method == "knowledge.chunks":
            doc_id = params["doc_id"]
            return {"doc": self.docs[doc_id], "chunks": self.chunks[doc_id]}
        if method == "knowledge.vector_report":
            event = params["event"]
            if event == "pending":
                pending = [dict(self.docs[k]) for k in self.docs
                           if self.status.get(k) != "done"]
                return {"docs": pending, "all_doc_ids": list(self.all_doc_ids),
                        "total_docs": self.total}
            if event == "doc_in_progress":
                self.status[params["doc_id"]] = "in_progress"
                return {"ok": True}
            if event == "doc_done":
                self.status[params["doc_id"]] = "done"
                return {"ok": True}
            if event == "doc_failed":
                self.status[params["doc_id"]] = "failed"
                return {"ok": True}
            if event == "finished":
                self.finished = params
                return {"ok": True}
        raise AssertionError(f"假对端不认识 {method}")


class _StubEncoder:
    """向量编码器替身：文本哈希决定向量方向（同文本同向量）。"""

    def __init__(self):
        self.fingerprint = FP

    def load(self):
        pass

    def embed(self, texts):
        out = np.zeros((len(texts), 1024), dtype=np.float32)
        for i, t in enumerate(texts):
            rng = np.random.RandomState(abs(hash(t)) % (2 ** 31))
            v = rng.randn(1024).astype(np.float32)
            out[i] = v / np.linalg.norm(v)
        return out


def _doc(doc_id: str, title: str) -> dict:
    return {"id": doc_id, "collection": "user_notes", "title": title,
            "content_hash": f"hash-{doc_id}"}


def _chunks(doc_id: str, n: int) -> list[dict]:
    return [{"chunk_id": f"user_notes:{doc_id}:{i}", "chunk_index": i,
             "text": f"切片内容 {doc_id} #{i}"} for i in range(n)]


class IndexerCycleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _peer(self, docs, chunks_by, all_ids=None, total=None):
        return _FakePeer(docs, chunks_by,
                         all_ids if all_ids is not None else [d["id"] for d in docs],
                         total if total is not None else len(docs))

    def test_full_cycle_reports_and_persists(self) -> None:
        peer = self._peer([_doc("d1", "文档一"), _doc("d2", "文档二")],
                          {"d1": _chunks("d1", 3), "d2": _chunks("d2", 2)})
        store = VectorStore(self.root)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)

        result = idx.run_cycle()
        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["done"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["chunks"], 5)
        self.assertEqual(store.count(), 5)
        # 状态推进顺序：in_progress 必须在 done 之前（每份文档）
        d1_calls = [p for m, p in peer.calls if m == "knowledge.vector_report" and p.get("doc_id") == "d1"]
        self.assertEqual(d1_calls[0]["event"], "doc_in_progress")
        self.assertEqual(d1_calls[-1]["event"], "doc_done")
        # finished 必须带模型指纹（vector_collections 首行的来源）
        self.assertEqual(peer.finished["model_id"], "bge-m3-int8")
        self.assertEqual(peer.finished["dim"], 1024)
        self.assertEqual(peer.finished["chunk_count"], 5)

    def test_crash_leftover_in_progress_is_reclaimed(self) -> None:
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 2)})
        peer.status["d1"] = "in_progress"  # 上次崩溃遗留
        store = VectorStore(self.root)
        VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store).run_cycle()
        self.assertEqual(peer.status["d1"], "done", "遗留的 in_progress 必须被重新接手")
        self.assertEqual(store.count(), 2)

    def test_rerun_is_idempotent_no_duplicate_vectors(self) -> None:
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 3)})
        store = VectorStore(self.root)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)
        idx.run_cycle()
        first = peer.finished
        # 重跑：状态全是 done → pending 为空 → idle（不产生第二份向量）
        peer.finished = None
        result = idx.run_cycle()
        self.assertEqual(result["status"], "idle")
        self.assertEqual(store.count(), 3, "重跑绝不产生重复向量（验收④）")
        self.assertIsNone(peer.finished, "空轮不该发 finished / 刷台账")

    def test_single_doc_failure_does_not_kill_the_cycle(self) -> None:
        peer = self._peer([_doc("d1", "坏文档"), _doc("d2", "好文档")],
                          {"d1": _chunks("d1", 2), "d2": _chunks("d2", 2)})
        store = VectorStore(self.root)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)

        # d1 的取切片失败一次（比如核心侧抖动）→ 该文档如实 failed，d2 照常完成
        original_call = peer.call

        def flaky(method, params=None, **kw):
            if method == "knowledge.chunks" and (params or {}).get("doc_id") == "d1":
                peer.calls.append((method, dict(params or {})))
                raise RuntimeError("专线抖动")
            return original_call(method, params, **kw)

        peer.call = flaky
        result = idx.run_cycle()
        self.assertEqual(result["done"], 1)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(peer.status["d1"], "failed")
        self.assertEqual(peer.status["d2"], "done")
        self.assertEqual(peer.finished["failed_count"], 1)

    def test_orphan_vectors_are_reconciled_away(self) -> None:
        # 核心库里已经没有 dead-doc，但向量库里还留着它的向量（删除发生在
        # 上一轮之后）—— 对账必须清掉它，活文档的向量一条不许动。
        store = VectorStore(self.root)
        rng = np.random.RandomState(1)
        v = rng.randn(1024).astype(np.float32)
        store.upsert(ids=["user_notes:dead-doc:0"], vectors=v[None, :],
                     metadatas=[{"collection": "user_notes", "doc_id": "dead-doc",
                                 "chunk_index": 0}])
        peer = self._peer([], {}, all_ids=["d1"], total=1)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)
        result = idx.run_cycle()
        self.assertEqual(result["status"], "idle")
        self.assertEqual(store.count(), 0, "孤儿向量必须被对账清掉")

    def test_orphan_reconcile_never_touches_in_flight_docs(self) -> None:
        store = VectorStore(self.root)
        rng = np.random.RandomState(2)
        v = rng.randn(1024).astype(np.float32)
        # "d-fly" 不在核心全量 id 里 —— 但它本轮刚被处理完，必须受 protect 保护
        store.upsert(ids=["user_notes:d-fly:0"], vectors=v[None, :],
                     metadatas=[{"collection": "user_notes", "doc_id": "d-fly",
                                 "chunk_index": 0}])
        peer = self._peer([_doc("d-fly", "在飞文档")],
                          {"d-fly": _chunks("d-fly", 1)},
                          all_ids=["d1"], total=1)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)
        idx.run_cycle()
        self.assertEqual(store.count(), 1, "本轮处理过的文档向量不许被对账误清")
        self.assertEqual(peer.status["d-fly"], "done")

    def test_model_unavailable_is_honest_degrade(self) -> None:
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 2)})
        store = VectorStore(self.root)

        class _NoModel:
            fingerprint = FP

            def load(self):
                raise ModelNotAvailable("本地模型未通过校验")

        result = VectorIndexer(self.root, peer, encoder=_NoModel(), store=store).run_cycle()
        self.assertEqual(result["status"], "model_unavailable")
        self.assertEqual(result["pending_docs"], 1)
        self.assertIsNone(peer.finished)
        self.assertEqual(store.count(), 0)

    def test_single_flight_shared_across_instances(self) -> None:
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 1)})
        idx1 = VectorIndexer(self.root, peer, encoder=_StubEncoder(),
                             store=VectorStore(self.root))
        idx2 = VectorIndexer(self.root, peer, encoder=_StubEncoder(),
                             store=VectorStore(self.root))
        with VectorIndexer._flight:
            self.assertTrue(idx1.is_running)
            self.assertTrue(idx2.is_running, "单飞锁是类级的：跨实例也必须互斥")
            self.assertEqual(idx2.run_cycle()["status"], "already_running")

    # ---------------------------------------------------------- 批次⑤：对账
    def test_reconcile_clears_orphans_and_keeps_live(self) -> None:
        store = VectorStore(self.root)
        rng = np.random.RandomState(3)
        v = rng.randn(1024).astype(np.float32)
        store.upsert(ids=["user_notes:live:0", "user_notes:dead:0"],
                     vectors=np.vstack([v, v]),
                     metadatas=[{"collection": "user_notes", "doc_id": "live",
                                 "chunk_index": 0},
                                {"collection": "user_notes", "doc_id": "dead",
                                 "chunk_index": 0}])
        peer = self._peer([], {}, all_ids=["live"], total=1)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=store)
        result = idx.reconcile()
        self.assertEqual(result["removed"], 1)
        self.assertEqual(store.count(), 1, "活文档的向量一条不许动")
        self.assertIn("对账", result["detail"])

    def test_reconcile_needs_no_model(self) -> None:
        """对账只比对 id 集合，不碰编码器 —— 没模型也必须能对账。"""
        store = VectorStore(self.root)
        peer = self._peer([], {}, all_ids=[], total=0)
        idx = VectorIndexer(self.root, peer, encoder=None, store=store)
        self.assertEqual(idx.reconcile()["removed"], 0)

    def test_reconcile_refuses_while_a_cycle_is_running(self) -> None:
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 1)})
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(),
                            store=VectorStore(self.root))
        with VectorIndexer._flight:
            result = idx.reconcile()
        self.assertEqual(result["removed"], 0)
        self.assertIn("正在运行", result["detail"])

    def test_model_unavailable_carries_a_reason(self) -> None:
        """模型不可用必须带回人话原因（设置页常驻面板要用它）。"""
        peer = self._peer([_doc("d1", "文档一")], {"d1": _chunks("d1", 2)})

        class _NoModel:
            fingerprint = FP

            def load(self):
                raise ModelNotAvailable("本地模型未通过校验，语义检索不可用\n第二行清单")

        result = VectorIndexer(self.root, peer, encoder=_NoModel(),
                               store=VectorStore(self.root)).run_cycle()
        self.assertEqual(result["status"], "model_unavailable")
        self.assertEqual(result["reason"], "本地模型未通过校验，语义检索不可用",
                         "reason 取第一行（多行清单留给日志）")


class IndexRunProgressTest(unittest.TestCase):
    """「重建索引进度条」的数据源：**这一轮**跑到哪了（2026-10-05）。

    与模型下载那条同口径：AI 只报事实，界面算比例。这里钉的就是"事实对不对"。
    ⚠️ 这些标记是**模块级**的（一个 AI 进程一份），测试之间必须清干净 ——
    不清的话上一条用例留下的 active 会让下一条误判。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        ix._end_run()
        self.addCleanup(ix._end_run)

    def _peer(self, docs, chunks_by, all_ids=None, total=None):
        return _FakePeer(docs, chunks_by,
                         all_ids if all_ids is not None else [d["id"] for d in docs],
                         total if total is not None else len(docs))

    def _spy(self, peer, events):
        """在指定事件被上报的**那一刻**抓一张 `current_run()` 快照。"""
        snaps = []
        original = peer.call

        def spy(method, params=None, **kw):
            result = original(method, params, **kw)
            if method == "knowledge.vector_report" and (params or {}).get("event") in events:
                snaps.append(ix.current_run())
            return result

        peer.call = spy
        return snaps

    def test_idle_reports_nothing(self) -> None:
        """没在算 → 全部报空 / 0（界面据此整块不显示，不拿旧数字冒充进度）。"""
        st = ix.current_run()
        self.assertFalse(st["index_running"])
        self.assertEqual(st["index_run_total"], 0)
        self.assertEqual(st["index_run_done"], 0)
        self.assertEqual(st["index_stalled_seconds"], 0)
        self.assertEqual(st["index_current_title"], "")

    def test_denominator_is_this_round_not_the_whole_library(self) -> None:
        """⚠️ 分母必须是**本轮**要处理的份数。

        全库 42 篇、其中 39 篇早就 done → 本轮只有 3 篇要算。拿全库数字当分母，
        进度条一上来就 93%（这正是 2026-10-05 那次诊断查出来的坑）。
        """
        docs = [_doc("d1", "文档一"), _doc("d2", "文档二"), _doc("d3", "文档三")]
        peer = self._peer(docs, {d["id"]: _chunks(d["id"], 1) for d in docs},
                          all_ids=[d["id"] for d in docs] + [f"done{i}" for i in range(39)],
                          total=42)
        snaps = self._spy(peer, {"doc_done"})
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=VectorStore(self.root))
        idx.run_cycle()

        self.assertEqual([s["index_run_total"] for s in snaps], [3, 3, 3],
                         "分母是本轮 3 篇，不是全库 42 篇")
        self.assertEqual([s["index_run_done"] for s in snaps], [1, 2, 3])
        self.assertTrue(all(s["index_running"] for s in snaps))
        self.assertFalse(ix.current_run()["index_running"], "收工必须清掉「在算」标记")

    def test_failed_docs_still_count_as_processed(self) -> None:
        """失败也算"处理过"—— 卡在失败的那篇不能让进度永远差一格。"""
        peer = self._peer([_doc("d1", "坏文档"), _doc("d2", "好文档")],
                          {"d1": _chunks("d1", 2), "d2": _chunks("d2", 2)})
        original_call = peer.call

        def flaky(method, params=None, **kw):
            if method == "knowledge.chunks" and (params or {}).get("doc_id") == "d1":
                raise RuntimeError("专线抖动")
            return original_call(method, params, **kw)

        # ⚠️ 顺序要紧：先装 flaky 再装 spy（spy 记的是"装它那一刻的 peer.call"，
        # 反过来的话 spy 会被 flaky 顶掉，快照一张都抓不到）。
        peer.call = flaky
        snaps = self._spy(peer, {"doc_done", "doc_failed"})
        VectorIndexer(self.root, peer, encoder=_StubEncoder(),
                      store=VectorStore(self.root)).run_cycle()
        self.assertEqual([s["index_run_done"] for s in snaps], [1, 2],
                         "失败那份也要让进度往前走")

    def test_current_title_follows_the_doc_in_flight(self) -> None:
        """42 篇这个量级，看到"正在处理哪一篇"比百分比更让人踏实。"""
        docs = [_doc("d1", "第一份"), _doc("d2", "第二份")]
        peer = self._peer(docs, {d["id"]: _chunks(d["id"], 1) for d in docs})
        snaps = self._spy(peer, {"doc_in_progress"})
        VectorIndexer(self.root, peer, encoder=_StubEncoder(),
                      store=VectorStore(self.root)).run_cycle()
        self.assertEqual([s["index_current_title"] for s in snaps], ["第一份", "第二份"])
        self.assertEqual(ix.current_run()["index_current_title"], "", "收工后不留标题")

    def test_reconcile_never_looks_like_indexing(self) -> None:
        """对账不是建索引 —— 不该让界面长出一条进度条。"""
        peer = self._peer([], {}, all_ids=[], total=0)
        idx = VectorIndexer(self.root, peer, encoder=None, store=VectorStore(self.root))
        begun: list[int] = []
        original = ix._begin_run
        ix._begin_run = lambda total: (begun.append(total), original(total))[1]
        try:
            idx.reconcile()
        finally:
            ix._begin_run = original
        self.assertEqual(begun, [], "对账不许开一轮进度")
        self.assertFalse(ix.current_run()["index_running"])

    def test_flag_is_cleared_even_when_the_cycle_blows_up(self) -> None:
        """⚠️ 抛异常也要清标记 —— 否则进度条永远停在那儿，且再也不会消失。"""
        class _BoomPeer(_FakePeer):
            def call(self, method, params=None, **kw):
                if method == "knowledge.vector_report" and (params or {}).get("event") == "doc_in_progress":
                    raise RuntimeError("专线抖动")
                return super().call(method, params, **kw)

        peer = _BoomPeer([_doc("d1", "文档一")], {"d1": _chunks("d1", 1)}, ["d1"], 1)
        idx = VectorIndexer(self.root, peer, encoder=_StubEncoder(), store=VectorStore(self.root))
        with self.assertRaises(RuntimeError):
            idx.run_cycle()
        self.assertFalse(ix.current_run()["index_running"])

    def test_stalled_seconds_grow_when_nothing_finishes(self) -> None:
        """静默时长要如实报（界面据此直说"没有新进展"）。"""
        import time as _time
        ix._begin_run(10)
        ix._note_progress(3)
        self.assertLessEqual(ix.current_run()["index_stalled_seconds"], 2)
        with ix._RUN_LOCK:                       # 把观测点往前挪 5 分钟
            ix._RUN["progress_at"] = _time.time() - 300
        self.assertAlmostEqual(ix.current_run()["index_stalled_seconds"], 300, delta=5)
        # 重复报同一个数**不算进展** —— 否则静默计时会被自己刷成 0
        ix._note_progress(3)
        self.assertAlmostEqual(ix.current_run()["index_stalled_seconds"], 300, delta=5)

    def test_numbers_are_json_ints_not_floats(self) -> None:
        """⚠️ 跨语言回执里 `0.0` 与 `0` 是两种东西。

        核心那边是 int64，回 float 会让**整条状态解析失败**，而失败的样子是
        "AI 不在"（2026-10-04 踩过：新增字段回了 0.0，端到端 6 条红）。
        这里过一遍**真实 JSON 编解码**钉住类型。
        """
        import json
        ix._begin_run(7)
        ix._note_progress(2)
        st = ix.current_run()
        for key in ("index_run_total", "index_run_done", "index_stalled_seconds"):
            value = st[key]
            self.assertIsInstance(value, int, f"{key} 必须是 int")
            self.assertNotIsInstance(value, bool)
        self.assertEqual(json.dumps(st["index_run_done"]), "2")
        self.assertNotIn(".", json.dumps({k: st[k] for k in
                                          ("index_run_total", "index_run_done",
                                           "index_stalled_seconds")}))


if __name__ == "__main__":
    unittest.main()
