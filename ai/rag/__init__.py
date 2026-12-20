"""ai.rag · 作用域向量检索与索引（P4/P5）。

- `search.py` —— 只按核心显式给出的作用域集合查询/写入向量：
  `scoped_semantic_candidates` 只返回候选（chunk_id/doc_id/distance），
  `index_scoped_documents` 按核心推送的文档与集合名建索引。

向量库 ChromaDB 由 Python 进程独占；语义路的一切（编码、查询、指纹核对）
都只发生在这里。旧的全局混合检索与全库索引路径已整体删除（P5）。
"""
