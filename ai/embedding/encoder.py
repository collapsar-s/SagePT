"""向量编码器 —— 把文本变成语义向量（bge-m3 INT8 · onnxruntime）。

## 口径（全部已定，引用不重议）

- 模型 = `BAAI/bge-m3` INT8（获取与校验收 `download.py`；本模块**只加载已通过
  sha256 校验的本地文件** —— 喂假模型文件必须在这里被拒绝，绝不静默继续）。
- 池化 = **CLS** + L2 归一化（bge-m3 dense 官方口径）。
- 懒加载 = 构造本对象**零副作用**（不 import 重库、不建 session、不读模型），
  首次 `embed()` 才加载 —— 设计「冷启动 < 5s」硬指标：加载绝不进启动路径。
- 批量 = 默认 16（2026-10-03 Spike 实测最优：动态 padding 下 116ms/片，
  batch 32 反而更慢 —— 切片长短不齐，pad 浪费随批变大）。
- 向量库 ChromaDB 由 Python 进程独占（`store.py`）；Go 核心与界面不碰。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

from ai.embedding import download as dl

logger = logging.getLogger(__name__)

#: 模型一次能读的最大 token 数（bge-m3 = 8192，切片目标 512 的 16 倍，余量充足）
MAX_LENGTH = 8192
DEFAULT_BATCH = 16


class ModelNotAvailable(Exception):
    """本地模型缺失 / 校验不过 —— 调用方必须降级为纯关键词检索，不许绕过。"""


@dataclass(frozen=True)
class EncoderFingerprint:
    """编码器的模型指纹（D-27 的依据；vector_collections 首行从这里取）。"""

    model_id: str
    repo: str
    quant: str
    dim: int
    files: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"model_id": self.model_id, "repo": self.repo,
                "quant": self.quant, "dim": self.dim}


def pooled_normalize(last_hidden_state: np.ndarray) -> np.ndarray:
    """CLS 池化 + L2 归一化（纯函数，方便单测钉口径）。

    `last_hidden_state` 形状 (batch, seq, dim)；取位置 0（CLS）后归一化。
    """
    cls = last_hidden_state[:, 0, :]
    return cls / (np.linalg.norm(cls, axis=1, keepdims=True) + 1e-12)


class Encoder:
    """bge-m3 INT8 编码器。构造零副作用，首次 embed 才加载（懒加载）。"""

    def __init__(self, data_root: Path | str, *, batch_size: int = DEFAULT_BATCH,
                 session=None, tokenizer=None):
        # ⚠️ session / tokenizer 仅单测注入替身用；生产路径一律不传。
        self._data_root = Path(data_root)
        self._batch_size = max(1, batch_size)
        self._session = session
        self._tokenizer = tokenizer
        self._loaded = session is not None and tokenizer is not None
        self._lock = threading.Lock()

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def fingerprint(self) -> EncoderFingerprint:
        return EncoderFingerprint(
            model_id=dl.MODEL_ID, repo=dl.MODEL_REPO, quant=dl.MODEL_QUANT,
            dim=dl.MODEL_DIM, files=tuple(spec.name for spec in dl.PINNED_FILES))

    # ------------------------------------------------------------------ 加载

    def load(self) -> None:
        """加载前**必须**先过 sha256 校验（验收②：假模型文件必须拒绝）。"""
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            presence = dl.verify_local(self._data_root)
            if not presence.ok:
                raise ModelNotAvailable(
                    "本地模型未通过校验，语义检索不可用（关键词检索照常）：\n"
                    + "\n".join(presence.problems))
            self._session, self._tokenizer = self._build_session_and_tokenizer()
            self._loaded = True
            logger.info("向量编码器已加载：%s（%s，%d 维）",
                        dl.MODEL_ID, dl.MODEL_QUANT, dl.MODEL_DIM)

    def _build_session_and_tokenizer(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        target = dl.model_dir(self._data_root)
        tokenizer = Tokenizer.from_file(str(target / "tokenizer.json"))
        tokenizer.enable_truncation(MAX_LENGTH)
        session = ort.InferenceSession(
            str(target / "BAAI-bge-m3_quantized.onnx"),
            providers=["CPUExecutionProvider"])
        return session, tokenizer

    # ------------------------------------------------------------------ 编码

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """把一批文本编码成 (n, 1024) 的归一化向量（首次调用触发懒加载）。"""
        texts = list(texts)
        if not texts:
            return np.zeros((0, dl.MODEL_DIM), dtype=np.float32)
        self.load()
        return self._embed_loaded(texts)

    def _embed_loaded(self, texts: Sequence[str]) -> np.ndarray:
        tok = self._tokenizer
        tok.no_padding()
        encodings = tok.encode_batch(list(texts))
        pad_id = tok.token_to_id("<pad>")
        out = np.zeros((len(encodings), dl.MODEL_DIM), dtype=np.float32)
        for start in range(0, len(encodings), self._batch_size):
            chunk = encodings[start:start + self._batch_size]
            length = max(len(e.ids) for e in chunk)
            input_ids = np.full((len(chunk), length), pad_id, dtype=np.int64)
            attention = np.zeros((len(chunk), length), dtype=np.int64)
            for row, e in enumerate(chunk):
                n = len(e.ids)
                input_ids[row, :n] = e.ids
                attention[row, :n] = 1
            feed = {"input_ids": input_ids, "attention_mask": attention,
                    "token_type_ids": np.zeros_like(input_ids)}
            hidden = np.asarray(self._session.run(None, feed)[0])
            out[start:start + len(chunk)] = pooled_normalize(hidden)
        return out
