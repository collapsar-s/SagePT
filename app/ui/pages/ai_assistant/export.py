"""AI 对话导出（占位接真，2026-09-27）：把一场会话落成 Markdown。

对话是**多块**文本（问答交替 + 工具时间线 + 思考过程），CSV 一张表装不下，
所以只出 Markdown —— 与项目报告同一取舍。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

#: 账本 role → 人话标签
_ROLE_LABELS = {"user": "我", "assistant": "SagePT AI",
                "system": "系统", "tool": "工具结果"}

#: 文件名不安全字符 → 下划线（会话标题是自由文本，不能直接当文件名）
_UNSAFE = re.compile(r'[\\/:*?"<>|]')


def default_base_name(title: str, count: int, now: datetime | None = None) -> str:
    """导出文件的建议名：`SagePT对话-标题-YYYYMMDD-HHMM`。"""
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    safe = _UNSAFE.sub("_", (title or "未命名会话").strip())[:40]
    return f"SagePT对话-{safe or '未命名会话'}-{stamp}-{count}条"


def build_md(title: str, messages: list[dict[str, Any]], *,
             now: datetime | None = None) -> str:
    """一场会话 → Markdown 文本。消息形状见 provider.chat_messages。"""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# 对话记录：{title or '未命名会话'}",
        "",
        f"> 导出自 SagePT · {len(messages)} 条消息 · {stamp}",
    ]
    for m in messages:
        role = str(m.get("role", "user"))
        label = _ROLE_LABELS.get(role, role)
        if role == "assistant" and m.get("model"):
            label += f"（模型 {m['model']}）"
        if m.get("time"):
            label += f" · {m['time']}"
        lines += ["", f"## {label}", ""]

        # 工具时间线（账本 tool_calls 列）排在正文前 —— AI 动了什么手是事实
        for call in m.get("tool_calls") or []:
            line = f"〔调用工具 {call.get('name', '?')}"
            if call.get("task_id"):
                line += f" → 任务 {call['task_id']}"
            if call.get("status"):
                line += f" · {call['status']}"
            line += "〕"
            lines.append(line)
            if call.get("summary"):
                lines.append(f"  ↳ {call['summary']}")

        text = str(m.get("text", "")).strip()
        if text:
            lines += [text, ""]

        # 思考过程（迁移 0021）：引用块跟在正文后，如实带上；没有就不写
        thinking = str(m.get("thinking", "")).strip()
        if thinking:
            lines += ["", "【思考过程】"]
            lines += [f"> {ln}".rstrip() for ln in thinking.splitlines()]

    return "\n".join(lines).rstrip() + "\n"
