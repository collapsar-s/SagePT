"""SagePT 规格常量 —— tasks

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


#: 任务来源 —— **落库枚举值 → 界面显示名**。
#:
#: 设计方案 §6.1.6 定稿 7 值（V6.0 统一，见 §16 C-25）。此前有三套写法互相打架：
#: DDL 5 值（`ui/ai/mcp/workflow/scheduler`）、产品口径 7 值、代码里另一套 5 值中文。
#:
#: ⚠️ **2026-10-17 所有者裁定（对外 MCP B5）：`mcp` 升为**独立来源**，共 8 值。**
#: 原设计口径是「mcp 不算独立来源，按归属计入 ai 或 ui」——那条口径与
#: "外部 AI 干的活要在任务中心一眼看得出来"直接冲突（审计能看出来，但列表里看不出）。
#: 所有者选了"看得出来"，设计 §6.1.6 已同步改成 8 值。
#:
#: 仍然成立的两条：
#:   1. **英文枚举只用于落库与接口传输**，界面一律显示中文名；
#:   2. 筛选下拉的选项从本表派生（`TASK_SOURCES`），**不许另写一份**。
#:
#: ⚠️ 尚未解决的既有问题（O-03，与本批无关）：核心 `ValidTaskSources` 只收
#: `ui/ai/mcp/workflow/scheduler` 五个，而本表还有 `agent` / `discovery` /
#: `vuln_verify` 三个核心**永远不会产生**的值 —— 界面上那三个筛选项目前筛不出任何东西。
#: 要么核心补产生路径，要么界面撤掉这三个选项，需另定。
SOURCE_ENUM: dict[str, str] = {
    "ui": "人工",
    "ai": "AI 助手",
    "mcp": "MCP 客户端",
    "agent": "Agent",
    "workflow": "Workflow",
    "discovery": "信息探测",
    "vuln_verify": "漏洞验证",
    "scheduler": "定时任务",
}

#: 界面筛选下拉框用的显示名列表（顺序与 `SOURCE_ENUM` 一致，即落库枚举的定义顺序）
TASK_SOURCES: list[str] = list(SOURCE_ENUM.values())

#: 「来源」筛选下拉**实际摆出来**的选项（2026-10-20）。
#:
#: ⚠️ 为什么不直接用 `TASK_SOURCES`：那 8 个是**落库口径**，其中
#:    `agent` / `discovery` / `vuln_verify` 三个核心**永远不会产生**
#:    （`storage.ValidTaskSources` 只收 ui/ai/mcp/workflow/scheduler）。
#:    把它们摆进下拉，就是三个永远筛出 0 条的死选项 —— 本项目的规矩是
#:    "没实现的东西不摆出来"。等对应任务类型真做出来（核心能写这三个值）
#:    再把它们加回来，翻译表（`SOURCE_ENUM`）先留着，不用改。
TASK_SOURCE_FILTERS: list[str] = [
    label
    for code, label in SOURCE_ENUM.items()
    if code not in {"agent", "discovery", "vuln_verify"}
]


SOURCE_ICON: dict[str, str] = {
    "人工": "user",
    "AI 助手": "sparkles",
    "MCP 客户端": "plug",
    "Agent": "bot",
    "Workflow": "workflow",
    "信息探测": "radar",
    "漏洞验证": "shield-check",
    "定时任务": "clock",
}


#: 任务类型（**7 类**；原 8 类，2026-09-21 摘掉「复测」）。
#:
#: ⚠️ **裁定 C-36（2026-09-21）：「复测」已从这里摘掉。**
#: 它是 C-35 早已撤销的产品环节 —— 全平台**没有任何入口**能建出复测任务，
#: 而这份清单同时喂任务中心的**类型筛选下拉**，选它**永远筛不出任何东西**。
#: 这与已删的探测类型「目录扫描」、发现结果「证书」是同一族缺陷（死选项）。
#: ⚠️ **代号 `retest` 仍留在 `mapping.TASK_TYPE` 里**（那是"代号 → 显示名"的读法表，
#: 删掉会让万一存在的历史数据显示成生代号）；只是界面不再提供它。
#: **其余 4 类（POC 验证 / 报告生成 / 配置审计 / 弱口令检测）保留** ——
#: 那是"还没做"，不是"不做"：筛不出结果是实话。
TASK_TYPES = ["信息探测", "端口扫描", "漏洞扫描", "POC 验证", "报告生成", "配置审计", "弱口令检测"]


#: 任务类型 → 图标。「复测」随 C-36 摘掉，**别捡回来**（它对应的产品环节已不存在）。
TYPE_ICON: dict[str, str] = {
    "信息探测": "radar",
    "端口扫描": "scan",
    "漏洞扫描": "bug",
    "POC 验证": "shield-check",
    "报告生成": "file-text",
    "配置审计": "sliders",
    "弱口令检测": "key",
}


#: 界面上出现过的全部任务状态名（**含历史状态**）。
#: ⚠️ 「已暂停」是**只读的历史状态**（★ 2026-10-25 撤掉暂停入口后没有任何路径再写入它，
#: 启动清扫会把历史 paused 行收成「已中断」）—— 它留着只为两件事：历史行仍显示成中文、
#: 色调表不至于 KeyError。**筛选项里已经没有它了**（选它永远筛不出东西），别再加回去。
TASK_STATUSES = ["等待中", "运行中", "结果待确认", "已完成", "失败", "已取消", "已暂停", "已中断"]


STATUS_TONE: dict[str, str] = {
    "等待中": "warning",
    "运行中": "primary",
    "结果待确认": "warning",
    "已完成": "success",
    "失败": "danger",
    "已取消": "neutral",
    "已暂停": "neutral",
    "已中断": "danger",
}


STATUS_ACTIONS: dict[str, list[str]] = {
    # 「开始执行」为执行器第一批新增（P0-2 定案 2026-09-19：手动触发，
    # 不会一建任务就对外发包）。与后台状态机 AvailableActions 同步维护。
    # ⚠️ 「暂停」「恢复」已撤（★ 2026-10-25 任务调度与控制批）：后台是
    #    幽灵动作（没有执行机制支撑，撤了 proto rpc），急停由「取消」承担
    #    —— 同批起取消是真停（执行器带任务级取消注册表）。
    "等待中": ["开始执行", "取消"],
    "运行中": ["取消"],
    "已完成": ["重新执行"],
    "失败": ["重试", "重新执行"],
    "已取消": ["重试"],
    # ★ 2026-10-26 补：崩溃/重启后收尾出来的「已中断」漏了这张镜像表
    #   （后台 `task.AvailableActions` 把 interrupted 与 failed 同等处理，
    #   允许重试与重新执行）—— 漏了的症状是**按钮一个都不显示**，
    #   使用者的中断任务永远没法重跑，而核心其实愿意接。
    "已中断": ["重试", "重新执行"],
}


def available_actions(status: str) -> list[str]:
    """某个任务状态下可以执行哪些操作。

    这是**产品规则**，不是业务数据 —— 与"当前有哪些任务"无关，故保留在规格里。
    """
    return STATUS_ACTIONS.get(status, [])


#: 执行日志单行的结果 → 语义色调（色调名取自 `tokens.STATUS_TONES`）。
#:
#: **这是呈现层着色，不是语义解析。** 界面只做一件事：把识别到的固定片段
#: 换一个颜色，让"哪几行是结果"一眼可见；认不出的行**一律不着色**，
#: 按普通正文渲染 —— 宁可不着色，也不能把某行错标成"成功"。
#:
#: 为什么放在规格里而不是页面里：这份片段表是**执行器输出文案的约定**
#: （由内置工具的执行器写出），界面只是镜像。执行器文案改了，改这一处；
#: 散在页面里就会漏改，而漏改的表现是"颜色悄悄不对"，不会报错。
#:
#: 后续方向：日志行应由核心随行下发 `level` 字段，届时本表整体删除，
#: 界面不再需要认识任何业务字样。
LOG_LINE_TONE: dict[str, str] = {
    "开放": "success",
    "无响应（过滤）": "neutral",
    "关闭": "neutral",
    "失败": "danger",
    "错误": "danger",
    "超时": "warning",
}

#: 首行（开始执行）与末行（执行完成）用主色强调 —— 它们是这次执行的"头尾"。
LOG_EDGE_TONE = "primary"


def log_line_tone(line: str, *, is_edge: bool = False) -> str:
    """一行日志该用哪个色调。认不出返回空串（= 不着色）。"""
    if is_edge:
        return LOG_EDGE_TONE
    for fragment, tone_name in LOG_LINE_TONE.items():
        if fragment in line:
            return tone_name
    return ""
