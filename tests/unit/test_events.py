"""核心事件桥的单测：节流发信号、后台收流标记脏、None 客户端安静等待。

跑法（与本目录其它用例相同）：

    .venv/bin/python -m unittest discover -s tests/unit -t .

需要 QApplication —— 离屏（offscreen）即可，不弹窗口。
"""

from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from app.ui.events import CoreEventBridge, StreamEdge  # noqa: E402
from app.infrastructure.rpc.gen.core.v1 import event_pb2  # noqa: E402

_APP = QApplication.instance() or QApplication([])


class TestCoreEventBridge(unittest.TestCase):
    def test_flush_emits_only_when_dirty(self) -> None:
        """事件是"该刷新了"的提示：脏了才发一次，没新事件不空发。"""
        bridge = CoreEventBridge(lambda: None)
        hits: list[int] = []
        bridge.changed.connect(lambda: hits.append(1))

        bridge._flush()  # noqa: SLF001 - 直接测节流逻辑，不起定时器
        self.assertEqual(hits, [])

        bridge._mark_dirty()  # noqa: SLF001
        bridge._flush()  # noqa: SLF001
        self.assertEqual(len(hits), 1)

        bridge._flush()  # noqa: SLF001 - 没有新事件，不再发
        self.assertEqual(len(hits), 1)

    def test_run_marks_dirty_on_stream_events(self) -> None:
        """后台线程从流里收到事件 → 标记脏（flush 负责发信号）。

        ⚠️ 打桩的客户端**只有 `event.SubscribeEvents`、没有 `task.WatchTasks`** ——
        这是刻意的：桥订的必须是**全量事件流**（首页要看到漏洞 / 项目 / 规则库
        的变化，任务专用流看不到）。哪天有人把桥改回订任务流，这里会
        直接 AttributeError 报出来，而不是悄悄退化成"首页只跟任务变"。
        """
        events = [event_pb2.Event(), event_pb2.Event()]
        client = SimpleNamespace(
            event=SimpleNamespace(SubscribeEvents=lambda _req: iter(events)),
            watch=lambda method, req: method(req),  # 与真客户端同形状
        )
        bridge = CoreEventBridge(lambda: client)
        bridge.start()
        deadline = time.time() + 3
        while time.time() < deadline:
            with bridge._lock:  # noqa: SLF001
                if bridge._dirty:
                    break
            time.sleep(0.05)
        with bridge._lock:  # noqa: SLF001
            self.assertTrue(bridge._dirty, "3 秒内应收到事件")
        bridge.stop()
        bridge._thread.join(timeout=2)
        self.assertFalse(bridge._thread.is_alive())

    def test_none_client_waits_quietly(self) -> None:
        """核心没连上：后台循环安静等待，start/stop 生命周期可正常退出。"""
        bridge = CoreEventBridge(lambda: None)
        bridge.start()
        bridge.stop()
        bridge._thread.join(timeout=2)
        self.assertFalse(bridge._thread.is_alive())


class TestStreamEdge(unittest.TestCase):
    """「断开 ⇄ 恢复」边沿检测（★ 2026-10-26 通知批）。

    通知只该在**状态翻转**时发：重连循环每次失败都看到"断着"，
    每次都喊就是刷屏。这里把翻转规则逐条钉死。
    """

    def test_first_connect_is_not_a_restore(self) -> None:
        """应用启动后的首次连上**不算恢复** —— "恢复"无从谈起。"""
        edge = StreamEdge()
        self.assertFalse(edge.restore())

    def test_lost_fires_once_per_loss(self) -> None:
        """断开只咬一次；重连循环里反复看到"还断着"不再咬。"""
        edge = StreamEdge()
        self.assertTrue(edge.lost())
        self.assertFalse(edge.lost())
        self.assertFalse(edge.lost())

    def test_restore_fires_once_after_loss(self) -> None:
        """断过之后恢复咬一次；恢复后再断再咬（状态机可循环）。"""
        edge = StreamEdge()
        self.assertTrue(edge.lost())
        self.assertTrue(edge.restore())
        self.assertFalse(edge.restore())
        self.assertTrue(edge.lost())
        self.assertTrue(edge.restore())


class TestCoreStreamSignals(unittest.TestCase):
    """桥级别的信号投放：断开恰好一次、启动首连不报恢复、没连过全程安静。"""

    def _stub_client(self, events: list) -> SimpleNamespace:
        return SimpleNamespace(
            event=SimpleNamespace(SubscribeEvents=lambda _req: iter(events)),
            watch=lambda method, req: method(req),  # 与真客户端同形状
        )

    def test_stream_end_emits_lost_once(self) -> None:
        """流被服务端关掉（= 核心退出）→ stream_lost 恰好一次、不报恢复。"""
        client = self._stub_client([event_pb2.Event(), event_pb2.Event()])
        holder = {"client": client}
        bridge = CoreEventBridge(lambda: holder["client"])
        lost: list[int] = []
        restored: list[int] = []
        bridge.stream_lost.connect(lambda: lost.append(1))
        bridge.stream_restored.connect(lambda: restored.append(1))
        bridge.start()
        deadline = time.time() + 3
        while time.time() < deadline and not lost:
            # ⚠️ 信号从后台线程**队列投递**到主线程 —— 单测没有运行中的事件循环，
            #    必须主动 processEvents() 才能把排队的信号送进槽。
            _APP.processEvents()
            time.sleep(0.02)
        # ⚠️ 断开后重连有 1 秒退避 —— 在窗口内切走客户端并停止，
        #    让"恢复"不可能发生，断言才钉得住。
        holder["client"] = None
        bridge.stop()
        bridge._thread.join(timeout=2)
        self.assertFalse(bridge._thread.is_alive())
        self.assertEqual(len(lost), 1, "流结束应恰好报一次断开（重试失败不再重复报）")
        self.assertEqual(restored, [], "启动首连不算恢复")

    def test_never_connected_stays_silent(self) -> None:
        """核心从头就没连上：两个状态信号都不发 —— 那是正常态，铃铛再喊是噪音。"""
        bridge = CoreEventBridge(lambda: None)
        lost: list[int] = []
        restored: list[int] = []
        bridge.stream_lost.connect(lambda: lost.append(1))
        bridge.stream_restored.connect(lambda: restored.append(1))
        bridge.start()
        time.sleep(0.2)
        bridge.stop()
        bridge._thread.join(timeout=2)
        self.assertEqual(lost, [])
        self.assertEqual(restored, [])

    def test_restart_after_stop_resumes_delivery(self) -> None:
        """stop() 之后再 start() 要能接回去（★ 2026-10-26 重启契约）。

        背景：验收脚本要"停桥做隔离实验"（验兜底轮询时切断事件流），
        实验做完把桥接回去 —— 旧线程是一次性的，start 必须换新线程接棒，
        否则停过一次的桥永远沉默，后面所有依赖事件推送的验收全部假失败。
        """
        events = [event_pb2.Event(), event_pb2.Event()]
        holder = {"client": self._stub_client(events)}
        bridge = CoreEventBridge(lambda: holder["client"])
        got: list = []
        bridge.event_received.connect(got.append)
        bridge.start()
        deadline = time.time() + 3
        while time.time() < deadline and len(got) < len(events):
            _APP.processEvents()
            time.sleep(0.02)
        self.assertEqual(len(got), len(events), "前置：首轮投递要通")

        # 隔离实验：停桥（等旧线程退场）→ 再启动 → 换一批新事件 → 还能收到
        bridge.stop()
        bridge._thread.join(timeout=2)
        holder["client"] = self._stub_client([event_pb2.Event()])
        bridge.start()
        deadline = time.time() + 3
        while time.time() < deadline and len(got) < len(events) + 1:
            _APP.processEvents()
            time.sleep(0.02)
        self.assertEqual(len(got), len(events) + 1, "重启后新事件要照常投递")
        bridge.stop()
        bridge._thread.join(timeout=2)

    def test_reconnect_catches_up_missed_events(self) -> None:
        """断线补拉（★ 2026-10-26）：重连窗口内错过的事件从 recent 捞回。

        真实形态（e2e 抓出）：核心重启后桥还在退避重连，事件在订阅建立前
        已发布 —— 总线不向新订阅者重放，不补拉就永远丢。重连成功后按
        「最后见过的时间戳」拉一次 recent，event_id 去重（补拉与在飞流
        可能交出同一条）。
        """
        e1 = event_pb2.Event(event_id="e1", type="task_status_changed",
                             timestamp_utc="2026-10-26T01:00:00Z")
        missed = event_pb2.Event(event_id="e2", type="ai_unavailable",
                                  timestamp_utc="2026-10-26T01:00:05Z")
        # e3 会出现在**补拉结果与在飞流两处**（订阅注册与 recent 快照之间
        # 没有原子性）—— 必须只喂一次
        e3 = event_pb2.Event(event_id="e3", type="ai_restored",
                             timestamp_utc="2026-10-26T01:00:08Z")

        holder: dict = {"client": self._stub_client([e1])}
        bridge = CoreEventBridge(lambda: holder["client"])
        got: list = []
        bridge.event_received.connect(got.append)
        bridge.start()
        deadline = time.time() + 3
        while time.time() < deadline and not got:
            _APP.processEvents()
            time.sleep(0.02)
        self.assertEqual([e.event_id for e in got], ["e1"], "首轮只喂 e1（不补拉）")

        # 重连：换客户端（新核心），流上只有 e3；recent 里有 e2+e3（e1 的
        # 时间戳是基准，核心按 >= 回 —— e1 靠 event_id 去重挡掉）。
        def _call(method, req, *a, **kw):
            return SimpleNamespace(events=[e1, missed, e3])

        client2 = self._stub_client([e3])
        # ⚠️ 桩要带上 GetRecentEvents（补拉的取数入口）—— 只给 SubscribeEvents
        #    会让补拉在属性访问时就 AttributeError 被静默吞掉（第一次就栽在这）。
        client2.event = SimpleNamespace(
            SubscribeEvents=client2.event.SubscribeEvents,
            GetRecentEvents=lambda: None)
        client2.call = _call
        holder["client"] = client2
        deadline = time.time() + 4
        while time.time() < deadline and not any(
                e.event_id == "e2" for e in got):
            _APP.processEvents()
            time.sleep(0.02)
        bridge.stop()
        bridge._thread.join(timeout=2)
        ids = [e.event_id for e in got]
        self.assertEqual(ids, ["e1", "e2", "e3"],
                         f"补拉要捞回错过的 e2，e1/e3 去重各喂一次：{ids}")


if __name__ == "__main__":
    unittest.main()
