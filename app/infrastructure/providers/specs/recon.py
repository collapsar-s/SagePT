"""SagePT 规格常量 —— recon

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


# 任务状态词表与任务中心同源（specs/tasks.py / mapping.TASK_STATUS）：
# 后台状态是「运行中」，探测页旧稿写的是「进行中」，两页必须同一个词。
TASK_STATUS_TONE: dict[str, str] = {
    "等待中": "warning",
    "运行中": "primary",
    "已完成": "success",
    "失败": "danger",
    "已取消": "neutral",
}


TYPE_ICON: dict[str, str] = {
    "子域名枚举": "network",
    "DNS": "globe",
    "IP": "target",
    "端口扫描": "scan",
    "HTTP 探测": "monitor",
    "指纹识别": "fingerprint",
    "内容发现": "search",
}
# ⚠️ 这里曾有第 8 项「目录扫描」——**永远筛不出结果**，已于 2026-09-21 删除。
#    目录扫描是**实现手段**的名字（设计方案 §7.x 讲插件时说「目录扫描 | FFUF 插件」），
#    而这一层用的是**能力名**：`CAPABILITIES` 与 `mapping.RECON_TYPE_BY_TOOL`
#    都把 `内置 dirscan` 叫「内容发现」。两个名字并存的结果是下拉里出现一个
#    选了必然为空的选项（`api_provider._recon_type_of` 严格相等比较）。


RECON_TYPES: list[str] = [
    "子域名枚举", "DNS", "IP", "端口扫描", "HTTP 探测", "指纹识别", "内容发现",
]


RESULT_STATE_TONE: dict[str, str] = {
    "已入库": "success",
    "待确认": "warning",
    "已忽略": "neutral",
}


RESULT_TYPES: list[str] = [
    "子域名", "IP", "端口", "HTTP 端点", "指纹", "目录", "DNS 记录", "证书", "服务",
]
# ✅ 第 8 项「证书」**已于 2026-10-08 加回来**（证书批）。
#    它当初（2026-09-21）被删的理由是"**永远筛不出结果**"——证书是设计方案里
#    规划中的采集项（§「域名信息 | 子域名、DNS、证书、WHOIS」），但核心当时
#    没有任何一条路径产出它。本批把采集侧补上了：**HTTP 探测在 TLS 握手时
#    顺手记一条 `certificate` 发现**（复用那次握手，不额外连目标）。
#    ⚠️ 加回来时**两处要一起改**：本表 + `mapping.FINDING_TYPE` 的
#    `certificate → 证书`。只加一处就会造出"筛了必然为空"的假选项 ——
#    那正是当初删它的理由，别让它回来。


RESULT_TYPE_ICON: dict[str, str] = {
    "子域名": "network",
    "IP": "target",
    "端口": "scan",
    "HTTP 端点": "monitor",
    "指纹": "fingerprint",
    "目录": "folder",
    "DNS 记录": "globe",
    "证书": "shield-lock",
    "服务": "plug",
}


CAPABILITIES: list[dict[str, Any]] = [
    # enabled 的口径（工具注册表批次起）：**该能力的工具已在核心注册表登记**
    # （core/internal/tools）。登记一个连实现都没有的工具等于在调度链上
    # 开空转的洞 —— 没登记的能力不再出现在表单里，而不是"建出来永远等待中"。
    {"key": "port", "name": "端口", "icon": "scan", "kind": "port_scan",
     "description": "TCP 端口扫描与服务版本识别", "tool": "内置 portscan", "enabled": True},
    {"key": "port_full", "name": "全端口扫描", "icon": "scan", "kind": "port_scan",
     "description": "1–65535 全端口 TCP 探测（用时与流量远高于常用端口扫描）",
     "tool": "port_scan_full", "enabled": True},
    {"key": "subdomain", "name": "子域名", "icon": "network", "kind": "subdomain",
     "description": "DNS 字典枚举：内置常用前缀逐个解析，不与目标建连（执行器第二批）",
     "tool": "内置 subdomain", "enabled": True},
    {"key": "dns", "name": "DNS", "icon": "globe", "kind": "dns_records",
     "description": "解析 A / AAAA / CNAME / MX / TXT / NS 记录（执行器第三批）",
     "tool": "内置 dnsx", "enabled": True},
    {"key": "ip", "name": "IP", "icon": "target", "kind": "ip_sweep",
     "description": "ICMP 存活探测：逐个 ping，支持网段扩展（执行器第五批）", "tool": "内置 ipsweep", "enabled": True},
    {"key": "http", "name": "HTTP", "icon": "monitor", "kind": "http_probe",
     "description": "HTTP/HTTPS 探测：状态码与页面标题（执行器第四批）", "tool": "内置 httpx", "enabled": True},
    {"key": "fingerprint", "name": "指纹", "icon": "fingerprint", "kind": "fingerprint",
     "description": "Web 指纹与技术栈识别：响应头 / 页面特征 / Cookie（执行器第六批）", "tool": "内置 fingerprint", "enabled": True},
    {"key": "content", "name": "内容发现", "icon": "folder", "kind": "content_discovery",
     "description": "目录 / 文件 / API 路径发现：内置字典 + 软 404 识别（执行器第七批）", "tool": "内置 dirscan", "enabled": True},
]


# ---------------------------------------------------------------------------
# 能力名 ↔ 工具代号（工作流「工具」节点下拉用）
# ---------------------------------------------------------------------------
# 为什么放在**这个文件里**：翻译表与它的出处必须待在一起。
# `CAPABILITIES` 是能力名的唯一出处、每项自带 `tool` 代号 —— 正反两向都从
# 这一份表推出来，就不会出现"两个方向各自的表慢慢分叉"。
#
# ⚠️ 工作流的工具节点只列**这些**（探测能力那 8 个内置工具）：
#    · 外部工具（`t-xxxx`）要 id ↔ 显示名的双向翻译，本批没做；
#    · 漏洞扫描（`内置 vulnscan`）由**漏洞中心**发起（它要读 POC 库、写漏洞），
#      不适合被工作流随手当普通工具调。
#    → 所以下拉里暂时没有它们，**不是漏加**；加的时候要走"三处逐字一致"那条纪律
#      （白名单 + 版本探测参数 + 执行器分支）。
def tool_options() -> list[str]:
    """「工具」下拉的选项：能力显示名，顺序与 `CAPABILITIES` 一致。"""
    return [c["name"] for c in CAPABILITIES]


def tool_label(code: str) -> str:
    """工具代号 → 能力显示名（认不得的**原样透出**，不编名字）。"""
    for cap in CAPABILITIES:
        if cap["tool"] == code:
            return str(cap["name"])
    return code


def tool_code(label: str) -> str:
    """能力显示名 → 工具代号；认不得的返回空串（**不猜**）。"""
    for cap in CAPABILITIES:
        if cap["name"] == label:
            return str(cap["tool"])
    return ""


DEFAULT_PARAMS: list[dict[str, Any]] = [
    {"key": "concurrency", "label": "并发数", "description": "同时发起的探测请求数量",
     "value": "50", "options": ["10", "20", "50", "100", "200"]},
    {"key": "timeout", "label": "超时时间", "description": "单个请求的超时时间（秒）",
     "value": "10", "options": ["3", "5", "10", "30", "60"]},
    {"key": "retry", "label": "重试次数", "description": "请求失败后的重试次数",
     "value": "2", "options": ["0", "1", "2", "3"]},
    {"key": "interval", "label": "请求间隔", "description": "同一目标两次请求之间的最小间隔（毫秒）",
     "value": "100", "options": ["0", "50", "100", "200", "500"]},
    {"key": "user_agent", "label": "默认 User-Agent", "description": "探测请求使用的 UA",
     "value": "SagePT/0.1 (Recon)", "options": None},
]


RESULT_RULES: list[dict[str, Any]] = [
    {"key": "auto_asset", "label": "自动入库为资产",
     "description": "探测结果自动标准化并写入资产中心，无需人工确认", "value": True},
    {"key": "dedup", "label": "去重策略", "description": "资产去重的判定维度",
     "value": "按 IP + 端口", "options": ["按域名", "按 IP", "按 IP + 端口", "按 URL"]},
    {"key": "track_change", "label": "记录资产变化",
     "description": "对比历史探测结果，记录新增 / 下线 / 属性变化", "value": True},
]
