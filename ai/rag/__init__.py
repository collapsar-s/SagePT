"""ai.rag · RAG 引擎（轻量自研，设计裁决：不引 LangChain 等外部框架）。

向量批批次④（2026-10-03）落地的"融合"半边：

- `fuse.py` —— RRF 融合纯函数（动态权重 / min_results + Top-K，设计 C-20）；
- `search.py` —— 混合检索编排（关键词路 + 语义路 + D-27 第②③道校验 + 富化）。

向量库 ChromaDB 由 Python 进程独占；语义路的一切（编码、查询、指纹核对）
都只发生在这里。入口 `search.hybrid_search` 被 `rag.search` 专线 handler
（界面检索经核心转发）与 AI 对话路径（回答带出处）共用 —— **同一条融合路**。
"""
