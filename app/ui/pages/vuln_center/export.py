"""漏洞导出 —— 列定义 + 两种格式的组装。

⚠️ **这套列定义是后面资产 / 任务 / 工作流导出的模板**（所有者 2026-09-20 裁定）。
   改之前想清楚：别的模块会照抄它。

## 两条已定的口径（所有者裁定）

1. **导出范围跟着当前列表筛选走** —— "先筛出高危再导出"直接可用。
2. **不带检测证据的原始请求 / 响应** —— 那里面往往有真实攻击 payload 与内网地址，
   报告一旦发出去就等于把测试载荷一并给了对方。报告里**只说"有没有证据"**。

## 为什么证据那一行要单独查

列表取数（`ListVulns`）**不带证据**，证据在 `GetVuln` 上。所以 Markdown 报告
会按条再查一次详情 —— 报告的价值有一半在"这条漏洞到底有没有可复现证据"，
省掉这一查，报告就只剩一张表。CSV 是表格形态，不查、不带这一列。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from ...components.exporter import csv_text as _csv_text, format_rows

#: 导出列（key → 表头）。顺序即报告与 CSV 的列顺序。
#: ⚠️ 这里的 key 必须与 `ApiProvider.vulns()` 返回的字段对齐（它给的是**显示值**，
#: 所以导出的是人话，不是落库代号）。
VULN_EXPORT_COLUMNS: list[tuple[str, str]] = [
    ("id", "漏洞编号"),
    ("name", "漏洞名称"),
    ("cve", "CVE 编号"),
    ("type", "漏洞类型"),
    ("severity", "严重程度"),
    ("status", "当前状态"),
    ("asset", "影响资产"),
    ("project", "所属项目"),
    ("found", "发现时间"),
]

#: 空值占位（`ApiProvider` 给的是这个）。导出时换成空串 ——
#: 表格里一列破折号没有信息量，Excel 筛选时还碍事。
PLACEHOLDER = "—"


def _clean(value: Any) -> str:
    text = "" if value is None else str(value)
    return "" if text == PLACEHOLDER else text


def csv_text(rows: list[dict[str, Any]]) -> str:
    """给 Excel 的表格：一行一条漏洞。"""
    headers, body = format_rows(
        rows, VULN_EXPORT_COLUMNS, transform=lambda _k, v: _clean(v)
    )
    return _csv_text(headers, body)


def markdown_text(
    rows: list[dict[str, Any]],
    *,
    scope_desc: str,
    filters_desc: str,
    evidence_of: Callable[[str], str] | None = None,
    now: datetime | None = None,
) -> str:
    """给人看的报告：标题 + 每条漏洞一节。

    `evidence_of(vuln_id)` 返回一句人话（如「已留存（原始请求 + 响应）」）。
    传 None 时**不写这一行**，而不是写"未知" —— 不知道就不说，别编。
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    lines: list[str] = [
        "# 漏洞报告",
        "",
        f"- 生成时间：{stamp}",
        f"- 导出范围：{scope_desc}",
        f"- 筛选条件：{filters_desc}",
        f"- 共 {len(rows)} 条",
        "",
        "> 本报告**不包含**检测证据的原始请求与响应（可能含测试载荷与内网地址）。",
        "> 需要查看证据，请到漏洞详情页的「检测证据」页签。",
        "",
        "---",
        "",
    ]

    if not rows:
        lines += ["（当前筛选条件下没有漏洞）", ""]
        return "\n".join(lines)

    for index, row in enumerate(rows, 1):
        lines.append(f"## {index}. {_clean(row.get('name')) or '（未命名）'}")
        lines.append("")
        for key, title in VULN_EXPORT_COLUMNS:
            if key == "name":
                continue
            value = _clean(row.get(key))
            if value:
                lines.append(f"- **{title}**：{value}")
        if evidence_of is not None:
            lines.append(f"- **检测证据**：{evidence_of(str(row.get('id', '')))}")
        lines.append("")
        description = _clean(row.get("description"))
        if description:
            lines += ["**漏洞描述**", "", description, ""]
        lines += ["---", ""]

    return "\n".join(lines)


def default_base_name(count: int, now: datetime | None = None) -> str:
    """导出文件名的**基名**（不含后缀）：`漏洞报告-20260920-1725-共3条`。

    带时间与条数是有用的 —— 同一批数据导两次不会互相覆盖，
    事后也能从文件名看出这是哪一次导的。
    后缀由「另存为」里选的格式决定（见 `components/exporter.py`）。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    return f"漏洞报告-{stamp}-共{count}条"


def build(
    rows: list[dict[str, Any]],
    fmt: str,
    *,
    scope_desc: str,
    filters_desc: str,
    evidence_of: Callable[[str], str] | None = None,
) -> str:
    """按格式组装内容。"""
    if fmt == "csv":
        return csv_text(rows)
    return markdown_text(
        rows,
        scope_desc=scope_desc,
        filters_desc=filters_desc,
        evidence_of=evidence_of,
    )
