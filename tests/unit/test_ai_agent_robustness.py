"""智能体二批（2026-10-02 运行健壮性）的循环层单测：假 provider 注入。

覆盖四件事：工具调用软闸（含续跑已用量）、单步重试的心跳与耗尽收尾、
单步超时（模型往返 + 工具等待）、绝对步数偏移。全部假桩，不联网不开子进程
—— 真模型下的表现归真机验收批（清单 DoD 如实划界）。
"""

from __future__ import annotations

import time
import unittest

from ai.assistant import Assistant, ChatLimits
from ai.core.errors import TransportError
from ai.llm.types import ChatChunk, ToolCall

from tests.unit.test_ai_assistant import RecordingPeer, _text_chunks


class ScriptedProvider:
    """按脚本逐次应答：脚本项是 chunk 列表（正常）或 Exception 实例（注入失败）。"""

    def __init__(self, script: list):
        self.script = script
        self.calls = 0

    def chat_stream(self, request):
        self.calls += 1
        item = self.script[self.calls - 1]
        if isinstance(item, Exception):
            raise item
        return iter(item)


def _multi_tool_chunks(calls: list[ToolCall]) -> list[ChatChunk]:
    """一帧模型回复带多个工具调用（软闸要在一轮里就撞上限）。"""
    chunks: list[ChatChunk] = []
    for i, call in enumerate(calls):
        chunks.append(ChatChunk(tool_call_delta=type(
            "TD", (), {"index": i, "id": call.id, "name": call.name,
                       "arguments_delta": call.arguments})()))  # type: ignore[arg-type]
    chunks.append(ChatChunk(finish_reason="tool_calls"))
    return chunks


def _assistant(provider) -> Assistant:
    return Assistant(provider, model="fake-model", system_prompt="纪律基座")


def _three_calls() -> list[ToolCall]:
    return [ToolCall(id=f"call-{i}", name="dns_records",
                     arguments='{"target": "example.com"}') for i in range(3)]


class TestToolCallSoftLimit(unittest.TestCase):
    """P0-2 工具软闸：运行累计触顶 → tool_call_limit 如实收尾（不许静默）。"""

    def test_stops_at_limit_within_one_iteration(self):
        peer = RecordingPeer(results=[{"task_id": "t1", "status": "succeeded"},
                                      {"task_id": "t2", "status": "succeeded"},
                                      {"task_id": "t3", "status": "succeeded"}])
        provider = ScriptedProvider([_multi_tool_chunks(_three_calls())])
        outcome = _assistant(provider).run(
            content="扫一遍", session_id="run-1", history=(), peer=peer,
            limits=ChatLimits(max_iterations=3, max_tool_calls=2))
        self.assertEqual(outcome.finish_reason, "tool_call_limit")
        self.assertEqual(len(outcome.tool_calls), 2)  # 第 3 次一发都不许再发
        self.assertEqual(len(peer.calls), 2)

    def test_resume_offset_counts_from_used(self):
        # 续跑段：已用 1 / 总上限 3 → 本段只许再发 2 次。
        peer = RecordingPeer(results=[{"task_id": "t2", "status": "succeeded"},
                                      {"task_id": "t3", "status": "succeeded"},
                                      {"task_id": "t4", "status": "succeeded"}])
        provider = ScriptedProvider([_multi_tool_chunks(_three_calls())])
        outcome = _assistant(provider).run(
            content="接着扫", session_id="run-1", history=(), peer=peer,
            limits=ChatLimits(max_iterations=3, max_tool_calls=3, tool_calls_used=1))
        self.assertEqual(outcome.finish_reason, "tool_call_limit")
        self.assertEqual(len(peer.calls), 2)

    def test_failures_count_toward_limit(self):
        # 失败的 dispatch 也计数（防止用报错刷免费调用）。
        peer = RecordingPeer(results=[TimeoutError("假超时"),
                                      {"task_id": "t2", "status": "succeeded"},
                                      {"task_id": "t3", "status": "succeeded"}])
        provider = ScriptedProvider([_multi_tool_chunks(_three_calls())])
        outcome = _assistant(provider).run(
            content="扫一遍", session_id="run-1", history=(), peer=peer,
            limits=ChatLimits(max_iterations=3, max_tool_calls=2))
        self.assertEqual(outcome.finish_reason, "tool_call_limit")
        self.assertEqual(len(peer.calls), 2)


class TestStepRetry(unittest.TestCase):
    """P0-1 单步重试：心跳必须发出去（不许静默重试），耗尽如实收尾。"""

    def test_retry_emits_and_exhausts_to_step_failed(self):
        events: list[tuple[str, dict]] = []
        provider = ScriptedProvider([
            TransportError("第 1 次网络抖动"),
            TransportError("第 2 次网络抖动"),
        ])
        outcome = _assistant(provider).run(
            content="扫一遍", session_id="run-1", history=(),
            peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=2, max_retries=1,
                              finish_on_step_failure=True),
            on_event=lambda kind, payload: events.append((kind, payload)))
        self.assertEqual(outcome.finish_reason, "step_failed")
        self.assertIn("连续 2 次失败", outcome.error)
        self.assertIn("网络抖动", outcome.error)
        retries = [p for k, p in events if k == "retry"]
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]["attempt"], 1)
        self.assertEqual(retries[0]["max"], 1)
        self.assertEqual(retries[0]["step"], 1)

    def test_chat_path_still_raises(self):
        # 对话路径（finish_on_step_failure=False）：错误原样抛给使用者。
        # max_retries=1 → 两次尝试都要脚本项；第二次抛出 = 耗尽，原样上天。
        provider = ScriptedProvider([TransportError("断网"), TransportError("还是断网")])
        with self.assertRaises(TransportError):
            _assistant(provider).run(
                content="在吗", session_id="chat-1", history=(),
                peer=RecordingPeer(),
                limits=ChatLimits(max_iterations=2, max_retries=1))

    def test_success_after_one_retry(self):
        provider = ScriptedProvider([
            TransportError("抖一下"),
            _text_chunks("好了"),
        ])
        outcome = _assistant(provider).run(
            content="扫一遍", session_id="run-1", history=(),
            peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=2, max_retries=2,
                              finish_on_step_failure=True))
        self.assertEqual(outcome.finish_reason, "stop")
        self.assertEqual(outcome.text, "好了")


if __name__ == "__main__":
    unittest.main()


class TestStepTimeout(unittest.TestCase):
    """P0-3 单步超时：模型往返与工具等待两级，话术必须诚实。"""

    def test_llm_roundtrip_times_out(self):
        class SlowProvider:
            def __init__(self, delay: float) -> None:
                self.delay = delay

            def chat_stream(self, request):
                time.sleep(self.delay)
                return iter(_text_chunks("迟到的话"))

        outcome = _assistant(SlowProvider(0.3)).run(
            content="扫一遍", session_id="run-1", history=(),
            peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=1, max_retries=0,
                              step_timeout_seconds=1,
                              finish_on_step_failure=True))
        # 0.3s 延迟 < 1s 上限：正常完成 —— 反向对照（守卫要真咬红）由
        # 下一条用超时档验证，这条先钉"不误伤正常慢思考"。
        self.assertEqual(outcome.finish_reason, "stop")

    def test_llm_roundtrip_timeout_bites(self):
        class StuckProvider:
            def chat_stream(self, request):
                time.sleep(1.5)  # 睡过 1s 上限：首块到达时 deadline 已过 → 必咬
                return iter(_text_chunks("永远到不了"))

        outcome = _assistant(StuckProvider()).run(
            content="扫一遍", session_id="run-1", history=(),
            peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=1, max_retries=0,
                              step_timeout_seconds=1,
                              finish_on_step_failure=True))
        self.assertEqual(outcome.finish_reason, "step_failed")
        self.assertIn("单步超过 1 秒", outcome.error)

    def test_tool_wait_timeout_is_honest(self):
        # 步超时打在工具等待上：话术必须说"任务仍在后台"，不许谎报失败；
        # 且这条 dispatch 计入软闸额度（与成功调用同价）。
        peer = RecordingPeer(results=[
            TimeoutError("等待核心响应「tool.invoke」超过 120.0s"),
            _text_chunks("收到"),
        ])
        provider = ScriptedProvider([
            _multi_tool_chunks(_three_calls()[:1]),
            _text_chunks("知道了"),
        ])
        events: list[tuple[str, dict]] = []
        outcome = _assistant(provider).run(
            content="扫一遍", session_id="run-1", history=(), peer=peer,
            limits=ChatLimits(max_iterations=2, max_tool_calls=1,
                              step_timeout_seconds=120),
            on_event=lambda kind, payload: events.append((kind, payload)))
        self.assertEqual(outcome.finish_reason, "stop")
        record = outcome.tool_calls[0]
        self.assertIn("仍在后台", record.error)
        self.assertIn("不要重复提交", record.error)
        self.assertIn("任务中心", record.error)


class TestIterationOffset(unittest.TestCase):
    """绝对步数：续跑段从已用量继续数，触顶判断与落库同一把尺子。"""

    def test_resume_counts_absolute(self):
        provider = ScriptedProvider([_text_chunks("第一段"), _text_chunks("第二段")])
        # 已走 5 步 / 总上限 7：本段只许再走 2 步（第 6、7 步）。
        outcome = _assistant(provider).run(
            content="接着干", session_id="run-1", history=(), peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=2, iterations_used=5))
        self.assertEqual(outcome.finish_reason, "stop")
        self.assertEqual(outcome.iterations, 6)

    def test_resume_hits_cap(self):
        provider = ScriptedProvider([
            _multi_tool_chunks(_three_calls()[:1]),   # 第 6 步调工具
            _multi_tool_chunks(_three_calls()[:1]),   # 第 7 步还想调 → 触顶
        ])
        outcome = _assistant(provider).run(
            content="接着干", session_id="run-1", history=(), peer=RecordingPeer(),
            limits=ChatLimits(max_iterations=2, iterations_used=5))
        self.assertEqual(outcome.finish_reason, "iteration_limit")
        self.assertEqual(outcome.iterations, 7)
