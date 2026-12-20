"""ai.protocols 的单测：帧层 / 消息层 / serve 循环 / 出站白名单闸门。

全部用内存流（BytesIO / 桩函数），**不开子进程、不碰网络** ——
真机 Go↔Python 握手是 supervisor 层与端到端验收的事，两层各验各的。
"""

from __future__ import annotations

import io
import json
import struct
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

from ai.protocols import (
    CODE_INTERNAL_ERROR,
    CODE_INVALID_REQUEST,
    CODE_METHOD_NOT_FOUND,
    CODE_PARSE_ERROR,
    FrameError,
    FrameEOF,
    MAX_FRAME_SIZE,
    PeerCaller,
    RequestCancelled,
    RequestPeer,
    RPCError,
    error_response,
    notification,
    parse_message,
    read_frame,
    request,
    result_response,
    serve,
    write_frame,
)


def _frame(payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + payload


class CapturingStream:
    """线程安全收集写入帧的桩（serve 的应答来自工作线程，必须防撕）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.frames: list[bytes] = []

    def write(self, data: bytes) -> None:
        self._lock.acquire()
        try:
            self._buf = getattr(self, "_buf", b"") + data
            # 按帧边界切：只要缓冲里能凑出完整帧就收走
            while len(self._buf) >= 4:
                (n,) = struct.unpack(">I", self._buf[:4])
                if len(self._buf) < 4 + n:
                    break
                self.frames.append(self._buf[4:4 + n])
                self._buf = self._buf[4 + n:]
        finally:
            self._lock.release()

    def flush(self) -> None:  # pragma: no cover - 接口占位
        pass

    def wait_frames(self, count: int, timeout: float = 5.0) -> list[bytes]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if len(self.frames) >= count:
                    return list(self.frames)
            time.sleep(0.01)
        with self._lock:
            return list(self.frames)


class TestFraming(unittest.TestCase):
    def test_roundtrip(self) -> None:
        buf = io.BytesIO()
        write_frame(buf, "第一帧".encode())
        write_frame(buf, b"second")
        buf.seek(0)
        self.assertEqual(read_frame(buf), "第一帧".encode())
        self.assertEqual(read_frame(buf), b"second")

    def test_write_rejects_oversize(self) -> None:
        with self.assertRaises(FrameError):
            write_frame(io.BytesIO(), b"x" * (MAX_FRAME_SIZE + 1))

    def test_read_rejects_oversize_declared_by_peer(self) -> None:
        # 长度是**对端说的**：报一个超限长度，读端必须拒绝（不能照单全收去分配内存）
        stream = io.BytesIO(struct.pack(">I", MAX_FRAME_SIZE + 1))
        with self.assertRaises(FrameError):
            read_frame(stream)

    def test_read_eof(self) -> None:
        with self.assertRaises(FrameEOF):
            read_frame(io.BytesIO())

    def test_read_half_frame_is_eof(self) -> None:
        stream = io.BytesIO(_frame(b"abc")[:6])  # 有前缀、载荷缺一截
        with self.assertRaises(FrameEOF):
            read_frame(stream)


class TestMessages(unittest.TestCase):
    def test_classify_request_notification_response(self) -> None:
        req = parse_message(request(7, "tool.invoke", {"x": 1}))
        self.assertEqual(req["kind"], "request")
        self.assertEqual(req["id"], 7)

        notice = parse_message(notification("llm.chunk", {"delta": "…"}))
        self.assertEqual(notice["kind"], "notification")
        self.assertNotIn("id", notice)  # 通知没有 id：一个 id 对应一次完整请求

        resp = parse_message(result_response(7, {"ok": True}))
        self.assertEqual(resp["kind"], "response")

    def test_garbage_is_parse_error(self) -> None:
        with self.assertRaises(RPCError) as caught:
            parse_message("不是json".encode("utf-8"))
        self.assertEqual(caught.exception.code, CODE_PARSE_ERROR)

    def test_missing_jsonrpc_is_invalid_request(self) -> None:
        with self.assertRaises(RPCError) as caught:
            parse_message(b'{"id": 1, "method": "x"}')
        self.assertEqual(caught.exception.code, CODE_INVALID_REQUEST)

    def test_unclassifiable_is_invalid_request(self) -> None:
        with self.assertRaises(RPCError) as caught:
            parse_message(b'{"jsonrpc": "2.0"}')
        self.assertEqual(caught.exception.code, CODE_INVALID_REQUEST)


class TestServe(unittest.TestCase):
    """serve 循环：请求应答 / 未实现拒绝 / 异常成错误 / 通知不打扰。"""

    def _run(self, handlers: dict, incoming: list[bytes], expect: int) -> CapturingStream:
        out = CapturingStream()
        stream_in = io.BytesIO(b"".join(_frame(x) for x in incoming))
        worker = threading.Thread(
            target=serve, args=(stream_in, out, handlers), daemon=True)
        worker.start()
        frames = out.wait_frames(expect)
        self.assertEqual(len(frames), expect,
                         f"应答数量不对：{frames!r}")
        return out

    def test_answer_registered_method(self) -> None:
        out = self._run(
            {"health.ping": lambda params, peer: {"ok": True, "model": "m"}},
            [request(1, "health.ping", {})], 1)
        msg = parse_message(out.frames[0])
        self.assertEqual(msg["kind"], "response")
        self.assertEqual(msg["id"], 1)
        self.assertEqual(msg["result"], {"ok": True, "model": "m"})

    def test_unregistered_method_is_method_not_found(self) -> None:
        # "声明了但没实现"在结构上不可能：没登记的方法一律 METHOD_NOT_FOUND
        out = self._run({}, [request(2, "tool.invoke", {})], 1)
        msg = parse_message(out.frames[0])
        self.assertEqual(msg["error"]["code"], CODE_METHOD_NOT_FOUND)

    def test_rpc_error_from_handler_keeps_code(self) -> None:
        def boom(params: dict, peer: PeerCaller) -> dict:
            raise RPCError(CODE_INVALID_REQUEST, "参数不是人话")

        out = self._run({"m": boom}, [request(3, "m", {})], 1)
        msg = parse_message(out.frames[0])
        self.assertEqual(msg["error"]["code"], CODE_INVALID_REQUEST)
        self.assertEqual(msg["error"]["message"], "参数不是人话")

    def test_unexpected_exception_becomes_internal_error(self) -> None:
        # 未预期的异常也要变成**有内容**的错误应答，而不是让线挂死
        def boom(params: dict, peer: PeerCaller) -> dict:
            raise ValueError("手滑")

        out = self._run({"m": boom}, [request(4, "m", {})], 1)
        msg = parse_message(out.frames[0])
        self.assertEqual(msg["error"]["code"], CODE_INTERNAL_ERROR)
        self.assertIn("手滑", msg["error"]["message"])

    def test_cancel_notification_flips_handler_cancelled(self) -> None:
        """取消帧（10-27 bug 审查 #7）：handler 跑着时对端发 cancel 通知，
        RequestPeer.cancelled() 必须翻转 —— 取消的对话/草稿要能就地收手，
        不再烧 token、不再经 tool.invoke 真建任务。"""
        started = threading.Event()
        observed: list[bool] = []

        def slow_handler(params: dict, peer) -> dict:
            started.set()
            deadline = time.time() + 5
            while not peer.cancelled() and time.time() < deadline:
                time.sleep(0.01)
            observed.append(peer.cancelled())
            return {"ok": True}

        out = self._run(
            {"llm.chat": slow_handler},
            [request(42, "llm.chat", {}), notification("cancel", {"req_id": 42})], 1)
        self.assertEqual(observed, [True], "取消帧必须把在跑的 handler 拦下来")
        msg = parse_message(out.frames[0])
        self.assertEqual(msg["kind"], "response")
        self.assertEqual(msg["result"], {"ok": True})

    def test_cancel_for_unknown_request_is_ignored(self) -> None:
        # 迟到 / 对不上号的取消不炸线（handler 已结束或根本没有这个请求）
        self._run({}, [notification("cancel", {"req_id": 999})], 0)

    def test_request_peer_cancelled_without_registry_is_false(self) -> None:
        # 直构造门面（单测桩形态）没接取消登记 —— 恒 False，行为与原来一致
        peer = RequestPeer(PeerCaller(lambda payload: None), lambda payload: None, 7)
        self.assertFalse(peer.cancelled())

    def test_notification_gets_no_reply(self) -> None:
        out = self._run({}, [notification("llm.chunk", {"delta": "…"})], 0)
        self.assertEqual(out.frames, [])

    def test_peer_notify_streams_before_response(self) -> None:
        # 回归（2026-09-27 真机验收抓到）：RequestPeer.notify 用了 notification()
        # 但 import 漏了 —— 流式增量一发就 NameError，整轮对话变内部错误。
        # 这个 bug 类只有"真的走一遍 handler 里发通知"才抓得住，桩测不出来。
        def handler(params: dict, peer: PeerCaller) -> dict:
            peer.notify("llm.chunk", {"delta": "你好"})
            return {"text": "你好"}

        out = self._run({"llm.chat": handler}, [request(9, "llm.chat", {})], 2)
        notice = parse_message(out.frames[0])
        resp = parse_message(out.frames[1])
        self.assertEqual(notice["kind"], "notification")
        self.assertEqual(notice["method"], "llm.chunk")
        self.assertEqual(notice["params"]["delta"], "你好")
        # 通知必须带 req_id：核心靠它把增量归到正确的请求上（§3.2.3）
        self.assertEqual(notice["params"]["req_id"], 9)
        self.assertEqual(resp["kind"], "response")
        self.assertEqual(resp["id"], 9)
        self.assertEqual(resp["result"], {"text": "你好"})


class TestCancellableOutboundCall(unittest.TestCase):
    def test_parent_cancel_sends_cancel_frame_for_outbound_request(self) -> None:
        """父对话取消时，Python→Core 的在途能力请求必须带 req_id 停手。

        只丢掉本地等待不够：Core 若没收到 cancel，仍会继续生成报告/草稿或
        启动运行。这里用真正 PeerCaller 验证请求帧与取消帧严格配对。
        """
        cancel = threading.Event()
        failures: list[BaseException] = []
        frames: list[bytes] = []
        peer = PeerCaller(frames.append, outbound_allowed={"capability.invoke"})

        def worker() -> None:
            try:
                peer.call(
                    "capability.invoke", {"capability_id": "workflow.draft.create"},
                    timeout=5, cancel_when=cancel.is_set)
            except RequestCancelled as exc:
                failures.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 2
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(frames), 1, "应先发出 capability.invoke 请求帧")
        request_msg = parse_message(frames[0])
        cancel.set()
        thread.join(timeout=2)

        self.assertFalse(thread.is_alive(), "取消后出站等待必须立即结束")
        self.assertEqual(len(failures), 1)
        self.assertEqual(len(frames), 2, "取消时必须再发一个 cancel 通知帧")
        cancel_msg = parse_message(frames[1])
        self.assertEqual(cancel_msg["kind"], "notification")
        self.assertEqual(cancel_msg["method"], "cancel")
        self.assertEqual(cancel_msg["params"]["req_id"], request_msg["id"])


class TestPeerCaller(unittest.TestCase):
    def test_empty_allowlist_blocks_write_before_any_byte(self) -> None:
        # 铁律 3 的落点：白名单检查在**写线之前** —— 违规调用连一个字节都发不出去
        sent: list[bytes] = []
        peer = PeerCaller(sent.append, outbound_allowed=frozenset())
        with self.assertRaises(PermissionError):
            peer.call("tool.invoke", {"tool": "port_scan"})
        self.assertEqual(sent, [], "违规调用一个字节都不许发出")

    def test_allowed_call_roundtrip(self) -> None:
        cell: dict = {}

        def fake_wire(payload: bytes) -> None:
            msg = json.loads(payload.decode())
            # 桩"对端"：收到请求立即回一个 result
            cell["peer"].deliver(parse_message(result_response(msg["id"], {"task_id": "t1"})))

        peer = PeerCaller(fake_wire, outbound_allowed=["tool.invoke"])
        cell["peer"] = peer
        self.assertEqual(peer.call("tool.invoke", {"tool": "port_scan"}), {"task_id": "t1"})

    def test_error_response_raises_rpc_error(self) -> None:
        cell: dict = {}

        def fake_wire(payload: bytes) -> None:
            msg = json.loads(payload.decode())
            cell["peer"].deliver(parse_message(error_response(msg["id"], -32601, "核心侧拒绝")))

        peer = PeerCaller(fake_wire, outbound_allowed=["tool.invoke"])
        cell["peer"] = peer
        with self.assertRaises(RPCError) as caught:
            peer.call("tool.invoke", {})
        self.assertEqual(caught.exception.code, -32601)
        self.assertEqual(caught.exception.message, "核心侧拒绝")

    def test_timeout_when_peer_never_answers(self) -> None:
        peer = PeerCaller(lambda payload: None, outbound_allowed=["tool.invoke"])
        with self.assertRaises(TimeoutError):
            peer.call("tool.invoke", {}, timeout=0.1)


class TestHealthPingHandler(unittest.TestCase):
    """ai.__main__ 的 health.ping：进程活着（ok）与配置能用（config_ok）分开报。"""

    def test_ping_reports_real_config(self) -> None:
        from ai.__main__ import _health_ping

        result = _health_ping({}, None)
        self.assertTrue(result["ok"])
        self.assertIsInstance(result["config_ok"], bool)
        # 仓库自带 openai 模板通道：配置正常时应如实报出通道与模型
        if result["config_ok"]:
            self.assertGreaterEqual(result["channels"], 1)
            self.assertTrue(result["model"])


class TestChannelSelection(unittest.TestCase):
    """llm.chat 的通道选择（第九批：对话内换模型）。

    全程打桩（load_channels / load_channel_key / build_provider / Assistant），
    不读本机配置、不发网络请求 —— 验的是"选了谁就用谁"这条接线。
    """

    @staticmethod
    def _fake_channels():
        from ai.core.config import LLMEndpoint

        endpoint_a = LLMEndpoint(
            channel_id="ch-a", display_name="通道甲", provider="openai_compat",
            base_url="https://a.example/v1", model="model-a")
        endpoint_b = LLMEndpoint(
            channel_id="ch-b", display_name="通道乙", provider="anthropic",
            base_url="https://b.example", model="model-b")

        class FakeChannels:
            default_id = "ch-a"
            by_id = {"ch-a": endpoint_a, "ch-b": endpoint_b}

            def default(self):
                return endpoint_a

            def get(self, channel_id):
                from ai.core.errors import ConfigError

                try:
                    return self.by_id[channel_id]
                except KeyError:
                    raise ConfigError(
                        f"没有叫 {channel_id!r} 的模型服务通道",
                        what_i_was_doing="按通道 id 找模型服务配置") from None

        return FakeChannels()

    def test_build_assistant_uses_requested_channel(self) -> None:
        import ai.__main__ as entry
        import ai.assistant.service as service
        import ai.llm as llm_pkg

        channels = self._fake_channels()
        captured: dict = {}

        class FakeAssistant:
            def __init__(self, provider, *, model="", tools=(), system_prompt=None):
                captured["assistant_model"] = model
                captured["assistant_tools"] = tools

        def fake_build_provider(endpoint, api_key):
            captured["endpoint"] = endpoint
            captured["key"] = api_key
            return object()

        def fake_load_key(root, cid, *, is_default):
            captured["key_load"] = (cid, is_default)
            return "key"

        with unittest.mock.patch.object(entry, "load_channels", lambda root: channels), \
             unittest.mock.patch.object(entry, "load_channel_key", fake_load_key), \
             unittest.mock.patch.object(llm_pkg, "build_provider", fake_build_provider), \
             unittest.mock.patch.object(service, "Assistant", FakeAssistant):
            _, channel = entry._build_chat_assistant(Path("/tmp"), "ch-b")

        self.assertEqual(captured["endpoint"].channel_id, "ch-b")
        self.assertEqual(captured["key_load"], ("ch-b", False))
        self.assertEqual(captured["assistant_model"], "model-b")
        self.assertEqual(channel.channel_id, "ch-b")

    def test_build_assistant_empty_means_default(self) -> None:
        import ai.__main__ as entry
        import ai.assistant.service as service
        import ai.llm as llm_pkg

        channels = self._fake_channels()
        captured: dict = {}

        class FakeAssistant:
            def __init__(self, provider, *, model="", tools=(), system_prompt=None):
                captured["assistant_model"] = model
                captured["assistant_tools"] = tools

        with unittest.mock.patch.object(entry, "load_channels", lambda root: channels), \
             unittest.mock.patch.object(entry, "load_channel_key",
                                        lambda *a, **k: None), \
             unittest.mock.patch.object(llm_pkg, "build_provider", lambda e, k: object()), \
             unittest.mock.patch.object(service, "Assistant", FakeAssistant):
            _, channel = entry._build_chat_assistant(Path("/tmp"), "")

        self.assertEqual(channel.channel_id, "ch-a")
        self.assertEqual(captured["assistant_model"], "model-a")

    def test_unknown_channel_error_names_the_missing_id(self) -> None:
        import ai.__main__ as entry

        channels = self._fake_channels()
        with unittest.mock.patch.object(entry, "load_channels", lambda root: channels):
            with self.assertRaises(Exception) as caught:
                entry._build_chat_assistant(Path("/tmp"), "不存在的")
        self.assertIn("不存在的", str(caught.exception))

    def test_build_assistant_passes_tool_list_through(self) -> None:
        """清单必须**穿过构造入口**交到执行件（缺这一步清单就到不了模型）。

        ⚠️ 这条与 `test_tool_list_reaches_the_model_request` 是**两段**：
        那条验"给了执行件就会进请求体"，这条验"构造入口真的会把它给执行件"。
        只写前一条时，把构造入口那一步摘掉**照样全绿** —— 反向对照验出来的。
        """
        import ai.__main__ as entry
        import ai.assistant.service as service
        import ai.llm as llm_pkg
        from ai.llm.types import ToolSpec

        channels = self._fake_channels()
        captured: dict = {}

        class FakeAssistant:
            def __init__(self, provider, *, model="", tools=(), system_prompt=None):
                captured["tools"] = tools

        spec = ToolSpec(name="port_scan", description="端口扫描（内置）",
                        parameters={"type": "object", "properties": {}})
        with unittest.mock.patch.object(entry, "load_channels", lambda root: channels), \
             unittest.mock.patch.object(entry, "load_channel_key", lambda *a, **k: None), \
             unittest.mock.patch.object(llm_pkg, "build_provider", lambda e, k: object()), \
             unittest.mock.patch.object(service, "Assistant", FakeAssistant):
            entry._build_chat_assistant(Path("/tmp"), "", (spec,))

        self.assertEqual([t.name for t in captured["tools"]], ["port_scan"])

    def test_llm_chat_forwards_channel_id(self) -> None:
        import ai.__main__ as entry

        captured: dict = {}

        class FakeAssistant:
            def run(self, **kwargs):
                captured["run_kwargs"] = kwargs
                return _FakeOutcome()

        class _FakeOutcome:
            def to_dict(self):
                return {"text": "好的", "model": "model-b"}

        def fake_build(data_root, channel_id="", tools=()):
            captured["channel_id"] = channel_id
            captured["tools"] = tools
            return FakeAssistant(), None

        with unittest.mock.patch.object(entry, "_build_chat_assistant", fake_build), \
             unittest.mock.patch.object(entry, "_data_root", lambda _explicit: Path("/tmp")):
            result = entry._llm_chat(
                {"content": "你好", "execution_auth": "auth-1", "channel_id": " ch-b "},
                None)

        self.assertEqual(captured["channel_id"], "ch-b")
        self.assertEqual(captured["run_kwargs"]["execution_auth"], "auth-1")
        self.assertNotIn("project_id", captured["run_kwargs"])
        self.assertNotIn("session_id", captured["run_kwargs"])
        self.assertNotIn("user_message_id", captured["run_kwargs"])
        self.assertEqual(result["model"], "model-b")


class TestOutboundPolicy(unittest.TestCase):
    """ai 进程的出站白名单：只读方法 + 唯一一条设计裁定的状态上报。"""

    def test_outbound_allowed_is_exactly_the_read_only_set(self) -> None:
        from ai.__main__ import OUTBOUND_ALLOWED

        # 只允许这五条：
        #   tool.invoke      —— 智能体干活。核心把它翻译成一次建任务（审计三段式
        #                       在核心侧，AI 层自己碰不到库）；
        #   capability.invoke —— AI 对话调平台能力的唯一入口（2026-12-11）；
        #                       能力编号、会话项目、调用方与智能体权限由核心判定；
        #   knowledge.search —— AI 查本机知识库（2026-10-02，只读、不建任务）；
        #   knowledge.chunks —— AI 取切片原文建索引（2026-10-03，只读）；
        #   knowledge.vector_report —— 向量状态上报（2026-10-03）。唯一一条
        #                       "写"：写的是**向量状态表**（vector_status /
        #                       vector_collections），不是知识库内容 —— 设计
        #                       既定降级「状态表 + 对账」的核心侧通道
        #                       （V6.2 §6.3.2）。知识库**内容**的写入口
        #                       永远不许进这里（§8.2 铁律 3 + 设计 §7）。
        self.assertEqual(
            OUTBOUND_ALLOWED,
            frozenset({"execution.check", "capability.invoke", "tool.invoke"}),
        )
        for legacy in (
            "knowledge.search",
            "knowledge.chunks",
            "knowledge.vector_report",
            "rag.search",
            "vector.rebuild",
        ):
            self.assertNotIn(legacy, OUTBOUND_ALLOWED)

    def test_outbound_allowlist_matches_the_core_gate(self) -> None:
        """两侧白名单必须**同源**：Python 放行的每一条，核心闸门都得认。

        为什么必须跨语言断言：两侧各写一份清单，迟早漂移。漂移的两个方向都坑 ——
        Python 放行、核心没登记 → 每次都调不通（fail-closed 会拒，但表现为
        "AI 查不了知识库"，只在真机上看得见）；核心放行、Python 不放 →
        核心白开一扇门，等于把闸门的宽度交给一份没人读的表。
        """
        import re
        from pathlib import Path

        from ai.__main__ import OUTBOUND_ALLOWED

        root = Path(__file__).resolve().parents[2]  # tests/unit/x.py → 仓库根
        src = (root / "core/internal/aibridge/whitelist.go").read_text(encoding="utf-8")
        block = src.split("var peerAllowedMethods", 1)[1].split("}", 1)[0]
        core = set(re.findall(r'"([^"]+)"\s*:\s*true', block))
        # P1 没有任何放行项；两侧都必须为空，不能悄悄回退到旧全局入口。
        self.assertEqual(set(OUTBOUND_ALLOWED), core)

    def test_main_wires_handler_and_allowlist(self) -> None:
        # main() 里把 health.ping 挂上注册表、把白名单接进 serve ——
        # 用源码断言钉住接线（serve 的 handlers 是运行时组装的，测不到实例）
        import inspect
        from ai import __main__ as entry

        src = inspect.getsource(entry.main)
        self.assertIn('"health.ping": _health_ping', src)
        self.assertIn("outbound_allowed=OUTBOUND_ALLOWED", src)


class TestChatToolList(unittest.TestCase):
    """核心下发的「本轮能力清单」→ 模型侧工具规格（2026-09-28）。

    背景：在此之前核心发的 `llm.chat` 载荷里**根本没有 tools** ——
    模型拿不到任何工具，"AI 自己动手建任务"在真机上一歩都走不到
    （协议 / 执行 / 审计 / 回显全都写好了，只是没人喂清单）。

    ⚠️ **判据不在这层**：给不给、给哪些由核心决定（唯一出处
    `core/internal/tools.AITools`）。所以这一组刻意不验"排除了哪个风险级别" ——
    在这一层再判一次就是第二个真相源（本项目同类缺陷已出过两次）。
    """

    _SAMPLE = [
        {"alias": "port_scan", "name": "内置 portscan", "display_name": "端口扫描（内置）",
         "description": "TCP 连接探测：常用端口或任务指定的端口集", "risk_level": "low",
         "parameters": {"type": "object", "properties": {"target": {"type": "string"}},
                        "required": ["target"], "additionalProperties": False}},
        {"alias": "t-aaaa", "name": "t-aaaa", "display_name": "外部 我的 nmap",
         "description": "外部工具：本机 nmap", "risk_level": "high",
         "parameters": {"type": "object", "properties": {}}},
    ]

    def test_tool_specs_translate_alias_and_schema(self) -> None:
        from ai.__main__ import _tool_specs

        specs = _tool_specs(self._SAMPLE)
        self.assertEqual([s.name for s in specs], ["port_scan", "t-aaaa"])
        # 参数表原样带过去（模型按它填参）
        self.assertEqual(specs[0].parameters["required"], ["target"])
        self.assertFalse(specs[0].parameters["additionalProperties"])

    def test_description_carries_display_name_and_risk(self) -> None:
        from ai.__main__ import _tool_specs

        specs = _tool_specs(self._SAMPLE)
        self.assertIn("端口扫描（内置）", specs[0].description)
        self.assertIn("TCP 连接探测", specs[0].description)
        # 风险级别**原样透出**（不翻中文）：模型判断"要不要先问一句"用的就是它
        self.assertIn("low", specs[0].description)
        self.assertIn("high", specs[1].description)

    def test_translation_only_does_not_filter_or_invent(self) -> None:
        """本层**只翻译**：不按风险级别过滤，也不补默认工具。"""
        from ai.__main__ import _tool_specs

        # 高风险照旧翻译 —— 要不要给是核心的判据，不是这里的
        self.assertEqual(len(_tool_specs(self._SAMPLE)), 2)
        # 空清单就是空，不许"顺手补几个默认工具"
        self.assertEqual(_tool_specs([]), ())
        self.assertEqual(_tool_specs(None), ())
        self.assertEqual(_tool_specs("port_scan"), ())

    def test_malformed_items_are_skipped_not_fatal(self) -> None:
        """形状不对的项跳过：核心侧缺陷不该让整轮对话起不来。"""
        from ai.__main__ import _tool_specs

        specs = _tool_specs([1, "x", {}, {"alias": "  "}, {"alias": "ok"}])
        self.assertEqual([s.name for s in specs], ["ok"])
        # 缺 parameters 时给空对象（下游要把它当 JSON Schema 用，不能是 None）
        self.assertEqual(specs[0].parameters, {})

    def test_capability_id_is_preserved(self) -> None:
        """能力清单的稳定标识必须原样进入 ToolSpec，否则会退化成技能调用。"""
        from ai.__main__ import _tool_specs

        specs = _tool_specs([{
            "alias": "knowledge_search",
            "capability_id": "knowledge.search",
            "display_name": "检索知识库",
            "description": "按需检索",
            "parameters": {"type": "object", "properties": {}},
        }])
        self.assertEqual(specs[0].capability_id, "knowledge.search")

    def test_llm_chat_forwards_tool_list_to_assistant(self) -> None:
        """_llm_chat 必须把载荷里的 tools 翻好、交给执行件。"""
        import ai.__main__ as entry

        captured: dict = {}

        class _FakeOutcome:
            def to_dict(self):
                return {"text": "好的", "model": "model-a"}

        class FakeAssistant:
            def run(self, **kwargs):
                captured["run_kwargs"] = kwargs
                return _FakeOutcome()

        def fake_build(data_root, channel_id="", tools=()):
            captured["tools"] = tools
            return FakeAssistant(), None

        with unittest.mock.patch.object(entry, "_build_chat_assistant", fake_build), \
             unittest.mock.patch.object(entry, "_data_root", lambda _explicit: Path("/tmp")):
            entry._llm_chat(
                {"content": "扫一下 example.com", "execution_auth": "auth-1",
                 "tools": self._SAMPLE},
                None)

        tools = captured["tools"]
        self.assertEqual([t.name for t in tools], ["port_scan", "t-aaaa"])
        self.assertIn("端口扫描（内置）", tools[0].description)
        self.assertEqual(captured["run_kwargs"]["execution_auth"], "auth-1")
        self.assertNotIn("project_id", captured["run_kwargs"])
        self.assertNotIn("session_id", captured["run_kwargs"])

    def test_scope_search_forwards_scoped_candidates(self) -> None:
        """向量查询必须把 Core 的范围化集合与允许 doc_id 原样传给向量层。"""
        import ai.__main__ as entry

        captured: dict = {}

        def fake_scoped(data_root, query, **kwargs):  # noqa: ARG001
            captured.update({"query": query, **kwargs})
            return {"semantic_used": False, "semantic_note": "x", "candidates": []}

        with unittest.mock.patch(
            "ai.rag.search.scoped_semantic_candidates", fake_scoped,
        ):
            out = entry._vector_scope_search({
                "query": "nmap",
                "top_k": 5,
                "collections": ["kb_project_a"],
                "allowed_doc_ids": ["d1"],
            }, None)

        self.assertEqual(captured["collections"], ["kb_project_a"])
        self.assertEqual(captured["allowed_doc_ids"], ["d1"])
        self.assertFalse(out["semantic_used"])
        # 旧无作用域处理器必须已从正式模块退出（P5）。
        self.assertFalse(hasattr(entry, "_rag_search"))

    def test_tool_payload_keys_match_the_core_contract(self) -> None:
        """跨语言契约：**核心发的 JSON 键 = 本层读的键**（两个方向都钉住）。

        为什么需要它：本层 `item.get("alias")` 取不到时是**静默丢掉整条工具** ——
        核心若把 json tag 改名（`display_name` → `displayName`），AI 会悄悄失去
        全部工具、退回"只会用嘴回答"，而**没有任何地方会报错**。
        这正是本次要修的那个缺口的形态（不报错、不崩、没人发现），
        所以不能只靠"两边各自自洽"的测试。

        ⚠️ 两个方向的键名都**从源码里扫出来**，不写死常量 —— 写死的话，
        这层守卫自己会先漂移（本项目"替缺陷站岗的断言"那一族）。
        """
        import re

        root = Path(__file__).resolve().parents[2]
        go_src = (root / "core" / "internal" / "tools" / "ai_offer.go").read_text(
            encoding="utf-8")
        go_block = go_src.split("type AITool struct {")[1].split("}")[0]
        go_keys = set(re.findall(r'json:"([a-z_]+)"', go_block))
        # 能力清单是另一张表：从 capability.invoke 的目录组装处扫出它真正
        # 下发的键（2026-12-11 起对话路径只发这张表）。
        cap_src = (root / "core" / "internal" / "server" / "capability_invoke.go").read_text(
            encoding="utf-8")
        cap_block = cap_src.split("out = append(out, map[string]any{")[1].split("})")[0]
        go_keys |= set(re.findall(r'"([a-z_]+)":', cap_block))

        py_src = (root / "ai" / "__main__.py").read_text(encoding="utf-8")
        py_keys = set(re.findall(r'item\.get\("([a-z_]+)"\)', py_src))

        self.assertTrue(py_keys, "没扫到本层读的键 —— 守卫自己失效了")
        self.assertEqual(
            py_keys - go_keys, set(),
            f"本层读了核心不发的键（读不到就是静默丢工具）: {sorted(py_keys - go_keys)}"
            f"（核心发的={sorted(go_keys)}）")
        # alias 是"能不能给模型工具"的那把钥匙：丢了就是整条清单全废
        self.assertIn("alias", go_keys)
        self.assertIn("alias", py_keys)


if __name__ == "__main__":
    unittest.main()
