"""SagePT 规格常量 —— knowledge

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。

## 口径（2026-10-03 向量批批次⑤ 之后）

知识库第一批 = **文档（MD / TXT / HTML）入库 + 关键字检索（FTS5 trigram）+ 溯源 +
删除**；向量批批次①②③④ 已落地 = 语义向量 + 建索引状态机 + **默认融合检索**。
本文件的 `SEARCH_STRATEGIES` / `RAG_PIPELINE` 就是**当前真的会跑的那条链**，
不再是"将来的完整版"。

第一批只有一个集合（user_notes，"我的资料"）；攻击技法 / 工具手册两个集合
只由 Payloader 同步链路写入（R-2）。

⚠️ 曾有过期的 `KB_SETTING_GROUPS` 规格（里面列着"远程 API 模型 / 启用 Rerank /
仅向量档位 / 相似度阈值"等，**全部与已定口径相悖**）。所有者 2026-10-03 裁定
设置页「不显示参数区」后它成为死规格，2026-10-05 收口批已连同
SpecProvider / 接口声明 / facade 的整条死链路一起删除，勿再回填。
"""

from __future__ import annotations

from typing import Any


#: 检索策略（2026-10-03 向量批批次④起：默认融合，所有者拍板）。
#: 语义路不可用时自动降级纯关键词 —— 界面如实显示，不冒充"融合在工作"。
SEARCH_STRATEGIES: list[str] = [
    "关键词+语义融合（默认）",
    "关键词检索（语义未启用时自动降级）",
]


#: 每页条数（2026-10-04 检索分页批，所有者拍板）：top_k 从"一次取几条"
#: 变为"每页显示几条"，配合结果页码条；默认 10（界面 setCurrentText 钉）。
#: 上限 50 与核心混合检索的单页硬顶（min(50)）同口径，不许再大。
TOP_K_OPTIONS: list[str] = ["5", "10", "20", "30", "50"]


#: 检索流程（批次④实际执行的那条链）。
#: 语义路由 AI 进程独占的向量库承担（ChromaDB，Go 不碰）；模型未就绪 /
#: 指纹不符时自动降级，链路的后半照常 —— 降级不是缺陷，是已定的功能降级。
RAG_PIPELINE: list[dict[str, Any]] = [
    {"label": "查询", "meta": "一句话或关键词，动态调权", "icon": "search"},
    {"label": "关键词检索", "meta": "SQLite FTS5 · trigram · bm25 排序", "icon": "filter"},
    {"label": "语义检索", "meta": "bge-m3 向量化 · ChromaDB 近邻（不可用时自动跳过）", "icon": "sparkles"},
    {"label": "RRF 融合", "meta": "两路排名合并 · Top K + 出处（文档 / 切片序号）", "icon": "check-circle"},
]


SEARCH_QUICK_QUERIES: list[str] = [
    "Apache Struts2 远程代码执行 修复方法",
    "内网横向移动 检测思路",
    "Redis 未授权访问 加固",
    "渗透测试报告 编写规范",
]


#: 第一批只收三种文本格式（P0-2）。PDF / Word 要配受限子进程沙箱，随后续批次；
#: 界面上如实写"暂不支持，后续批次"，不放假选项。
DOC_TYPES: list[str] = ["Markdown", "TXT", "HTML"]


#: 集合（显示名）。第一批只有 user_notes 开放人工上传；其余集合的写入者是
#: 后续批的同步链路 / POC 联动（R-2），界面上不出现"往里传"的入口。
DOC_CATEGORIES: list[str] = ["我的资料"]


#: 集合代号 → 显示名（**防露代号**：界面上不许出现 user_notes / tool_manual
#: 这类内部代号）。**唯一出处** —— 检索结果与 AI 引用卡片共用。
COLLECTION_NAME: dict[str, str] = {
    "user_notes": "我的资料",
    "technique_knowledge": "攻击技法",
    "tool_manual": "工具手册",
    "system_knowledge": "系统知识",
}


#: 投影集合 → 速查台 kind（I-9 深链与 AI 引用跳转共用；命中 meta.kind 缺失时的
#: 兜底推断）。**唯一出处** —— 别在页面里再抄一份。
COLLECTION_KIND: dict[str, str] = {
    "technique_knowledge": "payload",
    "tool_manual": "tool",
}


DOC_STATUS_TONE: dict[str, str] = {
    "已索引": "success",
    "处理中": "primary",
    "待索引": "warning",
    "失败": "danger",
}


#: 入库流程（第一批实际执行的那条链，4 步，同一事务）。
#: 解析 / 清洗 / 切片 / 索引在核心一个事务里完成 —— 半截数据比没有更糟（G-3），
#: 所以界面上没有"重试这一步"的入口：要么整篇成功，要么整篇失败。
INGEST_PIPELINE: list[dict[str, Any]] = [
    {"label": "文档解析", "meta": "Markdown / TXT / HTML（纯文本）", "icon": "file-text"},
    {"label": "文本清洗", "meta": "空白规范化", "icon": "wand"},
    {"label": "切片", "meta": "标题感知 · 代码块保护 · 512/64", "icon": "split"},
    {"label": "索引", "meta": "FTS5 trigram · 与文档同一事务", "icon": "database"},
]


STRATEGY_NOTE: dict[str, str] = {
    "混合检索（向量 + BM25 + RRF）": "向量与关键词双路召回后按 RRF 融合",
    "仅向量检索": "仅使用向量相似度召回，长尾词容易漏召",
    "仅关键词检索（BM25）": "仅使用 BM25 关键词召回，同义词与语义改写无法命中",
    "仅关键词检索（FTS5 trigram）": "关键词子串检索（向量批之前的唯一检索路，现为语义不可用时的自动降级路）",
}
