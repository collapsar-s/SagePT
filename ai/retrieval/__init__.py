"""ai.retrieval · 检索层（把"要什么资料"变成"给模型的参考资料"）。

## 现状（2026-10-05）

本机知识库的检索**两路齐全**：

- **关键字路**（`knowledge.py::search_bm25`）—— 复用核心现成的 `SearchKnowledge`
  （FTS5 trigram + bm25，与界面「知识检索」页签同一个实现），不装包、不出网、不花钱；
- **融合优先**（`knowledge.py::search_knowledge`，2026-10-03 向量批批次④起）——
  先走 `ai/rag/search.py::hybrid_search`（关键字 + 语义 RRF 融合），
  **任何一路失败都降级纯关键词并带人话原因**（不静默）。

**仍未做**（别以为已经有了）：**重排**（`ai/rerank/` 未建）—— 已定本批不做，
等全量大库的检索质量数据说话；将来如做选 `BAAI/bge-reranker-v2-m3`。

本层的两个入口（`search_knowledge` / `build_reference_block`）**签名从没改过** ——
向量批确实只是"再加一路召回 + 融合"，且加在了 `ai/rag/` 里，本层只多了一次转发。
"""

from __future__ import annotations

from .knowledge import (
    DEFAULT_TOP_K,
    KNOWLEDGE_CLOSE,
    KNOWLEDGE_OPEN,
    build_reference_block,
    search_knowledge,
)

__all__ = [
    "DEFAULT_TOP_K",
    "KNOWLEDGE_CLOSE",
    "KNOWLEDGE_OPEN",
    "build_reference_block",
    "search_knowledge",
]
