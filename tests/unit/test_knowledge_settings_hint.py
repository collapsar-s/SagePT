"""设置页「有 N 篇待建索引但还没开跑」那行实话的判据（2026-10-05 批次②-3）。

为什么要单独钉：这行的**显隐条件**就是"说实话"的关键 —— 真在跑（进度条已占位）、
没事可做（待处理 0）都不该出现；只有"排着队但没人动手"才出现。条件写错要么多话、
要么把图4 那个困惑（导入完看着像没反应）放回来。纯函数，直接断言判据。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.ui.pages.knowledge.settings_view import _pending_hint_text  # noqa: E402


class PendingHintTextTest(unittest.TestCase):
    def test_shows_when_queued_but_idle(self) -> None:
        text = _pending_hint_text(
            {"docs_pending": 26, "docs_in_progress": 0, "index_running": False})
        self.assertIsNotNone(text)
        self.assertIn("26 篇待建索引", text)
        self.assertIn("AI 未连接", text, "必须带兜底说明，否则 AI 掉线时是半真话")
        self.assertIn("重建索引", text, "要给出「立即开始」的出路")

    def test_hidden_while_running(self) -> None:
        self.assertIsNone(_pending_hint_text(
            {"docs_pending": 26, "docs_in_progress": 0, "index_running": True}),
            "真在跑时进度条已占位，不该再多一行")

    def test_hidden_when_nothing_pending(self) -> None:
        self.assertIsNone(_pending_hint_text(
            {"docs_pending": 0, "docs_in_progress": 0, "index_running": False}),
            "没事可做时不该出现")

    def test_hidden_when_already_in_progress(self) -> None:
        self.assertIsNone(_pending_hint_text(
            {"docs_pending": 26, "docs_in_progress": 3, "index_running": False}),
            "已经有在处理中 → 不是「排着队没人动手」")

    def test_hidden_when_status_empty(self) -> None:
        self.assertIsNone(_pending_hint_text({}), "拿不到状态时不许凭空冒一行")


if __name__ == "__main__":
    unittest.main()
