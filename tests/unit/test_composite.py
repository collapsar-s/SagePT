"""综合探测预置流程 + 复制命名的单测（第四批）。

这两件事都是"错了不报错、只会慢慢烂"的类型：
模板里的工具代号写错 → 保存时才炸（或炸在使用者面前）；
副本重名 → 列表里两条同名，谁是谁说不清 —— 所以在源头钉住。

跑法（项目根目录）：`.venv/bin/python -m unittest discover -s tests/unit -q`
"""

from __future__ import annotations

import json
import unittest

from app.infrastructure.providers.specs import composite
from app.infrastructure.providers.specs import recon as recon_spec
from app.services.workflow import copy_name


class TestPresetDefinition(unittest.TestCase):
    """预置流程定义：与画布保存的定义**同一种形状**、引用的都存在。"""

    def setUp(self) -> None:
        self.defn = json.loads(composite.build_preset_definition())

    def test_shape_matches_canvas_definition(self) -> None:
        """节点必带 id/type/title；边是 [from, to] 二元组 —— 与画布保存的一致。"""
        for node in self.defn["nodes"]:
            self.assertIn("id", node)
            self.assertIn("type", node)
            self.assertIn("title", node)
        for edge in self.defn["edges"]:
            self.assertEqual(len(edge), 2)

    def test_linear_chain_covers_all_nodes(self) -> None:
        """5 节点 4 边连成一条链（预置流程是顺序流，与画布同语义）。"""
        self.assertEqual(len(self.defn["nodes"]), 5)
        self.assertEqual(len(self.defn["edges"]), 4)
        ids = [n["id"] for n in self.defn["nodes"]]
        for src, dst in self.defn["edges"]:
            self.assertIn(src, ids)
            self.assertIn(dst, ids)
        # 起点 = start、终点 = end（核心校验要求显式起终点）
        self.assertEqual(self.defn["nodes"][0]["type"], "start")
        self.assertEqual(self.defn["nodes"][-1]["type"], "end")

    def test_tool_codes_come_from_capability_table(self) -> None:
        """工具代号**必须**经 `tool_code` 翻译（不手写）——手写会在能力清单
        改代号那天静默失效。这里核对：定义里的代号确实是清单里登记的那个。"""
        tools = [n["config"]["tool"] for n in self.defn["nodes"]
                 if n["type"] == "tool"]
        self.assertEqual(len(tools), 2)
        for code in tools:
            # 认得的代号 → 能翻回显示名（不是原样透出）
            self.assertNotEqual(recon_spec.tool_label(code), code)

    def test_condition_refs_an_upstream_node(self) -> None:
        """条件门的引用 `{{wf_scan.output.count}}` 指向**图里真实存在的**上游 ——
        引用不存在节点在保存时就会被核心拒（Output Schema 批起），模板自己先过这关。"""
        gate = next(n for n in self.defn["nodes"] if n["type"] == "condition")
        expr = gate["config"]["expression"]
        self.assertIn("wf_scan.output.count", expr)
        ids = {n["id"] for n in self.defn["nodes"]}
        self.assertIn("wf_scan", ids)

    def test_no_vulnscan_node_by_convention(self) -> None:
        """漏洞扫描**不在**预置流程里（沿用 specs/recon.py 的既有约定：
        vulnscan 由漏洞中心发起，不进工作流工具下拉）。这条钉住"别顺手加回去"。"""
        tools = [n["config"].get("tool", "") for n in self.defn["nodes"]
                 if n["type"] == "tool"]
        self.assertNotIn("内置 vulnscan", tools)


class TestCopyName(unittest.TestCase):
    """副本命名：不与现有工作流重名（核心没有重名校验，源头负责唯一）。"""

    def test_first_copy_gets_plain_suffix(self) -> None:
        self.assertEqual(copy_name("内网巡检", set()), "内网巡检 · 副本")

    def test_second_copy_gets_number(self) -> None:
        self.assertEqual(
            copy_name("内网巡检", {"内网巡检 · 副本"}), "内网巡检 · 副本 2")

    def test_skips_existing_numbers(self) -> None:
        self.assertEqual(
            copy_name("内网巡检", {"内网巡检 · 副本", "内网巡检 · 副本 2"}),
            "内网巡检 · 副本 3")


if __name__ == "__main__":
    unittest.main()
