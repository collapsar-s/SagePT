"""核心构建指纹守卫的单测（2026-10-07 真机"连到旧编译"事件的三件防线之一）。

跑着的核心进程与磁盘上的核心程序不是同一次编译时，界面必须**主动**说人话
（"请重启应用"），而不是等哪次调用撞上 unknown method 才以机器话现眼。
判据是纯函数 `stale_core_note`（核心侧在健康检查里上报自身哈希，GUI 侧
与磁盘二进制比对）；`describe()` 是它落到日志/系统状态的那一跳，
`api_provider.health()` 是它落到侧栏状态行的那一跳，三条都要钉住。
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from app.infrastructure.bootstrap import BackendStatus
from app.infrastructure.rpc.core_process import sha256_file, stale_core_note
from app.infrastructure.providers import api_provider as api_provider_module
from app.infrastructure.providers.api_provider import ApiProvider

_FP_A = "a" * 64


class TestSha256File(unittest.TestCase):
    """文件哈希：比对的地基 —— 哈希错了什么都错。"""

    def test_hash_matches_direct(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"sagept-build-guard")
            path = Path(f.name)
        try:
            want = hashlib.sha256(b"sagept-build-guard").hexdigest()
            self.assertEqual(sha256_file(path), want)
        finally:
            path.unlink(missing_ok=True)

    def test_unreadable_returns_empty(self) -> None:
        # 读不了不给半个哈希装样子 —— 空串让上层走"判不了不加戏"分支
        self.assertEqual(sha256_file(Path("/nonexistent/sagept-core")), "")


class TestStaleCoreNote(unittest.TestCase):
    """四条腿：空指纹=旧编译 / 不一致=提示 / 找不到程序=不猜 / 一致=静默。"""

    _BIN = Path("/nonexistent")  # 多数腿不关心磁盘比对，给个不存在的路径

    def test_empty_fingerprint_means_old_build(self) -> None:
        # 新核心启动就会算定指纹，空 = 进程来自"有指纹功能之前"的编译
        note = stale_core_note("", self._BIN)
        self.assertIn("旧编译", note)
        self.assertIn("重新打开", note)

    def test_mismatch_warns(self) -> None:
        note = stale_core_note(_FP_A, self._BIN)
        self.assertIn("不一致", note)
        self.assertIn("重新打开", note)

    def test_no_binary_no_claim(self) -> None:
        # 本机找不到核心程序 → 没法比对 → 空串，不猜
        self.assertEqual(stale_core_note(_FP_A, None), "")

    def test_match_is_silent(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"x" * 1024)
            path = Path(f.name)
        try:
            self.assertEqual(stale_core_note(sha256_file(path), path), "")
        finally:
            path.unlink(missing_ok=True)


class TestBackendStatusDescribe(unittest.TestCase):
    """stale_note 进日志的那一跳：带上人话、干净时不加戏、未连接时不掺和。"""

    def test_stale_note_appended_when_ready(self) -> None:
        status = BackendStatus(ready=True, endpoint="127.0.0.1:1",
                               version="0.1.0-phase0", stale_note="核心进程是旧编译")
        self.assertIn("核心已连接", status.describe())
        self.assertIn("核心进程是旧编译", status.describe())

    def test_no_note_no_suffix(self) -> None:
        status = BackendStatus(ready=True, endpoint="127.0.0.1:1",
                               version="0.1.0-phase0")
        self.assertNotIn("⚠️", status.describe())

    def test_unready_ignores_note(self) -> None:
        status = BackendStatus(ready=False, error="x", stale_note="核心进程是旧编译")
        self.assertTrue(status.describe().startswith("核心未连接"))


class _FakeClient:
    """只够 health() 用的替身：端点地址 + 一份健康回执。"""

    def __init__(self, fingerprint: str) -> None:
        self.endpoint = SimpleNamespace(address="127.0.0.1:59999")
        self._fp = fingerprint

    def health(self) -> SimpleNamespace:
        return SimpleNamespace(
            healthy=True, version="0.1.0-phase0",
            audit_chain_state="VALID", build_fingerprint=self._fp)


class TestHealthComposesStaleNote(unittest.TestCase):
    """health() 把提示拼进 text（侧栏状态行看得见）并单列 stale_note。"""

    def setUp(self) -> None:
        with tempfile.NamedTemporaryFile(delete=False) as f:
            f.write(b"fake-core-binary")
            self._bin = Path(f.name)
        # 比对的"磁盘程序"换成临时文件 —— 测试不依赖真机的核心构建产物
        self._orig_find = api_provider_module.find_core_binary
        api_provider_module.find_core_binary = lambda: self._bin

    def tearDown(self) -> None:
        api_provider_module.find_core_binary = self._orig_find
        self._bin.unlink(missing_ok=True)

    def test_match_silent(self) -> None:
        provider = ApiProvider(_FakeClient(sha256_file(self._bin)))
        result = provider.health()
        self.assertNotIn("⚠️", result["text"])
        self.assertEqual(result["stale_note"], "")

    def test_mismatch_visible(self) -> None:
        provider = ApiProvider(_FakeClient(_FP_A))
        result = provider.health()
        self.assertIn("⚠️", result["text"])
        self.assertIn("重新打开", result["text"])
        self.assertIn("重新打开", result["stale_note"])


if __name__ == "__main__":
    unittest.main()
