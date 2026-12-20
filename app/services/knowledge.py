"""知识库抽屉 —— 检索、文档台账、知识库设置。

对应设计方案 §3.8 的「AI 辅助 · 知识库」一行：
页面代码 `app/ui/pages/knowledge/`，主要 Core 模块 `ai_bridge/`，
主要 AI 模块 `rag/` `retrieval/` `embedding/`。

## 知识库是 AI 的知识底座

```
知识库 = AI 的知识    技能中心 = AI 的能力    智能体 = AI 的自主执行者
```

## 两条流程的归属

`rag_pipeline()`（查询 → Embedding → 向量检索 → 关键词检索 → Rerank → 返回）
与 `ingest_pipeline()`（解析 → 清洗 → Chunk → Embedding → 向量索引）
返回的都是**流程示意**（每一步叫什么、用了什么参数），属于产品规格，
后端未接入时照常返回 —— 界面据此画出步骤条。

真正执行这两条流程的是 `ai/` 层（RAG 引擎与检索），GUI 只发起查询与展示。
"""

from __future__ import annotations

from typing import Any

from .base import Service


class KnowledgeService(Service):
    """知识库抽屉。"""

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------
    def stats(self) -> list[dict[str, Any]]:
        """检索页顶部的统计卡。"""
        return self.provider.knowledge_stats()

    def search_strategies(self) -> list[str]:
        """检索策略选项（混合 / 仅向量 / 仅 BM25）—— 产品规格。"""
        return self.provider.knowledge_search_strategies()

    def top_k_options(self) -> list[str]:
        """Top K 选项 —— 产品规格。"""
        return self.provider.knowledge_top_k_options()

    def rag_pipeline(self) -> list[dict[str, Any]]:
        """RAG 检索流程示意（6 步，每步带真实参数）。"""
        return self.provider.knowledge_rag_pipeline()

    def quick_queries(self) -> list[dict[str, Any]]:
        """快捷查询模板 —— 产品规格。"""
        return self.provider.knowledge_quick_queries()

    def search(
        self, *, keyword: str = "", top_k: int = 5
    ) -> list[dict[str, Any]]:
        """关键字检索（纯关键词路：FTS5 trigram，短查询核心走 LIKE 兜底）。

        每条命中带出处（文档标题 / 集合 / 切片序号）。
        界面检索页走 `search_hybrid`（默认融合）；本方法保留给
        只要关键词结果的调用方与降级兜底。
        """
        return self.provider.knowledge_search(keyword=keyword, top_k=top_k)

    def search_hybrid(
        self, *, query: str = "", top_k: int = 5, offset: int = 0
    ) -> dict[str, Any]:
        """混合检索（2026-10-03 向量批批次④，所有者拍板「默认融合」）。

        返回 {hits, semantic_used, semantic_note, total_hits}：语义路不可用时
        hits 就是纯关键词结果，semantic_note 带人话原因（界面据此提示，不静默）。
        2026-10-04 分页批：top_k = 每页条数、offset = 页偏移（=(页码-1)×每页条数）、
        total_hits = 命中总数（界面页码条用它算页数）。
        """
        return self.provider.knowledge_hybrid_search(
            query=query, top_k=top_k, offset=offset)

    # ------------------------------------------------------------------
    # 文档台账
    # ------------------------------------------------------------------
    def docs(
        self,
        *,
        keyword: str = "",
        file_type: str = "",
    ) -> list[dict[str, Any]]:
        """已入库文档台账（第一批真数据）。"""
        return self.provider.knowledge_docs(keyword=keyword, file_type=file_type)

    def doc_detail(self, doc_id: str) -> dict[str, Any] | None:
        """文档详情（含全部切片原文，按序）—— 溯源"点开看原文"的取数。"""
        return self.provider.knowledge_doc_detail(doc_id)

    # ------------------------------------------------------------------
    # 写路径（第一批）。⚠️ 调用方必须先用 `backend_state.BACKEND_READY` 守卫：
    # 核心没连上时这些方法抛"连不上"，不冒充成功。
    # ------------------------------------------------------------------
    def doc_upload(
        self, *, title: str, file_type: str, content: str
    ) -> dict[str, Any]:
        """上传文档入库（核心侧审计三段式 + 文档/切片/索引同事务）。"""
        return self.provider.knowledge_doc_upload(
            title=title, file_type=file_type, content=content,
        )

    def doc_delete(self, doc_id: str) -> dict[str, Any]:
        """删除文档（连带切片同事务，G-5）。返回删除前快照。"""
        return self.provider.knowledge_doc_delete(doc_id)

    # ------------------------------------------------------------------
    # Payload 速查（B2）
    # ------------------------------------------------------------------
    def payload_categories(self, kind: str) -> list[dict[str, Any]]:
        """分类树带条数（kind：payload / tool）。"""
        return self.provider.payload_categories(kind)

    def payload_items(
        self, *, kind: str, category: str = "", subcategory: str = "",
        keyword: str = "", limit: int = 0,
    ) -> list[dict[str, Any]]:
        """列表 + 关键字过滤（I-2 / I-3 同一条取数路径）。"""
        return self.provider.payload_items(
            kind=kind, category=category, subcategory=subcategory,
            keyword=keyword, limit=limit,
        )

    def payload_detail(self, kind: str, item_id: str) -> dict[str, Any] | None:
        """详情（正文 / WAF 变体 / 语法解析 / 出处）。不存在返回 None。"""
        return self.provider.payload_detail(kind, item_id)

    def payload_import(
        self, data: bytes, *, mode: str = "merge", dry_run: bool = False
    ) -> dict[str, Any]:
        """导入速查台数据（写路径；dry_run=预览）。"""
        return self.provider.payload_import(data, mode=mode, dry_run=dry_run)

    def doc_types(self) -> list[str]:
        """支持的文档格式（第一批：Markdown / TXT / HTML）—— 产品规格。"""
        return self.provider.knowledge_doc_types()

    def categories(self) -> list[str]:
        """文档分类 —— 产品规格。"""
        return self.provider.knowledge_categories()

    def ingest_pipeline(self) -> list[dict[str, Any]]:
        """文档入库流程示意（第一批实际链路，4 步：解析/清洗/切片/索引同事务）。"""
        return self.provider.knowledge_ingest_pipeline()

    # ------------------------------------------------------------------
    # 知识库设置 · 索引管理（向量批批次⑤，2026-10-03 起接真）
    # ------------------------------------------------------------------
    def index_status(self, *, deep: bool = False) -> dict[str, Any]:
        """索引健康度：登记面（索引是用哪个模型建的）+ 本地面（本机模型能不能用）
        + 文档向量状态分布。`consistent` 由核心算好（D-27 第④道判据唯一出处）。"""
        return self.provider.knowledge_index_status(deep=deep)

    def rebuild_index(self, *, fresh: bool = False) -> dict[str, Any]:
        """触发一轮建索引（fresh=True = 换模型后的强制全量重建）。**异步**回执。"""
        return self.provider.knowledge_rebuild_index(fresh=fresh)

    def reconcile_index(self) -> dict[str, Any]:
        """手动对账（清孤儿向量，未完成项受保护）。"""
        return self.provider.knowledge_reconcile_index()

    def place_model(self, source_dir: str) -> dict[str, Any]:
        """离线手动放置模型（拷贝进模型目录 + 同一套 sha256 安检）。"""
        return self.provider.knowledge_place_model(source_dir)

    def download_model(self) -> dict[str, Any]:
        """手动下载语义模型（2026-10-04 改自动为手动）。**异步**回执；
        进度/结论看 `index_status` 的 downloading / model_note。"""
        return self.provider.knowledge_download_model()

    def delete_model(self) -> dict[str, Any]:
        """删除本机语义模型（2026-10-04「能进也能出」；破坏性，确认在界面层）。
        如实回执 {deleted, detail}。"""
        return self.provider.knowledge_delete_model()

    # ------------------------------------------------------------------
    # P4 知识域：系统/平台共享/项目知识、精确选择、复制/发布、待归类
    # ------------------------------------------------------------------
    def selectable_platform(self) -> list[dict[str, Any]]:
        """可选择的平台共享发布版本（只含已发布且未下架的精确版本）。"""
        return self.provider.knowledge_selectable_platform()

    def selections(self) -> list[dict[str, Any]]:
        """当前项目明确选择的平台发布版本。"""
        return self.provider.knowledge_selections()

    def set_selection(self, logical_id: str, version_no: int, action: str) -> dict[str, Any]:
        """select / upgrade / remove 当前项目的平台共享版本选择。"""
        return self.provider.knowledge_set_selection(logical_id, version_no, action)

    def copy_platform(self, logical_id: str, version_no: int, *,
                      title: str = "", idem_key: str = "") -> dict[str, Any]:
        """复制当前项目已选择的平台发布版本为独立项目文档。"""
        return self.provider.knowledge_copy_platform(
            logical_id, version_no, title=title, idem_key=idem_key)

    def publish_project(self, doc_id: str, *, preview: bool = True, title: str = "",
                        collection: str = "", idem_key: str = "") -> dict[str, Any]:
        """把项目文档显式发布为平台共享知识（先 preview 脱敏，再确认发布）。"""
        return self.provider.knowledge_publish_project(
            doc_id, preview=preview, title=title, collection=collection, idem_key=idem_key)

    def scope_summary(self) -> dict[str, Any]:
        """当前项目知识范围统计（仅允许集合，不泄露其他项目）。"""
        return self.provider.knowledge_scope()

    def platform_entries(self, *, keyword: str = "") -> dict[str, Any]:
        """平台知识管理入口：逻辑条目/草稿/发布版本（仅平台上下文）。"""
        return self.provider.platform_knowledge_entries(keyword=keyword)

    def save_platform_draft(self, *, logical_id: str = "", collection: str = "",
                            title: str = "", content: str = "", meta: str = "") -> dict[str, Any]:
        return self.provider.save_platform_knowledge_draft(
            logical_id=logical_id, collection=collection, title=title,
            content=content, meta=meta)

    def publish_platform(self, logical_id: str, *, idem_key: str = "") -> dict[str, Any]:
        return self.provider.publish_platform_knowledge(logical_id, idem_key=idem_key)

    def withdraw_platform_version(self, logical_id: str, version_no: int, *,
                                  reason: str = "") -> dict[str, Any]:
        return self.provider.withdraw_platform_knowledge_version(
            logical_id, version_no, reason=reason)

    def delete_platform_version(self, logical_id: str, version_no: int) -> dict[str, Any]:
        return self.provider.delete_platform_knowledge_version(logical_id, version_no)

    def platform_version(self, logical_id: str, version_no: int) -> dict[str, Any] | None:
        return self.provider.get_platform_knowledge_version(logical_id, version_no)

    def rebuild_platform_index(self, *, fresh: bool = False) -> dict[str, Any]:
        return self.provider.rebuild_platform_knowledge_index(fresh=fresh)
