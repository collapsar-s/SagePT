"""项目报告导出的单元测试（tests/unit）。

覆盖五类判据：
1. 章节完整性 —— 设计 §6.2.6 固定章节在报告里都有落点（或如实说明缺）；
2. 风险统计计数正确、空项目如实说空；
3. 证据默认不导出、勾选后导出且有上限（EVIDENCE_CAP）；
4. HTML 转义（md / html 两份文本输出）；
5. **PDF 的结构化内容块**（2026-10-01 报告批次：核心侧排版，块类型受白名单约束）。

⚠️ 报告批次之后，"落盘 / `.sha256` 侧车 / HMAC 签名 / 台账留底"全部移到**核心**
（`ReportService.GenerateReport`），所以本文件不再测侧车怎么算 —— 那改由
`core/internal/server/report_test.go` 的竖切覆盖。这里只测**界面侧组装**：
传给核心的东西对不对（md/html 传文本、pdf 传块），以及核心拒绝时如实报错。
"""

from __future__ import annotations

import unittest
from unittest import mock

from app.infrastructure.rpc.client import CoreUnavailable
from app.ui.pages.project_management import export


def make_detail(**overrides) -> dict:
    """一份最小可用的 `project_detail` 形状（与 `api_provider.project_detail` 对齐）。"""
    detail: dict = {
        "project": {
            "id": "p-1",
            "name": "示例项目",
            "status": "进行中",
            "created": "2026-09-21 09:00",
            "description": "一次授权测试",
            "assets_vulns_text": "2 / 3",
        },
        "tasks": [
            {"name": "端口扫描 · 10.0.0.1", "type": "端口扫描", "status": "已完成",
             "started": "2026-09-21 09:10", "cost": "12s"},
        ],
        "assets": [
            {"name": "10.0.0.1:80", "ip": "10.0.0.1", "type": "端口", "status": "活跃"},
            {"name": "www.example.com", "ip": "www.example.com", "type": "子域名",
             "status": "活跃"},
        ],
        "vulns": [
            {"id": "v-1", "name": "Git 仓库泄露", "cve": "—", "asset": "10.0.0.1:80",
             "severity": "高危", "status": "新发现", "found": "2026-09-21 09:20"},
            {"id": "v-2", "name": "phpinfo 页面暴露", "cve": "—", "asset": "10.0.0.1:80",
             "severity": "严重", "status": "待确认", "found": "2026-09-21 09:21"},
            {"id": "v-3", "name": "目录列表开启", "cve": "—", "asset": "10.0.0.1:8080",
             "severity": "高危", "status": "已关闭", "found": "2026-09-21 09:22"},
        ],
        "audit": [
            {"action": {"text": "创建任务"}, "status": "committed"},
            {"action": {"text": "创建任务"}, "status": "committed"},
            {"action": {"text": "登记漏洞"}, "status": "committed"},
        ],
        "audit_total": 30,
    }
    detail.update(overrides)
    return detail


class ReportMarkdownTests(unittest.TestCase):
    def test_design_sections_present(self):
        text = export.report_markdown(make_detail())
        for head in ("测试范围与覆盖", "风险统计", "资产清单", "漏洞明细", "附录",
                     "操作记录摘要", "报告生成说明"):
            self.assertIn(head, text)

    def test_scope_blank_marked_honestly(self):
        text = export.report_markdown(make_detail())
        self.assertIn("授权依据 · 编号：未填写", text)
        filled = export.report_markdown(
            make_detail(), options=export.ReportOptions(scope_no="AUTH-1", window="09:00~18:00")
        )
        self.assertIn("授权依据 · 编号：AUTH-1", filled)
        self.assertIn("授权依据 · 测试时间窗：09:00~18:00", filled)

    def test_risk_stats_counts(self):
        text = export.report_markdown(make_detail())
        self.assertIn("| 严重程度 · 高危 | 2 |", text)
        self.assertIn("| 严重程度 · 严重 | 1 |", text)
        self.assertIn("| 状态 · 新发现 | 1 |", text)
        # 中危 / 低危 / 信息一条都没有 → 不出现全 0 的行
        self.assertNotIn("严重程度 · 中危", text)

    def test_empty_sections_are_honest(self):
        text = export.report_markdown(make_detail(vulns=[], tasks=[], assets=[], audit=[],
                                                  audit_total=0))
        self.assertIn("该项目还没有任务", text)
        self.assertIn("该项目还没有漏洞，无风险统计", text)
        self.assertIn("该项目还没有操作记录", text)

    def test_audit_summary_counts_and_total(self):
        text = export.report_markdown(make_detail())
        self.assertIn("平台内共记录 30 条", text)
        self.assertIn("创建任务：2 条", text)
        self.assertIn("最近 3 条", text)

    def test_evidence_excluded_by_default(self):
        text = export.report_markdown(make_detail())
        self.assertNotIn("**原始证据**", text)
        self.assertIn("未包含**原始请求 / 响应", text)

    def test_evidence_included_when_requested(self):
        evidence = {"v-1": [{"title": "检测请求", "text": "GET /.git/HEAD HTTP/1.1"}]}
        text = export.report_markdown(
            make_detail(),
            options=export.ReportOptions(include_evidence=True),
            evidence_map=evidence,
        )
        self.assertIn("**原始证据**", text)
        self.assertIn("GET /.git/HEAD HTTP/1.1", text)
        # 证据正文不得被 Markdown 表格化 —— 用缩进代码块
        self.assertIn("    [检测请求]", text)

    def test_evidence_cap_is_disclosed(self):
        rows = [
            {"id": f"v-{i}", "name": f"漏洞{i}", "cve": "—", "asset": "a",
             "severity": "低危", "status": "新发现", "found": "—"}
            for i in range(export.EVIDENCE_CAP + 5)
        ]
        evidence = {
            r["id"]: [{"title": "检测请求", "text": "GET /"}] for r in rows
        }
        text = export.report_markdown(
            make_detail(vulns=rows),
            options=export.ReportOptions(include_evidence=True),
            evidence_map=evidence,
        )
        self.assertIn(f"仅收录前 {export.EVIDENCE_CAP} 条", text)
        self.assertIn("其余 5 条", text)

    def test_limits_no_longer_claim_pdf_is_missing(self):
        """如实文案：PDF 现在**能**由程序生成，附录不许再说"未由程序生成"。"""
        text = export.report_markdown(make_detail())
        self.assertNotIn("PDF：未由程序生成", text)
        self.assertNotIn("HMAC 签名与审计链链头绑定（D-31 完整形态）未实现", text)
        self.assertIn("HMAC 签名", text)


class ReportHtmlTests(unittest.TestCase):
    def test_printable_document(self):
        text = export.report_html(make_detail())
        self.assertTrue(text.startswith("<!DOCTYPE html>"))
        self.assertIn("<style>", text)
        self.assertIn("测试范围与覆盖", text)

    def test_dynamic_content_escaped(self):
        detail = make_detail()
        detail["project"]["name"] = "<script>alert(1)</script>"
        detail["vulns"][0]["name"] = "<img src=x onerror=1>"
        text = export.report_html(detail)
        self.assertNotIn("<script>alert", text)
        self.assertIn("&lt;script&gt;", text)
        self.assertNotIn("<img src=x", text)
        self.assertIn("&lt;img src=x", text)

    def test_evidence_escaped_too(self):
        evidence = {"v-1": [{"title": "检测请求", "text": "GET /?<b>payload</b> HTTP/1.1"}]}
        text = export.report_html(
            make_detail(),
            options=export.ReportOptions(include_evidence=True),
            evidence_map=evidence,
        )
        self.assertIn("GET /?&lt;b&gt;payload&lt;/b&gt;", text)
        self.assertNotIn("<b>payload</b>", text)


class ReportContentTests(unittest.TestCase):
    """PDF 的结构化内容块 —— 与 md / html 是**同一份数据、同一套章节**。

    核心 `blocksFromPB` 只认白名单里的 kind，发别的会被**当场拒绝**
    （静默丢内容比报错更糟），所以这里把"块类型不越界"钉住。
    """

    #: 与核心 `core/internal/server/report.go` 的 `blocksFromPB` 白名单同源。
    ALLOWED_KINDS = {"heading", "sub", "para", "bullet", "meta", "rule", "table", "code"}

    def test_block_kinds_within_core_whitelist(self):
        content = export.report_content(make_detail())
        kinds = {b["kind"] for b in content["blocks"]}
        self.assertTrue(kinds <= self.ALLOWED_KINDS, f"越界块类型：{kinds - self.ALLOWED_KINDS}")

    def test_design_sections_present(self):
        content = export.report_content(make_detail())
        heads = " ".join(
            b.get("text", "") for b in content["blocks"]
            if b["kind"] in ("heading", "sub")
        )
        for head in ("测试范围与覆盖", "风险统计", "资产清单", "漏洞明细", "附录",
                     "操作记录摘要", "报告生成说明"):
            self.assertIn(head, heads)

    def test_markdown_markers_do_not_leak_into_pdf(self):
        """PDF 没有 Markdown 解析器 —— `**` 会原样印在纸上，必须去掉。"""
        content = export.report_content(make_detail())
        joined = " ".join(b.get("text", "") for b in content["blocks"])
        self.assertNotIn("**", joined)

    def test_table_blocks_are_rectangular(self):
        content = export.report_content(make_detail())
        tables = [b for b in content["blocks"] if b["kind"] == "table"]
        self.assertTrue(tables, "风险统计与资产 / 漏洞清单都应是表格块")
        for block in tables:
            columns = block["table"]["columns"]
            self.assertTrue(columns)
            for row in block["table"]["rows"]:
                self.assertEqual(len(row), len(columns))

    def test_evidence_becomes_code_blocks(self):
        evidence = {"v-1": [{"title": "检测请求", "text": "GET /.git/HEAD HTTP/1.1"}]}
        content = export.report_content(
            make_detail(),
            options=export.ReportOptions(include_evidence=True),
            evidence_map=evidence,
        )
        codes = [b for b in content["blocks"] if b["kind"] == "code"]
        self.assertEqual(len(codes), 1)
        self.assertEqual(codes[0]["code_title"], "检测请求")
        self.assertIn("GET /.git/HEAD", codes[0]["code"])

    def test_evidence_excluded_by_default(self):
        content = export.report_content(make_detail())
        self.assertFalse([b for b in content["blocks"] if b["kind"] == "code"])

    def test_empty_sections_are_honest(self):
        content = export.report_content(
            make_detail(vulns=[], tasks=[], assets=[], audit=[], audit_total=0))
        joined = " ".join(b.get("text", "") for b in content["blocks"])
        self.assertIn("该项目还没有任务", joined)
        self.assertIn("该项目还没有漏洞，无风险统计", joined)
        self.assertIn("该项目还没有操作记录", joined)

    def test_limits_no_longer_claim_pdf_is_missing(self):
        content = export.report_content(make_detail())
        joined = " ".join(b.get("text", "") for b in content["blocks"])
        self.assertNotIn("PDF 未由程序生成", joined)


class FetchEvidenceTests(unittest.TestCase):
    def test_fetch_evidence_caps_and_omits(self):
        rows = [
            {"id": f"v-{i}", "name": f"漏洞{i}"} for i in range(export.EVIDENCE_CAP + 3)
        ]
        with mock.patch.object(export.services.vuln, "detail",
                               return_value={"evidence": [{"title": "t", "text": "x"}]}):
            evidence, omitted = export.fetch_evidence(rows)
        self.assertEqual(len(evidence), export.EVIDENCE_CAP)
        self.assertEqual(omitted, 3)


class ExportReportFlowTests(unittest.TestCase):
    """`export_report` 的**编排**：结果各档分开报，传下去的东西形状正确。

    ⚠️ 落盘与签名在核心，这里不造真文件 —— 真文件链路由端到端
    （`check_backend_ui.py` 验收⑮）与 Go 侧竖切覆盖。
    """

    def test_without_detail_no_file_and_honest_message(self):
        notify = mock.Mock()
        with mock.patch.object(export, "gather_report_options") as gather:
            export.export_report(None, {}, notify)
        gather.assert_not_called()
        notify.assert_called_once()
        self.assertIn("还没装载", notify.call_args[0][0])

    def test_cancel_at_options_dialog_writes_nothing(self):
        notify = mock.Mock()
        with mock.patch.object(export, "gather_report_options", return_value=None), \
                mock.patch.object(export, "ask_report_destination") as ask:
            export.export_report(None, make_detail(), notify)
        ask.assert_not_called()
        notify.assert_not_called()

    def test_md_flow_sends_text_payload_to_core(self):
        notify = mock.Mock()
        calls: dict = {}

        def fake_generate(**kw):
            calls.update(kw)
            return {"sha256": "a" * 64}

        opts = export.ReportOptions(scope_no="AUTH-9", window="", include_evidence=False)
        with mock.patch.object(export, "gather_report_options", return_value=opts), \
                mock.patch.object(export, "ask_report_destination",
                                  return_value=("/tmp/x.md", "md")), \
                mock.patch.object(export, "show_export_success") as success, \
                mock.patch.object(export.services.project, "generate_report",
                                  side_effect=fake_generate):
            export.export_report(None, make_detail(), notify)

        self.assertEqual(calls["fmt"], "md")
        self.assertEqual(calls["project_id"], "p-1")
        self.assertEqual(calls["file_path"], "/tmp/x.md")
        self.assertIn("授权依据 · 编号：AUTH-9", calls["text_payload"])
        self.assertNotIn("content", calls)  # md 不传结构化块
        self.assertIn("已留底并签名", notify.call_args[0][0])
        # 成功必须弹「打开所在文件夹」弹窗（2026-10-05 所有者裁定）
        success.assert_called_once_with(None, "/tmp/x.md")

    def test_pdf_flow_sends_structured_content(self):
        notify = mock.Mock()
        calls: dict = {}

        def fake_generate(**kw):
            calls.update(kw)
            return {"sha256": "b" * 64}

        with mock.patch.object(export, "gather_report_options",
                               return_value=export.ReportOptions()), \
                mock.patch.object(export, "ask_report_destination",
                                  return_value=("/tmp/x.pdf", "pdf")), \
                mock.patch.object(export, "show_export_success") as success, \
                mock.patch.object(export.services.project, "generate_report",
                                  side_effect=fake_generate):
            export.export_report(None, make_detail(), notify)

        self.assertEqual(calls["fmt"], "pdf")
        self.assertNotIn("text_payload", calls)  # pdf 不传整段文本
        self.assertTrue(calls["content"]["blocks"])
        self.assertIn("报告", calls["content"]["title"])
        success.assert_called_once()

    def test_core_refusal_is_reported_honestly(self):
        """核心拒绝 → 如实报原因（**不伪装成取消、也不伪装成成功**），
        且**不弹**「导出完成」弹窗。"""
        notify = mock.Mock()
        with mock.patch.object(export, "gather_report_options",
                               return_value=export.ReportOptions()), \
                mock.patch.object(export, "ask_report_destination",
                                  return_value=("/tmp/x.md", "md")), \
                mock.patch.object(export, "show_export_success") as success, \
                mock.patch.object(export.services.project, "generate_report",
                                  side_effect=CoreUnavailable("目标目录不存在：/tmp/没有")):
            export.export_report(None, make_detail(), notify)
        self.assertIn("导出失败", notify.call_args[0][0])
        self.assertIn("目标目录不存在", notify.call_args[0][0])
        success.assert_not_called()

    def test_formats_include_pdf(self):
        self.assertEqual(set(export.REPORT_FORMATS), {"md", "html", "pdf"})
        self.assertEqual(export.REPORT_FORMATS["pdf"][0], "pdf")


class KnowledgeSummaryTests(unittest.TestCase):
    """向量批批次⑦（2026-10-03）：报告「修复建议汇总」接知识库**融合检索**。

    口径（别改跑偏）：三块是**知识库原文摘录 + 出处**，**不是模型生成**；
    知识库里没有相关资料时如实写「未检索到」，绝不编。
    """

    def _hits(self) -> dict:
        return {
            "v-1": [
                {"doc_title": "Git 仓库泄露", "chunk_index": 2,
                 "text": "暴露的 .git 目录可用 git-dumper 还原源码，进而拿到凭据。"},
                {"doc_title": "Web 目录加固", "chunk_index": 0,
                 "text": "修复：删除 .git 目录并在 Web 服务器屏蔽隐藏路径。"},
            ]
        }

    def test_markdown_section_present_with_sources(self):
        text = export.report_markdown(make_detail(), knowledge_map=self._hits())
        self.assertIn("## 修复建议汇总", text)
        self.assertIn("**漏洞原理**（知识库原文）", text)
        self.assertIn("**修复建议**（知识库原文）", text)
        self.assertIn("**引用来源**：《Git 仓库泄露》第 3 段；《Web 目录加固》第 1 段", text)
        # 没命中的那两条如实说"未检索到"，不留空白
        self.assertIn("知识库中没有检索到与该漏洞相关的资料", text)

    def test_missing_knowledge_is_honest(self):
        text = export.report_markdown(make_detail())  # 压根没给 knowledge_map
        self.assertIn("## 修复建议汇总", text)
        self.assertIn("知识库中没有检索到与该漏洞相关的资料", text)
        self.assertNotIn("**漏洞原理**", text)

    def test_three_outputs_share_one_wording(self):
        """md / html / 预览块必须说同一件事（本项目最忌讳"两份表示漂移"）。"""
        detail, km = make_detail(), self._hits()
        md = export.report_markdown(detail, knowledge_map=km)
        html = export.report_html(detail, knowledge_map=km)
        blocks = export.report_content(detail, knowledge_map=km)["blocks"]
        joined = "\n".join(b.get("text", "") for b in blocks)
        for out in (md, html, joined):
            self.assertIn("修复建议汇总", out)
            self.assertIn("《Git 仓库泄露》第 3 段", out)
            self.assertIn("知识库中没有检索到与该漏洞相关的资料", out)

    def test_long_excerpt_is_truncated(self):
        km = {"v-1": [{"doc_title": "长文", "chunk_index": 0, "text": "甲" * 800}]}
        text = export.report_markdown(make_detail(), knowledge_map=km)
        self.assertIn("…", text)
        self.assertNotIn("甲" * (export.KNOWLEDGE_EXCERPT + 1), text)

    def test_fetch_knowledge_never_raises_and_skips_empty(self):
        """检索失败 / 命中为空 → 该条不进 map（报告里如实写"未检索到"），绝不抛。"""
        from app.services import services as svc

        vulns = make_detail()["vulns"]
        with mock.patch.object(svc.knowledge, "search_hybrid",
                               side_effect=CoreUnavailable("核心未连接")):
            self.assertEqual(export.fetch_knowledge(vulns), {})
        with mock.patch.object(svc.knowledge, "search_hybrid",
                               return_value={"hits": [{"text": "   "}]}):
            self.assertEqual(export.fetch_knowledge(vulns), {})
        with mock.patch.object(svc.knowledge, "search_hybrid",
                               return_value={"hits": [{"doc_title": "T", "chunk_index": 0,
                                                       "text": "有正文"}]}):
            got = export.fetch_knowledge(vulns[:1])
            self.assertEqual(list(got), ["v-1"], "有正文才进 map")

    def test_limits_no_longer_say_not_provided(self):
        """附录不许再说"该能力未接入，本报告不提供"（那是过期话）。"""
        text = export.report_markdown(make_detail())
        self.assertNotIn("本报告不提供", text)
        self.assertIn("融合检索", text)


if __name__ == "__main__":
    unittest.main()
