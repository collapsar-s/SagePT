"""SagePT 规格常量 —— assets

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


ASSET_STATUS_TONE: dict[str, str] = {
    "活跃": "success",
    "不活跃": "neutral",
    "已下线": "neutral",
    "待确认": "warning",
}


RISK_TONE: dict[str, str] = {"高": "danger", "中": "warning", "低": "success"}


TYPE_ICON: dict[str, str] = {
    "域名": "globe",
    "子域名": "network",
    "IP": "target",
    "端口": "scan",
    "URL": "link",
    "技术指纹": "fingerprint",
    "证书": "shield-lock",
    "网站": "monitor",
    "主机": "server",
    "服务": "plug",
    "应用": "box",
    "云资源": "cloud",
}


ASSET_TYPES: list[str] = [
    "域名", "子域名", "IP", "端口", "URL", "技术指纹", "证书",
    "网站", "主机", "服务", "应用", "云资源",
]
# ⚠️ 前 7 项是**真的会出现**的类型（与 `api_provider._REAL_ASSET_TYPES` 同源，
#    有单测守卫 `TestAssetTypeOptions` 盯着）；后 5 项是设计方案 §6.2.4 列过、
#    但**采集侧还没做**的类型 —— 留着是因为"规格类内容属产品定义，照常显示"
#    （见根 README「界面不显示任何假数据」那段的划界），选它们会如实返回空。
#    加「证书」时两处要一起改，只改一处就会被同源守卫当场咬红。


# ⚠️ 这里曾有 `RELATION_LEVELS` / `RELATION_TYPE_ICON` / `RELATION_TYPE_TONE`
#    （资产关系链的层级、图标与配色）。三者**只被 `relation_view.py` 使用**，
#    而那个视图渲染的是一个**恒为空**的取数结果 —— 已于 2026-09-21 一并删除。
#    关系链的产品定义在**设计方案 §3.8 / §13.1 偏离登记 ⑤**，不在界面预设表里；
#    将来做的时候请**重新设计**（含节点的图标与配色），而不是把这三张表捡回来。


CHANGE_TYPE_TONE: dict[str, str] = {
    "首次发现": "success",
    "属性变化": "primary",
    "端口变化": "warning",
    "状态变化": "neutral",
    "已下线": "danger",
}


CHANGE_TYPES: list[str] = ["首次发现", "属性变化", "端口变化", "状态变化", "已下线"]


#: ⚠️ `SEVERITY_KEY` 与 `VULN_STATUS_TONE` **不在这里定义** —— 唯一出处是
#: `specs/vulns.py`。这两张表曾经在 `specs/assets.py`、
#: `specs/vulns.py`、`ui/pages/project_management/detail_view.py` 各有一份副本，
#: 2026-09-20 漏洞状态改名（C-34）时验证了这个隐患：三份里漏掉任何一份，
#: 那一处就会显示已经不存在的中文名。要改这两张表，去 `specs/vulns.py`。
