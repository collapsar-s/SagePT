"""ai.rag.search（作用域向量检索与索引）的单测。

P5：旧的 `hybrid_search` / 全库索引 / 全局 `kb_chunks` 回退已整体删除；
这里只验证新的作用域契约：
  - 缺少 collections 或 allowed_doc_ids 时 fail-closed；
  - 只查/写显式给出的作用域集合，绝不回退旧全局集合；
  - 只返回候选（chunk_id/doc_id/distance），不返回正文；
  - 模型指纹不一致的集合被跳过并如实说明。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import download as dl
from ai.embedding.encoder import EncoderFingerprint, ModelNotAvailable
from ai.embedding.store import VectorStore
from ai.rag.search import index_scoped_documents, scoped_semantic_candidates


class _StubEncoder:
    def __init__(self, *, model_id: str = dl.MODEL_ID, dim: int | None = None,
                 fail_load: bool = False) -> None:
        self.fingerprint = EncoderFingerprint(
            model_id=model_id, repo="r", quant="int8",
            dim=dim or dl.MODEL_DIM, files=("f.onnx",))
        self._fail_load = fail_load

    def load(self) -> None:
        if self._fail_load:
            raise ModelNotAvailable("本地模型未通过校验，语义检索不可用")

    def embed(self, texts):
        out = np.zeros((len(texts), self.fingerprint.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            rng = np.random.RandomState(abs(hash(text)) % (2 ** 31))
            v = rng.randn(self.fingerprint.dim).astype(np.float32)
            out[i] = v / np.linalg.norm(v)
        return out


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.encoder = _StubEncoder()
        self.store = VectorStore(self.root)

    def _index(self, docs):
        return index_scoped_documents(self.root, docs, encoder=self.encoder,
                                      store=self.store)


class ScopedSemanticCandidatesTest(_Base):
    def _seed(self, doc_id: str, collection: str, text: str) -> None:
        self.store.upsert(
            ids=[f"user_notes:{doc_id}:0"], vectors=self.encoder.embed([text]),
            metadatas=[{"collection": "user_notes", "doc_id": doc_id,
                        "chunk_index": 0}],
            collection_name=collection)

    def test_fails_closed_without_scope(self) -> None:
        out = scoped_semantic_candidates(
            self.root, "查询", collections=[], allowed_doc_ids=["d1"],
            encoder=self.encoder, store=self.store)
        self.assertFalse(out["semantic_used"])
        self.assertEqual(out["candidates"], [])
        self.assertIn("作用域", out["semantic_note"])
        out2 = scoped_semantic_candidates(
            self.root, "查询", collections=["kb_project_a"], allowed_doc_ids=[],
            encoder=self.encoder, store=self.store)
        self.assertFalse(out2["semantic_used"])
        self.assertEqual(out2["candidates"], [])

    def test_empty_query_short_circuits(self) -> None:
        out = scoped_semantic_candidates(
            self.root, "   ", collections=["kb_project_a"], allowed_doc_ids=["d1"],
            encoder=self.encoder, store=self.store)
        self.assertFalse(out["semantic_used"])
        self.assertIn("查询为空", out["semantic_note"])

    def test_returns_candidates_only(self) -> None:
        self._index([{
            "doc_id": "d1", "collection_name": "kb_project_a",
            "collection": "user_notes",
            "chunks": [{"chunk_id": "user_notes:d1:0", "chunk_index": 0,
                        "text": "ALPHA 项目知识"}],
        }])
        out = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_a"],
            allowed_doc_ids=["d1"], encoder=self.encoder, store=self.store)
        self.assertTrue(out["semantic_used"], out)
        cand = out["candidates"][0]
        self.assertEqual(cand["doc_id"], "d1")
        self.assertIn("chunk_id", cand)
        self.assertIn("distance", cand)
        self.assertNotIn("text", cand, "向量层不能决定正文；正文由核心回查")

    def test_allowed_doc_ids_filters_candidates(self) -> None:
        self._index([{
            "doc_id": "d1", "collection_name": "kb_project_a",
            "chunks": [{"chunk_id": "user_notes:d1:0", "chunk_index": 0,
                        "text": "ALPHA 项目知识"}],
        }])
        out = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_a"],
            allowed_doc_ids=["d-other"], encoder=self.encoder, store=self.store)
        self.assertTrue(out["semantic_used"])
        self.assertEqual(out["candidates"], [])

    def test_legacy_global_collection_is_never_queried(self) -> None:
        # 旧全局集合里即便有向量，也不在任何允许集合里 → 不查询、不返回。
        self._seed("d1", "kb_chunks", "ALPHA 项目知识")
        out = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_b"],
            allowed_doc_ids=["d1"], encoder=self.encoder, store=self.store)
        self.assertFalse(out["semantic_used"])
        self.assertEqual(out["candidates"], [])

    def test_model_fingerprint_mismatch_is_skipped(self) -> None:
        self._index([{
            "doc_id": "d1", "collection_name": "kb_project_a",
            "chunks": [{"chunk_id": "user_notes:d1:0", "chunk_index": 0,
                        "text": "ALPHA"}],
        }])
        other = _StubEncoder(model_id="other-model")
        out = scoped_semantic_candidates(
            self.root, "ALPHA", collections=["kb_project_a"],
            allowed_doc_ids=["d1"], encoder=other, store=self.store)
        self.assertFalse(out["semantic_used"])
        self.assertIn("指纹", out["semantic_note"])

    def test_model_unavailable_degrades_honestly(self) -> None:
        out = scoped_semantic_candidates(
            self.root, "查询", collections=["kb_project_a"], allowed_doc_ids=["d1"],
            encoder=_StubEncoder(fail_load=True), store=self.store)
        self.assertFalse(out["semantic_used"])
        self.assertIn("模型", out["semantic_note"])


class IndexScopedDocumentsTest(_Base):
    def test_writes_only_the_explicit_collection(self) -> None:
        out = self._index([
            {"doc_id": "d1", "collection_name": "kb_project_a",
             "chunks": [{"chunk_id": "user_notes:d1:0", "chunk_index": 0,
                         "text": "ALPHA"}]},
            {"doc_id": "d2", "collection_name": "kb_project_b",
             "chunks": [{"chunk_id": "user_notes:d2:0", "chunk_index": 0,
                         "text": "BETA"}]},
        ])
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(out["results"]), 2)
        self.assertEqual(self.store.count("kb_project_a"), 1)
        self.assertEqual(self.store.count("kb_project_b"), 1)
        self.assertEqual(self.store.count("kb_chunks"), 0)

    def test_rerun_is_idempotent_no_duplicate_vectors(self) -> None:
        doc = {"doc_id": "d1", "collection_name": "kb_project_a",
               "chunks": [{"chunk_id": "user_notes:d1:0", "chunk_index": 0,
                           "text": "ALPHA"}]}
        self._index([doc])
        self._index([doc])
        self.assertEqual(self.store.count("kb_project_a"), 1)

    def test_missing_doc_or_collection_is_reported_failed(self) -> None:
        out = self._index([{"doc_id": "", "collection_name": "kb_project_a",
                            "chunks": [{"chunk_id": "c:1", "text": "x"}]}])
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["failed"]), 1)
        self.assertEqual(out["results"], [])

    def test_doc_without_chunks_is_reported_failed(self) -> None:
        out = self._index([{"doc_id": "d1", "collection_name": "kb_project_a",
                            "chunks": []}])
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("切片", out["failed"][0]["error"])

    def test_single_doc_failure_does_not_kill_the_batch(self) -> None:
        out = self._index([
            {"doc_id": "bad", "collection_name": "kb_project_a", "chunks": []},
            {"doc_id": "good", "collection_name": "kb_project_a",
             "chunks": [{"chunk_id": "user_notes:good:0", "chunk_index": 0,
                         "text": "OK"}]},
        ])
        self.assertEqual([r["doc_id"] for r in out["results"]], ["good"])
        self.assertEqual([f["doc_id"] for f in out["failed"]], ["bad"])

    def test_model_unavailable_is_honest(self) -> None:
        out = index_scoped_documents(
            self.root, [], encoder=_StubEncoder(fail_load=True), store=self.store)
        self.assertFalse(out["ok"])
        self.assertIn("模型", out["reason"])

    def test_bad_docs_argument_is_rejected(self) -> None:
        out = index_scoped_documents(self.root, "not-a-list", encoder=self.encoder,
                                     store=self.store)
        self.assertFalse(out["ok"])

    def test_legacy_hybrid_search_is_gone(self) -> None:
        import ai.rag.search as search
        self.assertFalse(hasattr(search, "hybrid_search"))


if __name__ == "__main__":
    unittest.main()
