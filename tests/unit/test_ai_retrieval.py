"""ai.retrieval 与「对话回答带知识库出处」的单测（2026-10-02，知识库二批前置）。

覆盖三件事：

1. `search_knowledge` / `build_reference_block` 的形状与兜底；
2. 对话路径（`use_knowledge=True`）真的把资料连出处一起交给了模型；
3. **默认路径一次都不查知识库** —— 智能体如果被顺手带上，等于把知识库的噪声
   灌进一个正在跑目标的任务里（"给智能体绑知识库"已由所有者裁定延后）。

全部用假 provider / 假 peer，不联网、不开子进程。
⚠️ 凡真跑 `search_knowledge` 的用例必须把 `SAGEPT_DATA_ROOT` 钉到**空沙箱**：
混合检索会按数据根找语义模型/向量库 —— 真库 data/ 里装了模型（2026-10-04 起
真机会下载/建索引），不隔离的话语义路会"意外地真的跑通"，测的就不再是降级契约。
"""

from __future__ import annotations

import os
import tempfile
import unittest
import unittest.mock
from typing import Any

from ai.assistant import Assistant
from ai.llm.types import ChatChunk, ChatRequest
from ai.retrieval import (
    KNOWLEDGE_CLOSE,
    KNOWLEDGE_OPEN,
    build_reference_block,
    search_knowledge,
)

#: 一条典型命中（字段名照核心 `aiKnowledgeSearch` 返回的形状，不许改）
_HIT: dict[str, Any] = {
    "doc_title": "nmap 使用手册",
    "chunk_index": 2,  # 0 基 → 给人看是"第 3 段"
    "text": "扫描前先确认目标授权范围。",
    "doc_id": "d1",
    "collection": "tool_manual",
    "source_type": "file",
}


class _FakeProvider:
    def __init__(self, text: str = "好的") -> None:
        self.calls: list[ChatRequest] = []
        self._text = text

    def chat_stream(self, request: ChatRequest):
        self.calls.append(request)
        return iter([ChatChunk(delta=self._text), ChatChunk(finish_reason="stop")])


class _RecordingPeer:
    """假专线门面：记录每一次出站调用；可指定 knowledge.search 的返回或抛错。"""

    def __init__(self, hits: list[dict] | None = None,
                 error: Exception | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.hits = hits or []
        self.error = error
        self.events: list[tuple[str, dict]] = []

    def call(self, method: str, params: dict | None = None, *,
             timeout: float = 10.0) -> Any:
        self.calls.append((method, params or {}))
        if self.error is not None:
            raise self.error
        if method == "knowledge.search":
            return {"hits": self.hits, "count": len(self.hits)}
        return {}

    def notify(self, method: str, params: dict | None = None) -> None:
        self.events.append((method, params or {}))

    def knowledge_calls(self) -> list[dict]:
        return [p for m, p in self.calls if m == "knowledge.search"]


class TestReferenceBlock(unittest.TestCase):
    """参考资料块的拼装 —— 空的不许拼成空块，有的一定要带得出处与引用要求。"""

    def test_empty_hits_build_nothing(self) -> None:
        self.assertEqual(build_reference_block(()), "")
        # 只有空正文也算"没命中"：注入一个空壳只会白占模型的上下文
        self.assertEqual(build_reference_block([{"doc_title": "x", "text": "   "}]), "")

    def test_block_carries_marker_source_and_citation_demand(self) -> None:
        block = build_reference_block((_HIT,))
        self.assertTrue(block.startswith(KNOWLEDGE_OPEN))
        self.assertTrue(block.endswith(KNOWLEDGE_CLOSE))
        self.assertIn("《nmap 使用手册》第 3 段", block)  # 0 基 2 → 给人看第 3 段
        self.assertIn("扫描前先确认目标授权范围。", block)
        # 结尾那句"要求标出处"是这一批的交付物本身，缺了它模型会把资料当己见说
        self.assertIn("依据：", block)

    def test_untitled_doc_does_not_produce_a_blank_source(self) -> None:
        block = build_reference_block([{"text": "正文", "doc_title": ""}])
        self.assertIn("未命名文档", block)


class _IsolatedDataRootMixin:
    """把数据根钉到空沙箱（无模型、无向量库）—— 见模块 docstring 的 ⚠️。"""

    def setUp(self) -> None:
        super().setUp()  # type: ignore[misc]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = unittest.mock.patch.dict(
            os.environ, {"SAGEPT_DATA_ROOT": str(tmp.name)})
        patcher.start()
        self.addCleanup(patcher.stop)


class TestSearchKnowledge(_IsolatedDataRootMixin, unittest.TestCase):
    """检索入口：调对方法、空关键词不出站、失败不掀翻整轮对话。"""

    def test_calls_the_dispatched_method_with_the_keyword(self) -> None:
        peer = _RecordingPeer(hits=[_HIT])
        got = search_knowledge(peer, "nmap 扫描")
        self.assertEqual([p["keyword"] for p in peer.knowledge_calls()], ["nmap 扫描"])
        self.assertEqual([m for m, _ in peer.calls], ["knowledge.search"])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["doc_title"], "nmap 使用手册")

    def test_blank_keyword_does_not_call_out(self) -> None:
        peer = _RecordingPeer(hits=[_HIT])
        self.assertEqual(search_knowledge(peer, "   "), ())
        self.assertEqual(peer.calls, [])

    def test_failure_is_swallowed_not_raised(self) -> None:
        # 检索是"锦上添花"：挂了就照常回答（原因进 stderr），不许让对话起不来
        peer = _RecordingPeer(error=RuntimeError("专线断了"))
        self.assertEqual(search_knowledge(peer, "nmap"), ())

    def test_unexpected_shape_is_tolerated(self) -> None:
        peer = _RecordingPeer()
        peer.call = lambda *a, **k: "不是字典"  # type: ignore[method-assign]
        self.assertEqual(search_knowledge(peer, "nmap"), ())


class TestAssistantKnowledgeInjection(_IsolatedDataRootMixin, unittest.TestCase):
    """对话路径注入 —— 以及**默认路径一次都不查**（智能体不许被顺手带上）。"""

    def _first_request(self, peer: Any, *, use_knowledge: bool) -> ChatRequest:
        provider = _FakeProvider()
        Assistant(provider, model="m").run(
            content="nmap 怎么用", session_id="s1", history=(), peer=peer,
            use_knowledge=use_knowledge,
        )
        return provider.calls[0]

    @staticmethod
    def _last_user(request: ChatRequest):
        return [m for m in request.messages if m.role == "user"][-1]

    def test_chat_path_injects_references_with_source(self) -> None:
        peer = _RecordingPeer(hits=[_HIT])
        request = self._first_request(peer, use_knowledge=True)
        user = self._last_user(request)
        self.assertIn(KNOWLEDGE_OPEN, user.content)
        self.assertIn("《nmap 使用手册》", user.content)
        # 问题本体必须还在、且排在资料之后（模型回答的是问题，不是资料）
        self.assertTrue(user.content.rstrip().endswith("nmap 怎么用"))

    def test_default_path_never_queries_knowledge(self) -> None:
        peer = _RecordingPeer(hits=[_HIT])
        request = self._first_request(peer, use_knowledge=False)
        self.assertEqual(peer.calls, [])  # 一次出站都没有
        self.assertEqual(self._last_user(request).content, "nmap 怎么用")  # 原样

    def test_no_hits_leaves_the_question_untouched(self) -> None:
        peer = _RecordingPeer(hits=[])
        request = self._first_request(peer, use_knowledge=True)
        self.assertEqual(self._last_user(request).content, "nmap 怎么用")

    def test_search_failure_still_runs_the_turn(self) -> None:
        peer = _RecordingPeer(error=RuntimeError("核心没连上"))
        request = self._first_request(peer, use_knowledge=True)
        self.assertEqual(self._last_user(request).content, "nmap 怎么用")


class TestKnowledgeEntryContract(unittest.TestCase):
    """知识库注入的两个入口（★ 0032 起两处都开，方式不同）。

    - **对话入口**：恒开（`use_knowledge=True`，回答带出处的既定行为）；
    - **智能体入口**：**按配置开** —— `use_knowledge` 来自核心下发的智能体
      配置（payload），不许硬编码 True（原先所有者裁定延后、2026-10-26 A2
      批放开为每智能体可配开关）。钉源码防"顺手硬编码"：静默生效比不生效
      更糟（多查一次没人知道）。
    """

    def test_chat_always_on_agent_config_gated(self) -> None:
        import inspect

        from ai import __main__ as entry

        chat_src = inspect.getsource(entry._llm_chat)
        agent_src = inspect.getsource(entry._agent_run)
        self.assertIn("use_knowledge=True", chat_src)
        self.assertIn('params.get("use_knowledge")', agent_src)
        self.assertNotIn("use_knowledge=True", agent_src,
                         "智能体入口只许按配置开，不许硬编码 True")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
