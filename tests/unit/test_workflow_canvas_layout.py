"""AI 草稿的分层布局（`canvas.auto_layout_positions`）与说明切行（`dialogs._note_rows`）。

背景（2026-10-11~12 真机反馈）：AI 只给图不给坐标 —— 分岔图的"否"边曾从中间
节点身上碾过去（→ 分层布局）；横排的链条又太长、要滚动一屏（→ 方向按形状定：
链条竖排一屏放下，分岔图横排错行）；列距按**节点真实宽度**收紧。这两个都是
**纯函数**，这里不碰任何控件。

跑法：`.venv/bin/python -m unittest discover -s tests/unit -t .`
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.ui.pages.workflow.canvas import auto_layout_positions  # noqa: E402
from app.ui.pages.workflow.dialogs import _note_rows  # noqa: E402


def _nodes(*ids: str) -> list[dict]:
    return [{"id": i, "type": "tool", "title": i} for i in ids]


def _edges(*pairs: tuple[str, str]) -> list[dict]:
    return [{"from": a, "to": b} for a, b in pairs]


class AutoLayoutTest(unittest.TestCase):
    """分层布局：链条竖排一列、分岔图横排错行、列距随真实宽度收紧。"""

    def test_chain_lays_out_in_one_column_going_down(self) -> None:
        """纯链条（无分岔）：竖排一列 —— x 恒定、y 逐级增大。
        典型 5~7 节点一屏放得下，不用左右滚动（2026-10-12 真机反馈）。"""
        nodes = _nodes("a", "b", "c")
        edges = _edges(("a", "b"), ("b", "c"))
        auto_layout_positions(nodes, edges, widths={"a": 130, "b": 180, "c": 150})
        pos = {n["id"]: n["position"] for n in nodes}
        self.assertEqual(pos["a"]["x"], pos["b"]["x"], "链条同列")
        self.assertEqual(pos["b"]["x"], pos["c"]["x"])
        self.assertLess(pos["a"]["y"], pos["b"]["y"])
        self.assertLess(pos["b"]["y"], pos["c"]["y"])

    def test_branch_join_is_horizontal_with_staggered_join(self) -> None:
        """有分岔 → 横排：列 = 深度；跨列汇入（否→汇聚）下错 2 行，
        "否"边从两列之间的通道绕行，不从中间节点身上碾过去。"""
        nodes = _nodes("start", "scan", "cond", "dir", "end")
        edges = _edges(("start", "scan"), ("scan", "cond"), ("cond", "dir"),
                       ("cond", "end"), ("dir", "end"))
        auto_layout_positions(nodes, edges,
                              widths={"start": 130, "scan": 200, "cond": 180,
                                      "dir": 200, "end": 130})
        pos = {n["id"]: n["position"] for n in nodes}
        self.assertGreater(pos["dir"]["x"], pos["cond"]["x"], "是支在下一列")
        self.assertGreater(pos["end"]["x"], pos["dir"]["x"], "汇聚点在最右列")
        self.assertGreater(pos["end"]["y"], pos["dir"]["y"],
                           "跨列汇入必须下错行，否则碾过中间节点")
        self.assertEqual(pos["scan"]["y"], pos["cond"]["y"])

    def test_column_pitch_follows_real_widths_not_a_fixed_step(self) -> None:
        """列距 = 每列最宽节点 + 通道，不再一律 364 —— 短标题节点不拖空白
        （2026-10-12 真机反馈"节点之间隔太多"）。"""
        nodes = _nodes("a", "b1", "b2")
        auto_layout_positions(nodes, _edges(("a", "b1"), ("a", "b2")),
                              widths={"a": 130, "b1": 180, "b2": 160})
        pos = {n["id"]: n["position"] for n in nodes}
        gap = pos["b1"]["x"] - pos["a"]["x"] - 130  # 减去 a 的宽 = 通道
        self.assertEqual(gap, 48, "通道就是 48，不按最宽节点一刀切")

    def test_parallel_branches_share_a_column_without_overlap(self) -> None:
        """同深度的两个分岔同列，自上而下装箱，不许叠在同一个点上。"""
        nodes = _nodes("a", "b", "c1", "c2")
        edges = _edges(("a", "b"), ("b", "c1"), ("b", "c2"))
        auto_layout_positions(nodes, edges,
                              widths={"a": 130, "b": 180, "c1": 200, "c2": 160})
        pos = {n["id"]: n["position"] for n in nodes}
        self.assertEqual(pos["c1"]["x"], pos["c2"]["x"], "同深度同列")
        self.assertNotEqual(pos["c1"]["y"], pos["c2"]["y"], "同列不许重叠")

    def test_cycle_graph_bails_out_without_touching_positions(self) -> None:
        """环图（正常被校验挡住，防御性兜底）：不收敛就什么都不写。"""
        nodes = _nodes("a", "b")
        edges = _edges(("a", "b"), ("b", "a"))
        auto_layout_positions(nodes, edges)
        for n in nodes:
            self.assertNotIn("position", n, "不收敛不许写坐标")

    def test_widthless_fallback_still_separates_nodes(self) -> None:
        """没量到宽度（widths 缺席）也能排：用估算宽兜底，不许两点重叠。"""
        nodes = _nodes("a", "b", "c")
        auto_layout_positions(nodes, _edges(("a", "b"), ("b", "c")))
        pos = {n["id"]: n["position"] for n in nodes}
        pts = {(p["x"], p["y"]) for p in pos.values()}
        self.assertEqual(len(pts), 3)


class NoteRowsTest(unittest.TestCase):
    """AI 说明按序号切行；切不动整段原样（防误切的两道闸）。"""

    def test_numbered_notes_split_into_rows(self) -> None:
        notes = ("假设：1) 启动时输入里有 target 字段，端口扫描与目录扫描都复用它；"
                 "2) 端口扫描结果按 output.count 表示开放端口数量来引用；"
                 "3) ports 留空表示用默认端口集；"
                 "4) 目录扫描默认使用该工具内置的字典。")
        rows = _note_rows(notes)
        self.assertEqual(len(rows), 4, f"四条假设切四行，实际 {rows}")
        self.assertTrue(rows[0].startswith("假设：1)"), "孤立的引导词并入第一条")
        self.assertIn("4) 目录扫描", rows[3])

    def test_code_like_text_is_not_shredded(self) -> None:
        """"n2.output" 里的 2. / 端口串里的数字不许当序号。"""
        notes = ("把条件表达式改成 {{n2.output.open_ports}} 长度判断即可，"
                 "如需指定可写 80,443,8080 这类文本。")
        self.assertEqual(_note_rows(notes), [notes.strip()], "纯散文整段返回")

    def test_empty_notes_are_empty_rows(self) -> None:
        self.assertEqual(_note_rows(""), [])
        self.assertEqual(_note_rows("   "), [])

    def test_multiline_notes_split_on_lines_too(self) -> None:
        notes = "先扫端口\n有开放端口再扫目录\n结束后汇总"
        self.assertEqual(len(_note_rows(notes)), 3)


if __name__ == "__main__":
    unittest.main()
