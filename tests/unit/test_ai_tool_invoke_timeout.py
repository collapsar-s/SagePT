"""tool.invoke 专线调用的超时契约守卫（2026-10-02 真机验收冒烟②咬红后立）。

缺陷史：核心 aiToolInvoke 要**等任务终态**才回话（aiToolWaitTimeout = 10min
+ 30s ctx 余量，core/internal/server/ai_dispatch.go），而循环里
peer.call("tool.invoke", ...) 没传 timeout，落进专线门面的 10 秒默认 ——
凡是超过 10 秒的工具（真实扫描都是分钟级），模型只会看到「等待核心响应
超时」，任务却在后台跑成功、没人收货。假 peer 没有时钟，单测/e2e 全绿；
只有真机冒烟能咬出来（实测：dns_records 任务 succeeded，模型却收到超时）。

本测试把「工具调用的等待上限 ≥ 核心等终态上限」钉成契约。
"""

from __future__ import annotations

import unittest

from ai.assistant import Assistant
from ai.llm.types import ToolCall
from tests.unit.test_ai_assistant import (
    FakeProvider,
    RecordingPeer,
    _text_chunks,
    _tool_chunks,
)

#: 核心侧等单工具终态的上限：aiToolWaitTimeout（10min）+ 其 ctx 余量（30s）。
#: Python 侧必须等得比它久，否则核心还在等任务、Python 先放弃。
CORE_TOOL_WAIT_CEILING = 630.0


class TimeoutRecordingPeer(RecordingPeer):
    """共享假件补记 timeout 实参（原假件只记 method/params）。"""

    def __init__(self, results: list | None = None) -> None:
        super().__init__(results)
        self.timeouts: list[float] = []

    def call(self, method, params=None, *, timeout=10.0):
        if method == "execution.check":
            return {"ok": True}
        self.timeouts.append(timeout)
        return super().call(method, params, timeout=timeout)


class TestToolInvokeTimeout(unittest.TestCase):
    def test_tool_invoke_waits_longer_than_core(self) -> None:
        call = ToolCall(id="t1", name="dns_records",
                        arguments='{"target": "example.com"}')
        provider = FakeProvider([
            _tool_chunks(call),
            _text_chunks("解析完成。"),
        ])
        peer = TimeoutRecordingPeer(results=[
            {"task_id": "task-1", "status": "succeeded", "summary": "ok"},
        ])
        Assistant(provider).run(  # type: ignore[arg-type]
            content="解析 example.com", session_id="s1", history=(), peer=peer,
            project_id="p1",
        )
        self.assertEqual(len(peer.timeouts), 1)
        self.assertGreaterEqual(
            peer.timeouts[0], CORE_TOOL_WAIT_CEILING,
            "tool.invoke 的等待上限低于核心等终态上限 —— 核心还在等任务，"
            "Python 先超时，模型看到假超时、任务成为没人收货的孤儿"
            "（真机冒烟②实锤：任务 succeeded、模型收到 10s 超时）",
        )


if __name__ == "__main__":
    unittest.main()
