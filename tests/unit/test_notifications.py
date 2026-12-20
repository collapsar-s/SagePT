"""通知中心（`app/ui/notifications.py`）的单元测试。

只钉两件事，都是**容易悄悄错**的地方：

1. **哪些事件该提醒、哪些不该** —— 尤其是 `task_status_changed`：
   它每次进度推进都会发，全都提醒会把铃铛刷屏；只有 `succeeded` 才算完成。
2. **开关真的管事** —— 关掉之后同一条事件不许再冒出来。

⚠️ 不写"界面长什么样"的测试：那属于 `scripts/dev/audit_ui.py`（离屏真机构造）。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from app.core import prefs
from app.ui import notifications as N


def _event(**kwargs):
    """造一条"长得像 proto Event"的对象（本模块只按属性取值，不认类型）。"""
    base = {
        "type": "",
        "payload": "",
        "task_id": "",
        "timestamp_utc": "2026-10-21T00:00:00Z",
        "project_id": "p1",
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestBuildItem(unittest.TestCase):
    """事件 → 通知的翻译表。"""

    def test_task_failed_makes_a_notification(self) -> None:
        item = N.build_item(_event(type="task_failed", task_id="abcdef1234567890"))
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_TASK_FAILED)
        self.assertEqual(item["title"], "任务失败")
        self.assertIn("abcdef12", item["text"])   # 只显示前 8 位
        self.assertEqual(item["page_key"], "task_center")

    def test_task_progress_does_not_notify(self) -> None:
        """运行中 / 等待中的状态变化**不产生通知**（否则同一个任务会刷屏）。"""
        for status in ("running", "pending", "queued", "paused", "cancelled"):
            with self.subTest(status=status):
                event = _event(type="task_status_changed",
                               payload=f'{{"status":"{status}","progress":40}}',
                               task_id="t1")
                self.assertIsNone(N.build_item(event))

    def test_task_succeeded_notifies_as_done(self) -> None:
        event = _event(type="task_status_changed",
                       payload='{"status":"succeeded","progress":100}',
                       task_id="t1")
        item = N.build_item(event)
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_TASK_DONE)
        self.assertEqual(item["title"], "任务完成")

    def test_mcp_rejected_carries_tool_and_reason(self) -> None:
        event = _event(type="mcp_call_rejected",
                       payload='{"tool":"port_scan","reason":"工具未授权"}')
        item = N.build_item(event)
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_DENIED)
        self.assertIn("port_scan", item["text"])
        self.assertIn("工具未授权", item["text"])

    def test_audit_degraded_uses_reason_as_text(self) -> None:
        event = _event(type="audit_degraded",
                       payload='{"reason":"task_start 的 committed 标记失败"}')
        item = N.build_item(event)
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_SYSTEM)
        self.assertIn("committed", item["text"])

    def test_broken_payload_does_not_crash(self) -> None:
        """payload 是坏 JSON 时不许抛异常 —— 事件流不能因为一条脏数据就断。"""
        item = N.build_item(_event(type="audit_degraded", payload="{不是 JSON"))
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_SYSTEM)

    def test_ai_unavailable_uses_reason_with_fallback(self) -> None:
        """AI 进程退出（★ 2026-10-26 接真）：带原因就说原因，没带就如实说在自动重启。"""
        item = N.build_item(_event(type="ai_unavailable",
                                   payload='{"reason":"进程退出：exit status 1"}'))
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_SYSTEM)
        self.assertIn("exit status 1", item["text"])
        fallback = N.build_item(_event(type="ai_unavailable"))
        assert fallback is not None
        self.assertIn("自动重启", fallback["text"])

    def test_ai_restored_names_model_when_known(self) -> None:
        """AI 恢复：模型名知道就说，不知道不编造（不冒充）。"""
        item = N.build_item(_event(type="ai_restored", payload='{"model":"fake-model"}'))
        assert item is not None
        self.assertEqual(item["kind"], N.KIND_SYSTEM)
        self.assertIn("fake-model", item["text"])
        bare = N.build_item(_event(type="ai_restored"))
        assert bare is not None
        self.assertNotIn("（模型", bare["text"])

    def test_other_event_types_are_silent(self) -> None:
        for event_type in ("project_created", "vuln_created",
                           "workflow_started", "poc_installed"):
            with self.subTest(type=event_type):
                self.assertIsNone(N.build_item(_event(type=event_type)))

    def test_every_notifiable_kind_has_a_switch_and_a_page(self) -> None:
        """每种通知都必须有开关归属、也能跳到某页（防"加了种类忘了配"）。"""
        self.assertEqual(set(N.KIND_PREF), set(N.KIND_PAGE))


class TestCenter(unittest.TestCase):
    """列表 / 未读数 / 开关过滤。"""

    def setUp(self) -> None:
        self.center = N.NotificationCenter()

    def test_unread_counts_and_mark_read(self) -> None:
        self.center.feed(_event(type="task_failed", task_id="t1"))
        self.center.feed(_event(type="task_failed", task_id="t2"))
        self.assertEqual(self.center.unread(), 2)
        self.assertEqual(len(self.center.items()), 2)
        self.center.mark_all_read()
        self.assertEqual(self.center.unread(), 0)
        self.assertEqual(len(self.center.items()), 2)   # 看过了不等于删掉

    def test_newest_first(self) -> None:
        self.center.feed(_event(type="task_failed", task_id="aaaa1111"))
        self.center.feed(_event(type="task_failed", task_id="bbbb2222"))
        self.assertIn("bbbb2222", self.center.items()[0]["text"])

    def test_switch_off_suppresses_that_kind_only(self) -> None:
        """关掉「任务失败」只影响失败类，完成类照常提醒。"""
        def fake_enabled(key: str) -> bool:
            return key != prefs.NOTIFY_TASK_FAILED

        with mock.patch.object(N.prefs, "notify_enabled", side_effect=fake_enabled):
            self.center.feed(_event(type="task_failed", task_id="t1"))
            self.center.feed(_event(type="task_status_changed",
                                    payload='{"status":"succeeded"}', task_id="t2"))
        self.assertEqual(len(self.center.items()), 1)
        self.assertEqual(self.center.items()[0]["kind"], N.KIND_TASK_DONE)

    def test_switch_off_produces_no_notification_at_all(self) -> None:
        with mock.patch.object(N.prefs, "notify_enabled", return_value=False):
            self.center.feed(_event(type="audit_degraded", payload='{"reason":"x"}'))
        self.assertEqual(self.center.items(), [])
        self.assertEqual(self.center.unread(), 0)

    def test_max_items_is_bounded(self) -> None:
        """长跑任务不许把内存撑大：超出上限丢最旧的。"""
        for i in range(N.MAX_ITEMS + 20):
            self.center.feed(_event(type="task_failed", task_id=f"t{i:08d}"))
        self.assertEqual(len(self.center.items()), N.MAX_ITEMS)


class TestPushSystem(unittest.TestCase):
    """客户端自产的系统类通知（★ 2026-10-26：核心断开 / 恢复）。"""

    def setUp(self) -> None:
        self.center = N.NotificationCenter()

    def test_push_system_makes_a_system_item(self) -> None:
        with mock.patch.object(N.prefs, "notify_enabled", return_value=True):
            self.center.push_system("核心断开", "与核心的连接已断开")
        self.assertEqual(self.center.unread(), 1)
        item = self.center.items()[0]
        self.assertEqual(item["kind"], N.KIND_SYSTEM)
        self.assertEqual(item["type"], N.CLIENT_STREAM_TYPE)
        self.assertEqual(item["title"], "核心断开")
        self.assertEqual(item["text"], "与核心的连接已断开")
        self.assertEqual(item["page_key"], N.KIND_PAGE[N.KIND_SYSTEM])
        # 时间是客户端现打的（与核心事件同口径格式化），不许是空串
        self.assertTrue(item["time"])

    def test_push_system_respects_switch(self) -> None:
        """「系统状态异常」开关在生成时判断：关掉就不再新增。"""
        with mock.patch.object(N.prefs, "notify_enabled", return_value=False):
            self.center.push_system("核心断开", "x")
        self.assertEqual(self.center.items(), [])
        self.assertEqual(self.center.unread(), 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
