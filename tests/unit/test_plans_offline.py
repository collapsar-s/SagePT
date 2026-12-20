"""计划任务下线期间的入口回归。"""

from __future__ import annotations

import unittest

from app.ui.navigation import page_keys
from app.ui.pages.registry import implemented_pages


class TestPlansOffline(unittest.TestCase):
    def test_plans_page_has_no_active_navigation_entry(self) -> None:
        self.assertNotIn("plans", page_keys())

    def test_plans_page_is_not_registered(self) -> None:
        self.assertNotIn("plans", implemented_pages())


if __name__ == "__main__":
    unittest.main()
