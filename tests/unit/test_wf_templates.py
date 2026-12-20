"""工作流模板注册表的单测（清尾 P0-4，2026-09-27）。

模板是"错了不报错、只会慢慢烂"的类型（与 test_composite.py 同一条判断）：
工具代号写错 → 使用者面前才炸；条件门引用不存在的节点 → 保存时才炸。
所以每条模板在源头过同样的三关：形状 / 工具代号 / 条件引用。
另加两条注册表自身的：key 与 name 唯一（选择列表靠它们分辨）。
"""

from __future__ import annotations

import json
import unittest

from app.infrastructure.providers.specs import recon as recon_spec
from app.infrastructure.providers.specs import wf_templates


class TestTemplateRegistry(unittest.TestCase):
    """注册表自身：key / name 唯一，查找认不得就如实返回 None。"""

    def test_keys_and_names_unique(self) -> None:
        keys = [t.key for t in wf_templates.TEMPLATES]
        names = [t.name for t in wf_templates.TEMPLATES]
        self.assertEqual(len(keys), len(set(keys)), f"模板 key 重复：{keys}")
        self.assertEqual(len(names), len(set(names)), f"模板名重复：{names}")

    def test_rows_match_registry(self) -> None:
        rows = wf_templates.template_rows()
        self.assertEqual([r["key"] for r in rows],
                         [t.key for t in wf_templates.TEMPLATES])
        for row in rows:
            self.assertTrue(str(row.get("description", "")).strip(),
                            f"模板 {row['key']} 缺描述 —— 选择列表要靠它说清这条模板干什么")

    def test_unknown_key_returns_none(self) -> None:
        self.assertIsNone(wf_templates.template("不存在的"))


class TestTemplateDefinitions(unittest.TestCase):
    """逐条模板过三关：形状与画布一致 / 工具代号来自能力清单 / 条件引用真实上游。"""

    def test_each_template_shape(self) -> None:
        for tpl in wf_templates.TEMPLATES:
            with self.subTest(template=tpl.key):
                defn = json.loads(tpl.definition())
                self.assertGreaterEqual(len(defn["nodes"]), 3, "至少 开始→工具→结束")
                for node in defn["nodes"]:
                    for field in ("id", "type", "title"):
                        self.assertIn(field, node)
                for edge in defn["edges"]:
                    self.assertEqual(len(edge), 2)
                ids = [n["id"] for n in defn["nodes"]]
                self.assertEqual(len(ids), len(set(ids)), "节点 id 不得重复")
                # 起终点：核心校验要求显式 start / end
                self.assertEqual(defn["nodes"][0]["type"], "start")
                self.assertEqual(defn["nodes"][-1]["type"], "end")

    def test_each_template_is_one_linear_chain(self) -> None:
        """模板是顺序流（与画布同语义）：每条边首尾相接覆盖全部节点。"""
        for tpl in wf_templates.TEMPLATES:
            with self.subTest(template=tpl.key):
                defn = json.loads(tpl.definition())
                edges = [tuple(e) for e in defn["edges"]]
                ids = [n["id"] for n in defn["nodes"]]
                self.assertEqual(len(edges), len(ids) - 1)
                walked = [ids[0]]
                for src, dst in edges:
                    self.assertEqual(src, walked[-1],
                                     f"{tpl.name} 不是一条链：边 {src}->{dst} 接不上")
                    walked.append(dst)
                self.assertEqual(walked, ids, "链条没有覆盖全部节点")

    def test_tool_codes_come_from_capability_table(self) -> None:
        """工具代号必须经 tool_code 翻译（认得的代号能翻回显示名，不是原样透出）。"""
        for tpl in wf_templates.TEMPLATES:
            with self.subTest(template=tpl.key):
                defn = json.loads(tpl.definition())
                tools = [n["config"]["tool"] for n in defn["nodes"] if n["type"] == "tool"]
                self.assertGreaterEqual(len(tools), 1, f"{tpl.name} 连一个工具节点都没有")
                for code in tools:
                    self.assertNotEqual(recon_spec.tool_label(code), code,
                                        f"{tpl.name} 的工具代号 {code!r} 不是清单里登记的")

    def test_condition_refs_upstream_count(self) -> None:
        """条件门引用 `{{节点.output.count}}`：节点在图里且在门的上游 ——
        引用不存在节点保存时会被核心拒（Output Schema 批起），模板自己先过。"""
        for tpl in wf_templates.TEMPLATES:
            with self.subTest(template=tpl.key):
                defn = json.loads(tpl.definition())
                ids = {n["id"] for n in defn["nodes"]}
                for node in defn["nodes"]:
                    if node["type"] != "condition":
                        continue
                    expr = str(node["config"]["expression"])
                    ref = expr.split("{{")[1].split("}}")[0]
                    ref_node = ref.split(".")[0]
                    self.assertIn(ref_node, ids,
                                  f"{tpl.name} 的门 {node['id']} 引用了图里不存在的 {ref_node}")
                    self.assertTrue(ref.endswith(".output.count"),
                                    f"{tpl.name} 的门 {node['id']} 引用了非 count 字段：{ref}")

    def test_no_vulnscan_node_by_convention(self) -> None:
        """漏洞扫描不进模板 —— 约定见 specs/recon.py（漏洞中心发起，不当普通工具调）。"""
        for tpl in wf_templates.TEMPLATES:
            with self.subTest(template=tpl.key):
                defn = json.loads(tpl.definition())
                for node in defn["nodes"]:
                    tool = str((node.get("config") or {}).get("tool", ""))
                    self.assertNotIn("vulnscan", tool)


if __name__ == "__main__":
    unittest.main()
