"""ai.embedding.encoder 的单测：CLS 池化口径 / 懒加载 / 假模型拒绝 / 批量编码。

**全程不触网、不备 570MB 真模型** —— session 与 tokenizer 用替身注入
（构造器注入仅测试用，生产路径不传）；「加载前必须 sha256 校验」用坏文件目录验。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from ai.embedding import download as dl
from ai.embedding.encoder import Encoder, ModelNotAvailable, pooled_normalize


class _StubEncoding:
    """tokenizers.Encoding 的最小替身（只有 encoder 用到的 .ids）。"""

    def __init__(self, n: int):
        self.ids = list(range(100, 100 + n))


class _StubTokenizer:
    """tokenizers.Tokenizer 的最小替身：按文本长度造 ids（长短不齐，验 padding）。"""

    def __init__(self, lengths: dict[str, int]):
        self._lengths = lengths

    def no_padding(self):
        pass

    def enable_truncation(self, max_length):
        pass

    def token_to_id(self, token):
        return 1 if token == "<pad>" else None

    def encode_batch(self, texts):
        return [_StubEncoding(self._lengths[t]) for t in texts]


class _StubSession:
    """onnxruntime session 替身：记下每次 feed，返回可识别的 last_hidden_state。"""

    def __init__(self, dim: int = dl.MODEL_DIM):
        self.dim = dim
        self.feeds: list[dict] = []

    def run(self, _outputs, feed):
        self.feeds.append(feed)
        ids = feed["input_ids"]
        hidden = np.zeros((ids.shape[0], ids.shape[1], self.dim), dtype=np.float32)
        # CLS 位置 = 每行喂进的第一个 token 值 ×10，好验证"取的确实是位置 0"
        for row in range(ids.shape[0]):
            hidden[row, 0, 0] = float(ids[row, 0]) * 10.0
        return [hidden]


class PooledNormalizeTest(unittest.TestCase):
    """池化口径（bge-m3 dense = CLS + L2）被单测钉住，谁改谁咬红。"""

    def test_cls_extraction_and_unit_norm(self) -> None:
        hidden = np.zeros((2, 5, 4), dtype=np.float32)
        hidden[0, 0] = [3, 0, 0, 0]
        hidden[1, 0] = [0, 4, 0, 0]
        hidden[0, 2] = [9, 9, 9, 9]  # 非 CLS 位置，必须被无视
        out = pooled_normalize(hidden)
        self.assertEqual(out.shape, (2, 4))
        self.assertAlmostEqual(float(out[0, 0]), 1.0)
        self.assertAlmostEqual(float(out[1, 1]), 1.0)
        self.assertAlmostEqual(float(np.linalg.norm(out[0])), 1.0)
        self.assertAlmostEqual(float(np.linalg.norm(out[1])), 1.0)


class EncoderLazyLoadTest(unittest.TestCase):
    """懒加载：构造零副作用；加载前必须过 sha256 校验（验收②的引擎侧）。"""

    def test_construct_has_no_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            enc = Encoder(tmp)
            self.assertFalse(enc.is_loaded, "构造不许建 session / 读模型")

    def test_missing_model_blocks_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            enc = Encoder(tmp)
            with self.assertRaises(ModelNotAvailable) as ctx:
                enc.embed(["随便一句"])
            self.assertIn("缺失", str(ctx.exception))

    def test_corrupt_model_blocks_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = dl.model_dir(tmp)
            target.mkdir(parents=True)
            # 等长伪装（1173 字节）：绕过 size 这道，必须栽在 sha256 上
            (target / "tokenizer_config.json").write_bytes(b"f" * 1173)
            enc = Encoder(tmp)
            with self.assertRaises(ModelNotAvailable) as ctx:
                enc.embed(["随便一句"])
            self.assertIn("sha256", str(ctx.exception), "假文件必须被 sha256 拦下")


class EncoderEmbedTest(unittest.TestCase):
    """用替身 session/tokenizer 验编码主流程（批量 / padding / 归一化）。"""

    def _encoder(self, batch_size: int, session: _StubSession):
        lengths = {"短": 3, "中等长度文本": 7, "这是一条比较长的文本内容用来撑大批内长度": 23}
        return Encoder("", batch_size=batch_size,
                       session=session, tokenizer=_StubTokenizer(lengths))

    def test_embed_shapes_norm_and_lazy_batches(self) -> None:
        session = _StubSession()
        enc = self._encoder(batch_size=2, session=session)
        out = enc.embed(["短", "中等长度文本", "这是一条比较长的文本内容用来撑大批内长度"])
        self.assertEqual(out.shape, (3, dl.MODEL_DIM))
        for row in out:
            self.assertAlmostEqual(float(np.linalg.norm(row)), 1.0, places=5)
        self.assertTrue(enc.is_loaded, "注入替身后 embed 直接可用")
        self.assertEqual(len(session.feeds), 2, "3 条 × batch=2 → 2 批")

    def test_dynamic_padding_and_token_type_ids(self) -> None:
        session = _StubSession()
        enc = self._encoder(batch_size=16, session=session)
        enc.embed(["短", "中等长度文本"])  # 长度 3 与 7 → pad 到 7
        feed = session.feeds[0]
        self.assertEqual(feed["input_ids"].shape, (2, 7))
        self.assertEqual(int(feed["input_ids"][0, 3]), 1, "短句尾部必须是 pad token")
        self.assertEqual(int(feed["attention_mask"][0, 3]), 0)
        self.assertEqual(int(feed["attention_mask"][1, 6]), 1)
        self.assertTrue((feed["token_type_ids"] == 0).all(), "XLM-R 侧 token_type 恒零")

    def test_empty_input_returns_empty(self) -> None:
        enc = Encoder("", session=_StubSession(), tokenizer=_StubTokenizer({}))
        out = enc.embed([])
        self.assertEqual(out.shape, (0, dl.MODEL_DIM))

    def test_fingerprint_matches_download_constants(self) -> None:
        fp = Encoder("").fingerprint
        self.assertEqual(fp.model_id, dl.MODEL_ID)
        self.assertEqual(fp.dim, dl.MODEL_DIM)
        self.assertEqual(fp.files, tuple(spec.name for spec in dl.PINNED_FILES))


if __name__ == "__main__":
    unittest.main()
