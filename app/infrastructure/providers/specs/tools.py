"""SagePT 规格常量 —— tools

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


BUILTIN_STATUS_TONE: dict[str, str] = {
    "正常": "success",
    "版本过旧": "warning",
    "未安装": "danger",
    "已禁用": "neutral",
}


#: 风险级别（**核心代号**）→ 徽标色调。**这是界面表现，不是数据**（数据来自核心）。
#: 未收录的代号给 neutral —— 不猜它属于哪一档。
#:
#: ⚠️ **工具与技能共用这一份**：技能的风险级别本来就是从绑定工具**派生**的
#: （设计 §7.3.8 派生表），两边各写一份色调表迟早会分叉。
RISK_TONE: dict[str, str] = {
    "low": "success",
    "high": "warning",
    "destructive": "danger",
}


EXTERNAL_MODES: list[str] = ["本地可执行文件", "Docker 容器", "远程服务", "自定义脚本"]


MODE_ICON: dict[str, str] = {
    "本地可执行文件": "terminal",
    "Docker 容器": "package",
    "远程服务": "cloud",
    "自定义脚本": "code",
}


# ⚠️ 2026-10-17 B4 起 MCP 页接真（本机对外服务）：状态代号由核心给出
# （stopped / starting / running / stopping / failed），下面这几张表是它的
# **唯一翻译处** —— 旧的"已连接 / 令牌失效"那套是给虚构台账用的，已删；
# `MCP_ROLE_TONE`（对内 / 对外两类角色）随台账形态一并删除：本机只有
# **一个**对外服务，不再有"角色"这个概念。
MCP_STATE_LABEL: dict[str, str] = {
    "stopped": "未启用",
    "starting": "启动中",
    "running": "运行中",
    "stopping": "正在停止",
    "failed": "启动失败",
}

MCP_STATE_TONE: dict[str, str] = {
    "stopped": "neutral",
    "starting": "info",
    "running": "success",
    "stopping": "info",
    "failed": "danger",
}

# 档位（方案 §17：判据唯一出处是核心 Spec.RiskLevel，界面只翻档位 → 词）。
MCP_TIER_LABEL: dict[str, str] = {
    "A": "默认开放",
    "B": "高危 · 需手动开启",
}

# 「被挡在门外」的原因代号 → 人话（2026-10-20）。
#
# ⚠️ 三条的**处理动作不同**，所以不能合并成一句"被拒绝"：
#   令牌 → 去界面重抄令牌；host → 地址或端口填错了；origin → 有网页在试着打本机端口。
# 代号由核心 `mcp.RejectReason*` 给，界面对应唯一翻译处就在这里。
MCP_REJECT_REASON: dict[str, str] = {
    "token": "令牌不正确，或没有带令牌",
    "host": "请求的地址不对，端口或地址填错了",
    "origin": "来自网页的跨站请求，被拒绝",
}


# 模型页签的产品常量（provider 显示名等）已随「模型配置中心」批次移到
# `app/infrastructure/ai_channels.py` —— 通道是客户端配置，不经过数据源接口，
# 旧的 MODEL_TYPES / MODEL_TYPE_TONE / MODEL_STATUS_TONE 属于"形状动态推导"时代的
# 假数据残留，随该批一并删除。


# ============================================================================
# API Key 台账（2026-10-12 接真）
#
# ⚠️ 下面两张"代号 → 显示名"的表是**产品定义**，不是界面表现：
#    · 界面下拉的选项从它们派生；
#    · 取数层把核心回的行翻译成中文也从它们派生。
#    **一处定义、两处使用** —— 抄第二份出来迟早分叉（本项目复发过的缺陷）。
#    跨语言守卫：`check_backend_ui.py` 会拿这两张表的键去对核心的
#    `tools.APIKeyPurposes` / `tools.DataSourceTypes`，加了用途忘了配界面会红。
# ============================================================================

#: 密钥用途（代号 → 显示名）。
#: ⚠️ 刻意**不含**「模型配置」：模型配置的密钥由「模型配置」页单独维护
#: （存 `data/runtime/ai.keys.json`），在这里给它一个选项就是给使用者一个
#: "登记了也不生效"的假入口 —— 所有者 2026-10-12 裁定。
KEY_PURPOSES: dict[str, str] = {
    "mcp_outbound": "MCP · 对外",
    "datasource": "第三方数据源",
    "external_tool": "外部工具",
}

#: 用途显示名列表（界面下拉用；兼容既有取数口 `key_scopes()`）。
KEY_SCOPES: list[str] = list(KEY_PURPOSES.values())

#: 密钥状态（核心派生的代号 → 显示名）。
#: ⚠️ 全是**日期事实**：`expiring` = 距过期不足 14 天，`expired` = 过期时间已过，
#: `disabled` = 已停用（停用盖过日期）。本批**没有**"失效检测"（那要真连网），
#: 所以没有"已失效"这个词 —— 用日期口径说"已过期"才是实话。
KEY_STATUS: dict[str, str] = {
    "active": "有效",
    "expiring": "即将过期",
    "expired": "已过期",
    "disabled": "已停用",
}

#: 状态显示名 → 徽标色调。键集必须与 `KEY_STATUS` 的值集一致（单测盯着）。
KEY_STATUS_TONE: dict[str, str] = {
    "有效": "success",
    "即将过期": "warning",
    "已过期": "danger",
    "已停用": "neutral",
}


# ============================================================================
# 第三方数据源台账（2026-10-12 接真）
# ============================================================================

#: 数据源类型（代号 → 显示名）。设计 §6.4.2 的五类。
SOURCE_TYPES: dict[str, str] = {
    "threat": "威胁情报",
    "ip": "IP 情报",
    "domain": "域名情报",
    "vuln": "漏洞情报",
    "asset": "资产情报",
}

#: 类型显示名列表（界面下拉用；兼容既有取数口 `source_types()`）。
SOURCE_TYPE_NAMES: list[str] = list(SOURCE_TYPES.values())

#: 数据源状态（核心派生的代号 → 显示名）。
#: ⚠️ **本批只有这两态** —— 平台还没有"真去同步"这条代码路径，设计里的
#: 「已同步 / 同步中 / 同步失败 / 未同步」产生不出来。所以界面上**不许留**
#: 这几个筛选项与统计卡：摆一个永远筛不出结果的选项，比没有这个选项更糟。
#: 后续批次做真同步时，把状态补回来要**同时**补这里的表、核心的派生规则
#: 与界面的筛选项。
SOURCE_STATUS: dict[str, str] = {
    "enabled": "已启用",
    "disabled": "已停用",
}

#: 状态显示名 → 徽标色调。
SOURCE_STATUS_TONE: dict[str, str] = {
    "已启用": "success",
    "已停用": "neutral",
}


# 内置工具的种类。原先是遍历示例工具表推导出来的；
# 它本质是产品定义（内置能力分几类），故写死，不再依赖任何记录。
BUILTIN_TOOL_KINDS: list[str] = [
    "子域名枚举",
    "DNS 解析",
    "端口扫描",
    "HTTP 探测",
    "目录发现",
    "漏洞检测",
    "子域名探测",
    "网段存活探测",
    "弱口令检测",
    "指纹识别",
    "报告生成",
    "字典库",
]