"""一句话生成工作流草稿（P2-⑥）的 AI 层单测。

钉三件事：

- **解析只搬运不修补**：信封/围栏/垃圾三态 —— 垃圾必须如实报错，
  "看起来像 JSON 的东西"硬解析出来更危险（图保存时反正要过核心校验）；
- **提示词带上工具清单与上轮问题**：AI 编造工具代号是白费一轮校验，
  菜单必须递到它面前；
- **generate_draft 全链**（假 provider，零触网）：模型回复 → 信封，
  模型犯病（吐垃圾）→ AIError 且人话。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from ai.core.errors import AIError
from ai.llm.types import ChatChunk
from ai.workflow_draft import (
    build_draft_prompt,
    generate_draft,
    parse_draft_reply,
)

_GOOD = json.dumps({
    "name": "端口扫描流程",
    "description": "扫端口",
    "definition": {"nodes": [{"id": "n1", "type": "start", "config": {}}],
                   "edges": []},
    "notes": "假设目标来自运行入参",
}, ensure_ascii=False)


class ParseDraftReplyTest(unittest.TestCase):
    """回复解析的三态。"""

    def test_plain_and_fenced(self) -> None:
        for text in (_GOOD, f"```json\n{_GOOD}\n```"):
            envelope = parse_draft_reply(text)
            self.assertEqual(envelope["name"], "端口扫描流程")
            self.assertIsInstance(envelope["definition"].get("nodes"), list)

    def test_garbage_raises(self) -> None:
        for bad in ("", "我不会生成流程。", '{"name": "缺图"}', "[1,2,3]"):
            with self.assertRaises(ValueError):
                parse_draft_reply(bad)


class BuildDraftPromptTest(unittest.TestCase):
    """提示词必须带全：规则、工具清单、上轮问题。"""

    def test_tools_and_issues_included(self) -> None:
        system, user = build_draft_prompt(
            "扫端口，有高危就出报告",
            [{"code": "内置 portscan", "name": "端口扫描"}],
            ["节点「n2」用的工具「不存在的」没有登记"])
        self.assertIn("内置 portscan", system)
        self.assertIn("分别标注", system)  # 岔路标注规则
        self.assertIn("扫端口，有高危就出报告", user)
        self.assertIn("没有登记", user)  # 上轮问题喂回来了

    def test_skills_menu_included_and_empty_means_no_skill_nodes(self) -> None:
        """技能批（2026-10-11）起：已启用技能随清单下发（**编号**不是名字）。

        空清单时明确写"不要放 skill 节点" —— 否则模型会编一个技能名进去，
        而核心校验只认编号（config.skill 存的是 id），一来一回全是浪费的重试。
        """
        system, _ = build_draft_prompt(
            "扫端口", [{"code": "内置 portscan", "name": "端口扫描"}], [],
            skills=[{"id": "sk-1", "name": "端口探测"}])
        self.assertIn("skill（调用已启用的技能）", system)  # 类型清单跟上
        self.assertIn("http（调一次 HTTP 接口）", system)   # HTTP 批跟上
        self.assertIn("loop（对列表逐项跑同一个工具）", system)  # 循环批跟上
        self.assertIn("{{loop.item}}", system)
        self.assertIn("config.url 必填", system)
        self.assertIn("sk-1（端口探测）", system)          # 编号原样给
        self.assertIn("原样选编号", system)                # 规则点名"不是名字"
        empty, _ = build_draft_prompt("扫端口", [], [])
        self.assertIn("不要放 skill 节点", empty)


class _FakeProvider:
    """只吐一段固定文本的假 provider（collect 会把它折成回复）。"""

    provider_name = "fake"

    def __init__(self, text: str):
        self._text = text

    def chat_stream(self, request):
        assert request.messages[0].role == "system"
        for i in range(0, len(self._text), 7):
            yield ChatChunk(delta=self._text[i:i + 7])


class GenerateDraftTest(unittest.TestCase):
    """generate_draft 全链（假 provider，零触网）。"""

    def test_generates_envelope(self) -> None:
        import ai.llm as registry
        import ai.core.credentials as credentials
        import ai.core.config as config

        seen = {}

        def fake_build(endpoint, api_key, *, transport=None):
            seen["model"] = endpoint.model
            seen["key"] = api_key
            return _FakeProvider(_GOOD)

        orig_build = registry.build_provider
        orig_key = credentials.load_channel_key
        orig_channels = config.load_channels
        registry.build_provider = fake_build
        credentials.load_channel_key = lambda *a, **k: "test-key"
        config.load_channels = lambda root=None: _FakeChannels()
        try:
            envelope = generate_draft(Path("/tmp"), "扫端口",
                                      [{"code": "内置 portscan", "name": "端口扫描"}], [])
        finally:
            registry.build_provider = orig_build
            credentials.load_channel_key = orig_key
            config.load_channels = orig_channels
        self.assertEqual(envelope["name"], "端口扫描流程")
        self.assertEqual(seen["key"], "test-key")

    def test_model_garbage_becomes_aierror(self) -> None:
        import ai.llm as registry
        import ai.core.credentials as credentials
        import ai.core.config as config

        orig_build = registry.build_provider
        orig_key = credentials.load_channel_key
        orig_channels = config.load_channels
        registry.build_provider = lambda *a, **k: _FakeProvider("我不会生成流程。")
        credentials.load_channel_key = lambda *a, **k: ""
        config.load_channels = lambda root=None: _FakeChannels()
        try:
            with self.assertRaises(AIError) as ctx:
                generate_draft(Path("/tmp"), "扫端口", [], [])
        finally:
            registry.build_provider = orig_build
            credentials.load_channel_key = orig_key
            config.load_channels = orig_channels
        # AIError 的 str() 天然带"想做什么"（项目硬约定）
        self.assertIn("生成工作流草稿", str(ctx.exception))


class HandlerCancellationTest(unittest.TestCase):
    class _Peer:
        def cancelled(self) -> bool:
            return True

    def test_workflow_draft_handler_passes_parent_cancel(self) -> None:
        """P3 取消传播：Core 放弃等待后，main 的草稿 handler 不能继续烧模型。"""
        from ai.__main__ import _workflow_draft

        peer = self._Peer()
        with patch("ai.workflow_draft.generate_draft",
                   return_value={"name": "n", "notes": "", "definition": {}}) as generate:
            _workflow_draft({"description": "扫端口"}, peer)
        kwargs = generate.call_args.kwargs
        self.assertIsNotNone(kwargs.get("should_stop"))
        self.assertTrue(kwargs["should_stop"]())


class _FakeChannels:
    """load_channels 的最小替身（只要 default() 与 default_id）。"""

    default_id = "fake"

    def default(self):
        return _FakeChannel()

    def get(self, channel_id):
        return _FakeChannel()


class _FakeChannel:
    channel_id = "fake"
    model = "fake-model"
    provider = "openai_compat"
    base_url = "http://127.0.0.1:9"
    temperature = 0.2
    max_tokens = 512
    thinking = False
    connect_timeout_seconds = 5
    read_timeout_seconds = 30


if __name__ == "__main__":
    unittest.main()
