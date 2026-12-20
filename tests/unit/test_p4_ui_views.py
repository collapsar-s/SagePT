"""P4 界面附加断言：知识页恢复、平台选择/平台知识可渲染。"""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app.services import services  # noqa: E402
from app.ui.pages.registry import create_page  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class _FakeKnowledge:
    def knowledge_scope(self):
        return {"system_release": "b#h", "system_docs": 2, "selected_platform_docs": 1, "project_docs": 3}

    def knowledge_selections(self):
        return [{"logical_id": "kp_1", "version_no": 1, "title": "共享资料", "collection": "user_notes",
                 "withdrawn": False, "upgrade_available": True, "latest_version_no": 2}]

    def knowledge_selectable_platform(self):
        return [{"logical_id": "kp_1", "version_no": 2, "title": "共享资料", "collection": "user_notes",
                 "content_hash": "abc"}]

    def platform_knowledge_entries(self, *, keyword=""):
        return {"entries": [{
            "logical_id": "kp_1", "collection": "user_notes", "title": "共享资料",
            "draft": {"title": "共享资料", "content": "正文", "meta": "{}", "updated_at": ""},
            "versions": [{"logical_id": "kp_1", "version_no": 1, "title": "共享资料",
                          "content_hash": "abc", "created_at": "", "withdrawn": False,
                          "withdrawn_reason": "", "in_use": True}],
        }], "total": 1, "catalog_projection_docs": 2}

    def __getattr__(self, name):
        if name == "knowledge_hybrid_search":
            return lambda **kw: {"hits": [], "semantic_used": False,
                                 "semantic_note": "核心未连接", "total_hits": 0}
        if name == "knowledge_index_status":
            return lambda **kw: {"docs_total": 0, "docs_done": 0, "registered": False}
        return lambda *a, **k: []


class P4UIViewsTest(unittest.TestCase):
    def setUp(self):
        self._old = services.knowledge._injected
        services.knowledge._injected = _FakeKnowledge()

    def tearDown(self):
        services.knowledge._injected = self._old

    def test_project_knowledge_page_is_restored_with_selection_view(self):
        page = create_page("knowledge")
        self.assertEqual(page.page_key, "knowledge")
        self.assertTrue(hasattr(page, "selection_view"))
        page.selection_view.refresh()
        self.assertEqual(page.selection_view.selected_table.rowCount(), 1)
        self.assertEqual(page.selection_view.available_table.rowCount(), 1)

    def test_platform_view_renders_and_quarantine_tab_is_removed(self):
        from app.ui.pages.settings.page import TAB_TITLES
        from app.ui.pages.settings.platform_knowledge_view import PlatformKnowledgeView

        platform = PlatformKnowledgeView()
        platform.refresh()
        self.assertEqual(platform.table.rowCount(), 1)
        self.assertIn("平台目录同步投影 2", platform._status.text())
        self.assertNotIn("迁移待归类", TAB_TITLES)
        page = create_page("settings")
        self.assertFalse(hasattr(page, "quarantine_view"))


if __name__ == "__main__":
    unittest.main()
