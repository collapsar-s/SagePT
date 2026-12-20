"""ai.rag 的单测：RRF 融合口径 / 动态权重 / D-27 第②③道降级 / 富化。

hybrid_search 的语义路用替身编码器 + 真 ChromaDB（临时目录），
关键词路用假对端 —— 逻辑链真实，只有模型是假的。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai.embedding.encoder import ModelNotAvailable
from ai.embedding.store import VectorStore
from ai.rag.fuse import query_weights, rrf_fuse
from ai.rag.search import ModelMismatch, hybrid_search


class QueryWeightsTest(unittest.TestCase):
    """动态权重：标识符/命令 → 关键词路为主；自然语言 → 语义路为主。"""

    def test_identifier_query_favors_bm25(self) -> None:
        for q in ("CVE-2021-44228", "nmap -sT 192.168.1.100", "sqlmap --tamper=space2comment"):
            with self.subTest(q=q):
                w_bm25, w_sem = query_weights(q)
                self.assertGreater(w_bm25, w_sem)

    def test_natural_language_favors_semantic(self) -> None:
        for q in ("怎么绕过 WAF 的过滤规则？", "内网横向移动的检测思路", "how to evade waf filtering"):
            with self.subTest(q=q):
                w_bm25, w_sem = query_weights(q)
                self.assertGreater(w_sem, w_bm25)

    def test_weights_sum_to_one(self) -> None:
        for q in ("CVE-2021-44228", "绕过", "nmap", ""):
            w_bm25, w_sem = query_weights(q)
            self.assertAlmostEqual(w_bm25 + w_sem, 1.0)


def _hit(cid: str, **extra) -> dict:
    return {"chunk_id": cid, **extra}


class RrfFuseTest(unittest.TestCase):
    def test_both_routes_boost_and_dedup(self) -> None:
        bm25 = [_hit("a"), _hit("b"), _hit("c")]
        sem = [_hit("c"), _hit("d")]  # c 两路都看好 → 应排最前
        out = rrf_fuse(bm25, sem, top_k=5, min_results=3)
        self.assertEqual(out[0]["chunk_id"], "c")
        self.assertEqual(out[0]["via"], "both")
        ids = [h["chunk_id"] for h in out]
        self.assertEqual(len(ids), len(set(ids)), "融合结果不许有重复 chunk")

    def test_rank_direction_is_bigger_is_better(self) -> None:
        out = rrf_fuse([_hit("a"), _hit("b")], [_hit("b")], top_k=5, min_results=3)
        scores = {h["chunk_id"]: h["rank"] for h in out}
        self.assertGreater(scores["b"], scores["a"], "两路都看好的 b 分应更高")

    def test_top_k_cap_and_min_results_floor(self) -> None:
        bm25 = [_hit(f"k{i}") for i in range(10)]
        out = rrf_fuse(bm25, [], top_k=3, min_results=5)
        self.assertEqual(len(out), 3, "top_k 是上限 —— min_results 不能突破它")
        out = rrf_fuse([_hit("a")], [], top_k=5, min_results=3)
        self.assertEqual(len(out), 1, "候选不足时有多少给多少，绝不填假结果")

    def test_weights_change_ordering(self) -> None:
        # a 只在 bm25 路，b 只在语义路；关键词权重高时 a 应胜出
        out = rrf_fuse([_hit("a"), _hit("b")], [_hit("b"), _hit("a")],
                       top_k=2, min_results=2, weights=(0.9, 0.1))
        self.assertEqual(out[0]["chunk_id"], "a")
        out = rrf_fuse([_hit("a"), _hit("b")], [_hit("b"), _hit("a")],
                       top_k=2, min_results=2, weights=(0.1, 0.9))
        self.assertEqual(out[0]["chunk_id"], "b")


class _FakePeer:
    """关键词路 + 富化取数的假对端。"""

    def __init__(self, bm25: list[dict], docs: dict[str, dict] | None = None):
        self.bm25 = bm25
        self.docs = docs or {}
        self.calls: list[tuple[str, dict]] = []

    def call(self, method: str, params: dict | None = None, *, timeout: float = 10.0):
        self.calls.append((method, dict(params or {})))
        if method == "knowledge.search":
            return {"hits": self.bm25, "count": len(self.bm25)}
        if method == "knowledge.chunks":
            return self.docs[params["doc_id"]]
        raise AssertionError(f"假对端不认识 {method}")


class _StubEncoder:
    def __init__(self, model_id: str = "bge-m3-int8", dim: int = 1024):
        from ai.embedding import encoder as enc_mod

        self.fingerprint = enc_mod.EncoderFingerprint(
            model_id=model_id, repo="r", quant="int8", dim=dim, files=("f",))
        self.loaded = False

    def load(self):
        self.loaded = True

    def embed(self, texts):
        out = np.zeros((len(texts), self.fingerprint.dim), dtype=np.float32)
        for i in range(len(texts)):
            rng = np.random.RandomState(i + 7)
            v = rng.randn(self.fingerprint.dim).astype(np.float32)
            out[i] = v / np.linalg.norm(v)
        return out


class HybridSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_semantic_used_with_enrichment(self) -> None:
        store = VectorStore(self.root)  # 真库：metadata 登记的就是当前模型
        rng = np.random.RandomState(3)
        v = rng.randn(1024).astype(np.float32)
        store.upsert(ids=["user_notes:d1:0"], vectors=v[None, :],
                     metadatas=[{"collection": "user_notes", "doc_id": "d1",
                                 "chunk_index": 0}])
        peer = _FakePeer(
            bm25=[_hit("user_notes:d9:9", doc_id="d9", doc_title="关键词命中",
                       text="kw 正文", chunk_index=9, source_type="file",
                       source_id="", meta="{}")],
            docs={"d1": {"doc": {"title": "语义命中文档", "source_type": "file",
                                 "source_id": "", "meta": "{}"},
                          "chunks": [{"chunk_id": "user_notes:d1:0",
                                      "chunk_index": 0, "text": "语义正文"}]}})
        result = hybrid_search(peer, self.root, "一句话的语义查询",
                               encoder=_StubEncoder(), store=store, top_k=5)
        self.assertTrue(result["semantic_used"])
        ids = [h["chunk_id"] for h in result["hits"]]
        self.assertIn("user_notes:d1:0", ids)
        # 富化：语义命中要带全正文与出处（消费方不用分叉）
        sem_hit = next(h for h in result["hits"] if h["chunk_id"] == "user_notes:d1:0")
        self.assertEqual(sem_hit["text"], "语义正文")
        self.assertEqual(sem_hit["doc_title"], "语义命中文档")

    def test_degrades_honestly_when_model_missing(self) -> None:
        peer = _FakePeer(bm25=[_hit("user_notes:d1:0", doc_id="d1", doc_title="T",
                                     text="x", chunk_index=0, source_type="file",
                                     source_id="", meta="{}")])
        result = hybrid_search(peer, self.root, "随便查查",
                               encoder=_StubEncoder(), store=None, top_k=5)
        # 没建过索引 → 向量库为空 → model_info 如实 None → 降级
        self.assertFalse(result["semantic_used"])
        self.assertTrue(result["semantic_note"], "降级必须带人话原因")
        self.assertEqual(len(result["hits"]), 1, "降级后关键词结果照常给")

    def test_degrades_on_model_fingerprint_mismatch(self) -> None:
        class _MismStore:
            def model_info(self):
                return {"model_id": "some-other-model", "embed_dim": 1024}

        peer = _FakePeer(bm25=[])
        result = hybrid_search(peer, self.root, "怎么绕过 WAF",
                               encoder=_StubEncoder(), store=_MismStore())
        self.assertFalse(result["semantic_used"])
        self.assertIn("some-other-model", result["semantic_note"])

    def test_degrades_on_dim_mismatch(self) -> None:
        class _DimStore:
            def model_info(self):
                return {"model_id": "bge-m3-int8", "embed_dim": 512}

        peer = _FakePeer(bm25=[])
        result = hybrid_search(peer, self.root, "怎么绕过 WAF",
                               encoder=_StubEncoder(), store=_DimStore())
        self.assertFalse(result["semantic_used"])
        self.assertIn("维度", result["semantic_note"])

    def test_empty_query_short_circuits(self) -> None:
        peer = _FakePeer(bm25=[])
        result = hybrid_search(peer, self.root, "   ")
        self.assertEqual(result["hits"], [])
        self.assertEqual(peer.calls, [], "空查询不出站")

    def test_vector_library_load_failure_is_not_raised(self) -> None:
        class _BrokenStore:
            def model_info(self):
                raise RuntimeError("chroma 起不来")

        peer = _FakePeer(bm25=[_hit("x", doc_id="d", doc_title="T", text="t",
                                     chunk_index=0, source_type="file",
                                     source_id="", meta="{}")])
        result = hybrid_search(peer, self.root, "查询", store=_BrokenStore())
        self.assertFalse(result["semantic_used"])
        self.assertEqual(len(result["hits"]), 1)


class HybridSearchPaginationTest(unittest.TestCase):
    """分页批（2026-10-04）：top_k=每页条数、offset=页偏移、total_hits=全量总数。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    @staticmethod
    def _pool(n: int) -> list[dict]:
        return [_hit(f"user_notes:d{k}:{k}", doc_id=f"d{k}", doc_title=f"T{k}",
                     text=f"正文{k}", chunk_index=k, source_type="file",
                     source_id="", meta="{}") for k in range(n)]

    def test_degraded_pagination_windows_and_total(self) -> None:
        peer = _FakePeer(bm25=self._pool(25))
        out = hybrid_search(peer, self.root, "查询", encoder=_StubEncoder(),
                            top_k=10, offset=10)
        self.assertFalse(out["semantic_used"], "没建索引 → 降级纯关键词")
        self.assertEqual(out["total_hits"], 25, "总数 = 候选池全量，不是本页条数")
        self.assertEqual([h["chunk_id"] for h in out["hits"]],
                         [f"user_notes:d{k}:{k}" for k in range(10, 20)],
                         "第二页 = [10, 20) 窗口")

    def test_offset_beyond_total_returns_empty_page(self) -> None:
        peer = _FakePeer(bm25=self._pool(25))
        out = hybrid_search(peer, self.root, "查询", encoder=_StubEncoder(),
                            top_k=10, offset=99)
        self.assertEqual(out["hits"], [], "越界页如实给空 —— 绝不回绕到第一页")
        self.assertEqual(out["total_hits"], 25)

    def test_semantic_total_counts_full_fusion(self) -> None:
        # 语义路参与：total = 两路并集去重后的全量条数（25 关键词 + 5 纯语义）
        store = VectorStore(self.root)
        rng = np.random.RandomState(11)
        n_sem = 5
        store.upsert(
            ids=[f"user_notes:s{k}:0" for k in range(n_sem)],
            vectors=np.stack([rng.randn(1024).astype(np.float32)
                              for _ in range(n_sem)]),
            metadatas=[{"collection": "user_notes", "doc_id": f"s{k}",
                        "chunk_index": 0} for k in range(n_sem)])
        peer = _FakePeer(
            bm25=self._pool(25),
            docs={f"s{k}": {"doc": {"title": f"S{k}", "source_type": "file",
                                    "source_id": "", "meta": "{}"},
                            "chunks": [{"chunk_id": f"user_notes:s{k}:0",
                                        "chunk_index": 0, "text": f"语义{k}"}]}
                  for k in range(n_sem)})
        out = hybrid_search(peer, self.root, "一句话的语义查询",
                            encoder=_StubEncoder(), store=store,
                            top_k=10, offset=0)
        self.assertTrue(out["semantic_used"])
        self.assertEqual(out["total_hits"], 30, "并集去重（两路无重叠 → 25+5）")
        self.assertEqual(len(out["hits"]), 10, "hits 只含本页窗口")
        # 富化只做本页：本页若含语义命中，正文必须已补齐
        sem_in_page = [h for h in out["hits"] if h["chunk_id"].startswith("user_notes:s")]
        for h in sem_in_page:
            self.assertTrue(h.get("text"), "语义命中出页前必须富化出正文")


class CandidatePoolTest(unittest.TestCase):
    """池收紧（2026-10-05 真机验收后）：池=相关候选窗口，不是越大越好。

    旧窗口 500/200 按 Payloader 全量库（9129 切片）定，小库（真机 342 切片）
    会被语义路一次捞进 58% 且融合无截断 → 整库排序翻出 20 页噪声尾。
    收紧为 120/60，语义路再按库规模自适应（min(60, 库内向量数)）。
    """

    def test_pool_constants_pinned(self) -> None:
        from ai.rag import search as rag_search

        self.assertEqual(rag_search.BM25_POOL, 120,
                         "关键词池窗口=120（防回流到整库口径）")
        self.assertEqual(rag_search.SEMANTIC_POOL, 60,
                         "语义池窗口=60（防回流到整库口径）")

    def test_bm25_pool_window_passed_to_core(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        peer = _FakePeer(bm25=[])
        hybrid_search(peer, Path(self._tmp.name), "查询",
                      encoder=_StubEncoder(), store=None)
        kw_calls = [p for m, p in peer.calls if m == "knowledge.search"]
        self.assertTrue(kw_calls, "关键词路必须出站查询")
        self.assertEqual(kw_calls[0].get("top_k"), 120,
                         "关键词路取数窗口=BM25_POOL（核心侧照此截断）")

    def test_semantic_pool_adapts_to_library_size(self) -> None:
        class _CountingStore:
            def __init__(self, n: int):
                self._n = n
                self.query_top_ks: list[int] = []

            def model_info(self):
                return {"model_id": "bge-m3-int8", "embed_dim": 1024}

            def count(self):
                return self._n

            def query(self, qvec, top_k=5):
                self.query_top_ks.append(top_k)
                return []

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)

        small = _CountingStore(10)
        hybrid_search(_FakePeer(bm25=[]), root, "一句话查询",
                      encoder=_StubEncoder(), store=small)
        self.assertEqual(small.query_top_ks, [10],
                         "小库：语义路有多少取多少（min(60, 10)=10）")

        big = _CountingStore(9129)
        hybrid_search(_FakePeer(bm25=[]), root, "一句话查询",
                      encoder=_StubEncoder(), store=big)
        self.assertEqual(big.query_top_ks, [60],
                         "大库：语义路窗口=SEMANTIC_POOL=60")


if __name__ == "__main__":
    unittest.main()
