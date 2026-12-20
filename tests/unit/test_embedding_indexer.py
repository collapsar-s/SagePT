"""ai.embedding.indexer（作用域索引运行进度事实）的单测。

P5：旧全局 `VectorIndexer` 已整体删除；本模块只记录"这一轮作用域索引跑到
哪了"，向量写入只发生在 `ai.rag.search.index_scoped_documents`。
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import download as dl
from ai.embedding import indexer as ix
from ai.embedding.encoder import EncoderFingerprint
from ai.embedding.store import VectorStore
from ai.rag.search import index_scoped_documents


class _StubEncoder:
    def __init__(self, dim: int | None = None) -> None:
        self.fingerprint = EncoderFingerprint(
            model_id=dl.MODEL_ID, repo="r", quant="int8",
            dim=dim or dl.MODEL_DIM, files=("f.onnx",))

    def load(self) -> None:
        return None

    def embed(self, texts):
        out = np.zeros((len(texts), self.fingerprint.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            rng = np.random.RandomState(abs(hash(text)) % (2 ** 31))
            v = rng.randn(self.fingerprint.dim).astype(np.float32)
            out[i] = v / np.linalg.norm(v)
        return out


class IndexRunProgressTest(unittest.TestCase):
    """「重建索引进度条」的数据源：**这一轮**跑到哪了。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        ix.end_run()
        self.addCleanup(ix.end_run)

    def test_idle_reports_nothing(self) -> None:
        st = ix.current_run()
        self.assertFalse(st["index_running"])
        self.assertEqual(st["index_run_total"], 0)
        self.assertEqual(st["index_run_done"], 0)
        self.assertEqual(st["index_stalled_seconds"], 0)
        self.assertEqual(st["index_current_title"], "")

    def test_denominator_is_this_round_not_the_whole_library(self) -> None:
        ix.begin_run(3)
        ix.note_progress(1)
        st = ix.current_run()
        self.assertEqual(st["index_run_total"], 3)
        self.assertEqual(st["index_run_done"], 1)
        self.assertTrue(st["index_running"])
        ix.end_run()
        self.assertFalse(ix.current_run()["index_running"])

    def test_failed_docs_still_count_as_processed(self) -> None:
        docs = [
            {"doc_id": "d1", "collection_name": "kb_project_a", "chunks": []},
            {"doc_id": "d2", "collection_name": "kb_project_a",
             "chunks": [{"chunk_id": "user_notes:d2:0", "chunk_index": 0, "text": "好文档"}]},
        ]
        out = index_scoped_documents(self.root, docs, encoder=_StubEncoder(),
                                     store=VectorStore(self.root))
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["failed"]), 1)
        self.assertEqual(out["failed"][0]["doc_id"], "d1")
        self.assertEqual(len(out["results"]), 1)
        # 一轮收工后进度标记必须清掉。
        self.assertFalse(ix.current_run()["index_running"])

    def test_current_title_follows_the_doc_in_flight(self) -> None:
        ix.begin_run(1)
        ix.note_current("第一份")
        self.assertEqual(ix.current_run()["index_current_title"], "第一份")
        ix.end_run()
        self.assertEqual(ix.current_run()["index_current_title"], "", "收工后不留标题")

    def test_flag_is_cleared_even_when_the_cycle_blows_up(self) -> None:
        class _BoomEncoder(_StubEncoder):
            def embed(self, texts):
                raise RuntimeError("专线抖动")

        ix.begin_run(1)
        try:
            docs = [{"doc_id": "d1", "collection_name": "kb_project_a",
                     "chunks": [{"chunk_id": "c:1", "chunk_index": 0, "text": "x"}]}]
            out = index_scoped_documents(self.root, docs, encoder=_BoomEncoder(),
                                         store=VectorStore(self.root))
            self.assertTrue(out["ok"])
            self.assertEqual(len(out["failed"]), 1)
            self.assertFalse(ix.current_run()["index_running"])
        finally:
            ix.end_run()

    def test_stalled_seconds_grow_when_nothing_finishes(self) -> None:
        ix.begin_run(10)
        ix.note_progress(3)
        self.assertLessEqual(ix.current_run()["index_stalled_seconds"], 2)
        with ix._RUN_LOCK:                       # 把观测点往前挪 5 分钟
            ix._RUN["progress_at"] = time.time() - 300
        self.assertAlmostEqual(ix.current_run()["index_stalled_seconds"], 300, delta=5)
        # 重复报同一个数**不算进展** —— 否则静默计时会被自己刷成 0
        ix.note_progress(3)
        self.assertAlmostEqual(ix.current_run()["index_stalled_seconds"], 300, delta=5)

    def test_numbers_are_json_ints_not_floats(self) -> None:
        ix.begin_run(7)
        ix.note_progress(2)
        st = ix.current_run()
        for key in ("index_run_total", "index_run_done", "index_stalled_seconds"):
            value = st[key]
            self.assertIsInstance(value, int, f"{key} 必须是 int")
            self.assertNotIsInstance(value, bool)
        self.assertEqual(json.dumps(st["index_run_done"]), "2")
        self.assertNotIn(".", json.dumps({k: st[k] for k in
                                          ("index_run_total", "index_run_done",
                                           "index_stalled_seconds")}))

    def test_legacy_global_indexer_is_gone(self) -> None:
        self.assertFalse(hasattr(ix, "VectorIndexer"))


if __name__ == "__main__":
    unittest.main()
