"""对话导出（收尾批）的单测：build_md 的内容契约。

E2E 驱动的是"流程出文件"；这里钉的是**内容** —— 思考 / 工具时间线 /
模型标签都要如实进文件，标题里的不安全字符要被处理。
"""

from __future__ import annotations

import unittest

from app.ui.pages.ai_assistant.export import build_md, default_base_name


class TestBuildMd(unittest.TestCase):
    def test_includes_roles_model_and_thinking(self) -> None:
        text = build_md("外网资产分析", [
            {"role": "user", "text": "有多少资产？", "time": "12:30"},
            {"role": "assistant", "text": "共 3 个。",
             "model": "deepseek-chat", "time": "12:31",
             "thinking": "先查清单。\n再数一遍。",
             "tool_calls": [{"name": "list_assets", "task_id": "T-1",
                             "status": "已完成", "summary": "发现 3 个"}]},
        ], now=__import__("datetime").datetime(2026, 9, 27, 12, 31))
        self.assertIn("# 对话记录：外网资产分析", text)
        self.assertIn("## 我 · 12:30", text)
        self.assertIn("## SagePT AI（模型 deepseek-chat） · 12:31", text)
        self.assertIn("〔调用工具 list_assets → 任务 T-1 · 已完成〕", text)
        self.assertIn("  ↳ 发现 3 个", text)
        self.assertIn("【思考过程】", text)
        self.assertIn("> 先查清单。", text)
        self.assertIn("> 再数一遍。", text)

    def test_unsafe_title_chars_are_sanitized_in_base_name(self) -> None:
        name = default_base_name("扫描 a/b:c?", 3,
                                 now=__import__("datetime").datetime(2026, 9, 27, 12, 0))
        self.assertNotIn("/", name)
        self.assertNotIn(":", name)
        self.assertIn("3条", name)

    def test_empty_thinking_writes_no_block(self) -> None:
        """没吐思考的回复不写【思考过程】—— 导出与界面同一口径：零造假。"""
        text = build_md("t", [{"role": "assistant", "text": "答"}])
        self.assertNotIn("【思考过程】", text)


if __name__ == "__main__":
    unittest.main()
