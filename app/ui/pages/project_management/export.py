"""项目报告导出 —— 一份能交出去的项目报告。

## 与其他模块导出的不同

别的模块导的是"当前列表"（一张表）。项目报告是**多块拼起来的**：
项目概况 + 覆盖说明 + 风险统计 + 资产 + 任务 + 漏洞明细 + 附录 —— 因为「项目」
本来就是一个容器，交出去的交付物要能一次看全。

**格式**：Markdown（给人读）、HTML（可打印）与 **PDF（程序直接生成，中文正常）**
三选一，在"另存为"里选。CSV 是一张表，塞不进多块结构，不做。

## 章节结构对照（设计方案 §6.2.6）

| 设计章节 | 本报告的落点 |
|---|---|
| 封面 | 抬头（项目名 / 编号 / 状态 / 生成时间） |
| 执行摘要 | 风险统计一节 + 抬头里的资产 / 漏洞总数 |
| 测试范围与依据（人工填写） | 「授权依据」两行：编号 / 时间窗（生成前弹窗填，不填如实写「未填写」） |
| 测试方法（★ 必须含覆盖与未覆盖说明） | 「测试范围与覆盖」：执行过的任务表 + 固定的未覆盖说明 |
| 资产清单 / 风险统计 / 漏洞明细 | 对应三节 |
| 修复建议汇总 / 漏洞原理 / 引用来源 | ✅ **已提供**（2026-10-03 向量批批次⑦）：见「修复建议汇总」一节 —— 按漏洞名走**知识库融合检索**（关键词 + 语义 RRF），给出**原文摘录 + 出处**。⚠️ 是**检索**不是模型生成（设计 §6.2.6 写的是"RAG 增强生成"，要不要再加模型改写见 `待办与未接入.md`） |
| 附录（原始证据 / 审计链凭证） | 操作记录摘要 + 报告生成说明 |

## 数据来源

全部来自 `project_detail` 一次带回的**已接真取数**（授权依据除外 —— 那是设计
规定的人工填写项）。哪一块空就如实说哪一块空。

## 完整性（D-31 完整形态，2026-10-01 报告批次）

**"写文件"这件事已经移到核心**（`ReportService.GenerateReport`）：核心写主文件 +
同名 `.sha256` 侧车（`sha256sum` 兼容）+ **HMAC 签名**（复用审计链密钥）+
`reports` 台账行（含生成时的审计链链头序号）+ 审计三段式；`VerifyReport` 当场
复核"文件在不在 / 摘要对不对 / 签名对不对"。

⚠️ **红线「报告在界面侧生成」的精确口径**：**内容组装仍在界面侧**
（md / html 拼好整段文本传下去；pdf 传结构化块，核心只负责排版落盘）。
核心侧新增的只有"渲染 PDF / 写文件 / 签名 / 记台账"这四件**必须单点**的事 ——
界面永远见不到审计密钥，也不自己算签名。

## 证据（原始请求 / 响应）默认**不**随报告导出

证据里往往有真实攻击载荷与内网地址（2026-09-20 所有者裁定：漏洞列表导出
不带证据）。但设计 §6.2.6 要求正式报告的漏洞明细必含原始证据 —— 两者不矛盾：
列表导出是"把表存下来"，报告是"对外交付物"，证据随不随走**由生成者决定**。
生成前弹窗里默认不勾；勾选后每条漏洞经 `services.vuln.detail()` 取证据，
**最多收录 20 条**（`EVIDENCE_CAP`），超出的在附录里如实说明。
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, NamedTuple

from PyQt6.QtWidgets import QWidget

from ...components import exporter
from ...components.exporter import PLACEHOLDER
from ...theme import tokens
from ....infrastructure.rpc.client import CoreUnavailable
from ....services import services

#: 报告标题（H1 与文件名前缀）。
REPORT_TITLE = "项目报告"

#: 三种格式的（后缀, 文件对话框过滤器）。代号与迁移 0027 的 CHECK 约束、
#: 核心 `storage.ReportFormat*`、`mapping.REPORT_FORMAT_NAME` 同源。
REPORT_FORMATS: dict[str, tuple[str, str]] = {
    "md": ("md", "Markdown 报告 (*.md)"),
    "html": ("html", "可打印 HTML 报告 (*.html)"),
    "pdf": ("pdf", "PDF 报告 (*.pdf)"),
}

#: 证据收录上限。超出部分**如实说明**，不静默丢弃。
EVIDENCE_CAP = 20

#: 风险统计的展示顺序（与漏洞严重程度的口径一致；未收录的排在最后）。
SEVERITY_ORDER: tuple[str, ...] = ("严重", "高危", "中危", "低危", "信息")

#: `QDialog.DialogCode.Accepted` 的整数值。写成常量是为了本模块顶端不必
#: 依赖 QtWidgets 的对话框类 —— 拼装函数保持"零对话框依赖"的可测性。
_DIALOG_ACCEPTED = 1


class ReportOptions(NamedTuple):
    """生成报告前由使用者确认的三件事。"""

    #: 授权书编号（人工填写，可空 —— 空则报告写「未填写」）
    scope_no: str = ""
    #: 测试时间窗（人工填写，可空）
    window: str = ""
    #: 是否随报告携带原始请求 / 响应（默认不勾，理由见模块文档串）
    include_evidence: bool = False


#: 三张子表的列（key → 表头）。key 与 `project_detail` 返回的字段对齐。
_ASSET_COLUMNS: list[tuple[str, str]] = [
    ("name", "资产名称"),
    ("ip", "IP 地址"),
    ("type", "类型"),
    ("status", "状态"),
]

_TASK_COLUMNS: list[tuple[str, str]] = [
    ("name", "任务名称"),
    ("type", "类型"),
    ("status", "状态"),
    ("started", "开始时间"),
    ("cost", "耗时"),
]

_VULN_COLUMNS: list[tuple[str, str]] = [
    ("name", "漏洞名称"),
    ("cve", "CVE 编号"),
    ("asset", "影响资产"),
    ("severity", "严重程度"),
    ("status", "状态"),
    ("found", "发现时间"),
]


def _clean(value: Any) -> str:
    """空值占位换成空串 —— 报告里一列破折号没有信息量。"""
    text = "" if value is None else str(value)
    return "" if text == PLACEHOLDER else text


def _cell(value: Any) -> str:
    """单元格文本：换行与竖线会破坏 Markdown 表格，换成空格 / 斜杠。"""
    return _clean(value).replace("|", "/").replace("\n", " ").strip()


def _table(rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> list[str]:
    """把一批行排成 Markdown 表格。"""
    lines = [
        "| " + " | ".join(title for _key, title in columns) + " |",
        "|" + "|".join("---" for _ in columns) + "|",
    ]
    for row in rows:
        lines.append(
            "| " + " | ".join(_cell(row.get(key)) for key, _t in columns) + " |"
        )
    return lines


def _section(
    title: str,
    rows: list[dict[str, Any]],
    columns: list[tuple[str, str]],
    empty_hint: str,
) -> list[str]:
    """一节小标题 + 表格；**空就说空**，不给一张只有表头的空表。"""
    lines = [f"## {title}（共 {len(rows)} 条）", ""]
    if not rows:
        lines += [f"（{empty_hint}）", ""]
        return lines
    lines += _table(rows, columns)
    lines.append("")
    return lines


def _risk_stats(
    vulns: list[dict[str, Any]],
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    """按严重程度与状态分组计数。空类目**不出现**（一张全是 0 的表没有信息量）。

    严重程度按 `SEVERITY_ORDER` 排；不在表里的代号按首次出现顺序垫底，
    不猜它的中文名（`project_detail` 已翻译过）。
    """
    by_severity: dict[str, int] = {}
    for row in vulns:
        key = _clean(row.get("severity")) or "未标注"
        by_severity[key] = by_severity.get(key, 0) + 1
    ordered: list[tuple[str, int]] = [
        (name, by_severity.pop(name))
        for name in SEVERITY_ORDER
        if by_severity.get(name)
    ] + sorted(by_severity.items())

    by_status: dict[str, int] = {}
    for row in vulns:
        key = _clean(row.get("status")) or "未标注"
        by_status[key] = by_status.get(key, 0) + 1
    return ordered, sorted(by_status.items())


def _coverage_notes(tasks: list[dict[str, Any]],
                    detail_loop_notes: list[str] | None = None) -> list[str]:
    """覆盖与未覆盖说明（设计 §6.2.6：测试方法必须含这一块）。

    只陈述**平台如实可证**的范围，不替使用者扩大或缩小承诺。
    """
    lines = [
        f"- 本报告仅覆盖**上列 {len(tasks)} 个任务实际执行过的目标、端口与能力**；"
        "未发起的任务对应的目标与端口不在本次测试范围内。",
        "- 资产模型当前仅含「端口」与（人工确认的）「子域名」两类"
        "（设计方案 §3.9.3、§7.3.2）：Web / 证书 / 技术指纹等节点尚未纳入资产表，"
        "相关发现仍在信息探测的结果里查看。",
        "- 漏洞仅收录平台检测与人工登记的记录；证据门槛（无原始请求 + 响应"
        "不得标「已确认」）由平台状态机强制，见漏洞明细各条的「状态」。",
    ]
    # 工作流循环截断的实况（§5.6.4②）：fetch_loop_coverage 算好挂在 detail 上；
    # 纯函数不自己取数（可测性），没挂 / 为空 = 这一节不出现。
    lines += list(detail_loop_notes or [])
    return lines


def _report_limits(
    options: ReportOptions, vulns: list[dict[str, Any]]
) -> list[str]:
    """附录的「报告生成说明」—— **三份输出（md / html / pdf）共用这一份**。

    原先 md 与 html 各写一遍，措辞已经漂了；报告批次再加 PDF 就会变三份。
    收成一处之后，改这里 = 三份输出同时改准（本项目最忌讳"两份表示漂移"）。
    """
    omitted = max(len(vulns) - EVIDENCE_CAP, 0)
    limits = [
        "修复建议 / 漏洞原理 / 引用来源：由本机知识库**融合检索**（关键词 + 语义 RRF）"
        "给出**原文摘录与出处**（见「修复建议汇总」一节），**不是模型生成的文字**；"
        "知识库里没有相关资料时，该条如实写「未检索到」。",
        "本报告另有 PDF 版可由程序直接生成（导出时选「PDF 报告」），"
        "中文渲染正常，无需再走浏览器打印。",
        "完整性：随报告写出同名 `.sha256` 校验文件（SHA-256），并附 HMAC 签名"
        "与生成时的审计链链头序号；可在「项目详情 → 报告」当场校验文件是否被改动过。",
    ]
    if options.include_evidence and omitted:
        limits.append(
            f"原始证据仅收录前 {EVIDENCE_CAP} 条漏洞，其余 {omitted} 条未随报告导出"
            "（可在漏洞中心按筛选收窄后单独导出）。"
        )
    if not options.include_evidence and vulns:
        limits.append(
            "本报告**未包含**原始请求 / 响应（生成时未勾选）；"
            "证据可在漏洞中心各漏洞的「检测证据」页签查看。"
        )
    return limits


# ---------------------------------------------------------------------------
# 修复建议汇总（向量批批次⑦，2026-10-03）：漏洞原理 / 修复建议 / 引用来源
#
# 口径（重要，别改跑偏）：这三块是**知识库检索结果的原文摘录 + 出处**，
# **不是模型生成的文字**。每一条都带《文档名》第 N 段，可回溯到切片。
# 设计 §6.2.6 的字段来源写的是「RAG 增强生成」/「RAG 检索修复规范」——
# 本批先落"检索"这一半；要不要再加模型改写由所有者裁定（待办已登记）。
# ---------------------------------------------------------------------------

#: 每条漏洞去知识库取几条（融合检索：关键词 + 语义 RRF）。
KNOWLEDGE_TOP_K = 3

#: 单条知识库原文进报告时的摘录上限 —— 报告是给人看的，不做全文搬运。
KNOWLEDGE_EXCERPT = 300


def _knowledge_source(hit: dict[str, Any]) -> str:
    """一条命中的出处：「《文档名》第 N 段」（与检索页的出处口径一致）。"""
    title = _clean(hit.get("doc_title")) or "未命名文档"
    try:
        nth = int(hit.get("chunk_index")) + 1  # 库里 0 基，给人看从 1 起
    except (TypeError, ValueError):
        nth = 0
    return f"《{title}》" + (f"第 {nth} 段" if nth else "")


def _knowledge_excerpt(hit: dict[str, Any]) -> str:
    """命中原文的摘录（折叠空白 + 截断）—— **一字不改**，只做长度收敛。"""
    text = " ".join(str(hit.get("text") or "").split())
    return text[:KNOWLEDGE_EXCERPT] + "…" if len(text) > KNOWLEDGE_EXCERPT else text


def _knowledge_view(hits: list[dict[str, Any]]) -> dict[str, str]:
    """命中 → 三块文案。**三份输出（md / html / 预览块）共用这一份口径**。

    一条都没命中 → `missing` 给如实说明（不编、不留空白）。
    """
    items = [h for h in hits if str(h.get("text") or "").strip()]
    if not items:
        return {"principle": "", "advice": "", "sources": "",
                "missing": "知识库中没有检索到与该漏洞相关的资料"}
    principle = f"{_knowledge_excerpt(items[0])}（依据：{_knowledge_source(items[0])}）"
    advice = "；".join(
        f"{_knowledge_excerpt(h)}（依据：{_knowledge_source(h)}）" for h in items[1:]
    )
    sources = "；".join(_knowledge_source(h) for h in items)
    return {"principle": principle, "advice": advice, "sources": sources, "missing": ""}


def knowledge_summary(
    vulns: list[dict[str, Any]], knowledge_map: dict[str, list[dict[str, Any]]] | None
) -> list[dict[str, str]]:
    """「修复建议汇总」的**唯一数据来源**（三份输出共用，防"两份表示漂移"）。

    顺序与「漏洞明细」一致；每条给 漏洞原理 / 修复建议 / 引用来源 三块。
    """
    out: list[dict[str, str]] = []
    for row in vulns:
        view = _knowledge_view((knowledge_map or {}).get(str(row.get("id") or "")) or [])
        out.append({"name": _cell(row.get("name")) or "（未命名漏洞）", **view})
    return out


def fetch_knowledge(
    vuln_rows: list[dict[str, Any]], *, top_k: int = KNOWLEDGE_TOP_K
) -> dict[str, list[dict[str, Any]]]:
    """按漏洞名去知识库做**融合检索**（`services.knowledge.search_hybrid`）。

    返回 {漏洞 id: 命中}。**绝不抛错、绝不编**：核心没连上 / 检索失败 /
    一条都没命中 → 该条不进 map，报告里如实写「未检索到」。
    ⚠️ **只读** —— 报告生成不写知识库（AI 与界面对知识库的写入口边界不变）。
    """
    from ....services import services

    out: dict[str, list[dict[str, Any]]] = {}
    for row in vuln_rows:
        vid = str(row.get("id") or "")
        name = _clean(row.get("name"))
        if not vid or not name:
            continue
        try:
            res = services.knowledge.search_hybrid(query=name, top_k=top_k)
        except Exception:  # noqa: BLE001 —— 检索失败 = 这条没资料，不是报告失败
            continue
        hits = [h for h in (res.get("hits") or []) if str(h.get("text") or "").strip()]
        if hits:
            out[vid] = hits
    return out


def _evidence_markdown(
    row: dict[str, Any], evidence_map: dict[str, list[dict[str, str]]] | None
) -> list[str]:
    """一条漏洞的原始证据（Markdown 用缩进代码块 —— 证据里可能有 ```，围栏会破）。"""
    vid = str(row.get("id") or "")
    blocks = (evidence_map or {}).get(vid) or []
    if not blocks:
        return []
    lines = ["", "**原始证据**", ""]
    for block in blocks:
        lines.append(f"    [{block.get('title') or '证据'}]")
        for raw in str(block.get("text") or "").splitlines() or [""]:
            lines.append(f"    {raw}" if raw.strip() else "    ")
    lines.append("")
    return lines


def _evidence_html(
    row: dict[str, Any], evidence_map: dict[str, list[dict[str, str]]] | None
) -> str:
    """一条漏洞的原始证据（HTML `<pre>`；调用方负责对内容做转义）。"""
    vid = str(row.get("id") or "")
    blocks = (evidence_map or {}).get(vid) or []
    if not blocks:
        return ""
    parts = ['<div class="evidence">']
    for block in blocks:
        title = html.escape(str(block.get("title") or "证据"))
        text = html.escape(str(block.get("text") or ""))
        parts.append(f'<p class="evidence-title">{title}</p><pre>{text}</pre>')
    parts.append("</div>")
    return "".join(parts)


def fetch_loop_coverage(project_id: str, *, limit: int = 50) -> list[str]:
    """工作流循环截断的覆盖实况（§5.6.4②：报告"测试方法"必须含覆盖与未覆盖说明）。

    扫本项目最近的运行（封顶 `limit` 条），对带截断的循环节点逐条列实况：
    覆盖 X/共 Y、策略、剩余 Z 项、是否已续跑。读不到（核心没连 / 没跑过
    工作流）返回空 —— 报告里这一节不出现（没有工作流数据时写"无"是占位，
    与零假数据口径冲突）。
    """
    from ....services import workflow as _wf_service

    if not project_id:
        return []
    try:
        runs = services.workflow.runs(project_id=project_id) or []
    except Exception:  # noqa: BLE001 - 覆盖实况是尽力而为，读不到不拦报告
        return []
    notes: list[str] = []
    for run in runs[:limit]:
        rid = str(run.get("id", "") or "")
        if not rid:
            continue
        try:
            detail = services.workflow.run_detail(rid) or {}
        except Exception:  # noqa: BLE001 - 单条读不到就跳过那条
            continue
        for node in detail.get("nodes") or []:
            cov = _wf_service.WorkflowService.loop_coverage(node)
            if cov is None:
                continue
            policy = cov["policy"] or "—"
            note = (f"- 工作流「{run.get('workflow', '')}」运行 {rid} · 循环节点"
                    f"「{cov['node_name']}」：覆盖 {cov['covered']} / 共 {cov['total']}"
                    f"（截断策略 {policy}），剩余 {len(cov['skipped'])} 项未覆盖")
            if cov["continued"]:
                note += " —— 本运行是一次分批续跑（处理的是上一轮的剩余项）"
            notes.append(note)
    return notes


def default_report_name(
    project: dict[str, Any], now: datetime | None = None
) -> str:
    """默认文件名基名：`项目报告-20260920-1845-示例项目`。

    项目名里可能有 `/` 这类不能进文件名的字符，先剔掉；
    剔完为空就退回不带名字的形式。
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M")
    raw = str(project.get("name", ""))
    safe = "".join(ch for ch in raw if ch not in '/\\:*?"<>|').strip()
    return f"{REPORT_TITLE}-{stamp}-{safe}" if safe else f"{REPORT_TITLE}-{stamp}"


def _header_lines(detail: dict[str, Any], options: ReportOptions) -> list[str]:
    """抬头：项目信息 + 人工填写的授权依据（空 → 如实写「未填写」）。"""
    project = detail.get("project") or {}
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    return [
        f"# {REPORT_TITLE} · {_clean(project.get('name')) or '（未命名项目）'}",
        "",
        f"- 生成时间：{stamp}",
        f"- 项目编号：{_clean(project.get('id')) or '—'}",
        f"- 项目状态：{_clean(project.get('status')) or '—'}",
        f"- 创建时间：{_clean(project.get('created')) or '—'}",
        f"- 资产 / 漏洞：{_clean(project.get('assets_vulns_text')) or '—'}",
        f"- 授权依据 · 编号：{options.scope_no or '未填写'}",
        f"- 授权依据 · 测试时间窗：{options.window or '未填写'}",
        "",
    ]


def report_markdown(
    detail: dict[str, Any],
    *,
    options: ReportOptions | None = None,
    evidence_map: dict[str, list[dict[str, str]]] | None = None,
    knowledge_map: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    """把 `project_detail` 的返回拼成一份 Markdown 报告。"""
    options = options or ReportOptions()
    project = detail.get("project") or {}

    lines = _header_lines(detail, options)

    description = _clean(project.get("description"))
    if description:
        lines += ["## 项目描述", "", description, ""]

    tasks = detail.get("tasks") or []
    vulns = detail.get("vulns") or []

    lines += ["---", "", "## 测试范围与覆盖", ""]
    if tasks:
        lines += _table(tasks, _TASK_COLUMNS) + [""]
    else:
        lines += ["（该项目还没有任务）", ""]
    lines += _coverage_notes(tasks, detail.get("loop_coverage")) + [""]

    by_severity, by_status = _risk_stats(vulns)
    lines += ["## 风险统计", ""]
    if vulns:
        lines += ["| 分组 | 数量 |", "|---|---|"]
        lines += [f"| 严重程度 · {name} | {count} |" for name, count in by_severity]
        lines += [f"| 状态 · {name} | {count} |" for name, count in by_status]
        lines.append("")
    else:
        lines += ["（该项目还没有漏洞，无风险统计）", ""]

    lines += ["---", ""]
    lines += _section("资产清单", detail.get("assets") or [], _ASSET_COLUMNS,
                      "该项目还没有资产")
    lines += _section("漏洞明细", vulns, _VULN_COLUMNS,
                      "该项目还没有漏洞")
    if vulns and options.include_evidence:
        for row in vulns:
            ev = _evidence_markdown(row, evidence_map)
            if ev:
                lines += [f"### 证据 · {_cell(row.get('name')) or '（未命名漏洞）'}", ""]
                lines += ev

    lines += ["---", "", "## 修复建议汇总", ""]
    if not vulns:
        lines += ["（该项目还没有漏洞）", ""]
    else:
        for item in knowledge_summary(vulns, knowledge_map):
            lines += [f"### {item['name']}", ""]
            if item["missing"]:
                lines += [f"- {item['missing']}", ""]
                continue
            lines += [f"- **漏洞原理**（知识库原文）：{item['principle']}"]
            lines += [
                "- **修复建议**（知识库原文）："
                + (item["advice"] or "知识库只检索到一条相关资料，未单独给出修复条目。")
            ]
            lines += [f"- **引用来源**：{item['sources']}", ""]

    lines += ["---", "", "## 附录", ""]

    audit_rows = detail.get("audit") or []
    audit_total = int(detail.get("audit_total") or len(audit_rows))
    lines += [f"### 操作记录摘要（平台内共记录 {audit_total} 条）", ""]
    if audit_rows:
        by_action: dict[str, int] = {}
        for row in audit_rows:
            action = row.get("action")
            key = _clean(action.get("text") if isinstance(action, dict) else action) or "其他"
            by_action[key] = by_action.get(key, 0) + 1
        lines += [f"- {name}：{count} 条" for name, count in sorted(by_action.items())]
        if audit_total > len(audit_rows):
            lines.append(
                f"-（上列为**最近 {len(audit_rows)} 条**的分布；完整记录可在"
                "「项目详情 → 操作记录」查看，链完整性可用审计校验命令复核）"
            )
        lines.append("")
    else:
        lines += ["（该项目还没有操作记录）", ""]

    lines += ["### 报告生成说明", ""]
    lines += [f"- {t}" for t in _report_limits(options, vulns)]
    lines += [""]

    lines += ["---", "", "> 本报告内容全部取自 SagePT 当前数据，未做人工修饰。", ""]
    return "\n".join(lines)


def report_html(
    detail: dict[str, Any],
    *,
    options: ReportOptions | None = None,
    evidence_map: dict[str, list[dict[str, str]]] | None = None,
    knowledge_map: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    """同一份报告的可打印 HTML（内联样式；**所有动态内容经 `html.escape`**）。

    打印入口就是浏览器自带的「打印 → 存为 PDF」。
    """
    options = options or ReportOptions()
    project = detail.get("project") or {}
    name = _clean(project.get("name")) or "（未命名项目）"

    def table(rows: list[dict[str, Any]], columns: list[tuple[str, str]]) -> str:
        if not rows:
            return ""
        head = "".join(f"<th>{html.escape(title)}</th>" for _k, title in columns)
        body = "".join(
            "<tr>"
            + "".join(f"<td>{html.escape(_cell(row.get(key)))}</td>" for key, _t in columns)
            + "</tr>"
            for row in rows
        )
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"

    vulns = detail.get("vulns") or []
    tasks = detail.get("tasks") or []
    by_severity, by_status = _risk_stats(vulns)

    cover_rows = [
        ("项目编号", _clean(project.get("id")) or "—"),
        ("项目状态", _clean(project.get("status")) or "—"),
        ("创建时间", _clean(project.get("created")) or "—"),
        ("资产 / 漏洞", _clean(project.get("assets_vulns_text")) or "—"),
        ("授权依据 · 编号", options.scope_no or "未填写"),
        ("授权依据 · 测试时间窗", options.window or "未填写"),
    ]
    cover = "".join(
        f"<p><b>{html.escape(k)}：</b>{html.escape(v)}</p>" for k, v in cover_rows
    )

    description = _clean(project.get("description"))

    coverage = "".join(
        f"<li>{html.escape(note[2:] if note.startswith('- ') else note)}</li>"
        for note in _coverage_notes(tasks, detail.get("loop_coverage"))
    )

    risk_rows = [(f"严重程度 · {n}", c) for n, c in by_severity]
    risk_rows += [(f"状态 · {n}", c) for n, c in by_status]
    risk_html = (
        "<table><thead><tr><th>分组</th><th>数量</th></tr></thead><tbody>"
        + "".join(f"<tr><td>{html.escape(n)}</td><td>{c}</td></tr>" for n, c in risk_rows)
        + "</tbody></table>"
        if vulns else "<p>该项目还没有漏洞，无风险统计</p>"
    )

    evidence_html = ""
    if vulns and options.include_evidence:
        parts = ["<h2>原始证据</h2>"]
        for row in vulns:
            block = _evidence_html(row, evidence_map)
            if block:
                parts.append(
                    f"<h3>{html.escape(_cell(row.get('name')) or '（未命名漏洞）')}</h3>"
                    + block
                )
        evidence_html = "".join(parts)

    # 「修复建议汇总」：与 md / 预览块**同一份口径**（knowledge_summary），只是输出成 HTML。
    if not vulns:
        knowledge_html = "<p>该项目还没有漏洞</p>"
    else:
        kparts = []
        for item in knowledge_summary(vulns, knowledge_map):
            kparts.append(f"<h3>{html.escape(item['name'])}</h3>")
            if item["missing"]:
                kparts.append(f"<ul><li>{html.escape(item['missing'])}</li></ul>")
                continue
            advice = item["advice"] or "知识库只检索到一条相关资料，未单独给出修复条目。"
            kparts.append(
                "<ul>"
                f"<li><b>漏洞原理</b>（知识库原文）：{html.escape(item['principle'])}</li>"
                f"<li><b>修复建议</b>（知识库原文）：{html.escape(advice)}</li>"
                f"<li><b>引用来源</b>：{html.escape(item['sources'])}</li>"
                "</ul>"
            )
        knowledge_html = "".join(kparts)

    audit_rows = detail.get("audit") or []
    audit_total = int(detail.get("audit_total") or len(audit_rows))
    by_action: dict[str, int] = {}
    for row in audit_rows:
        action = row.get("action")
        key = _clean(action.get("text") if isinstance(action, dict) else action) or "其他"
        by_action[key] = by_action.get(key, 0) + 1
    audit_items = [f"{n}：{c} 条" for n, c in sorted(by_action.items())]
    if audit_total > len(audit_rows):
        audit_items.append(
            f"上列为最近 {len(audit_rows)} 条的分布；完整记录见「项目详情 → 操作记录」"
        )
    audit_html = (
        f"<p>平台内共记录 {audit_total} 条。</p><ul>"
        + "".join(f"<li>{html.escape(i)}</li>" for i in audit_items) + "</ul>"
        if audit_items else "<p>该项目还没有操作记录</p>"
    )

    limits_html = (
        "<ul>"
        + "".join(f"<li>{html.escape(t)}</li>" for t in _report_limits(options, vulns))
        + "</ul>"
    )

    body = (
        f"<h1>{html.escape(REPORT_TITLE)} · {html.escape(name)}</h1>"
        + cover
        + (f"<h2>项目描述</h2><p>{html.escape(description)}</p>" if description else "")
        + "<h2>测试范围与覆盖</h2>"
        + (table(tasks, _TASK_COLUMNS) or "<p>该项目还没有任务</p>")
        + f"<ul>{coverage}</ul>"
        + "<h2>风险统计</h2>"
        + risk_html
        + f"<h2>资产清单（共 {len(detail.get('assets') or [])} 条）</h2>"
        + (table(detail.get("assets") or [], _ASSET_COLUMNS) or "<p>该项目还没有资产</p>")
        + f"<h2>漏洞明细（共 {len(vulns)} 条）</h2>"
        + (table(vulns, _VULN_COLUMNS) or "<p>该项目还没有漏洞</p>")
        + evidence_html
        + "<h2>修复建议汇总</h2>"
        + knowledge_html
        + "<h2>附录</h2><h3>操作记录摘要</h3>"
        + audit_html
        + "<h3>报告生成说明</h3>"
        + limits_html
        + '<p class="footer">本报告内容全部取自 SagePT 当前数据，未做人工修饰。</p>'
    )

    return (
        "<!DOCTYPE html>\n<html lang=\"zh\">\n<head>\n<meta charset=\"utf-8\">\n"
        f"<title>{html.escape(REPORT_TITLE)} · {html.escape(name)}</title>\n"
        "<style>\n"
        # 颜色取 tokens 的浅色快照（报告落在白纸上，不跟主题走；见 tokens.LIGHT_PALETTE）
        + (
            "  body { font-family: -apple-system, 'PingFang SC', 'Microsoft YaHei',"
            f" sans-serif; color: {tokens.c_light('text_primary')};"
            " margin: 40px auto; max-width: 860px; line-height: 1.6; }\n"
            "  h1 { font-size: 22px; } h2 { font-size: 17px; margin-top: 28px;"
            f" border-bottom: 1px solid {tokens.c_light('border_strong')};"
            " padding-bottom: 4px; }\n"
            "  table { border-collapse: collapse; width: 100%; margin: 8px 0; }\n"
            f"  th, td {{ border: 1px solid {tokens.c_light('border_strong')};"
            " padding: 6px 10px; text-align: left; font-size: 13px; }\n"
            f"  th {{ background: {tokens.c_light('bg_subtle')}; }}\n"
            f"  pre {{ background: {tokens.c_light('bg_subtle')};"
            f" border: 1px solid {tokens.c_light('border_strong')}; padding: 10px;"
            " white-space: pre-wrap; word-break: break-all; font-size: 12px; }\n"
            "  .evidence { margin: 8px 0 16px; }\n"
            "  .evidence-title { font-weight: 500; margin: 8px 0 2px; }\n"
            f"  .footer {{ color: {tokens.c_light('text_secondary')};"
            " font-size: 12px; margin-top: 32px;"
            f" border-top: 1px solid {tokens.c_light('border_strong')};"
            " padding-top: 8px; }\n"
        )
        + "</style>\n</head>\n<body>\n"
        + body
        + "\n</body>\n</html>\n"
    )


def _plain(text: str) -> str:
    """去掉 Markdown 强调标记。

    PDF 是**排版后的成品**，没有 Markdown 解析器 —— 不过滤的话 `**上列 3 个任务**`
    里的星号会原样印在纸上（md / html 两份保留标记是对的，PDF 必须去掉）。
    """
    return text.replace("**", "")


def _table_block(
    rows: list[dict[str, Any]], columns: list[tuple[str, str]]
) -> dict[str, Any]:
    """一批行 → 表格块（与 `_table` 同源：同一份列定义、同一套单元格清洗）。"""
    return {
        "kind": "table",
        "table": {
            "columns": [title for _key, title in columns],
            "rows": [
                [_cell(row.get(key)) for key, _title in columns] for row in rows
            ],
        },
    }


def _content_section(
    title: str,
    rows: list[dict[str, Any]],
    columns: list[tuple[str, str]],
    empty_hint: str,
) -> list[dict[str, Any]]:
    """一节小标题 + 表格块；**空就说空**（与 `_section` 同口径）。"""
    out: list[dict[str, Any]] = [
        {"kind": "sub", "text": f"{title}（共 {len(rows)} 条）"}
    ]
    if not rows:
        out.append({"kind": "para", "text": f"（{empty_hint}）"})
        return out
    out.append(_table_block(rows, columns))
    return out


def _evidence_blocks(
    row: dict[str, Any], evidence_map: dict[str, list[dict[str, str]]] | None
) -> list[dict[str, Any]]:
    """一条漏洞的原始证据 → 代码块（与 `_evidence_markdown` 同一份数据）。

    证据里可能有 ``` 围栏，所以走 `code` 块而不是拼进段落 —— 核心侧排版
    按原样换行，不做任何 Markdown 解析。
    """
    vid = str(row.get("id") or "")
    blocks = (evidence_map or {}).get(vid) or []
    if not blocks:
        return []
    out: list[dict[str, Any]] = [
        {"kind": "sub", "text": f"证据 · {_cell(row.get('name')) or '（未命名漏洞）'}"}
    ]
    for block in blocks:
        out.append({
            "kind": "code",
            "code": str(block.get("text") or ""),
            "code_title": str(block.get("title") or "证据"),
        })
    return out


def report_content(
    detail: dict[str, Any],
    *,
    options: ReportOptions | None = None,
    evidence_map: dict[str, list[dict[str, str]]] | None = None,
    knowledge_map: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """把 `project_detail` 的返回拼成**结构化内容块**（PDF 用，排版由核心做）。

    ⚠️ 与 `report_markdown` / `report_html` 是**同一份数据、同一套章节**，只是
    输出形状不同（块 vs 文本）。三处必须一起改 —— 改一处忘两处会让 PDF 与
    Markdown 两份报告的说法不一致（本项目最忌讳的"两份表示漂移"）。
    附录说明已经收在 `_report_limits` 一处，不再各写一遍。

    ⚠️ 这**不是模板引擎**（P0-4 裁定不引入模板系统）：块类型是显示语义，
    没有变量、没有控制流，注入面为零。块的取值范围由核心 `blocksFromPB`
    的白名单钉住 —— 发出白名单外的 kind 会被**当场拒绝**，而不是静默丢内容。
    """
    options = options or ReportOptions()
    project = detail.get("project") or {}
    assets = detail.get("assets") or []
    tasks = detail.get("tasks") or []
    vulns = detail.get("vulns") or []

    blocks: list[dict[str, Any]] = [{"kind": "heading", "text": REPORT_TITLE}]
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    for line in (
        f"生成时间：{stamp}",
        f"项目名称：{_clean(project.get('name')) or '（未命名项目）'}",
        f"项目编号：{_clean(project.get('id')) or '—'}",
        f"项目状态：{_clean(project.get('status')) or '—'}",
        f"创建时间：{_clean(project.get('created')) or '—'}",
        f"资产 / 漏洞：{_clean(project.get('assets_vulns_text')) or '—'}",
        f"授权依据 · 编号：{options.scope_no or '未填写'}",
        f"授权依据 · 测试时间窗：{options.window or '未填写'}",
    ):
        blocks.append({"kind": "meta", "text": line})

    description = _clean(project.get("description"))
    if description:
        blocks.append({"kind": "sub", "text": "项目描述"})
        blocks.append({"kind": "para", "text": description})

    blocks.append({"kind": "rule"})
    blocks.append({"kind": "sub", "text": "测试范围与覆盖"})
    blocks.append(
        _table_block(tasks, _TASK_COLUMNS)
        if tasks
        else {"kind": "para", "text": "（该项目还没有任务）"}
    )
    blocks += [
        {"kind": "bullet", "text": _plain(note.lstrip("- ").strip())}
        for note in _coverage_notes(tasks, detail.get("loop_coverage"))
    ]

    by_severity, by_status = _risk_stats(vulns)
    blocks.append({"kind": "sub", "text": "风险统计"})
    if vulns:
        rows = [[f"严重程度 · {name}", str(count)] for name, count in by_severity]
        rows += [[f"状态 · {name}", str(count)] for name, count in by_status]
        blocks.append({
            "kind": "table",
            "table": {"columns": ["分组", "数量"], "rows": rows},
        })
    else:
        blocks.append({"kind": "para", "text": "（该项目还没有漏洞，无风险统计）"})

    blocks.append({"kind": "rule"})
    blocks += _content_section("资产清单", assets, _ASSET_COLUMNS, "该项目还没有资产")
    blocks += _content_section("漏洞明细", vulns, _VULN_COLUMNS, "该项目还没有漏洞")
    if vulns and options.include_evidence:
        for row in vulns:
            blocks += _evidence_blocks(row, evidence_map)

    blocks.append({"kind": "rule"})
    blocks.append({"kind": "sub", "text": "修复建议汇总"})
    if not vulns:
        blocks.append({"kind": "para", "text": "（该项目还没有漏洞）"})
    else:
        for item in knowledge_summary(vulns, knowledge_map):
            blocks.append({"kind": "heading", "text": item["name"]})
            if item["missing"]:
                blocks.append({"kind": "bullet", "text": item["missing"]})
                continue
            advice = item["advice"] or "知识库只检索到一条相关资料，未单独给出修复条目。"
            blocks.append({"kind": "bullet",
                           "text": f"漏洞原理（知识库原文）：{_plain(item['principle'])}"})
            blocks.append({"kind": "bullet",
                           "text": f"修复建议（知识库原文）：{_plain(advice)}"})
            blocks.append({"kind": "bullet",
                           "text": f"引用来源：{_plain(item['sources'])}"})

    blocks.append({"kind": "rule"})
    blocks.append({"kind": "sub", "text": "附录"})
    audit_rows = detail.get("audit") or []
    audit_total = int(detail.get("audit_total") or len(audit_rows))
    blocks.append({
        "kind": "heading",
        "text": f"操作记录摘要（平台内共记录 {audit_total} 条）",
    })
    if audit_rows:
        by_action: dict[str, int] = {}
        for row in audit_rows:
            action = row.get("action")
            key = _clean(action.get("text") if isinstance(action, dict) else action) or "其他"
            by_action[key] = by_action.get(key, 0) + 1
        blocks += [
            {"kind": "bullet", "text": f"{name}：{count} 条"}
            for name, count in sorted(by_action.items())
        ]
        if audit_total > len(audit_rows):
            blocks.append({
                "kind": "bullet",
                "text": f"（上列为最近 {len(audit_rows)} 条的分布；完整记录可在"
                        "「项目详情 → 操作记录」查看，链完整性可用审计校验命令复核）",
            })
    else:
        blocks.append({"kind": "para", "text": "（该项目还没有操作记录）"})

    blocks.append({"kind": "heading", "text": "报告生成说明"})
    blocks += [
        {"kind": "bullet", "text": _plain(t)} for t in _report_limits(options, vulns)
    ]
    blocks.append({"kind": "rule"})
    blocks.append({
        "kind": "para", "text": "本报告内容全部取自 SagePT 当前数据，未做人工修饰。",
    })
    return {
        "title": f"{REPORT_TITLE} · {_clean(project.get('name')) or '（未命名项目）'}",
        "meta_lines": [],
        "blocks": blocks,
    }


def fetch_evidence(
    vuln_rows: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, str]]], int]:
    """按需取各条漏洞的检测证据（`services.vuln.detail`）。

    返回（vuln_id → 证据块列表, 未收录条数）。**上限 `EVIDENCE_CAP`**：
    每条一次 gRPC 往返，一次取几百条会把界面线程卡住；
    超出的条数由报告附录如实说明，不静默丢弃。
    """
    evidence_map: dict[str, list[dict[str, str]]] = {}
    picked = 0
    for row in vuln_rows:
        vid = str(row.get("id") or "")
        if not vid or picked >= EVIDENCE_CAP:
            continue
        detail = services.vuln.detail(vid) or {}
        blocks = detail.get("evidence") or []
        if blocks:
            evidence_map[vid] = blocks
        picked += 1
    return evidence_map, max(len(vuln_rows) - picked, 0)


def gather_report_options(
    parent: QWidget | None,
    project: dict[str, Any],
    _notify: Callable[[str], None],
) -> ReportOptions | None:
    """弹一次「生成选项」。使用者取消返回 `None`（不是失败，不打扰）。

    ⚠️ **模块级函数**：验收脚本要替换它（模态弹窗会把脚本卡死）——
    与 `exporter.ask_save_path` 同一条先例，别把它内联进 `export_report`。
    """
    from PyQt6.QtWidgets import QDialog

    from .report_dialog import ReportOptionsDialog

    dialog = ReportOptionsDialog(str(project.get("name") or ""), parent)
    if dialog.exec() != _DIALOG_ACCEPTED:
        return None
    scope_no, window, include_evidence = dialog.options()
    return ReportOptions(scope_no=scope_no, window=window, include_evidence=include_evidence)


def _other_project_names(project: dict[str, Any]) -> set[str]:
    """其他项目的名字集合（默认目录重名检测用）。

    名单取不到（核心没连）就返回空集 —— 只影响"同名项目加短 id"这层
    保险，不影响导出本身（尽力而为，不拦路）。
    """
    pid = str(project.get("id") or "")
    try:
        rows = services.project.list() or []
    except Exception:  # noqa: BLE001 —— 名单取不到只影响重名检测，不拦导出
        return set()
    return {str(r.get("name") or "") for r in rows if str(r.get("id") or "") != pid}


def ask_report_destination(
    parent: QWidget | None,
    project: dict[str, Any],
    notify: Callable[[str], None],
) -> tuple[str, str] | None:
    """问"导出到哪里"（2026-10-05 所有者裁定：默认目录 + 自选并存）。

    - **默认目录** = `<数据根>/exports/<项目名>/`（exporter.default_export_dir
      自动创建；与其他项目重名自动追加短 id）；主按钮一键导，落盘前查同名
      自动加序号 —— **绝不覆盖**已有文件。
    - **选择其他位置…** → 现有原生「另存为」面板（既有行为一行不改）。
    - 目录建不出来（权限/磁盘满）→ **人话提示原因 + 自动降级**到「另存为」
      （降级必须带原因，绝不静默、不拦人）。
    - 取消 → `None`（不是失败，不打扰）。

    ⚠️ **模块级函数**：验收脚本要替换它（与 `gather_report_options` 同一条先例）。
    """
    from .report_dialog import ReportDestinationDialog

    name = default_report_name(project)
    dir_path, err = exporter.default_export_dir(
        project.get("name"), project.get("id"),
        taken_names=_other_project_names(project),
    )
    if dir_path is None:
        notify(f"{err}，已改用手动选择位置")
        return exporter.ask_save_path(parent, name, formats=REPORT_FORMATS)
    dialog = ReportDestinationDialog(
        str(project.get("name") or ""), dir_path,
        formats=REPORT_FORMATS, parent=parent,
    )
    dialog.set_stem(name)
    if dialog.exec() != _DIALOG_ACCEPTED:
        return None
    if dialog.custom_requested:
        return exporter.ask_save_path(parent, name, formats=REPORT_FORMATS)
    return dialog.chosen


def show_export_success(parent: QWidget | None, path: str,
                        project_root: Path | None = None) -> None:
    """导出成功弹窗：路径可选中复制 +【打开所在文件夹】。

    路径展示走 `exporter.display_path`：项目根目录内一律**从 /SagePT 写起**
    （所有者 2026-10-05 裁定：家目录不许上界面、锚定项目根），项目根外的
    （自选位置）原样显示。裁掉了就在弹窗里**说清 /SagePT = 项目根目录**。
    按钮统一命名**「打开所在文件夹」**（跨平台：macOS=访达 / Windows=资源管理器）。
    ⚠️ **模块级函数**：验收脚本要替换它（模态会卡脚本，先例同上）。
    """
    from ...components.dialog import ModalDialog
    from ...components.descriptions import Descriptions

    shown = exporter.display_path(path, project_root=project_root)
    trimmed = shown != str(path)
    rows = [("文件", shown), ("位置", exporter.display_path(
        str(Path(path).parent), project_root=project_root))]
    if trimmed:
        rows.append(("说明", "以上路径以 /SagePT（项目根目录）开头"))
    dialog = ModalDialog(
        "导出完成",
        subtitle="项目报告已写出（路径可选中复制）",
        submit_text="打开所在文件夹",
        cancel_text="关闭",
        parent=parent,
    )
    dialog.add(Descriptions(rows, columns=1))
    dialog.submitted.connect(lambda: exporter.open_folder(path))
    dialog.exec()


def export_report(
    parent: QWidget | None,
    detail: dict[str, Any],
    notify: Callable[[str], None],
) -> None:
    """导出项目报告。**各档结果如实分开报**（与其余导出同一口径）。

    - 详情没装载 → 不出文件（导出只会得到没有项目名的空壳）；
    - 使用者取消（选项弹窗或另存为）→ 不提示，那不是失败；
    - 写不进去 → 报原因，不把故障伪装成使用者的选择；
    - 成功 → 报路径、三块条数与完整性校验文件的落点。
    """
    project = detail.get("project") or {}
    if not project:
        notify("项目详情还没装载，未导出（请先打开一个项目）")
        return

    options = gather_report_options(parent, project, notify)
    if options is None:
        return

    vulns = detail.get("vulns") or []
    evidence_map: dict[str, list[dict[str, str]]] = {}
    if options.include_evidence and vulns:
        evidence_map, _omitted = fetch_evidence(vulns)

    # 「修复建议汇总」的取数：按漏洞名走知识库**融合检索**（只读）。
    # 取不到（核心没连 / 知识库空 / 没命中）→ 报告里如实写「未检索到」，绝不编。
    knowledge_map = fetch_knowledge(vulns) if vulns else {}

    # 工作流循环截断的覆盖实况（§5.6.4②）：只读、尽力而为 —— 读不到不拦报告，
    # 没有截断运行时报告里这一节自然不出现。
    detail = dict(detail)
    detail["loop_coverage"] = fetch_loop_coverage(
        str(project.get("id", "") or ""))

    # 「导出到哪里」（2026-10-05）：默认目录一键导 / 自选「另存为」，目录建不出
    # 来自动降级 —— 全在 ask_report_destination（模块级，验收可替换）。
    # ⚠️ 仍走**模块引用**而不是 `from ... import`：验收脚本要把这些钩子换掉
    #    （模态对话框会把脚本自己卡死），导入时绑定会让替换失效。
    chosen = ask_report_destination(parent, project, notify)
    if chosen is None:
        return
    path, fmt = chosen

    # 内容组装**仍在界面侧**（红线精确口径）：md / html 拼成整段文本，
    # pdf 拼成结构化块 —— 核心只负责排版落盘。
    if fmt == "pdf":
        payload: dict[str, Any] = {
            "content": report_content(detail, options=options, evidence_map=evidence_map,
                                      knowledge_map=knowledge_map)
        }
    else:
        payload = {"text_payload": (
            report_html(detail, options=options, evidence_map=evidence_map,
                        knowledge_map=knowledge_map)
            if fmt == "html"
            else report_markdown(detail, options=options, evidence_map=evidence_map,
                                 knowledge_map=knowledge_map)
        )}

    # ⚠️ **写文件在核心做**（2026-10-01 报告批次）：主文件 + `.sha256` 侧车 +
    #    HMAC 签名 + `reports` 台账 + 审计三段式，四件事一个入口。
    #    失败带核心原话回来 —— 如实报原因，**不伪装成取消、也不伪装成成功**。
    try:
        record = services.project.generate_report(
            project_id=str(project.get("id") or ""),
            title=f"{REPORT_TITLE} · {_clean(project.get('name')) or '（未命名项目）'}",
            fmt=fmt,
            file_path=path,
            **payload,
        )
    except CoreUnavailable as exc:
        notify(f"导出失败：{exc}")
        return

    tasks = detail.get("tasks") or []
    digest = str(record.get("sha256") or "")
    # 路径从 /SagePT（项目根目录）写起（所有者 2026-10-05 裁定：家目录不许上界面）
    notify(
        f"已导出项目报告到 {exporter.display_path(path)}"
        f"（资产 {len(detail.get('assets') or [])} · 任务 {len(tasks)} · 漏洞 {len(vulns)}）"
        f" · 已留底并签名（SHA-256 {digest[:16]}…）"
    )
    # 成功弹窗带【打开所在文件夹】（2026-10-05 所有者裁定）——路径在弹窗里
    # 可选中复制，一键直达文件夹（模块级钩子，验收可替换）。
    show_export_success(parent, path)
