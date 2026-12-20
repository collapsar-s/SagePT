"""`clear_runtime_caches`（系统设置 → 数据管理 → 清理缓存）的单元测试。

★ 2026-10-25「危险操作」接真批新增。这个函数是**真的删文件**，
所以它的边界必须在单测里钉死、且全程**不碰真实缓存**
（显式传 `dirs=` 临时目录 —— 函数 docstring 写明的测试契约）。

    .venv/bin/python -m unittest discover -s tests/unit -t .
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from app.ui.pages.settings.data_view import clear_runtime_caches


class TestClearRuntimeCaches(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_clears_files_and_subdirs_with_counts(self) -> None:
        target = self.root / "cache"
        (target / "sub" / "deep").mkdir(parents=True)
        (target / "a.png").write_bytes(b"x" * 100)
        (target / "sub" / "b.png").write_bytes(b"y" * 50)
        (target / "sub" / "deep" / "c.bin").write_bytes(b"z" * 27)

        files, freed, errors = clear_runtime_caches([target])

        self.assertEqual((files, freed, errors), (3, 177, []))
        self.assertEqual(list(target.iterdir()), [], "目录本身保留、内容清空")

    def test_missing_and_empty_dirs_are_zero_not_error(self) -> None:
        files, freed, errors = clear_runtime_caches(
            [self.root / "nope", self.root / "empty"])
        self.assertEqual((files, freed, errors), (0, 0, []))

    def test_symlink_is_unlinked_not_followed(self) -> None:
        """软链接只删链接本身 —— 跟着删目标是灾难（可能指向缓存外）。"""
        target = self.root / "cache"
        target.mkdir()
        real = self.root / "real.txt"
        real.write_bytes(b"keep me")
        link = target / "link.txt"
        link.symlink_to(real)

        files, _freed, errors = clear_runtime_caches([target])

        self.assertEqual((files, errors), (1, []))
        self.assertFalse(link.exists())
        self.assertTrue(real.exists(), "链接目标必须原样保留")

    def test_partial_failure_reported_and_rest_still_cleared(self) -> None:
        """删得掉的照删、删不掉的进失败明细 —— 尽力而为 + 如实回报。"""
        target = self.root / "cache"
        stuck = target / "stuck"
        stuck.mkdir(parents=True)
        (stuck / "inside.txt").write_bytes(b"x")
        (target / "normal.txt").write_bytes(b"y")
        # 目录自体只读 → rmtree 删不动它（macOS/Linux 一致语义）
        os.chmod(stuck, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, stuck, stat.S_IRWXU)

        files, _freed, errors = clear_runtime_caches([target])

        self.assertTrue((target / "stuck").exists(), "删不掉的目录必须还在")
        self.assertFalse((target / "normal.txt").exists(), "别的照删")
        self.assertEqual(files, 1)
        self.assertEqual(len(errors), 1)
        self.assertIn("stuck", errors[0])


if __name__ == "__main__":
    unittest.main()
