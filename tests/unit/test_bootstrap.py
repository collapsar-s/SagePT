"""接线顺序的回归测试。

## 为什么专门为此写一个测试

本批次真机验收抓到一个 bug：`bootstrap.connect_backend()` 里
**先换了数据源、后标记"已连接"**，而 `set_provider()` 会按当时的状态决定
是否把实现包装成空实现 —— 于是真实现被静静包成空实现，界面永远显示占位。

这个 bug 的特点是：**不报错、不抛异常，单元测试全绿**，只有真启动一遍才看得见。
它值得一条专门的回归 —— 顺序是人最容易写错、也最难在代码里一眼看出来的东西。
"""

from __future__ import annotations

import unittest
from unittest import mock

from app.infrastructure import bootstrap, providers
from app.infrastructure.providers import backend
from app.infrastructure.providers.api_provider import ApiProvider
from app.infrastructure.rpc import client as rpc_client
from app.infrastructure.rpc import core_process
from tests.unit.test_api_provider import FakeClient, _project, _stats


class TestConnectOrder(unittest.TestCase):
    def tearDown(self) -> None:
        # 每个用例跑完都把全局状态恢复原样，避免互相影响
        backend.set_backend_ready(False, "")
        providers.reset_provider()
        bootstrap.shutdown_backend()

    def test_provider_is_not_wrapped_into_empty(self) -> None:
        """连上之后，数据层拿到的必须是**真实现**，不是被包装过的空实现。"""
        fake = FakeClient(projects=(_project("p1", "内网评估"),), stats=_stats())

        with mock.patch.object(rpc_client, "connect", return_value=fake), \
             mock.patch.object(core_process.CoreProcess, "start", return_value=True):
            status = bootstrap.connect_backend()

        self.assertTrue(status.ready, status.describe())
        self.assertIsInstance(providers.get_provider(), ApiProvider)
        self.assertEqual(len(providers.get_provider().projects()), 1)

    def test_not_ready_keeps_empty_provider(self) -> None:
        """连不上时数据层必须是空实现，且状态里留下原因。"""
        with mock.patch.object(
            rpc_client, "connect",
            side_effect=rpc_client.CoreUnavailable("连不上"),
        ), mock.patch.object(core_process.CoreProcess, "start", return_value=False):
            status = bootstrap.connect_backend()

        self.assertFalse(status.ready)
        self.assertTrue(backend.BACKEND_ERROR)
        self.assertEqual(providers.get_provider().projects(), [])

    def test_missing_binary_is_reported_in_plain_words(self) -> None:
        """没找到核心程序时，理由要说人话（而不是一句"连不上"）。"""
        with mock.patch.object(
            rpc_client, "connect",
            side_effect=rpc_client.CoreUnavailable("未找到 data/runtime/endpoint.json"),
        ), mock.patch.object(core_process.CoreProcess, "start", return_value=False), \
             mock.patch.object(core_process, "find_core_binary", return_value=None):
            status = bootstrap.connect_backend()

        self.assertFalse(status.ready)
        self.assertIn("未找到核心程序", status.error)


class TestStatusDescribe(unittest.TestCase):
    def test_describe_mentions_who_started_it(self) -> None:
        ready = bootstrap.BackendStatus(
            ready=True, endpoint="127.0.0.1:1", version="0.1.0", started_by_us=True
        )
        self.assertIn("由本程序启动", ready.describe())

        borrowed = bootstrap.BackendStatus(
            ready=True, endpoint="127.0.0.1:1", version="0.1.0", started_by_us=False
        )
        self.assertIn("已在运行", borrowed.describe())


if __name__ == "__main__":
    unittest.main()
