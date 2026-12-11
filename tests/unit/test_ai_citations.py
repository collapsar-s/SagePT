"""AI 回答「引用来源」可点批（2026-10-05）的单测。

钉三件事：
1. 卡片文案是**人话** —— 不拿 bm25 的 `rank` 冒充"相似度"，不露集合代号；
2. 点一条**回哪条** —— 回调带的是整条命中（跳转全靠它，错了就跳错地方）；
3. 两条**守门口径**：界面显示的出处条数与 AI 侧同值；`CitationBlock`
   **真的有生产者**（它此前是"预制好却从未接线"的组件，本批才接上）。
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

_app = QApplication.instance() or QApplication([])

from app.ui.components.chat import (  # noqa: E402
    ChatMessage,
    CitationBlock,
    _ClickAware,
    _citation_meta,
    _citation_title,
)

_REPO = Path(__file__).resolve().parents[2]


def _src(rel: str) -> str:
    return (_REPO / rel).read_text(encoding="utf-8")


class TestCitationText(unittest.TestCase):
    """卡片上的字：人话、不造假指标、不露代号。"""

    def test_title_falls_back_to_placeholder(self):
        self.assertEqual(_citation_title({"doc_title": "   "}), "未命名文档")
        self.assertEqual(_citation_title({}), "未命名文档")

    def test_meta_is_human_and_never_leaks_rank_or_code(self):
        text = _citation_meta(
            {"collection": "user_notes", "chunk_index": 2, "source_type": "file"})
        self.assertIn("第 3 段", text)          # 库里 0 基 → 给人看从第 1 段起
        self.assertIn("我的资料", text)          # 集合代号翻成人话
        self.assertNotIn("相似度", text)         # rank 是 bm25 排序依据，不是分数
        self.assertNotIn("user_notes", text)    # 不许把内部代号露到界面

    def test_meta_marks_quickref_projection(self):
        text = _citation_meta(
            {"collection": "tool_manual", "chunk_index": 0, "source_type": "sync"})
        self.assertIn("工具手册", text)
        self.assertIn("来自 Payload 速查", text)

    def test_meta_unknown_collection_stays_blank(self):
        """认不得的集合 → 留空（宁可少一句，也不露代号）。"""
        self.assertNotIn("unknown_coll", _citation_meta({"collection": "unknown_coll"}))

    def test_meta_tolerates_missing_chunk_index(self):
        self.assertEqual(_citation_meta({}), "")


class TestCitationBlock(unittest.TestCase):
    """组件：能渲染、能点、没命中就不造空卡片。"""

    ITEMS = [
        {"doc_id": "d1", "doc_title": "Struts2 修复指南", "collection": "user_notes",
         "chunk_index": 2, "source_type": "file"},
        {"doc_id": "d2", "doc_title": "XSS 平台", "collection": "tool_manual",
         "chunk_index": 0, "source_type": "sync", "source_id": "tc-9",
         "meta": {"kind": "tool"}},
    ]

    def _message(self, items):
        msg = ChatMessage("assistant", text="这是回答", streaming=False)
        got: list[dict] = []
        msg.citationTriggered.connect(got.append)
        msg.append_citations(items)
        return msg, got

    def test_renders_one_block_with_doc_titles(self):
        msg, _ = self._message(self.ITEMS)
        blocks = msg.findChildren(CitationBlock)
        self.assertEqual(len(blocks), 1)
        labels = [lb.text() for lb in blocks[0].findChildren(QLabel)]
        self.assertTrue(any("《Struts2 修复指南》" in t for t in labels))
        self.assertTrue(any("《XSS 平台》" in t for t in labels))

    def test_every_row_is_clickable_and_returns_that_hit(self):
        msg, got = self._message(self.ITEMS)
        rows = msg.findChildren(CitationBlock)[0].findChildren(_ClickAware)
        self.assertEqual(len(rows), len(self.ITEMS), "每条都该可点")
        rows[1].clicked.emit()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["doc_id"], "d2", "点哪条就得回哪条（跳转靠它）")

    def test_no_hits_means_no_block(self):
        msg, _ = self._message([])
        self.assertEqual(msg.findChildren(CitationBlock), [], "0 条命中不许造空卡片")


class TestFetchCitations(unittest.TestCase):
    """对话页取引用出处：拿得到就给，拿不到就空（绝不编）。"""

    def _view_mod(self):
        from app.ui.pages.ai_assistant import chat_view
        return chat_view

    def test_returns_hits(self):
        cv = self._view_mod()
        fake = SimpleNamespace(
            knowledge=SimpleNamespace(
                search_hybrid=lambda **kw: {"hits": [{"doc_id": "x"}]}))
        with mock.patch.object(cv, "services", fake):
            self.assertEqual(cv.ChatView._fetch_citations(None, "怎么绕过 WAF"),
                             [{"doc_id": "x"}])

    def test_swallows_failure_and_blank_question(self):
        cv = self._view_mod()

        def _boom(**kw):
            raise RuntimeError("核心没连")

        fake = SimpleNamespace(knowledge=SimpleNamespace(search_hybrid=_boom))
        with mock.patch.object(cv, "services", fake):
            self.assertEqual(cv.ChatView._fetch_citations(None, "q"), [])
        with mock.patch.object(cv, "services", fake):
            self.assertEqual(cv.ChatView._fetch_citations(None, "   "), [])

    def test_hits_shape_guarded(self):
        """返回的不是约定形状（None / 非 dict 条目）→ 只留合法 dict。"""
        cv = self._view_mod()
        fake = SimpleNamespace(
            knowledge=SimpleNamespace(search_hybrid=lambda **kw: "不是 dict"))
        with mock.patch.object(cv, "services", fake):
            self.assertEqual(cv.ChatView._fetch_citations(None, "q"), [])


class TestCitationWiring(unittest.TestCase):
    """守门：这批是"把预制组件接上"，别再断回去。"""

    def test_top_k_matches_ai_side(self):
        """界面显示的出处条数必须与 AI 侧同值 —— 两边各写各的就是两个真相源。"""
        from ai.retrieval import knowledge as kn
        from app.ui.pages.ai_assistant import chat_view as cv
        self.assertEqual(cv._CITATION_TOP_K, kn.DEFAULT_TOP_K)

    def test_citation_block_has_a_real_producer(self):
        """`CitationBlock` 必须有生产者：它此前全仓只有定义与注册两处。"""
        self.assertIn("append_citations", _src("app/ui/pages/ai_assistant/chat_view.py"))

    def test_chat_view_forwards_the_message_citation_signal(self):
        """消息里的点击要真的透传到视图 —— 少这一根线，卡片点了没反应。"""
        self.assertIn("citationTriggered.connect",
                      _src("app/ui/pages/ai_assistant/chat_view.py"))

    def test_assistant_page_wires_the_jump(self):
        src = _src("app/ui/pages/ai_assistant/page.py")
        self.assertIn("citationRequested.connect", src)
        self.assertIn("_on_citation", src)

    def test_knowledge_page_exposes_cross_page_entries(self):
        from app.ui.pages.knowledge.page import KnowledgePage
        for name in ("open_doc", "open_quickref"):
            self.assertTrue(callable(getattr(KnowledgePage, name, None)),
                            f"知识库页要给出跨页入口 {name}")

    def test_collection_kind_has_single_source(self):
        """集合→kind 映射只在 specs 里一份（检索页与引用跳转共用）。"""
        sv = _src("app/ui/pages/knowledge/search_view.py")
        self.assertIn("COLLECTION_KIND", sv)
        self.assertNotIn("_COLLECTION_KIND = {", sv, "别在页面里再抄一份")


if __name__ == "__main__":
    unittest.main()
