"""「关于页的数字」不许写死 —— 数据层契约（★ 2026-10-15 诚实性清尾批）。

## 这一组守的是什么

2026-10-15 体检实测：关于页的版本表**整张是编的** ——
核心实际 `0.1.0-phase0`（侧栏就写着）而表里写 `v0.9.0`；
ChromaDB 实际 1.5.9 而写 `0.5.5`；SQLite 实际 3.53.1 而写 `3.45.1`；Qt 实际 6.11 而写 6.8。
开源组件表还列了两个**平台从不调用**的外部工具（ffuf / dnsx）与一个**根本没装**的
Python 包（sentence-transformers），同时漏掉 4 个真依赖。

**一页给交付 / 合规看的表写着假数字，比"这一格空着"更糟** —— 它让人以为核实过了。

所以本组钉三件事（都是**数据层**的结构约束，界面侧的行为断言在
`scripts/dev/audit_ui.py` 的 56 组与 `scripts/dev/check_backend_ui.py` 的验收④）：

1. 两张表**只声明来源**（`version_from`），**不许出现版本号字面量**；
2. 每一个来源都必须是**认得出来的**（`core/versions.py` 里的常量，或两个"本来就没有
   版本号"的标记）—— 加来源时忘了登记会走到"读不到"，那是**静默降级**；
3. 核心那一格在**没连**时如实说「核心未连接」，**不许**回落成 `—` 或任何编的数。
"""

from __future__ import annotations

import unittest
from unittest import mock

from app.core import config, versions
from app.infrastructure.providers import backend
from app.infrastructure.providers import spec_provider
from app.infrastructure.providers.specs import settings


def _known_sources() -> set[str]:
    """认得出来的全部来源：本地解析器 + 核心 + 两个"本来就没有版本号"的标记。"""
    return {
        versions.SOURCE_APP, versions.SOURCE_CORE, versions.SOURCE_PYQT,
        versions.SOURCE_QT, versions.SOURCE_PYQT_QT, versions.SOURCE_SQLITE,
        versions.SOURCE_CHROMADB, versions.SOURCE_ONNXRUNTIME,
        versions.SOURCE_NUMPY, versions.SOURCE_HF_HUB, versions.SOURCE_GRPCIO,
        versions.SOURCE_HTTPX, versions.SOURCE_MARKDOWN_IT,
        versions.FOLLOWS_CLIENT, versions.INSTALLED_LOCALLY,
    }


class TestVersionTablesDeclareSourcesOnly(unittest.TestCase):
    """两张表只许声明来源，不许写版本号。"""

    def test_about_versions_has_no_literal_version(self) -> None:
        for row in settings.ABOUT_VERSIONS:
            with self.subTest(row=row.get("name")):
                self.assertNotIn(
                    "version", row,
                    "关于页版本表不许写版本号字面量（它是编的源头）—— 只声明 version_from",
                )
                self.assertIn("version_from", row)

    def test_open_source_has_no_literal_version(self) -> None:
        for row in settings.OPEN_SOURCE:
            with self.subTest(row=row.get("name")):
                self.assertNotIn(
                    "version", row,
                    "开源组件表不许写版本号字面量 —— 只声明 version_from",
                )
                self.assertIn("version_from", row)

    def test_every_source_is_known(self) -> None:
        """来源必须认得出来 —— 写错一个名字会静默变成「—」，没有任何报错。"""
        known = _known_sources()
        for row in (*settings.ABOUT_VERSIONS, *settings.OPEN_SOURCE):
            with self.subTest(row=row.get("name")):
                self.assertIn(row["version_from"], known)


class TestResolveLocalVersions(unittest.TestCase):
    """本地版本解析：读得到就是真的，读不到回空串（**不许**编）。"""

    def test_app_version_comes_from_config(self) -> None:
        """客户端版本取自 `config.APP_VERSION` —— 不许另写一个字面量。"""
        self.assertEqual(versions.resolve(versions.SOURCE_APP), config.APP_VERSION)

    def test_installed_distributions_are_real(self) -> None:
        """真依赖必须真的装着（这条正是抓出 `sentence-transformers` 的那种判据）。"""
        for row in settings.OPEN_SOURCE:
            if row["version_from"] == versions.INSTALLED_LOCALLY:
                continue  # 外挂工具由使用者自行安装，平台量不到
            with self.subTest(row=row["name"]):
                got = versions.resolve(row["version_from"])
                self.assertTrue(
                    got and got != versions.NO_VERSION,
                    f"{row['name']} 读不到版本 —— 它真的装了 / 真的是依赖吗？",
                )

    def test_core_source_is_not_resolved_locally(self) -> None:
        """核心版本**必须问后端** —— 本地解析器不许替它编一个。"""
        self.assertFalse(versions.is_local(versions.SOURCE_CORE))
        self.assertEqual(versions.resolve(versions.SOURCE_CORE), "")


class TestCoreVersionRowIsHonest(unittest.TestCase):
    """核心那一格：连上显示真值、没连如实说读不到。"""

    def test_offline_says_core_not_connected(self) -> None:
        class _Offline:
            BACKEND_READY = False
            CORE_OFFLINE_TITLE = backend.CORE_OFFLINE_TITLE

            @staticmethod
            def core_version() -> str:
                return ""

        with mock.patch.object(spec_provider, "backend", _Offline):
            rows = dict((n, v) for n, v, _ in spec_provider.SpecProvider().about_versions())
        got = rows["Go Engine"]
        self.assertEqual(got, backend.CORE_OFFLINE_TITLE)
        # ⚠️ 不许回落成「—」：`—` 的意思是"本该有、读不出来"，
        #    与"核心没连上"是两件处置完全不同的事。
        self.assertNotEqual(got, versions.NO_VERSION)

    def test_online_uses_the_version_the_core_reported(self) -> None:
        class _Online:
            BACKEND_READY = True
            CORE_OFFLINE_TITLE = backend.CORE_OFFLINE_TITLE

            @staticmethod
            def core_version() -> str:
                return "9.9.9-probe"

        with mock.patch.object(spec_provider, "backend", _Online):
            rows = dict((n, v) for n, v, _ in spec_provider.SpecProvider().about_versions())
        self.assertEqual(rows["Go Engine"], "9.9.9-probe")

    def test_online_without_answer_is_not_fabricated(self) -> None:
        """连上了但核心没答版本 → 显示「—」，**不许**拿出厂默认或别的数顶上。"""

        class _OnlineNoAnswer:
            BACKEND_READY = True
            CORE_OFFLINE_TITLE = backend.CORE_OFFLINE_TITLE

            @staticmethod
            def core_version() -> str:
                return ""

        with mock.patch.object(spec_provider, "backend", _OnlineNoAnswer):
            rows = dict((n, v) for n, v, _ in spec_provider.SpecProvider().about_versions())
        self.assertEqual(rows["Go Engine"], versions.NO_VERSION)


class TestBackendCoreVersionCache(unittest.TestCase):
    """核心版本缓存的清空语义 —— 断开之后不许还留着一个版本号。"""

    def test_disconnect_clears_the_version(self) -> None:
        saved = (backend._BACKEND_READY, backend.BACKEND_ERROR, backend._CORE_VERSION)
        try:
            backend.set_backend_ready(True)
            backend.set_core_version("1.2.3")
            self.assertEqual(backend.core_version(), "1.2.3")
            backend.set_backend_ready(False, "已断开")
            self.assertEqual(
                backend.core_version(), "",
                "核心断开了还留着它的版本号 = 告诉使用者「它还在」",
            )
        finally:
            backend._BACKEND_READY, backend.BACKEND_ERROR, backend._CORE_VERSION = saved


if __name__ == "__main__":
    unittest.main()
