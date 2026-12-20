"""ai.embedding.download 的单测：sha256 校验 / 下载幂等 / 坏文件阻断 / 出网台账。

**全程不触网、不备 570MB 真模型** —— 下载动作用注入的替身 fetch 落小文件，
校验清单用注入的小清单（生产路径默认 `PINNED_FILES`，两不耽误）。
手动下载的线程行为用替身 ensure_model 验，绝不真跑下载/真出网。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from ai.embedding import download as dl


def _spec(name: str, content: bytes) -> dl.ModelFile:
    """按内容造一个小指纹（与 PINNED_FILES 同形状）。"""
    return dl.ModelFile(name=name, size=len(content),
                        sha256=hashlib.sha256(content).hexdigest())


#: 替身"下载"落到磁盘的内容（任意小字节串即可；指纹按内容现算，保证自洽）
_CONTENT = {
    "a.bin": b"raw::a.bin",
    "b.json": b'{"beta": 1}',
    "c.txt": b"raw::c.txt",
}
TINY = tuple(_spec(name, raw) for name, raw in _CONTENT.items())


def _read_ledger(data_root: Path) -> list[dict]:
    path = dl.ledger_path(data_root)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class PinnedManifestTest(unittest.TestCase):
    """内置指纹清单本身的结构守卫（防手滑改坏一个字符）。"""

    def test_pinned_manifest_is_complete_and_wellformed(self) -> None:
        names = [spec.name for spec in dl.PINNED_FILES]
        self.assertIn("BAAI-bge-m3_quantized.onnx", names)
        self.assertIn("tokenizer.json", names)
        self.assertGreaterEqual(len(names), 5)
        self.assertEqual(len(names), len(set(names)), "清单里不许有重名文件")
        for spec in dl.PINNED_FILES:
            with self.subTest(file=spec.name):
                self.assertGreater(spec.size, 0)
                self.assertRegex(spec.sha256, r"^[0-9a-f]{64}$")
        onnx = next(spec for spec in dl.PINNED_FILES if spec.name.endswith(".onnx"))
        self.assertAlmostEqual(onnx.size, 570 * 1000 * 1000, delta=20 * 1000 * 1000,
                               msg="INT8 ONNX 应约 570MB（体积突变=换模型，必须整表重写）")
        self.assertEqual(dl.MODEL_DIM, 1024)
        self.assertTrue(dl.MODEL_REPO.startswith("hotchpotch/vespa-onnx-BAAI-bge-m3"),
                        "换下载源 = 换坐标系，必须走裁定并整表重写指纹")


class CheckDirTest(unittest.TestCase):
    """本地校验（verify_local / check_dir）的纯本地行为。"""

    def test_ok_dir_passes_and_corrupt_is_named(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for name, raw in _CONTENT.items():
                (d / name).write_bytes(raw)
            self.assertEqual(dl.check_dir(d, TINY), [])

            # 同长度篡改：绕不过 size 这道，只能栽在 sha256 上（A4 的逐文件校验）
            (d / "b.json").write_bytes(b"tampered!!!")
            problems = dl.check_dir(d, TINY)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn("b.json", problems[0])
            self.assertIn("sha256", problems[0])

    def test_missing_files_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            problems = dl.check_dir(Path(tmp), TINY)
            self.assertEqual(len(problems), len(TINY))
            self.assertTrue(all("缺失" in p for p in problems))

    def test_verify_local_uses_pinned_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 造一个"内容不对的 tokenizer_config.json"（小文件，可造）—— 必须被点名
            d = dl.model_dir(root)
            d.mkdir(parents=True)
            (d / "tokenizer_config.json").write_bytes(b"fake")
            presence = dl.verify_local(root)
            self.assertFalse(presence.ok)
            self.assertTrue(any("tokenizer_config.json" in p for p in presence.problems))


class EnsureModelTest(unittest.TestCase):
    """幂等主流程（替身 fetch，验收④下载侧 + 验收②引擎侧）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _fetch_ok(self, calls: list[int]):
        def _fetch(target_dir: Path, files, progress) -> int:
            calls.append(1)
            total = 0
            for spec in files:
                raw = _CONTENT[spec.name]
                (target_dir / spec.name).write_bytes(raw)
                total += len(raw)
            return total
        return _fetch

    def test_first_run_downloads_second_run_skips_network(self) -> None:
        calls: list[int] = []
        r1 = dl.ensure_model(self.root, fetch=self._fetch_ok(calls), files=TINY)
        self.assertEqual(r1.status, "downloaded")
        self.assertEqual(len(calls), 1)

        r2 = dl.ensure_model(self.root, fetch=self._fetch_ok(calls), files=TINY)
        self.assertEqual(r2.status, "already", "已就绪必须秒回且不再出网（幂等）")
        self.assertEqual(len(calls), 1, "第二次调用绝不能再触发下载")
        self.assertTrue((dl.model_dir(self.root) / "fingerprint.json").is_file())

    def test_corrupt_download_is_blocked_and_discarded(self) -> None:
        calls: list[int] = []

        def _fetch_corrupt(target_dir: Path, files, progress) -> int:
            calls.append(1)
            for name, raw in _CONTENT.items():
                (target_dir / name).write_bytes(raw)
            (target_dir / "b.json").write_bytes(b"replaced-by-attacker")  # 假模型文件
            return 123

        with self.assertRaises(dl.ModelDownloadBlocked) as ctx:
            dl.ensure_model(self.root, fetch=_fetch_corrupt, files=TINY)
        self.assertIn("b.json", str(ctx.exception))
        # 坏文件必须已作废删除（重跑安全），好文件不许误删
        self.assertFalse((dl.model_dir(self.root) / "b.json").is_file())
        self.assertTrue((dl.model_dir(self.root) / "a.bin").is_file())

        # 重跑（这次下载正确的）必须能恢复 —— 幂等重跑不产生重复
        r = dl.ensure_model(self.root, fetch=self._fetch_ok(calls), files=TINY)
        self.assertEqual(r.status, "downloaded")
        self.assertEqual(dl.check_dir(dl.model_dir(self.root), TINY), [])

    def test_download_exception_is_blocked_honestly(self) -> None:
        def _fetch_boom(target_dir: Path, files, progress) -> int:
            raise ConnectionError("网络断了")

        with self.assertRaises(dl.ModelDownloadBlocked) as ctx:
            dl.ensure_model(self.root, fetch=_fetch_boom, files=TINY)
        self.assertIn("网络断了", str(ctx.exception))
        self.assertFalse((dl.model_dir(self.root) / "a.bin").is_file(), "半截/未落文件不许残留")


class LedgerTest(unittest.TestCase):
    """出网台账（A5）：每次出网动作都要留下可查的账。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_events_recorded_with_network_flag(self) -> None:
        calls: list[int] = []

        def _fetch(target_dir: Path, files, progress) -> int:
            calls.append(1)
            for name, raw in _CONTENT.items():
                (target_dir / name).write_bytes(raw)
            return sum(len(raw) for raw in _CONTENT.values())

        dl.ensure_model(self.root, fetch=_fetch, files=TINY)   # 出网一次
        dl.ensure_model(self.root, fetch=_fetch, files=TINY)   # 已就绪（零出网）

        entries = _read_ledger(self.root)
        events = [e["event"] for e in entries]
        self.assertIn("download_start", events)
        self.assertIn("download_finish", events)
        self.assertIn("verify_ok", events)
        for e in entries:
            with self.subTest(event=e["event"]):
                self.assertRegex(e["ts"], r"^\d{4}-\d{2}-\d{2}T")
                self.assertEqual(e["model"], dl.MODEL_ID)
                self.assertIn("network", e)
        start = next(e for e in entries if e["event"] == "download_start")
        finish = next(e for e in entries if e["event"] == "download_finish")
        again = next(e for e in entries if e["event"] == "verify_ok")
        self.assertTrue(start["network"] and finish["network"], "真实下载必须记为出网")
        self.assertFalse(again["network"], "已就绪的本地校验不是出网")
        self.assertGreaterEqual(finish.get("bytes", 0), 1)

    def test_ledger_failure_never_breaks_download(self) -> None:
        # 台账路径指向一个目录 → open("a") 抛 IsADirectoryError（OSError 子类）
        # 模拟"账本写不了"，契约：只记 stderr，绝不把下载/校验流程炸掉。
        blocker = self.root / "not-a-ledger"
        blocker.mkdir()
        with unittest.mock.patch.object(dl, "ledger_path", return_value=blocker):
            dl._append_ledger(self.root, {"event": "download_start", "network": True})


class ManualDownloadTest(unittest.TestCase):
    """手动下载（2026-10-04 所有者裁定「改自动为手动」）。

    2026-10-04 起**没有自动下载**：启动路径绝不调用本模块的下载函数，
    下载只从 vector.download_model（弹窗 / 设置页按钮经核心转发）发起。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        # 模块级运行标记是全局的 —— 每条测试都还原，防串扰
        dl._DOWNLOAD_ACTIVE.clear()
        self.addCleanup(dl._DOWNLOAD_ACTIVE.clear)

    def test_auto_download_is_gone(self) -> None:
        """⚠️ 防回流钉子：自动下载的入口必须**不存在**，而不是"没人调用"。

        首启静默出网 600MB 是所有者明确否掉的形态 —— 谁把它加回来，
        这条先咬红。
        """
        self.assertFalse(hasattr(dl, "start_background_bootstrap"),
                         "start_background_bootstrap（首启自动下载）必须已拆除")
        self.assertFalse(hasattr(dl, "auto_download_enabled"),
                         "auto_download_enabled（自动下载开关）必须已拆除")
        self.assertFalse(hasattr(dl, "_AUTO_DOWNLOAD_ENV"))

    def test_model_looks_ready_uses_cheap_check(self) -> None:
        self.assertFalse(dl.model_looks_ready(self.root, files=TINY))
        target = dl.model_dir(self.root)
        target.mkdir(parents=True)
        for name, raw in _CONTENT.items():
            (target / name).write_bytes(raw)
        self.assertTrue(dl.model_looks_ready(self.root, files=TINY))

    def test_status_carries_repo_url_and_model_dir_even_when_missing(self) -> None:
        """三次补充（2026-10-04 所有者：来源写网址、位置写路径）的**源头钉子**：
        这两个是"客观事实"，与文件在不在无关（告知窗恰恰在没装时展示）——
        谁把 missing 态的这两个键改回报空，这里先咬红。"""
        st = dl.local_status(self.root, files=TINY)
        self.assertEqual(st["repo_url"], dl.MODEL_REPO_URL)
        self.assertTrue(st["repo_url"].startswith("https://huggingface.co/"))
        self.assertEqual(Path(st["model_dir"]), dl.model_dir(self.root))

    def test_start_background_download_runs_and_sets_event_on_success(self) -> None:
        ev = threading.Event()
        ran = threading.Event()

        def _fake_ensure(root, **kwargs):
            ran.set()
            return dl.EnsureResult(status="already")

        with unittest.mock.patch.object(dl, "ensure_model", _fake_ensure):
            result = dl.start_background_download(self.root, done_event=ev)
            self.assertTrue(result["started"], result)
            # ⚠️ **等待必须在 `with` 里面**：替身只在 with 期间有效，而线程是异步起的 ——
            # 出了 with 再等，线程可能还没被调度、替身已经撤掉，于是**真去下 570MB**
            # （2026-10-04 实测踩到：这条单测跑了 1 分半、真出网）。
            self.assertTrue(ran.wait(timeout=5), "后台线程必须真的跑起来")
            self.assertTrue(ev.wait(timeout=5),
                            "有结论必须置位 —— 否则建索引 watch 永远等（批次⑥ 那个坑）")
        self.assertFalse(dl.download_in_progress(), "跑完必须清掉运行标记")

    def test_start_background_download_sets_event_on_failure(self) -> None:
        """⚠️ **失败也要置位** —— 不然"模型永远下不来"会让 watch 永远等。"""
        ev = threading.Event()

        def _boom(root, **kwargs):
            raise dl.ModelDownloadBlocked("模拟：下载失败")

        with unittest.mock.patch.object(dl, "ensure_model", _boom):
            result = dl.start_background_download(self.root, done_event=ev)
            self.assertTrue(result["started"])
            # ⚠️ 同上：等结论必须在 with 里，出了 with 替身就没了
            self.assertTrue(ev.wait(timeout=5), "失败也必须置位")
        self.assertFalse(dl.download_in_progress())

    def test_second_trigger_while_running_is_refused(self) -> None:
        """幂等闸：已在下载中不再起第二个线程（防两份并发下载）。"""
        ev = threading.Event()
        release = threading.Event()
        entered = threading.Event()
        calls: list[int] = []

        def _slow_ensure(root, **kwargs):
            calls.append(1)
            entered.set()
            release.wait(timeout=5)
            return dl.EnsureResult(status="already")

        with unittest.mock.patch.object(dl, "ensure_model", _slow_ensure):
            first = dl.start_background_download(self.root, done_event=ev)
            self.assertTrue(first["started"])
            self.assertTrue(entered.wait(timeout=5))
            second = dl.start_background_download(self.root, done_event=None)
            self.assertFalse(second["started"], "下载中再次触发必须被幂等闸挡下")
            self.assertIn("正在后台下载", second["detail"])
            release.set()
            self.assertTrue(ev.wait(timeout=5))
        self.assertEqual(len(calls), 1, "第二个触发绝不能再跑一次 ensure_model")

    def test_local_status_reports_downloading(self) -> None:
        """下载中 → local_status 的 downloading=True + 人话 note（设置页的数据源）。"""
        release = threading.Event()
        entered = threading.Event()

        def _slow_ensure(root, **kwargs):
            entered.set()
            release.wait(timeout=5)
            return dl.EnsureResult(status="already")

        with unittest.mock.patch.object(dl, "ensure_model", _slow_ensure):
            dl.start_background_download(self.root)
            self.assertTrue(entered.wait(timeout=5))
            st = dl.local_status(self.root, files=TINY)
            self.assertTrue(st["downloading"])
            self.assertIn("正在后台下载", st["note"])
            release.set()
            import time as _time
            deadline = _time.monotonic() + 5
            while dl.download_in_progress() and _time.monotonic() < deadline:
                _time.sleep(0.02)
            self.assertFalse(dl.local_status(self.root, files=TINY)["downloading"])


class LocalStatusAndPlaceTest(unittest.TestCase):
    """向量批批次⑤（2026-10-03）：本机模型状态 + 离线手动放置。

    全程用注入的小清单（TINY）—— 绝不备 570MB 真模型。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write_into_model_dir(self, names: list[str]) -> None:
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        for name in names:
            (target / name).write_bytes(_CONTENT[name])

    # ---------------------------------------------------------------- 状态
    def test_missing_when_nothing_on_disk(self) -> None:
        st = dl.local_status(self.root, files=TINY)
        self.assertFalse(st["available"])
        self.assertEqual(st["state"], "missing")
        self.assertTrue(st["note"], "不可用时必须有人话原因")
        self.assertFalse(st["download_failed"])

    def test_ready_after_files_are_in_place(self) -> None:
        self._write_into_model_dir(list(_CONTENT))
        st = dl.local_status(self.root, files=TINY, deep=True)
        self.assertTrue(st["available"], st["note"])
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["note"], "")
        self.assertEqual(st["dim"], dl.MODEL_DIM)

    def test_invalid_when_a_file_is_corrupted(self) -> None:
        # 一个文件字节被改坏（大小也可能变）→ invalid，且原因原样带上
        # ⚠️ 2026-10-04 起判据要求"**曾经完整装好过**"（有指纹文件）才报 invalid ——
        # 光有文件缺/坏只能说明"没下完"，那是正常中间态（见
        # DownloadProgressStatusTest.test_interrupted_download_is_not_reported_as_broken）。
        self._write_into_model_dir(list(_CONTENT))
        (dl.model_dir(self.root) / "fingerprint.json").write_text("{}", encoding="utf-8")
        (dl.model_dir(self.root) / "a.bin").write_bytes(b"tampered!!")
        st = dl.local_status(self.root, files=TINY, deep=True)
        self.assertFalse(st["available"])
        self.assertEqual(st["state"], "invalid")
        self.assertIn("a.bin", st["note"])

    def test_shallow_check_is_size_only_but_never_claims_ready_on_missing(self) -> None:
        # 浅查（页面刷新）不做 sha256：同大小但内容被换掉时它咬不出来 ——
        # 这是**已知取舍**，但"缺文件"必须照旧报成不可用（missing，不是"就绪"）。
        self._write_into_model_dir(["a.bin"])
        st = dl.local_status(self.root, files=TINY)
        self.assertFalse(st["available"], "只放了一个文件不算就绪")

    # ---------------------------------------------------------------- 台账
    def test_last_download_failure_only_looks_at_the_last_entry(self) -> None:
        path = dl.ledger_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"event": "download_failed", "error": "旧故障"}) + "\n"
            + json.dumps({"event": "download_finish", "bytes": 10}) + "\n",
            encoding="utf-8")
        self.assertEqual(dl.last_download_failure(self.root), "",
                         "最后一条不是失败就不该报故障（三个月前的旧账不算数）")

    def test_last_download_failure_reports_and_flags(self) -> None:
        path = dl.ledger_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"event": "download_failed", "error": "连接超时"}) + "\n",
                        encoding="utf-8")
        st = dl.local_status(self.root, files=TINY)
        self.assertTrue(st["download_failed"])
        self.assertIn("连接超时", st["note"])

    # ---------------------------------------------------------------- 放置
    def test_place_local_copies_verifies_and_writes_fingerprint(self) -> None:
        src = self.root / "src"
        src.mkdir()
        for name, raw in _CONTENT.items():
            (src / name).write_bytes(raw)
        presence = dl.place_local(self.root, src, files=TINY)
        self.assertTrue(presence.ok, presence.problems)
        target = dl.model_dir(self.root)
        for name in _CONTENT:
            self.assertTrue((target / name).is_file(), f"{name} 必须已就位")
        self.assertTrue((target / "fingerprint.json").is_file(), "通过后要写指纹")
        self.assertTrue(dl.local_status(self.root, files=TINY, deep=True)["available"])

    def test_place_local_rejects_tampered_source(self) -> None:
        src = self.root / "src"
        src.mkdir()
        for name, raw in _CONTENT.items():
            (src / name).write_bytes(raw)
        (src / "b.json").write_bytes(b'{"beta": 999}')  # 大小不同 → 当场拒
        presence = dl.place_local(self.root, src, files=TINY)
        self.assertFalse(presence.ok)
        self.assertTrue(any("b.json" in p for p in presence.problems), presence.problems)
        self.assertFalse((dl.model_dir(self.root) / "fingerprint.json").is_file(),
                         "校验不过不许写指纹")

    def test_place_local_reports_missing_directory(self) -> None:
        presence = dl.place_local(self.root, self.root / "nope", files=TINY)
        self.assertFalse(presence.ok)
        self.assertTrue(any("目录不存在" in p for p in presence.problems))


class DeleteModelTest(unittest.TestCase):
    """删除模型（2026-10-04「能进也能出」）的文件半边：幂等、删得干净。

    在飞拒绝（下载中 / 建索引中）在 ai/__main__ 的 handler 编排层，由端到端
    与真机冒烟覆盖 —— 本类只钉纯文件行为。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        dl._DOWNLOAD_ACTIVE.clear()
        self.addCleanup(dl._DOWNLOAD_ACTIVE.clear)

    def test_delete_removes_model_dir_and_is_idempotent(self) -> None:
        target = dl.model_dir(self.root)
        target.mkdir(parents=True)
        for name, raw in _CONTENT.items():
            (target / name).write_bytes(raw)
        (target / "fingerprint.json").write_text("{}", encoding="utf-8")

        presence = dl.delete_local_model(self.root)
        self.assertTrue(presence.ok)
        self.assertFalse(target.exists(), "模型目录（含指纹文件）必须删干净")

        # 幂等：目录本来就不存在（重试 / 半截态收尾）也算成功，不抛错
        presence2 = dl.delete_local_model(self.root)
        self.assertTrue(presence2.ok)

    def test_delete_then_status_is_missing(self) -> None:
        target = dl.model_dir(self.root)
        target.mkdir(parents=True)
        for name, raw in _CONTENT.items():
            (target / name).write_bytes(raw)
        self.assertTrue(dl.local_status(self.root, files=TINY, deep=True)["available"])
        dl.delete_local_model(self.root)
        st = dl.local_status(self.root, files=TINY)
        self.assertEqual(st["state"], "missing", "删除后必须如实回到 missing")
        self.assertFalse(st["available"])


class DownloadProgressStatusTest(unittest.TestCase):
    """下载进度上报 + 「下载中不报故障」（2026-10-04 所有者裁定「要进度条」）。

    ⚠️ 判据里最要紧的两条：
    1. **半截文件必须算进"已下载"** —— 下载库把正在下的文件先写成
       `<模型目录>/.cache/huggingface/download/*.incomplete`，只看正式文件名
       进度就只有"0 → 97% → 100%"三跳；
    2. **下载中不许报成 invalid** —— 那是"文件坏 / 被掉包"的语义，下载中这么报
       会让界面弹"模型文件有问题"（真缺陷，2026-10-04 红框截图查出）。

    全程用注入的小清单（TINY），不触网、不备 570MB 真模型。
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        #: 直接用进程内的运行标记模拟"正在下载" —— 不起线程，免得测试变成时序题。
        #: ⚠️ 必须清干净：它是模块级的，漏掉会污染同一进程里后面的用例。
        self.addCleanup(dl._DOWNLOAD_ACTIVE.clear)

    def _partial(self, name: str, size: int) -> Path:
        """在 `.cache/huggingface/download/` 下造一个半截文件（下载库的真实落点）。"""
        d = dl.model_dir(self.root) / ".cache" / "huggingface" / "download"
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        p.write_bytes(b"x" * size)
        return p

    def test_progress_counts_partial_files_and_pinned_total(self) -> None:
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        (target / "c.txt").write_bytes(_CONTENT["c.txt"])       # 一个小文件已下完
        self._partial("blob.etag.incomplete", 20)               # 半截文件
        dl._DOWNLOAD_ACTIVE.set()

        st = dl.local_status(self.root, files=TINY)
        total = sum(spec.size for spec in TINY)
        self.assertTrue(st["downloading"])
        self.assertEqual(st["download_total_bytes"], total,
                         "分母 = 内置指纹清单的字节和（确定性，不依赖网络）")
        self.assertEqual(st["download_done_bytes"], len(_CONTENT["c.txt"]) + 20,
                         "半截文件必须算进已下载，否则进度只有几跳")

    def test_progress_is_zero_when_not_downloading(self) -> None:
        """不在下载 → 一律报 0：界面据此藏进度条，绝不拿陈旧字节冒充进度。"""
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        (target / "c.txt").write_bytes(_CONTENT["c.txt"])
        st = dl.local_status(self.root, files=TINY)
        self.assertFalse(st["downloading"])
        self.assertEqual(st["download_done_bytes"], 0)
        self.assertEqual(st["download_total_bytes"], 0)

    def test_downloading_is_not_reported_as_invalid(self) -> None:
        """下载中 = 正常中间态：state 报 missing，note 里不许出现"校验未通过"。"""
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        (target / "c.txt").write_bytes(_CONTENT["c.txt"])   # 只下完一个 → 有"缺失"
        dl._DOWNLOAD_ACTIVE.set()
        st = dl.local_status(self.root, files=TINY)
        self.assertEqual(st["state"], "missing",
                         "下载中报 invalid 会被界面读成「文件坏了」")
        self.assertNotIn("校验未通过", st["note"])
        self.assertIn("正在后台下载", st["note"])

    def test_files_lost_after_successful_install_is_invalid(self) -> None:
        """⚠️ 真故障不许被吞：**曾经完整装好过**（有指纹文件）现在却不齐 → invalid。

        指纹文件是"下载成功过"的凭据 —— 有它才说明"以前是好的、现在出事了"。
        """
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        (target / "fingerprint.json").write_text("{}", encoding="utf-8")
        (target / "c.txt").write_bytes(_CONTENT["c.txt"])
        (target / "a.bin").write_bytes(b"tampered")          # 内容被换 → sha256 不符
        st = dl.local_status(self.root, files=TINY, deep=True)
        self.assertFalse(st["downloading"])
        self.assertEqual(st["state"], "invalid")
        self.assertIn("校验未通过", st["note"])

    def test_interrupted_download_is_not_reported_as_broken(self) -> None:
        """⚠️ 反向腿：**从没下完整过**（没有指纹文件）时缺文件 = 没下完，不是坏了。

        2026-10-04 真机误报：一次下载被打断（4/5 个文件在、最大的没下完）→
        之后每次开软件都弹「模型文件有问题」。真相只是"没下完"，点下载就自愈。
        """
        target = dl.model_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        (target / "c.txt").write_bytes(_CONTENT["c.txt"])     # 只下完一个 → 其余"缺失"
        st = dl.local_status(self.root, files=TINY)
        self.assertFalse(st["downloading"])
        self.assertEqual(st["state"], "missing", "没下完不是故障")
        self.assertNotIn("校验未通过", st["note"])
        self.assertIn("还没下载完整", st["note"],
                      "要说清是「没下完」，不能笼统说「本机还没有模型文件」")
        self.assertEqual(st["model_id"], "",
                         "不可用时本机模型一律报空 → 界面显示「未就绪」"
                         "（跟着 state 走会让「下载中」与「被打断」两种显示）")

    def test_progress_ignores_stale_partial_from_previous_attempt(self) -> None:
        """⚠️ 进度只算**这一轮**写出来的字节。

        下载库每次尝试都用**随机名**新建临时文件，上一轮中断留下的孤儿既不会被
        复用也不会被清理。不过滤的话：一个 469MB 的孤儿会让进度一打开就是 83%，
        真下到一小半就顶到 100% 然后卡住不动（2026-10-04 真机实测）。
        """
        target = dl.model_dir(self.root)
        inc = target / ".cache" / "huggingface" / "download"
        inc.mkdir(parents=True, exist_ok=True)
        orphan = inc / "old.etag.aaaa1111.incomplete"
        orphan.write_bytes(b"x" * 5000)
        os.utime(orphan, (time.time() - 3600, time.time() - 3600))   # 一小时前 = 上一轮
        dl._DOWNLOAD_STARTED_AT = time.time()
        self.addCleanup(lambda: setattr(dl, "_DOWNLOAD_STARTED_AT", 0.0))
        (inc / "new.etag.bbbb2222.incomplete").write_bytes(b"y" * 2000)
        dl._DOWNLOAD_ACTIVE.set()

        st = dl.local_status(self.root, files=TINY)
        self.assertEqual(st["download_done_bytes"], 2000,
                         "只算本轮那个 2000 字节；孤儿 5000 不算")

    def test_stale_partials_are_discarded_before_download(self) -> None:
        """开跑前清掉上一轮的孤儿（省磁盘），**本轮那个必须留着**。"""
        inc = dl.model_dir(self.root) / ".cache" / "huggingface" / "download"
        inc.mkdir(parents=True, exist_ok=True)
        orphan = inc / "old.etag.aaaa1111.incomplete"
        orphan.write_bytes(b"x" * 100)
        os.utime(orphan, (time.time() - 3600, time.time() - 3600))
        started = time.time()                       # ← 与 start_background_download 同序
        current = inc / "new.etag.bbbb2222.incomplete"
        current.write_bytes(b"y" * 100)

        removed = dl._discard_stale_partials(dl.model_dir(self.root), started)
        self.assertEqual(removed, 1)
        self.assertEqual([p.name for p in inc.glob("*.incomplete")], [current.name],
                         "只删孤儿，本轮那个不能碰")

    def test_start_background_download_discards_stale_partials(self) -> None:
        """⚠️ **接线**断言：`start_background_download` 开跑前必须真的去清孤儿。

        光验 `_discard_stale_partials` 函数本身不算数 —— 把调用删掉照样绿。
        """
        inc = dl.model_dir(self.root) / ".cache" / "huggingface" / "download"
        inc.mkdir(parents=True, exist_ok=True)
        orphan = inc / "old.etag.aaaa1111.incomplete"
        orphan.write_bytes(b"x" * 100)
        os.utime(orphan, (time.time() - 3600, time.time() - 3600))
        ev = threading.Event()

        def _fake_ensure(root, **kwargs):
            return dl.EnsureResult(status="already")

        with unittest.mock.patch.object(dl, "ensure_model", _fake_ensure):
            result = dl.start_background_download(self.root, done_event=ev)
            self.assertTrue(result["started"])
            # 等结论也必须在 with 里（出了 with 替身就没了 → 会真出网，见上一条注释）
            self.assertTrue(ev.wait(timeout=5))
        self.assertFalse(orphan.exists(), "开跑前必须清掉上一轮的孤儿半截文件")

    def test_status_numbers_are_json_ints_not_floats(self) -> None:
        """⚠️ 跨语言契约：这几个字段 Go 侧是 `int64`，回 `0.0` 会让**整条 status 的
        JSON 解析失败**，而失败的样子是"AI 不在" —— 整块模型状态全空、看着像 AI 挂了。

        2026-10-04 e2e 实测踩到：`cannot unmarshal number 0.0 into Go struct field
        .download_stalled_seconds of type int64` → 6 条断言红。过一遍真实 JSON 编解码
        （`0` 与 `0.0` 在 JSON 里是两种东西），而不是只看 Python 里的类型。
        """
        dl._DOWNLOAD_ACTIVE.set()
        st = dl.local_status(self.root, files=TINY)
        back = json.loads(json.dumps(st))
        for key in ("download_done_bytes", "download_total_bytes",
                    "download_stalled_seconds", "dim"):
            with self.subTest(key=key):
                self.assertIsInstance(back[key], int, f"{key} 必须是 int")
                self.assertNotIsInstance(back[key], bool)

    def test_stalled_seconds_grow_when_bytes_stop(self) -> None:
        """静默时长要如实报（界面据此直说"没有新进展"）。"""
        dl._DOWNLOAD_ACTIVE.set()
        self.addCleanup(lambda: setattr(dl, "_PROGRESS_SAMPLE", None))
        st = dl.local_status(self.root, files=TINY)
        self.assertLess(st["download_stalled_seconds"], 2.0, "刚采样不该报停滞")
        # 把观测点往前挪 5 分钟 = 模拟"这 5 分钟一个字节没动"
        dl._PROGRESS_SAMPLE = (time.time() - 300, st["download_done_bytes"])
        st = dl.local_status(self.root, files=TINY)
        self.assertGreaterEqual(st["download_stalled_seconds"], 299.0)

    def test_dir_bytes_on_missing_dir_is_zero(self) -> None:
        """量不到就报 0，不抛错、更不许报成"下完了"。"""
        self.assertEqual(dl._dir_bytes(dl.model_dir(self.root)), 0)


if __name__ == "__main__":
    unittest.main()
