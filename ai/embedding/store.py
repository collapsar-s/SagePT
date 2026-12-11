"""向量库（ChromaDB）—— **由 Python 进程独占**（AI 体系架构裁决 V1.2）。

⚠️ Go 核心与界面**不碰**这个目录、不碰 chromadb —— 向量这条路的所有读写都在
本模块。落点 `<data>/vectors/chroma/`，与模型缓存（`models/`）、业务库
（`database/`）、运行时（`runtime/`）互相隔离。

⚠️ **遥测必须关**：chromadb 默认会发匿名遥测（posthog 出网）—— 本项目
「唯一出网口」是根本纪律，模型下载那一次之外不许再有任何出网，所以
`Settings(anonymized_telemetry=False)` 是硬性参数，不是可选项。

模型登记（D-27 第①道的载体之一）：collection metadata 里写 `model_id` /
`embed_dim` —— 向量库自己记得"这些向量是哪个模型算的"；批次④检索前用它
做指纹核对，不符就降级 BM25（绝不静默混用两个坐标系）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from ai.embedding import download as dl

logger = logging.getLogger(__name__)

VECTORS_DIR_NAME = "vectors"
COLLECTION_NAME = "kb_chunks"


def store_exists(data_root: Path | str) -> bool:
    """向量库目录是否已经存在。

    「删除模型」用它决定要不要清向量：目录不在就**不建** VectorStore ——
    否则"删个模型"反而凭空建出一套空向量库目录（副作用纪律：没必要的落盘不做）。
    """
    return (Path(data_root) / VECTORS_DIR_NAME / "chroma").is_dir()


@dataclass(frozen=True)
class VectorHit:
    """一次向量检索的命中：切片 id / 相似距离 / 元数据（doc_id 等）。"""

    id: str
    distance: float
    metadata: dict


class VectorStore:
    """ChromaDB 的薄包装：upsert（幂等）/ query / count / 模型登记读取。"""

    def __init__(self, data_root: Path | str):
        # 懒 import：chromadb 拖 numpy/pydantic 一大家子，import 本模块保持轻。
        import chromadb
        from chromadb.config import Settings

        path = Path(data_root) / VECTORS_DIR_NAME / "chroma"
        self._client = chromadb.PersistentClient(
            path=str(path),
            settings=Settings(anonymized_telemetry=False))

    def collection(self):
        """取（无则建）知识库切片集合，metadata 登记"哪个模型、多少维"。"""
        return self._client.get_or_create_collection(
            COLLECTION_NAME,
            metadata={"hnsw:space": "cosine",
                      "model_id": dl.MODEL_ID,
                      "embed_dim": dl.MODEL_DIM})

    # ------------------------------------------------------------------ 写

    def upsert(self, ids: Sequence[str], vectors: np.ndarray,
               metadatas: Sequence[dict]) -> None:
        """按切片 id 幂等写入（同 id 覆盖，不产生重复向量 —— 验收④的底座）。"""
        assert len(ids) == len(metadatas) == len(vectors), "ids/向量/元数据必须等长"
        if not ids:
            return
        self.collection().upsert(
            ids=list(ids), embeddings=np.asarray(vectors, dtype=np.float32).tolist(),
            metadatas=list(metadatas))

    # ------------------------------------------------------------------ 读

    def query(self, vector: np.ndarray, top_k: int = 5,
              where: dict | None = None) -> list[VectorHit]:
        """按向量取最近邻（cosine 距离，越小越近）。"""
        res = self.collection().query(
            query_embeddings=[np.asarray(vector, dtype=np.float32).tolist()],
            n_results=max(1, top_k), where=where,
            include=["metadatas", "distances"])
        hits: list[VectorHit] = []
        ids = res.get("ids", [[]])[0]
        dists = res.get("distances", [[]])[0]
        metas = res.get("metadatas", [[]])[0]
        for i, cid in enumerate(ids):
            hits.append(VectorHit(id=cid, distance=float(dists[i]),
                                  metadata=metas[i] if i < len(metas) else {}))
        return hits

    def count(self) -> int:
        return self.collection().count()

    # ------------------------------------------------------------------ 对账
    # 「状态表 + 对账」降级的向量库半边：SQLite 侧删掉的文档 / 重写后缩水的切片，
    # 向量库里会留下孤儿 —— 这里按 doc_id 清理（向量库是 Python 的独占地盘，
    # 对账发生在 Python 侧；未完成项由调用方放进 protect，绝不清错）。

    def all_doc_ids(self) -> set[str]:
        """向量库里现存向量的全部 doc_id（元数据里登记的）。"""
        got = self.collection().get(include=["metadatas"])
        out: set[str] = set()
        for meta in got.get("metadatas") or []:
            if meta and meta.get("doc_id"):
                out.add(str(meta["doc_id"]))
        return out

    def delete_doc_vectors(self, doc_id: str) -> int:
        """删掉一份文档的全部向量（重写前先删 = 幂等重跑不产生重复）。"""
        doc_id = str(doc_id)
        got = self.collection().get(where={"doc_id": doc_id})
        ids = list(got.get("ids") or [])
        if ids:
            self.collection().delete(ids=ids)
        return len(ids)

    def delete_orphan_vectors(self, live_doc_ids: set[str],
                              protect: set[str] = ()) -> int:
        """清掉 doc_id 不在 live_doc_ids 里的孤儿向量；protect 里的绝不碰。

        protect = 正在处理中的文档（状态机在飞）—— 对账不许把"还没算完的"
        当垃圾清掉（验收③/批次③清单第 3 条）。
        """
        stale = self.all_doc_ids() - set(live_doc_ids) - set(protect)
        removed = 0
        for doc_id in sorted(stale):
            removed += self.delete_doc_vectors(doc_id)
        return removed

    def reset_collection(self) -> None:
        """清空向量库（整集合删除重建）—— D-17「换模型强制全量重建」的向量半边。

        配套顺序：核心侧 ResetVectorStates + DeleteVectorCollectionInfo（SQLite），
        本方法清向量，然后重跑建索引。重建期间语义检索因指纹缺失如实降级
        （模型登记已删 → hybrid_search 查不到登记 → 走纯关键词）。
        """
        self._client.delete_collection(COLLECTION_NAME)
        self.collection()

    def model_info(self) -> dict[str, Any] | None:
        """读 collection metadata 里登记的模型指纹。

        空库（0 条向量）返回 None —— 登记在集合创建时就写上了，但"登记了模型、
        一条向量都没有"对检索方来说等同"语义未启用"：没有内容可贡献，
        如实返回 None 让上层走降级提示，而不是让空库冒充"融合在工作"。
        """
        if self.count() == 0:
            return None
        meta = self.collection().metadata or {}
        if not meta.get("model_id"):
            return None
        return {"model_id": meta.get("model_id"), "embed_dim": meta.get("embed_dim")}
