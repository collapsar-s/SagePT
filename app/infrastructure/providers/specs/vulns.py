"""SagePT 规格常量 —— vulns

本文件是从原 fixtures 中**只保留产品定义**后的结果。
被删除的是"示例记录"（为了界面好看而编的假数据）；保留的是枚举 / 选项 /
色调 / 图标 / 流程示意 —— 这些是产品预先定好的结构，不随后端数据变化，
也是后续实现 Go 核心时的依据。
"""

from __future__ import annotations

from typing import Any


SEVERITY_KEY: dict[str, str] = {
    "严重": "critical", "高危": "high", "中危": "medium", "低危": "low", "信息": "info",
}


SEVERITIES: list[str] = ["严重", "高危", "中危", "低危", "信息"]


VULN_STATUS_TONE: dict[str, str] = {
    "新发现": "primary",
    "待确认": "warning",
    "已确认": "primary",
    "已关闭": "neutral",
    "误报": "neutral",
}


#: 五个状态的中文名（顺序 = 生命周期顺序，也是列表筛选下拉的顺序）。
#:
#: ⚠️ 与 `proto/core/v1/vuln.proto` 文件头的五态对照表逐字一致 —— 那张表就是
#: 裁定 C-10 要求的"映射表"（C-34 补记）。
#:
#: ⚠️ 2026-09-20 所有者裁定 **C-35**：去掉「修复」「复测」两个环节 → 九态减到五态。
#: 已作废的代号**不许回流**（静态断言守着）：V6.0 派生物 `pending_confirmation` /
#: `pending_fix` / `fixed` / `pending_retest` / `retested` / `false_positive`（C-34），
#: 以及随 C-35 删除的 `remediating` / `remediated` / `retest_pending` / `reopened`。
VULN_STATUSES: list[str] = ["新发现", "待确认", "已确认", "已关闭", "误报"]


#: 生命周期四环节 —— 漏洞详情页那条进度条的节点。
#:
#: 2026-09-20 去掉「修复」「复测」（C-35）：平台不再跟踪"修没修、复测通没通过"，
#: 那是客户侧的事；本平台的职责到"确认这是个真漏洞"为止。
LIFECYCLE = ["发现", "确认", "验证", "关闭"]


VULN_TYPES: list[str] = [
    "业务逻辑",
    "信息泄露",
    "加密缺陷",
    "反序列化",
    "弱口令",
    "未授权访问",
    "权限提升",
    "注入",
    "认证绕过",
    "认证缺陷",
    "越权",
    "跨站脚本",
    "路径穿越",
    "远程代码执行",
    "配置缺陷",
]


# ⚠️ `RETEST_STATES` / `RETEST_STATE_TONE` 已随「复测」环节删除（C-35）：
# 「复测管理」页签与「复测记录」页签都不存在了，这两张表没有任何使用者。
#
# ⚠️ `VERIFY_METHODS` / `VERIFY_STATES` / `VERIFY_STATE_TONE` 已随「漏洞验证」
# 页签撤掉（2026-09-20 所有者裁定）—— 这三张表**唯一的使用者**是
# `app/ui/pages/vuln_center/verify_view.py`（筛选下拉与状态色），该文件已删除，
# 它们从此没有任何使用者。删掉而不是留着：留一张没人读的产品预设表，
# 只会让下一位接手的人以为"验证功能还在"。


# ⚠️ `EVIDENCE_TEMPLATES`（检测请求 / 响应 / 命令的**示例文本**，含一段模拟 SQL 注入
# payload）已删除（2026-09-20）。它**全仓零引用** —— 唯一出现处就是定义本身，
# 因为证据页早已改成读 `GetVuln` 的真数据。留着它就是本项目定义的"假数据残留"：
# 下一位接手的人会以为证据页还在用示例数据。
# 将来若真要做"证据模板"功能，应按当时的需求重新设计，而不是把这批示例文本捡回来。


# ⚠️ `FIX_ADVICE` / `DEFAULT_FIX` 已随「修复」环节删除（C-35）：
# 「修复建议」页签不存在了，这两张表（本来就没人引用）一并清掉。
