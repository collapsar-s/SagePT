"""SagePT 规格常量 —— skills

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化。

## ⚠️ 2026-09-28（技能中心接真）之后，这里只剩"核心真支持"的那几样

**删掉的**（核心没有对应字段，留着就是"永远用不上的选项"）：

| 删掉的常量 | 为什么 |
|---|---|
| `PERMISSION_LEVELS`（只读 / 标准 / 高风险 / 禁止） | 界面外壳自造的四档。真正的风险级别是从**绑定的工具派生**的（设计 §7.3.8）：`low` / `high` / `destructive`，中文名走 `mapping.BUILTIN_RISK_NAME` |
| `TARGET_OPTIONS`（当前项目内的域名 / IP / 全部资产） | "允许目标"随「安全策略」模块一起移除（V6.2 §0.3.0），技能表里没有这一列 |
| `RESOURCE_OPTIONS`（1 核 / 256 MB …） | 契约里没有资源限制字段（`Skill` 只有超时与并发度） |
| `SKILL_TEMPLATE_SECTIONS` | 技能结构已由核心的 `Skill` 消息承载，界面不再自己拼一份结构 |

**状态只有两档**（`enabled` / `disabled`）：设计 §8.1 给 `SkillService` 的"启停"
就是 `SetSkillEnabled` 一个开关。这里原先还有一档「草稿」，而没有任何东西能产生
那个状态 —— 它同时被做成了列表的筛选项，于是那是一个**永远筛不出结果的选项**，
已删。**别再把它加回来。**
"""

from __future__ import annotations

from typing import Any


SKILL_CATEGORIES: list[str] = ["信息收集", "漏洞检测", "数据查询", "AI 分析", "结果输出"]


CATEGORY_TONE: dict[str, str] = {
    "信息收集": "primary",
    "漏洞检测": "danger",
    "数据查询": "cyan",
    "AI 分析": "purple",
    "结果输出": "teal",
}


#: 技能状态的**显示名** → 色调。
#: 显示名与核心代号的对应关系在 `mapping.SKILL_STATUS_NAME`（那一侧是唯一翻译表）。
SKILL_STATUS_TONE: dict[str, str] = {
    "已启用": "success",
    "已停用": "neutral",
}


#: 执行超时的常用档位。表单给一组档，省得手打错。
#: 换算成秒走 `timeout_seconds()`；核心侧的 `0` 表示"用绑定工具的默认超时"。
TIMEOUT_OPTIONS: list[str] = ["30s", "60s", "120s", "300s", "600s", "900s", "1800s"]

#: 超时下拉的第一档：**不指定**，用绑定工具的默认值（核心侧就是 `timeout_seconds = 0`）。
#: ⚠️ 它跟"超时为 0 秒"是两件事 —— 所以不能靠"填 0"表达，得有个明确的选项。
TIMEOUT_DEFAULT_LABEL = "用工具默认值"


#: 平台统一的**安全护栏**（设计 §6.3.3 的 `safety_policy` 一段）。
#:
#: ⚠️ 它**不随技能变化** —— 是全平台单点强制的，所以**不是表单字段、也不落库**。
#: 技能详情页照实展示这几条，让使用者知道"不管这个技能怎么配，这几条都在"。
SAFETY_POLICY: dict[str, Any] = {
    "egress": "出站统一经内置正向代理 + 白名单",
    "redirect": "HTTP 重定向由平台逐跳校验，工具禁止内部跟随",
    "fail_closed": True,
    "audit": "每次调用写入独立审计链 audit.db",
}


def timeout_seconds(option: str) -> int:
    """把「300s」这种选项翻成秒数（核心的 `timeout_seconds` 是整数）。

    ⚠️ 认不出来就返回 **0** —— 0 在契约里表示"用绑定工具的默认超时"，
    **不是"超时为 0 秒"**。宁可退回默认，也不猜一个数出来。
    """
    text = str(option).strip().lower()
    if text.endswith("s"):
        text = text[:-1]
    try:
        return max(0, int(text))
    except ValueError:
        return 0
