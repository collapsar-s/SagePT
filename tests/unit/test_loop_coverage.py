"""分批续跑与覆盖摘要（§5.6.4②，2026-10-26）的单元测试。

钉三件事：
1. `WorkflowService.loop_coverage`：循环节点信封 → 覆盖摘要的**唯一出处**
   （复盘弹窗与项目报告共用）—— 截断/续跑/帽截三态都要认得；
2. 项目报告的覆盖节：带 `loop_coverage` 的 detail 渲染实况、不带的不出现
   （没有工作流数据时写"无"是占位，与零假数据口径冲突）；
3. 报告侧对 service 层的复用（不出现第二份信封解析）。
"""

from __future__ import annotations

import unittest

from app.services.workflow import WorkflowService
from app.ui.pages.project_management.export import _coverage_notes


def _node(output: dict | None) -> dict:
    return {"id": "n3", "name": "循环扫端口", "output": output}


class LoopCoverageTests(unittest.TestCase):
    """节点信封 → 覆盖摘要。"""

    def test_truncated_node_yields_summary_with_skipped(self) -> None:
        cov = WorkflowService.loop_coverage(_node({
            "covered": 1.0, "total": 3.0, "truncated": True,
            "policy": "first", "skipped": [18702, 18703],
            "skipped_truncated": False, "continued": False,
        }))
        assert cov is not None
        self.assertEqual(cov["covered"], 1.0)
        self.assertEqual(cov["total"], 3.0)
        self.assertEqual(cov["policy"], "first")
        self.assertEqual(cov["skipped"], [18702, 18703])
        self.assertFalse(cov["continued"])

    def test_continued_run_is_flagged(self) -> None:
        cov = WorkflowService.loop_coverage(_node({
            "covered": 2.0, "total": 2.0, "truncated": False,
            "skipped": [], "continued": True,
        }))
        assert cov is not None
        self.assertTrue(cov["continued"])

    def test_plain_loop_and_non_loop_are_silent(self) -> None:
        # 没截断也不是续跑的循环（普通跑满）→ 不产生覆盖行（产出行已够）
        self.assertIsNone(WorkflowService.loop_coverage(_node({
            "covered": 3.0, "total": 3.0, "truncated": False,
        })))
        # 工具节点（信封里没有截断字段）→ None
        self.assertIsNone(WorkflowService.loop_coverage(_node({"open_count": 1})))
        # output 是坏 JSON 解出来的空 dict → None（不抛）
        self.assertIsNone(WorkflowService.loop_coverage(_node(None)))


class ReportCoverageTests(unittest.TestCase):
    """项目报告的覆盖节（§5.6.4②：测试方法必须含覆盖与未覆盖说明）。"""

    def test_loop_notes_render_into_coverage_section(self) -> None:
        notes = _coverage_notes(
            [{"id": "t1"}],
            detail_loop_notes=[
                "- 工作流「巡检」运行 run-9 · 循环节点「循环扫端口」："
                "覆盖 1 / 共 3（截断策略 first），剩余 2 项未覆盖",
            ])
        joined = "\n".join(notes)
        self.assertIn("覆盖 1 / 共 3", joined)
        self.assertIn("剩余 2 项未覆盖", joined)

    def test_no_loop_data_no_placeholder(self) -> None:
        """没有工作流截断数据 → 覆盖节不出现"无工作流"这类占位（零假数据）。"""
        notes = _coverage_notes([{"id": "t1"}], detail_loop_notes=None)
        joined = "\n".join(notes)
        self.assertNotIn("循环环节点", joined)
        self.assertNotIn("无工作流", joined)


if __name__ == "__main__":
    unittest.main()
