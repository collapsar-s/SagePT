"""向量批 · 共享目录约定（模型缓存 / 向量库落点）。

向量库 ChromaDB 由 Python 进程独占（设计裁决），Go 核心与界面都不碰；
这里的目录口径是向量批各模块（download / encoder / store / rag）共同遵守的唯一真相源：
模型缓存放 `<data>/models/`，向量库放 `<data>/vectors/`，与知识库（`data/database/`）、
运行时（`data/runtime/`）互相隔离 —— 设计口径「数据目录与程序目录分离，升级不覆盖用户数据」。

子模块：
- `download.py` —— 模型下载唯一出口（出网口选项②）
- `encoder.py` —— bge-m3 INT8 编码器（onnxruntime，懒加载，CLS + L2）
- `store.py` —— ChromaDB 薄包装（upsert 幂等 / query / 模型指纹登记）
"""
