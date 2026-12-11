"""SagePT 规格常量 —— chat

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


SESSION_GROUPS = ["今天", "昨天", "更早"]


CONTEXT_SECTIONS: list[dict[str, Any]] = [
    {
        "title": "项目",
        "items": [
            {"icon": "folder", "label": "当前项目", "value": "外网安全评估",
             "meta": "进行中 · 2025-09-15 ~ 2025-10-15"},
        ],
    },
    {
        "title": "安全数据",
        "items": [
            {"icon": "database", "label": "资产", "value": "26",
             "meta": "活跃 24 · 高风险 6"},
            {"icon": "bug", "label": "漏洞", "value": "42",
             "meta": "严重 3 · 高危 9 · 待确认 7"},
            {"icon": "tasks", "label": "任务", "value": "3",
             "meta": "运行中 2 · 等待中 1"},
        ],
    },
    {
        "title": "AI 能力",
        "items": [
            {"icon": "book", "label": "知识库", "value": "3 篇命中",
             "meta": "漏洞知识 / 修复方案"},
            {"icon": "zap", "label": "Skill", "value": "5 个可用",
             "meta": "漏洞查询 · 资产查询 · 报告生成 …"},
            {"icon": "bot", "label": "Agent", "value": "2 个可用",
             "meta": "资产侦察 Agent · 漏洞分析 Agent"},
        ],
    },
]


QUICK_PROMPTS: list[dict[str, str]] = [
    {"icon": "bug", "text": "当前项目有哪些高危漏洞？"},
    {"icon": "database", "text": "最近新增了哪些资产？"},
    {"icon": "file-text", "text": "生成本项目的安全评估报告"},
    # 原为「检查这些漏洞的修复状态」—— 平台已不跟踪修复状态（2026-09-20 裁定 C-35
    # 去掉「修复」环节），照原样问会得到一个答不出来的问题（假承诺）。
    # 换成平台真能回答的：漏洞的确认进度。
    {"icon": "shield-check", "text": "还有哪些漏洞没确认？"},
]
