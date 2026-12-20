"""ai.retrieval 与知识取数边界的单测（P5 收口）。

覆盖：

1. `build_reference_block` 的形状与兜底（引用块唯一实现）；
2. 旧无作用域 `search_knowledge` 入口已从 `ai.retrieval` 与对话路径退出；
3. 普通对话不再自动预检索知识库 —— 知识由模型经受作用域约束的
   `capability.invoke` 按需调用，核心最终校验来源。
"""

from __future__ import annotations

import inspect
import unittest
from typing import Any

from ai.assistant import Assistant
from ai.llm.types import ChatChunk, ChatRequest
from ai.retrieval import (
    KNOWLEDGE_CLOSE,
    KNOWLEDGE_OPEN,
    build_reference_block,
)

#: 一条典型命中（字段名照核心受作用域知识能力返回的形状）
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
    """假专线门面：记录每一次出站调用（普通对话不该有知识检索出站）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.events: list[tuple[str, dict]] = []

    def call(self, method: str, params: dict | None = None, *,
             timeout: float = 10.0) -> Any:  # noqa: ARG002
        self.calls.append((method, params or {}))
        if method == "execution.check":
            return {"ok": True}
        return {}

    def notify(self, method: str, params: dict | None = None) -> None:
        self.events.append((method, params or {}))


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
        self.assertIn("依据：", block)

    def test_untitled_doc_does_not_produce_a_blank_source(self) -> None:
        block = build_reference_block([{"text": "正文", "doc_title": ""}])
        self.assertIn("未命名文档", block)


class TestLegacyUnscopedEntryIsGone(unittest.TestCase):
    """P5：无作用域 `search_knowledge` 入口与对话自动注入已整体删除。"""

    def test_retrieval_package_has_no_search_knowledge(self) -> None:
        import ai.retrieval as retrieval

        self.assertFalse(hasattr(retrieval, "search_knowledge"))

    def test_assistant_run_has_no_use_knowledge_parameter(self) -> None:
        signature = inspect.signature(Assistant.run)
        self.assertNotIn("use_knowledge", signature.parameters)

    def test_plain_chat_never_calls_knowledge_out_of_band(self) -> None:
        peer = _RecordingPeer()
        provider = _FakeProvider()
        Assistant(provider, model="m").run(
            content="nmap 怎么用", session_id="s1", history=(), peer=peer,
        )
        methods = [m for m, _ in peer.calls]
        self.assertNotIn("knowledge.search", methods)
        self.assertNotIn("rag.search", methods)
        user = [m for m in provider.calls[0].messages if m.role == "user"][-1]
        self.assertEqual(user.content, "nmap 怎么用")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
