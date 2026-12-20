"""翻译层单测：后台枚举值 / 时间 → 界面显示。

跑法（在项目根目录）：

    .venv/bin/python -m unittest discover -s tests/unit -t .

## 为什么用标准库 unittest，不引 pytest

`tests/README.md` 里 Python 测试框架一栏仍是「未定」（R19 未闭环）。
在框架定下来之前先引一个依赖，等于替所有者做了个决定，而且以后要迁一次。
标准库够用，零依赖，跑法也最短。
"""

from __future__ import annotations

import unittest

from app.infrastructure.rpc import mapping


class TestProjectStatus(unittest.TestCase):
    def test_known_values(self) -> None:
        self.assertEqual(mapping.project_status("active"), "进行中")
        self.assertEqual(mapping.project_status("archived"), "已归档")

    def test_unknown_passes_through(self) -> None:
        """不认识的取值**原样透出**，不能猜、不能吞掉。

        猜错的代价比显示一个陌生的英文词大得多：界面显示 `weird_state`
        至少能看出"后台有了新状态、界面还没跟上"。
        """
        self.assertEqual(mapping.project_status("weird_state"), "weird_state")
        self.assertEqual(mapping.project_status(""), "")


class TestTaskStatus(unittest.TestCase):
    def test_folds_match_backend_counting(self) -> None:
        """合并口径必须与后台统计一致，否则"列表里的数"和"统计卡上的数"对不上。"""
        self.assertEqual(mapping.task_status("pending"), "等待中")
        self.assertEqual(mapping.task_status("queued"), "等待中")
        # ★ 2026-10-25 起 interrupted 独立成「已中断」（启动清扫让它真的可达；
        # 仪表盘的统计口径仍是 failed+interrupted 并入失败，显示与统计分层）
        self.assertEqual(mapping.task_status("interrupted"), "已中断")
        # 「授权范围」模块已整体删除，"scope_revoked" 已不在 task_status 映射表里

    def test_cancelled_is_not_failed(self) -> None:
        """「已取消」是独立状态 —— 混进「失败」会把"用户主动停掉"说成"跑挂了"。"""
        self.assertEqual(mapping.task_status("cancelled"), "已取消")


class TestTaskAuthorizationLabels(unittest.TestCase):
    def test_short_labels_stay_compact_and_unknown_passes_through(self) -> None:
        self.assertEqual(mapping.task_authorization_state("unrecorded"), "未记录授权依据")
        self.assertEqual(mapping.task_authorization_short("unrecorded"), "未记录")
        self.assertEqual(mapping.task_authorization_short(""), "未记录")
        self.assertEqual(mapping.task_authorization_short("approved"), "已批准")
        self.assertEqual(mapping.task_authorization_short("revoked"), "已撤销")
        self.assertEqual(mapping.task_authorization_short("future_state"), "future_state")


class TestSourceAndType(unittest.TestCase):
    def test_source_eight_values(self) -> None:
        # 2026-10-17 所有者裁定：`mcp` 升为独立来源（原 7 值）。
        # 根因是核心会写 `source="mcp"`，而界面没有这条翻译 → 列表里显示英文代号。
        self.assertEqual(len(mapping.TASK_SOURCE), 8)
        self.assertEqual(mapping.task_source("mcp"), "MCP 客户端")
        self.assertEqual(mapping.task_source("vuln_verify"), "漏洞验证")

    def test_type_unknown_passes_through(self) -> None:
        self.assertEqual(mapping.task_type("port_scan"), "端口扫描")
        self.assertEqual(mapping.task_type("brand_new_kind"), "brand_new_kind")

    def test_attempt_trigger_kind_labels(self) -> None:
        self.assertEqual(mapping.task_trigger_kind("initial"), "首次提交")
        self.assertEqual(mapping.task_trigger_kind("manual_retry"), "人工重试")
        self.assertEqual(mapping.task_trigger_kind("auto_retry"), "自动重试")
        self.assertEqual(mapping.task_trigger_kind("re_execute"), "重新执行")
        self.assertEqual(mapping.task_trigger_kind(""), "历史尝试")
        self.assertEqual(mapping.task_trigger_kind("future_kind"), "future_kind")


class TestTime(unittest.TestCase):
    def test_format_is_local_not_utc(self) -> None:
        """显示本地时间：使用者关心的是"我几点建的"，不是"以协调世界时计几点"。"""
        import datetime as dt

        utc = "2026-09-18T12:00:00Z"
        expected = (
            dt.datetime.fromisoformat(utc).astimezone().strftime("%Y-%m-%d %H:%M")
        )
        self.assertEqual(mapping.format_time(utc), expected)
        self.assertEqual(len(mapping.format_time(utc)), 16)

    def test_bad_input_is_empty_not_exception(self) -> None:
        """一条时间格式不对，不该让整页数据取不出来。"""
        self.assertEqual(mapping.format_time("not-a-time"), "")
        self.assertEqual(mapping.format_time(""), "")

    def test_duration(self) -> None:
        self.assertEqual(
            mapping.format_duration("2026-09-18T12:00:00Z", "2026-09-18T12:00:05Z"),
            "5 秒",
        )
        self.assertEqual(
            mapping.format_duration("2026-09-18T12:00:00Z", "2026-09-18T12:03:05Z"),
            "3 分 5 秒",
        )
        self.assertEqual(
            mapping.format_duration("2026-09-18T12:00:00Z", "2026-09-18T12:03:00Z"),
            "3 分",
        )

    def test_duration_missing_end_is_empty_not_zero(self) -> None:
        """缺数据时给空串。**给 `0 秒` 会被读成"跑完了、几乎没花时间"**，
        而实际是"还没开始" —— 两者含义完全不同。"""
        self.assertEqual(mapping.format_duration("2026-09-18T12:00:00Z", ""), "")
        self.assertEqual(mapping.format_duration("", ""), "")

    def test_duration_clock_skew_is_empty(self) -> None:
        """时间倒挂（时钟回拨）时不给负值。"""
        self.assertEqual(
            mapping.format_duration("2026-09-18T12:00:10Z", "2026-09-18T12:00:00Z"),
            "",
        )


class TestVulnEnums(unittest.TestCase):
    def test_severity_known_values(self) -> None:
        self.assertEqual(mapping.vuln_severity("critical"), "严重")
        self.assertEqual(mapping.vuln_severity("high"), "高危")
        self.assertEqual(mapping.vuln_severity("medium"), "中危")

    def test_status_five_values_match_specs(self) -> None:
        """五个状态的中文名必须与 specs/vulns.py 的定稿清单完全一致。

        落库代号以 `proto/core/v1/vuln.proto` 文件头的五态对照表为准
        （裁定 C-10 要求的那张映射表 = C-34 补记；C-35 又去掉「修复 / 复测」
        两个环节）。这里顺手钉住"已作废的代号不再被认得"——**两批都要钉**：
        V6.0 派生物（C-34）与随 C-35 删除的修复 / 复测四个。
        """
        from app.infrastructure.providers.specs.vulns import VULN_STATUSES

        self.assertEqual(sorted(mapping.VULN_STATUS.values()), sorted(VULN_STATUSES))
        self.assertEqual(len(VULN_STATUSES), 5, "去掉修复 / 复测后应剩 5 个状态（C-35）")
        self.assertEqual(mapping.vuln_status("discovered"), "新发现")
        self.assertEqual(mapping.vuln_status("evidence_ok"), "待确认")
        self.assertEqual(mapping.vuln_status("false_pos"), "误报")
        # 已作废的代号：认不得就**原样透出**，而不是翻成中文名
        for dead in ("pending_confirmation", "retested", "false_positive",
                     "remediating", "remediated", "retest_pending", "reopened"):
            self.assertEqual(mapping.vuln_status(dead), dead)

    def test_unknown_passes_through(self) -> None:
        self.assertEqual(mapping.vuln_severity("weird"), "weird")
        self.assertEqual(mapping.vuln_status("weird"), "weird")


class TestFindingAndToolNames(unittest.TestCase):
    """发现类型 / 工具名 / 探测页类型：执行器第三批（DNS 记录）的翻译。"""

    def test_finding_type_includes_dns_record(self) -> None:
        self.assertEqual(mapping.finding_type("dns_record"), "DNS 记录")
        self.assertEqual(mapping.finding_type("subdomain"), "子域名")
        self.assertEqual(mapping.finding_type("port"), "端口")
        self.assertEqual(mapping.finding_type("weird"), "weird")

    def test_finding_type_includes_http_endpoint(self) -> None:
        self.assertEqual(mapping.finding_type("http_endpoint"), "HTTP 端点")

    def test_httpx_tool_name_and_recon_type(self) -> None:
        self.assertEqual(mapping.tool_name("内置 httpx"), "HTTP 探测（内置）")
        self.assertEqual(mapping.RECON_TYPE_BY_TOOL["内置 httpx"], "HTTP 探测")

    def test_ipsweep_tool_name_and_finding_type(self) -> None:
        self.assertEqual(mapping.tool_name("内置 ipsweep"), "IP 存活探测（内置）")
        self.assertEqual(mapping.RECON_TYPE_BY_TOOL["内置 ipsweep"], "IP")
        self.assertEqual(mapping.finding_type("host"), "IP")

    def test_fingerprint_tool_name_and_finding_type(self) -> None:
        self.assertEqual(mapping.tool_name("内置 fingerprint"), "指纹识别（内置）")
        self.assertEqual(mapping.RECON_TYPE_BY_TOOL["内置 fingerprint"], "指纹识别")
        self.assertEqual(mapping.finding_type("fingerprint"), "指纹")

    def test_dirscan_tool_name_and_finding_type(self) -> None:
        self.assertEqual(mapping.tool_name("内置 dirscan"), "内容发现（内置）")
        self.assertEqual(mapping.RECON_TYPE_BY_TOOL["内置 dirscan"], "内容发现")
        self.assertEqual(mapping.finding_type("dir"), "目录")

    def test_all_seven_recon_capabilities_enabled(self) -> None:
        """七种探测能力全部登记实现后，规格里应全部 enabled=True。"""
        from app.infrastructure.providers.specs.recon import CAPABILITIES

        self.assertTrue(all(c["enabled"] for c in CAPABILITIES),
                        f"仍有未解锁的能力: {[c['name'] for c in CAPABILITIES if not c['enabled']]}")

    def test_dnsx_tool_name_and_recon_type(self) -> None:
        self.assertEqual(mapping.tool_name("内置 dnsx"), "DNS 记录解析（内置）")
        self.assertEqual(mapping.RECON_TYPE_BY_TOOL["内置 dnsx"], "DNS")
        # 工具登记表批次起表单可提供的能力与 RECON_TYPES 的定稿能力名一致
        from app.infrastructure.providers.specs.recon import RECON_TYPES

        self.assertIn(mapping.RECON_TYPE_BY_TOOL["内置 dnsx"], RECON_TYPES)


class TestReverseMap(unittest.TestCase):
    def test_project_status_reverse_is_one_to_one(self) -> None:
        self.assertEqual(mapping.BACKEND_PROJECT_STATUS["进行中"], "active")

    def test_task_status_has_no_reverse_map(self) -> None:
        """任务状态**故意**没有反向表。

        界面上的「等待中」对应后台三个状态，反着查只能随便挑一个，
        会把"筛等待中"悄悄变成"筛 pending"，少给一半数据。
        """
        self.assertFalse(hasattr(mapping, "BACKEND_TASK_STATUS"))

    def test_vuln_reverse_maps_are_one_to_one(self) -> None:
        """漏洞的严重程度与状态都是一对一，反向表用于提交表单时换码。"""
        self.assertEqual(mapping.BACKEND_VULN_SEVERITY["高危"], "high")
        self.assertEqual(mapping.BACKEND_VULN_STATUS["新发现"], "discovered")
        self.assertEqual(len(mapping.BACKEND_VULN_STATUS), len(mapping.VULN_STATUS))


class TestFindingTypePairing(unittest.TestCase):
    """发现类型的两处声明必须成对（2026-10-08 证书批）。

    背景：发现结果页的「类型」下拉（`specs/recon.RESULT_TYPES`）与翻译表
    （`mapping.FINDING_TYPE`）是**同一件事的两处声明**，少一边就出事 ——
    下拉里有、翻译表里没有 → 那行显示英文代号；翻译表里有、下拉里没有 →
    那个类型永远筛不出来。

    2026-09-21 就是因为"核心没有任何一条路径产出证书"，把「证书」从下拉里删了
    （留着 = 一个选了必然为空的假选项）；2026-10-08 补上采集后加回来。
    下面第二条断言正是防它再退化成假选项。
    """

    def test_dropdown_and_translation_are_the_same_set(self) -> None:
        from app.infrastructure.providers.specs.recon import RESULT_TYPES

        self.assertEqual(
            set(mapping.FINDING_TYPE.values()), set(RESULT_TYPES),
            "「类型」下拉的选项与翻译表的显示名必须是同一套（少一边就有假选项）",
        )

    def test_new_finding_options_have_real_producers_in_core(self) -> None:
        """下拉里的每一项都必须**真有产出路径** —— 扫核心源码逐个确认。

        这条挡的正是当初删「证书」的那个理由：**选项在、能力无**（点了必然筛不出结果）。
        判据：核心的发现类型常量必须在**非测试**的执行器源码里被引用 ——
        **把整段产出逻辑删掉就会红**。
        ⚠️ 如实划界：它只能证明"执行器里确实有这条产出路径"，**不能**证明
        "每次跑都真的产出"（那是运行期的事）—— 后半句由核心单测
        （`TestHttpProbeRecordsCertificateFromHandshake` / 服务识别那组）
        真起本地服务钉住。两条是**互补**的，别删任何一条。
        """
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]  # tests/unit/x.py → 仓库根
        sources = {
            p.name: p.read_text(encoding="utf-8")
            for p in (root / "core/internal/executor").glob("*.go")
            if not p.name.endswith("_test.go")
        }
        #: 显示名 → 核心的发现类型常量（2026-10-08 两批新增的这两类）
        cases = {
            "证书": "storage.FindingTypeCertificate",
            "服务": "storage.FindingTypeService",
        }
        for label, symbol in cases.items():
            with self.subTest(finding=label):
                producers = sorted(n for n, src in sources.items() if symbol in src)
                self.assertTrue(
                    producers,
                    f"「{label}」在界面下拉里，但核心执行器没有任何产出路径"
                    f"（找不到 {symbol}）—— 那是个假选项",
                )


if __name__ == "__main__":
    unittest.main()
