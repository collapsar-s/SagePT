"""P4 知识域与作用域向量 Python 侧验收测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import download as dl
from ai.embedding.encoder import EncoderFingerprint
from ai.embedding.store import VectorStore
from ai.rag.search import index_scoped_documents, scoped_semantic_candidates


class _StubEncoder:
    def __init__(self):
        self.fingerprint = EncoderFingerprint(
            model_id=dl.MODEL_ID, repo="r", quant="int8", dim=dl.MODEL_DIM,
            files=("f.onnx",))

    def load(self):
        return None

    def embed(self, texts):
        out = np.zeros((len(texts), dl.MODEL_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            rng = np.random.RandomState(abs(hash(text)) % (2 ** 31))
            v = rng.randn(dl.MODEL_DIM).astype(np.float32)
            out[i] = v / np.linalg.norm(v)
        return out


class ScopedVectorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.encoder = _StubEncoder()
        self.store = VectorStore(self.root)

    def test_named_collections_are_isolated(self):
        vec = np.zeros((1, dl.MODEL_DIM), dtype=np.float32)
        vec[0, 0] = 1.0
        self.store.upsert(ids=["c:1:0"], vectors=vec,
                          metadatas=[{"doc_id": "d1", "collection": "user_notes"}],
                          collection_name="kb_project_a")
        self.store.upsert(ids=["c:1:0"], vectors=vec,
                          metadatas=[{"doc_id": "d2", "collection": "user_notes"}],
                          collection_name="kb_project_b")
        hits_a = self.store.query(vec[0], top_k=5, collection_name="kb_project_a")
        hits_b = self.store.query(vec[0], top_k=5, collection_name="kb_project_b")
        self.assertEqual([h.metadata["doc_id"] for h in hits_a], ["d1"])
        self.assertEqual([h.metadata["doc_id"] for h in hits_b], ["d2"])
        self.assertEqual(self.store.count("kb_project_a"), 1)
        self.assertEqual(self.store.count("kb_project_b"), 1)
        removed = self.store.delete_orphan_vectors_in("kb_project_a", set())
        self.assertEqual(removed, 1)
        self.assertEqual(self.store.count("kb_project_a"), 0)
        self.assertEqual(self.store.count("kb_project_b"), 1,
                         "对一个作用域集合的对账不得影响其他项目")

    def test_scoped_semantic_fails_closed_without_scope(self):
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

    def test_scoped_semantic_returns_candidates_only(self):
        indexed = index_scoped_documents(self.root, [{
            "doc_id": "d1", "collection_name": "kb_project_a",
            "collection": "user_notes",
            "chunks": [
                {"chunk_id": "user_notes:d1:0", "chunk_index": 0, "text": "ALPHA 项目知识"},
                {"chunk_id": "user_notes:d1:1", "chunk_index": 1, "text": "其他片段"},
            ],
        }], encoder=self.encoder, store=self.store)
        self.assertTrue(indexed["ok"], indexed)
        self.assertEqual(indexed["results"][0]["chunk_count"], 2)
        out = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_a"],
            allowed_doc_ids=["d1"], encoder=self.encoder, store=self.store)
        self.assertTrue(out["semantic_used"], out)
        cand = out["candidates"][0]
        self.assertEqual(cand["doc_id"], "d1")
        self.assertIn("chunk_id", cand)
        self.assertIn("distance", cand)
        self.assertNotIn("text", cand, "向量层不能决定正文；正文由核心回查")
        # allowed_doc_ids 不含 d1 时，即便集合里有向量也返回空候选。
        filtered = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_a"],
            allowed_doc_ids=["d-other"], encoder=self.encoder, store=self.store)
        self.assertTrue(filtered["semantic_used"])
        self.assertEqual(filtered["candidates"], [])
        # 未列出的集合不会被查询（不能 fallback 到旧全局 kb_chunks）。
        legacy = VectorStore(self.root)
        legacy.upsert(ids=["user_notes:d9:0"],
                      vectors=self.encoder.embed(["ALPHA 项目知识"]),
                      metadatas=[{"doc_id": "d1", "collection": "user_notes"}],
                      collection_name="kb_chunks")
        fallback = scoped_semantic_candidates(
            self.root, "ALPHA 项目知识", collections=["kb_project_b"],
            allowed_doc_ids=["d1"], encoder=self.encoder, store=self.store)
        self.assertFalse(fallback["semantic_used"])
        self.assertEqual(fallback["candidates"], [])

    def test_scope_search_handler_rejects_unscoped_call(self):
        import ai.__main__ as entry
        out = entry._vector_scope_search({"query": "nope", "top_k": 5}, None)
        self.assertFalse(out["semantic_used"])
        self.assertEqual(out["candidates"], [])
        self.assertIn("作用域", out["semantic_note"])
        # 旧无作用域检索处理器已退出正式模块（P5）。
        self.assertFalse(hasattr(entry, "_rag_search"))

    def test_scope_reconcile_and_index_handlers_fail_closed_without_scope(self):
        import ai.__main__ as entry
        out = entry._vector_scope_reconcile({"collections": []}, None)
        self.assertEqual(out["removed"], 0)
        self.assertIn("作用域", out["detail"])
        indexed = entry._vector_scope_index({"docs": "bad"}, None)
        self.assertFalse(indexed["ok"])


if __name__ == "__main__":
    unittest.main()
