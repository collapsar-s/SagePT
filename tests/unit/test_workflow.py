"""工作流第一批的单测：翻译表、节点配置构造、画布 → 定义的拼装。

## 为什么这三件事要单独钉住

它们都是**静默失效**的高发区：翻错了不报错、字段少一个不报错、拼出来的边不对
也不报错 —— 只会在界面上表现为"状态一列全灰底""保存按钮点了没反应"。

跑法（项目根目录）：

    .venv/bin/python -m unittest discover -s tests/unit -q
"""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from app.infrastructure.providers.specs import recon as recon_spec
from app.infrastructure.providers.specs import workflows as workflow_spec
from app.infrastructure.rpc import mapping
from app.services.workflow import build_definition


class TestWorkflowMappings(unittest.TestCase):
    """落库代号 ↔ 界面显示名：两个方向必须严丝合缝。"""

    def test_status_round_trip(self) -> None:
        self.assertEqual(mapping.workflow_status("draft"), "草稿")
        self.assertEqual(mapping.workflow_status("enabled"), "已启用")
        self.assertEqual(mapping.workflow_status("disabled"), "已停用")
        for code, name in mapping.WORKFLOW_STATUS.items():
            self.assertEqual(mapping.BACKEND_WORKFLOW_STATUS[name], code)

    def test_run_status_round_trip(self) -> None:
        self.assertEqual(mapping.workflow_run_status("pending"), "等待中")
        self.assertEqual(mapping.workflow_run_status("succeeded"), "已完成")
        for code, name in mapping.WORKFLOW_RUN_STATUS.items():
            self.assertEqual(mapping.BACKEND_WORKFLOW_RUN_STATUS[name], code)

    def test_node_status_round_trip(self) -> None:
        """节点状态（第二批）：执行记录详情里的逐节点徽标要用它。"""
        self.assertEqual(mapping.workflow_node_status("skipped"), "已跳过")
        self.assertEqual(mapping.workflow_node_status("succeeded"), "已完成")
        # 认不得的原样透出（不编一个中文名）
        self.assertEqual(mapping.workflow_node_status("weird"), "weird")

    def test_node_status_covers_every_tone_key(self) -> None:
        """节点状态的翻译表必须与色调表同集合 —— 否则那种状态永远灰底。

        ⚠️ 与运行状态是**两套**：节点多一个「已跳过」、少一个「已取消」。
        把两套混用会出现"已取消的节点查不到色调"（静默灰底）。
        """
        self.assertEqual(set(mapping.WORKFLOW_NODE_STATUS.values()),
                         set(workflow_spec.NODE_STATUS_TONE))
        self.assertNotEqual(set(mapping.WORKFLOW_NODE_STATUS.values()),
                            set(mapping.WORKFLOW_RUN_STATUS.values()))

    def test_workflow_event_names_are_translated(self) -> None:
        """工作流事件（含 AI 草稿保存）的词都要在 EVENT_NAME 里。

        验收脚本里还有一条**全量**守卫（扫 core 里所有事件类型逐个查表），
        这里钉的是工作流事件确实收录了 —— 包内单测跑得快，能早一步发现。
        """
        for name in ("workflow_started", "workflow_node_settled",
                     "workflow_finished", "workflow_failed",
                     "workflow_changed"):
            self.assertIn(name, mapping.EVENT_NAME)
            self.assertNotEqual(mapping.event_name(name), name)

    def test_trigger_round_trip(self) -> None:
        for code, name in mapping.WORKFLOW_TRIGGER.items():
            self.assertEqual(mapping.BACKEND_WORKFLOW_TRIGGER[name], code)

    def test_unknown_values_pass_through(self) -> None:
        """不认识的取值**原样透出**，不猜（与其它映射同一原则）。"""
        self.assertEqual(mapping.workflow_status("weird"), "weird")
        self.assertEqual(mapping.workflow_trigger("weird"), "weird")

    def test_status_translation_covers_every_tone_key(self) -> None:
        """⚠️ 这条是防"静默灰底"的：界面按**中文显示名**查色调表。

        翻译表少一个取值 → 那种状态在列表里永远是灰底、且不报错。
        所以两边必须是同一个集合。
        """
        self.assertEqual(set(mapping.WORKFLOW_STATUS.values()),
                         set(workflow_spec.WORKFLOW_STATUS_TONE))
        self.assertEqual(set(mapping.WORKFLOW_RUN_STATUS.values()),
                         set(workflow_spec.RUN_STATUS_TONE))

    def test_status_options_match_tone_table(self) -> None:
        """列表页状态筛选用 `WORKFLOW_STATUSES`，它必须与色调表同集合。

        此前筛选下拉少了「草稿」—— 而新建出来的工作流**就是草稿态**：
        刚建完一筛"已启用"发现什么都没有，会以为保存失败了。
        """
        self.assertEqual(set(workflow_spec.WORKFLOW_STATUSES),
                         set(workflow_spec.WORKFLOW_STATUS_TONE))


class TestWorkflowEventRefresh(unittest.TestCase):
    def test_core_event_refreshes_list_but_not_canvas(self) -> None:
        """`workflow_changed` 到达时列表重取；设计器不重建，避免抹掉未保存改动。"""
        from app.ui.pages.workflow import page as workflow_page_module

        calls: list[str] = []
        list_like = SimpleNamespace(refresh=lambda: calls.append("refresh"))
        page = SimpleNamespace(
            stack=SimpleNamespace(currentWidget=lambda: list_like),
            design_view=object(),
        )
        workflow_page_module.WorkflowPage.on_core_events(page)
        self.assertEqual(calls, ["refresh"])

        calls.clear()
        page.design_view = list_like
        workflow_page_module.WorkflowPage.on_core_events(page)
        self.assertEqual(calls, [])


class TestTriggerSpec(unittest.TestCase):
    def test_triggers_are_the_design_four_values(self) -> None:
        """触发方式以**设计方案 §7.3.5 的 4 值**为准（2026-09-22 裁定）。

        此前有三份不一致的清单（设计 4 / 规格 5 / 执行记录页又一份 4），
        这里钉住"规格与落库代号一一对应"，防它再长出一份。
        """
        self.assertEqual(len(workflow_spec.TRIGGERS), 4)
        self.assertEqual(set(workflow_spec.TRIGGERS),
                         set(mapping.BACKEND_WORKFLOW_TRIGGER))
        # 「任务触发 / 项目触发」已按裁定合并成「事件触发」，不许回流
        self.assertNotIn("任务触发", workflow_spec.TRIGGERS)
        self.assertNotIn("项目触发", workflow_spec.TRIGGERS)


class TestToolVocabulary(unittest.TestCase):
    def test_label_and_code_round_trip(self) -> None:
        for label in recon_spec.tool_options():
            code = recon_spec.tool_code(label)
            self.assertTrue(code, f"能力「{label}」没有对应的工具代号")
            self.assertEqual(recon_spec.tool_label(code), label)

    def test_unknown_is_not_guessed(self) -> None:
        self.assertEqual(recon_spec.tool_code("不存在的工具"), "")
        self.assertEqual(recon_spec.tool_label("不存在代号"), "不存在代号")


class TestNodeProps(unittest.TestCase):
    def test_condition_has_syntax_hint_below_expression(self) -> None:
        """条件表达式下方要带只读用法提示（kind="note" 分节结构）。

        提示与引擎真规则一一对着写：运算符集、引用白名单的抄法、
        类型规则、例子、连线语义 —— 少了任何一块，使用者就得翻文档或试错。
        """
        props = workflow_spec.node_props("condition", title="条件判断")
        note = next((p for p in props if p.get("kind") == "note"), None)
        self.assertIsNotNone(note, "条件节点应带 note 提示")
        self.assertEqual(note["label"], "使用说明")
        self.assertEqual(note["section"], "notes")
        titles = [sec["title"] for sec in note["sections"]]
        for need in ("运算符", "引用", "类型", "例子", "连线"):
            self.assertIn(need, titles, need)
        by_title = {sec["title"]: sec for sec in note["sections"]}
        self.assertIn("{{previous.output.count}} > 0",
                      by_title["例子"]["code"])
        joined = " ".join(" ".join(sec["lines"]) for sec in note["sections"])
        for needle in ("照下方「可引用的产出字段」抄", "「是」「否」", "跳过"):
            self.assertIn(needle, joined, needle)
        # 提示出现在表达式字段的**后面**（阅读顺序：先输入框后提示）
        keys = [p["key"] for p in props]
        self.assertLess(keys.index("expression"), keys.index("usage"))

    def test_every_implemented_type_has_usage_note(self) -> None:
        """每个能用的节点类型都带一份用法提示（2026-10-11 所有者要求）。

        分节结构完整性：每节有标题；说明行与示例行至少有一样
        （只有标题没有内容的空节是占位假话）。
        """
        for typ in workflow_spec.IMPLEMENTED_NODE_TYPES:
            props = workflow_spec.node_props(typ, title="x")
            note = next((p for p in props if p.get("kind") == "note"), None)
            self.assertIsNotNone(note, f"{typ} 应带用法提示")
            self.assertTrue(note["sections"], f"{typ} 的提示不应是空的")
            for sec in note["sections"]:
                self.assertTrue(sec.get("title"), f"{typ} 有无标题的小节")
                self.assertTrue(sec.get("lines") or sec.get("code"),
                                f"{typ} 的「{sec.get('title')}」节是空的")

    def test_condition_has_expression_field(self) -> None:
        """新建的条件节点**必须**带 expression 字段（专用条件编辑器）。

        少了它：界面上没地方填 → 保存必然被拒 → 使用者无从下手
        （本批实测踩到过：探针里新加的条件节点就填不了表达式）。
        """
        props = workflow_spec.node_props("condition", title="条件判断")
        prop = next(p for p in props if p["key"] == "expression")
        self.assertEqual(prop["kind"], "condition")
        self.assertTrue(prop["required"])
        self.assertTrue(prop["insert_refs"])

    def test_tool_has_resource_picker(self) -> None:
        props = workflow_spec.node_props("tool", title="工具")
        tool_prop = next(p for p in props if p["label"] == "工具")
        self.assertEqual(tool_prop["key"], "tool")
        self.assertEqual(tool_prop["kind"], "resource")
        self.assertEqual(tool_prop["value"], "")
        values = {item["value"] for item in tool_prop["options"]}
        self.assertIn("内置 portscan", values)
        self.assertFalse(tool_prop["unavailable"])

    def test_unknown_saved_tool_stays_unavailable_and_preserved(self) -> None:
        """存的工具不在能力清单里时保留原值、标不可用，绝不自动替换。

        """
        props = workflow_spec.node_props(
            "tool", title="工具", config={"tool": "某个老工具"})
        tool_prop = next(p for p in props if p["label"] == "工具")
        self.assertTrue(tool_prop["unavailable"])
        self.assertEqual(tool_prop["value"], "某个老工具")
        unavailable = [o for o in tool_prop["options"] if o["value"] == "某个老工具"]
        self.assertEqual(len(unavailable), 1)
        self.assertTrue(unavailable[0]["unavailable"])

    def test_tool_has_target_and_ports_fields(self) -> None:
        """工具节点要有「目标」「端口」两项（第二批：给"换目标反复跑"用）。

        少了它们：目标只能靠运行时填，而"节点里写死目标"这种正常用法就表达不出来。
        """
        props = workflow_spec.node_props("tool", title="工具")
        labels = [p["label"] for p in props]
        self.assertIn("目标", labels)
        self.assertIn("端口", labels)

    def test_transform_has_expression_and_key_fields(self) -> None:
        props = workflow_spec.node_props("transform", title="数据转换")
        by_key = {p["key"]: p for p in props}
        self.assertEqual(by_key["expression"]["kind"], "transform")
        self.assertTrue(by_key["expression"]["insert_refs"])
        self.assertEqual(by_key["key"]["kind"], "text")

    def test_retired_types_get_no_config_fields(self) -> None:
        """已裁定的两类（agent / notify）**不再列进节点库**，且**不给配置字段**。

        2026-10-12 所有者裁定：这两个功能都不做 → 节点库不再列出它们
        （此前是"灰显、仍列出"，见 §二.70 沿革）。但 `node_props` 的**兜底**要一直在：
        认不得的类型一律只给「节点名称」—— 它是"不编能力"的落点，将来加新类型时
        走的也是同一道闸（`is_node_implemented()` 同一条纪律）。
        """
        for typ in ("agent", "notify"):
            props = workflow_spec.node_props(typ, title="x")
            self.assertEqual([p["label"] for p in props], ["节点名称"], typ)
            self.assertNotIn(typ, workflow_spec.NODE_TYPES, typ)
            self.assertNotIn(typ, workflow_spec.IMPLEMENTED_NODE_TYPES, typ)

    def test_node_library_lists_exactly_the_runnable_types(self) -> None:
        """节点库"列什么"与"能不能跑"两张表**必须一致**（2026-10-12 起）。

        ⚠️ 这两张表**故意分开**（`NODE_TYPES` 管列什么、`IMPLEMENTED_NODE_TYPES` 管能不能跑），
        所以有一条"它们恰好等长"的不变量要钉住：一旦不等，说明节点库里又出现了
        "看得见摸不着"的灰项 —— 那正是 2026-10-05 修掉、2026-10-12 更进一步删掉的假入口。
        将来真开放某一类时，这条会红：提醒你**同改三处**（Go 的 `ImplementedNodeTypes`
        + 本清单 + `node_props()`），而不是只改一处。
        """
        listed = [t for _group, types in workflow_spec.NODE_CATEGORIES for t in types]
        self.assertEqual(sorted(listed), sorted(workflow_spec.NODE_TYPES))
        self.assertEqual(sorted(listed), sorted(workflow_spec.IMPLEMENTED_NODE_TYPES))

    def test_skill_has_select_with_codes_and_target(self) -> None:
        """技能节点选择器保存稳定 id；已删除/停用的技能保留原值并标不可用。"""
        choices = [
            {"value": "sk-1", "label": "端口探测", "description": "绑定能力：端口",
             "available": True},
            {"value": "sk-2", "label": "子域名收集", "description": "绑定能力：子域名",
             "available": True},
        ]
        props = workflow_spec.node_props(
            "skill", title="技能", config={"skill": "sk-1"},
            available_skills=choices)
        skill_prop = next(p for p in props if p["label"] == "技能")
        self.assertEqual(skill_prop["kind"], "resource")
        self.assertEqual(skill_prop["value"], "sk-1")
        self.assertFalse(skill_prop["unavailable"])
        self.assertEqual({o["value"] for o in skill_prop["options"]}, {"sk-1", "sk-2"})
        labels = [p["label"] for p in props]
        self.assertIn("目标", labels)
        self.assertIn("端口", labels)
        props_gone = workflow_spec.node_props(
            "skill", title="技能", config={"skill": "sk-gone"},
            available_skills=choices)
        gone_prop = next(p for p in props_gone if p["label"] == "技能")
        self.assertTrue(gone_prop["unavailable"])
        self.assertEqual(gone_prop["value"], "sk-gone")
        self.assertIn("sk-gone", {o["value"] for o in gone_prop["options"]})

    def test_implemented_mirror_contains_skill(self) -> None:
        """镜像清单要与核心同步：skill 进来了（跨语言守卫在 audit 里比对全表）。"""
        self.assertIn("skill", workflow_spec.IMPLEMENTED_NODE_TYPES)
        self.assertTrue(workflow_spec.is_node_implemented("skill"))

    def test_implemented_mirror_contains_loop(self) -> None:
        """镜像清单要与核心同步：loop 进来了（跨语言守卫在 audit 里比对全表）。"""
        self.assertIn("loop", workflow_spec.IMPLEMENTED_NODE_TYPES)
        self.assertTrue(workflow_spec.is_node_implemented("loop"))

    def test_loop_has_over_max_policy_tool_fields(self) -> None:
        """循环节点包含列表字段选择、可搜索工具、数字上限与截断策略。"""
        props = workflow_spec.node_props(
            "loop", title="循环",
            config={"over": "{{n1.output.ports}}", "max_iterations": 3,
                    "truncate_policy": "first", "tool": "内置 portscan"})
        by_key = {p["key"]: p for p in props}
        for need in ("over", "tool", "target", "ports", "max_iterations",
                     "truncate_policy"):
            self.assertIn(need, by_key)
        self.assertEqual(by_key["over"]["kind"], "field_ref")
        self.assertEqual(by_key["over"]["accept_types"], ["list"])
        self.assertEqual(by_key["max_iterations"]["kind"], "number")
        self.assertEqual(by_key["max_iterations"]["value"], 3)
        self.assertEqual(by_key["tool"]["kind"], "resource")
        self.assertEqual(by_key["tool"]["value"], "内置 portscan")
        self.assertEqual(by_key["truncate_policy"]["value"], "first")
        policy_codes = [o["value"] for o in by_key["truncate_policy"]["options"]]
        self.assertEqual(policy_codes, ["first", "sample"])

    def test_http_has_url_method_headers_body_fields(self) -> None:
        """HTTP 节点四项；方法用落库代号，请求头使用键值编辑器。"""
        props = workflow_spec.node_props("http", title="HTTP")
        by_key = {p["key"]: p for p in props}
        for need in ("url", "method", "headers", "body"):
            self.assertIn(need, by_key)
        method_prop = by_key["method"]
        self.assertEqual(
            [o["value"] for o in method_prop["options"]],
            workflow_spec.HTTP_METHODS,
        )
        self.assertIn(method_prop["value"], workflow_spec.HTTP_METHODS)
        self.assertEqual(by_key["headers"]["kind"], "kv_json")
        self.assertEqual(by_key["body"]["kind"], "multiline")


class TestBuildDefinition(unittest.TestCase):
    def test_chain_edges_follow_canvas_order(self) -> None:
        """画布是垂直顺序流：边按顺序连成一条链。"""
        nodes = [
            {"id": "a", "type": "start", "title": "开始", "props": [], "config": {}},
            {"id": "b", "type": "end", "title": "结束", "props": [], "config": {}},
        ]
        defn = json.loads(build_definition(nodes))
        self.assertEqual([n["id"] for n in defn["nodes"]], ["a", "b"])
        self.assertEqual(defn["edges"], [["a", "b"]])

    def test_explicit_edges_are_serialized_verbatim(self) -> None:
        """显式连线（真分支批②）原样落库：带「是 / 否」标注的边不能被链化拍平。"""
        nodes = [
            {"id": "a", "type": "start", "title": "开始", "props": [], "config": {}},
            {"id": "c", "type": "condition", "title": "判断", "props": [], "config": {}},
            {"id": "y", "type": "tool", "title": "是路", "props": [], "config": {}},
            {"id": "n", "type": "tool", "title": "否路", "props": [], "config": {}},
            {"id": "z", "type": "end", "title": "结束", "props": [], "config": {}},
        ]
        edges = [{"from": "a", "to": "c", "label": ""},
                 {"from": "c", "to": "y", "label": "是"},
                 {"from": "c", "to": "n", "label": "否"},
                 {"from": "y", "to": "z", "label": ""},
                 {"from": "n", "to": "z", "label": ""}]
        defn = json.loads(build_definition(nodes, edges))
        self.assertEqual(defn["edges"], [["a", "c"], ["c", "y", "是"],
                                         ["c", "n", "否"], ["y", "z"], ["n", "z"]])

    def test_explicit_edges_accept_tuple_form_and_corrupt_edges_pass_through(self) -> None:
        """元组形式的边照常收；读不懂的边**原样带出去**让核心校验拒绝 ——
        在这一层静默丢掉就是"拍平"的另一种重演。"""
        defn = json.loads(build_definition(
            [], edges=[("a", "b"), ["b", "c", "否"], "垃圾边"]))
        self.assertEqual(defn["edges"], [["a", "b"], ["b", "c", "否"], ["垃圾边"]])

    def test_node_position_is_written_back_but_old_nodes_stay_bare(self) -> None:
        """画布摆放坐标（自由画布批③）随节点回写；旧图（没有坐标）不写 ——
        空着 = 界面下次打开时自动排布，**不默认 (0,0)**（那是"真的摆在左上角"）。"""
        nodes = [
            {"id": "a", "type": "start", "title": "开始", "props": [], "config": {},
             "position": {"x": 40, "y": 26}},
            {"id": "b", "type": "end", "title": "结束", "props": [], "config": {}},
        ]
        defn = json.loads(build_definition(nodes))
        self.assertEqual(defn["nodes"][0]["position"], {"x": 40, "y": 26})
        self.assertNotIn("position", defn["nodes"][1])

    def test_node_width_rides_along_but_unset_stays_bare(self) -> None:
        """节点宽度（2026-10-12，拖右缘改宽）随节点回写 —— 定义 JSON 的正式
        字段（proto WorkflowNode.width），保存 / 导出全程带着走。
        没拖过的（0 / 缺席）不写 —— "没设过"与"宽 0"不许互相冒充，
        界面以缺席 = 按内容自适应宽。"""
        nodes = [
            {"id": "a", "type": "start", "title": "开始", "props": [], "config": {},
             "width": 320},
            {"id": "b", "type": "end", "title": "结束", "props": [], "config": {},
             "width": 0},
            {"id": "c", "type": "tool", "title": "工具", "props": [], "config": {}},
        ]
        defn = json.loads(build_definition(nodes))
        self.assertEqual(defn["nodes"][0]["width"], 320)
        self.assertNotIn("width", defn["nodes"][1], "宽 0 = 没拖过，不写键")
        self.assertNotIn("width", defn["nodes"][2])

    def test_props_translate_back_into_config(self) -> None:
        """界面形状 → 落库形状：按稳定 key 写回，label 不再参与映射。"""
        nodes = [{
            "id": "n1", "type": "tool", "title": "端口", "config": {},
            "props": [{"key": "title", "label": "节点名称", "kind": "text", "value": "扫一下"},
                      {"key": "tool", "label": "工具", "kind": "resource",
                       "value": "内置 portscan"}],
        }]
        defn = json.loads(build_definition(nodes))
        node = defn["nodes"][0]
        self.assertEqual(node["title"], "扫一下")
        self.assertEqual(node["config"]["tool"], "内置 portscan")

    def test_label_change_does_not_change_config_key(self) -> None:
        """中文 label 改名不影响写回：稳定 key 才是契约。"""
        nodes = [{
            "id": "n1", "type": "tool", "title": "工具",
            "config": {"tool": "内置 portscan"},
            "props": [{"key": "target", "label": "目标（新名字）", "value": "10.0.0.1"}],
        }]
        defn = json.loads(build_definition(nodes))
        self.assertEqual(defn["nodes"][0]["config"]["tool"], "内置 portscan")
        self.assertEqual(defn["nodes"][0]["config"]["target"], "10.0.0.1")
        self.assertNotIn("目标（新名字）", defn["nodes"][0]["config"])

    def test_skill_prop_translates_back_to_id(self) -> None:
        """技能值本身已是稳定 id，按 key 原样落库。"""
        nodes = [{
            "id": "n1", "type": "skill", "title": "技能", "config": {},
            "props": [{"key": "title", "value": "跑技能"},
                      {"key": "skill", "value": "sk-1"}],
        }]
        node = json.loads(build_definition(nodes))["nodes"][0]
        self.assertEqual(node["config"]["skill"], "sk-1")

    def test_unknown_skill_name_keeps_existing_config(self) -> None:
        """未知技能 id 保留在 props 里时，保存不会抹掉它。"""
        nodes = [{
            "id": "n1", "type": "skill", "title": "技能",
            "config": {"skill": "sk-keep"},
            "props": [{"key": "skill", "kind": "resource", "value": "sk-gone",
                       "unavailable": True}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["skill"], "sk-gone")

    def test_http_props_translate_back_into_config(self) -> None:
        """HTTP 节点四项照实写回 config（URL 必填是核心的事，这里只搬运）。"""
        nodes = [{
            "id": "n1", "type": "http", "title": "HTTP", "config": {},
            "props": [{"key": "url", "value": "http://127.0.0.1:9/api"},
                      {"key": "method", "value": "POST"},
                      {"key": "headers", "kind": "kv_json", "value": '{"X-Token": "abc"}'},
                      {"key": "body", "kind": "multiline", "value": '{"a":1}'}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["url"], "http://127.0.0.1:9/api")
        self.assertEqual(cfg["method"], "POST")
        self.assertEqual(cfg["headers"], '{"X-Token": "abc"}')
        self.assertEqual(cfg["body"], '{"a":1}')

    def test_loop_props_translate_back_into_config(self) -> None:
        """循环节点写回现有 config 键，值保持核心代号。"""
        nodes = [{
            "id": "n1", "type": "loop", "title": "循环", "config": {},
            "props": [{"key": "over", "kind": "field_ref", "value": "{{n1.output.ports}}"},
                      {"key": "max_iterations", "kind": "number", "value": 3},
                      {"key": "truncate_policy", "kind": "select", "value": "sample"},
                      {"key": "tool", "kind": "resource", "value": "内置 portscan"},
                      {"key": "target", "kind": "text", "value": "127.0.0.1"}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["over"], "{{n1.output.ports}}")
        self.assertEqual(cfg["max_iterations"], 3)
        self.assertEqual(cfg["truncate_policy"], "sample")
        self.assertEqual(cfg["tool"], "内置 portscan")
        self.assertEqual(cfg["target"], "127.0.0.1")

    def test_loop_max_iterations_non_numeric_stored_verbatim(self) -> None:
        """最大次数填了非数字：原样存（让核心报人话），这一层不装懂。"""
        nodes = [{
            "id": "n1", "type": "loop", "title": "循环", "config": {},
            "props": [{"key": "max_iterations", "kind": "number", "value": "好多个"}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["max_iterations"], "好多个")

    def test_loop_cleared_max_iterations_removes_key(self) -> None:
        nodes = [{
            "id": "n1", "type": "loop", "title": "循环",
            "config": {"max_iterations": 3},
            "props": [{"key": "max_iterations", "kind": "number", "value": None}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertNotIn("max_iterations", cfg)

    def test_unknown_config_keys_are_preserved(self) -> None:
        """本批不认识的配置项要原样带走（将来加参数时不会因为界面没字段就被丢）。"""
        nodes = [{"id": "n1", "type": "transform", "title": "转换",
                  "config": {"future_key": 42}, "props": []}]
        defn = json.loads(build_definition(nodes))
        self.assertEqual(defn["nodes"][0]["config"]["future_key"], 42)

    def test_target_and_ports_are_written_back(self) -> None:
        """「目标」「端口」要真的写回 config —— 否则界面上填了等于没填。"""
        nodes = [{
            "id": "n1", "type": "tool", "title": "工具", "config": {},
            "props": [
                {"key": "tool", "kind": "resource", "value": "内置 portscan"},
                {"key": "target", "kind": "text", "value": "127.0.0.1"},
                {"key": "ports", "kind": "text", "value": "80,443"},
            ],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["target"], "127.0.0.1")
        self.assertEqual(cfg["ports"], "80,443")

    def test_clearing_target_really_clears_it(self) -> None:
        """把节点里的目标清空要**真的清空**（不能保留旧值）。

        保留旧值的后果：使用者以为改成了"用运行时的目标"，实际还在打老目标。
        """
        nodes = [{
            "id": "n1", "type": "tool", "title": "工具",
            "config": {"tool": "内置 portscan", "target": "老目标"},
            "props": [{"key": "target", "kind": "text", "value": ""}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["target"], "")

    def test_transform_key_is_written_back(self) -> None:
        nodes = [{
            "id": "n1", "type": "transform", "title": "转换", "config": {},
            "props": [{"key": "expression", "kind": "transform", "value": "{{n2.output.count}}"},
                      {"key": "key", "kind": "text", "value": "alive_count"}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        self.assertEqual(cfg["expression"], "{{n2.output.count}}")
        self.assertEqual(cfg["key"], "alive_count")

    def test_readonly_and_note_props_are_not_written_to_config(self) -> None:
        nodes = [{
            "id": "n1", "type": "start", "title": "开始", "config": {},
            "props": [{"key": "info", "kind": "readonly", "value": "x"},
                      {"key": "usage", "kind": "note", "value": "y"},
                      {"key": "output_fields", "kind": "fields", "value": None}],
        }]
        cfg = json.loads(build_definition(nodes))["nodes"][0]["config"]
        for key in ("info", "usage", "output_fields"):
            self.assertNotIn(key, cfg)

    def test_node_view_includes_output_fields(self) -> None:
        """核心给的产出字段表要变成右栏的**只读**清单项（kind="fields"）。"""
        from app.infrastructure.providers import api_provider as api_provider_module
        from app.infrastructure.rpc.gen.core.v1 import workflow_pb2

        n = workflow_pb2.WorkflowNode(
            id="n3_condition", type="condition", title="条件",
            config='{"expression":"{{n2_tool.output.count}} > 0"}',
        )
        n.output_fields.add(node_id="n2_tool", tool="内置 portscan",
                            name="count", type="number", desc="开放端口数")
        n.output_fields.add(node_id="n1_start", name="started", type="bool", desc="流程已开始")
        view = api_provider_module._workflow_node_view(n)
        fields_props = [p for p in view["props"] if p.get("kind") == "fields"]
        self.assertEqual(len(fields_props), 1)
        names = {f["node_id"] + "." + f["name"] for f in fields_props[0]["fields"]}
        self.assertIn("n2_tool.count", names)
        self.assertIn("n1_start.started", names)

    def test_node_view_without_fields_has_no_fields_prop(self) -> None:
        """没登记字段表（空）时**不给** fields 项 —— 不是给一个空清单占位。"""
        from app.infrastructure.providers import api_provider as api_provider_module
        from app.infrastructure.rpc.gen.core.v1 import workflow_pb2

        n = workflow_pb2.WorkflowNode(id="n2_tool", type="tool", title="工具",
                                      config='{"tool":"内置 portscan"}')
        view = api_provider_module._workflow_node_view(n)
        self.assertFalse([p for p in view["props"] if p.get("kind") == "fields"])

    def test_nodes_without_id_are_skipped(self) -> None:
        defn = json.loads(build_definition([{"type": "start", "title": "坏节点"}]))
        self.assertEqual(defn["nodes"], [])
        self.assertEqual(defn["edges"], [])


class JoinStrategySpecTest(unittest.TestCase):
    """汇聚策略（P1-⑤）的翻译表与写回：显示名 ↔ 落库代号必须严丝合缝。

    翻错了的表现是静默的：下拉选「任一失败就停」，存进定义的却是
    all_merge —— 界面看着配好了，跑起来不按配的算。
    """

    def test_name_code_round_trip(self) -> None:
        from app.infrastructure.providers.specs import workflows as workflow_spec

        self.assertEqual(workflow_spec.join_strategy_code("全合并"), "all_merge")
        self.assertEqual(workflow_spec.join_strategy_code("取最后"), "last")
        self.assertEqual(workflow_spec.join_strategy_code("取第一个非空"),
                         "first_non_empty")
        self.assertEqual(workflow_spec.join_strategy_code("任一失败就停"), "fail_fast")
        for s in workflow_spec.JOIN_STRATEGIES:
            self.assertEqual(workflow_spec.join_strategy_name(s["code"]), s["name"])

    def test_unknown_name_keeps_empty(self) -> None:
        from app.infrastructure.providers.specs import workflows as workflow_spec

        # 认不得的显示名 → 空代号（调用方保留原配置，不覆盖成空）
        self.assertEqual(workflow_spec.join_strategy_code("看心情"), "")

    def test_build_definition_writes_join_strategy(self) -> None:
        defn = json.loads(build_definition([{
            "id": "n4", "type": "transform", "title": "汇聚",
            "config": {},
            "props": [{"key": "join_strategy", "kind": "select", "value": "fail_fast"}],
        }]))
        self.assertEqual(defn["nodes"][0]["config"]["join_strategy"], "fail_fast")

    def test_join_strategy_prop_marks_unknown_value_unavailable(self) -> None:
        prop = workflow_spec.make_join_strategy_prop({"join_strategy": "看心情"})
        self.assertEqual(prop["key"], "join_strategy")
        self.assertEqual(prop["section"], "advanced")
        self.assertEqual(prop["value"], "看心情")
        self.assertTrue(prop["unavailable"])
        self.assertTrue(any(
            option["value"] == "看心情" and option["unavailable"]
            for option in prop["options"]
        ))

    def test_build_definition_preserves_join_strategy_without_prop(self) -> None:
        defn = json.loads(build_definition([{
            "id": "n4", "type": "transform", "title": "汇聚",
            "config": {"join_strategy": "last"}, "props": [],
        }]))
        self.assertEqual(defn["nodes"][0]["config"]["join_strategy"], "last")


class WorkflowPhaseOneViewTest(unittest.TestCase):
    def test_build_definition_distinguishes_legacy_and_declared_inputs(self) -> None:
        legacy = json.loads(build_definition([]))
        self.assertNotIn("inputs", legacy)
        declared = json.loads(build_definition([], inputs=[]))
        self.assertEqual(declared["inputs"], [])
        with_input = json.loads(build_definition([], inputs=[{
            "name": "host", "type": "string", "required": True,
        }]))
        self.assertEqual(with_input["inputs"][0]["name"], "host")

    def test_workflow_view_exposes_declared_inputs_and_project_requirement(self) -> None:
        from app.infrastructure.providers import api_provider as api_provider_module
        from app.infrastructure.rpc.gen.core.v1 import workflow_pb2

        w = workflow_pb2.Workflow(
            id="w1", name="流程", inputs_declared=True, requires_project=False,
        )
        w.inputs.add(name="count", type="number", required=True, default_json="3",
                     description="次数")
        view = api_provider_module._workflow_view(w)
        self.assertTrue(view["inputs_declared"])
        self.assertFalse(view["requires_project"])
        self.assertEqual(view["input_schema"][0]["default"], 3)

    def test_stop_and_resume_statuses_are_translated(self) -> None:
        self.assertEqual(mapping.workflow_run_status("cancelling"), "正在取消")
        self.assertEqual(mapping.workflow_run_status("stopped"), "已停止")
        self.assertIn("已停止", workflow_spec.RUN_STATUS_TONE)


if __name__ == "__main__":
    unittest.main()
