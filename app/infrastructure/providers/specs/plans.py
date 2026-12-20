"""SagePT 规格常量 —— plans（计划任务，定时扫描）

口径（登记簿 §102①，2026-10-26 所有者拍板，见
docs/development/需求_计划任务_双栏清单_V1.0.md）：
周期**简单档**两式（每天定点 HH:MM / 每隔 N 小时）—— 完整档（周几/几号/Cron）
刻意不做，别在这里加回来；错过不补（跳过原因如实显示）；
第一版只支持扫描类（任务类型由核心按工具派生，**计划不带类型字段**）。
"""

from __future__ import annotations

#: 周期类型 —— **落库代号 → 界面显示名**（与 SOURCE_ENUM 同方向：代号做键）。
SCHEDULE_KIND: dict[str, str] = {
    "daily": "每天定点",
    "interval_hours": "每隔 N 小时",
}

#: 表单「周期类型」下拉的显示名列表（顺序 = 落库代号的定义顺序）。
SCHEDULE_KIND_OPTIONS: list[str] = list(SCHEDULE_KIND.values())


def schedule_kind_code(label: str) -> str:
    """显示名 → 落库代号；认不得的原样返回（与其它映射同一原则）。"""
    for code, name in SCHEDULE_KIND.items():
        if name == label:
            return code
    return label


def schedule_kind_label(code: str) -> str:
    """落库代号 → 显示名；认不得的原样返回。"""
    return SCHEDULE_KIND.get(code, code)


#: 「每隔 N 小时」的下拉选项（小时数）。
#: 档位取能整除 24 的为主 —— 到点时刻稳定可预期；「每天定点」覆盖其余场景。
INTERVAL_HOUR_OPTIONS: list[int] = [1, 2, 3, 4, 6, 8, 12, 24]


def interval_hours_label(n: int) -> str:
    """小时数 → 下拉显示名（提交时反向取整数值）。"""
    return f"每 {n} 小时"


def interval_hours_value(label: str) -> str:
    """下拉显示名 → 落库字符串（核心校验 1..168 的整数）。"""
    text = (label or "").strip()
    for n in INTERVAL_HOUR_OPTIONS:
        if text == interval_hours_label(n):
            return str(n)
    return text


#: 「每天定点」时刻的下拉选项（24 小时制 HH:MM）。
#: 定点扫描最常用的是整点与半点；自由时刻走输入框，不硬造 48 个选项。
DAILY_TIME_OPTIONS: list[str] = [
    "00:00", "02:00", "04:00", "06:00", "08:00", "10:00", "12:00",
    "14:00", "16:00", "18:00", "20:00", "22:00",
]

#: 计划「启用中」状态徽标色调（键 = 核心落库的 enabled 布尔的显示面）。
PLAN_ENABLED_TONE: dict[str, str] = {
    "已启用": "success",
    "已停用": "neutral",
}
