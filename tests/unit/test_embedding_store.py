"""ai.embedding.store 的单测：按作用域集合 upsert 幂等 / 查询 / 模型指纹登记。

用**真 chromadb**（本机 sqlite + hnsw，零出网 —— 遥测在模块里显式关闭），
临时目录各测各的，互不串。P5：集合名必须显式给出（kb_project_* 等作用域
集合），旧单一全局集合已退出。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import download as dl
from ai.embedding.store import VectorStore


def _vec(seed: int, dim: int = 1024) -> np.ndarray:
    rng = np.random.RandomState(seed)
    v = rng.randn(dim).astype(np.float32)
    return v / np.linalg.norm(v)


COLLECTION = "kb_project_test"


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_upsert_query_roundtrip(self) -> None:
        store = VectorStore(self.root)
        base = _vec(1)
        near = base + 0.01 * _vec(2)          # 与 base 几乎同向
        far = _vec(3)                          # 随机另一向
        store.upsert(ids=["c:1:0", "c:1:1", "c:2:0"],
                     vectors=np.stack([base, near, far]),
                     metadatas=[{"collection": "user_notes", "doc_id": "1", "chunk_index": 0},
                                {"collection": "user_notes", "doc_id": "1", "chunk_index": 1},
                                {"collection": "tool_manual", "doc_id": "2", "chunk_index": 0}],
                     collection_name=COLLECTION)
        self.assertEqual(store.count(COLLECTION), 3)

        hits = store.query(base, top_k=2, collection_name=COLLECTION)
        self.assertEqual(hits[0].id, "c:1:0", "最近邻必须是 base 自己")
        self.assertLessEqual(hits[0].distance, hits[1].distance, "距离必须升序")
        self.assertEqual(hits[0].metadata["doc_id"], "1")

        hits = store.query(base, top_k=5, where={"collection": "tool_manual"},
                           collection_name=COLLECTION)
        self.assertEqual([h.id for h in hits], ["c:2:0"], "where 过滤必须生效")

        # 另一作用域集合互不可见（A/B 隔离的向量层底座）。
        other = "kb_project_other"
        self.assertEqual(store.count(other), 0)
        self.assertEqual(store.query(base, top_k=5, collection_name=other), [])

    def test_upsert_is_idempotent(self) -> None:
        store = VectorStore(self.root)
        v = _vec(1)
        store.upsert(ids=["c:1:0"], vectors=v[None, :],
                     metadatas=[{"doc_id": "1"}], collection_name=COLLECTION)
        store.upsert(ids=["c:1:0"], vectors=_vec(9)[None, :],
                     metadatas=[{"doc_id": "1"}], collection_name=COLLECTION)
        self.assertEqual(store.count(COLLECTION), 1,
                         "同 id 重写必须覆盖，不许产生重复向量（验收④底座）")

    def test_collection_registers_model_fingerprint(self) -> None:
        store = VectorStore(self.root)
        # 空库 → 如实 None（登记了模型但零向量 = 语义未启用，不许冒充）
        self.assertIsNone(store.model_info_for(COLLECTION))
        v = _vec(1)
        store.upsert(ids=["c:1:0"], vectors=v[None, :],
                     metadatas=[{"doc_id": "1"}], collection_name=COLLECTION)
        info = store.model_info_for(COLLECTION)
        self.assertEqual(info["model_id"], dl.MODEL_ID)
        self.assertEqual(info["embed_dim"], dl.MODEL_DIM)
        # 持久化：另开一个客户端，登记与数据都还在
        again = VectorStore(self.root)
        self.assertEqual(again.model_info_for(COLLECTION)["model_id"], dl.MODEL_ID)
        self.assertEqual(again.count(COLLECTION), 1)

    def test_empty_upsert_is_noop(self) -> None:
        store = VectorStore(self.root)
        store.upsert(ids=[], vectors=np.zeros((0, dl.MODEL_DIM), dtype=np.float32),
                     metadatas=[], collection_name=COLLECTION)
        self.assertEqual(store.count(COLLECTION), 0)

    def test_collection_name_is_required(self) -> None:
        store = VectorStore(self.root)
        with self.assertRaises(ValueError):
            store.collection("")


if __name__ == "__main__":
    unittest.main()
