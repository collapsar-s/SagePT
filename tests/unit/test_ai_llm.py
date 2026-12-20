"""AI 模型适配层单测（P0-1「模型端点」）。

跑法（在项目根目录）：

    .venv/bin/python -m unittest discover -s tests/unit -t .

## 这一批验什么，为什么分三层

P0-1 的验收判据是"能连上模型服务"。但"连上"这件事在单测里不能真的去连
（要密钥、要网络、要花钱）。所以拆成三层，每层验的东西不一样：

1. **配置与凭据** —— 读得到、覆盖得住、缺了会如实报错（且错误里带"想做什么"）
2. **协议翻译** —— 喂假帧，看翻译出来的增量对不对。这层不碰网络
3. **真 HTTP + 真 SSE** —— 本地起一个假模型服务，验证 transport 真的能分帧

⚠️ 只验第 1 层是不够的：协议翻译写错了照样能全绿。
⚠️ 只验第 2 层也是不够的：`FakeTransport` 替换掉的正是最容易写错的那一段
（分帧、粘包、`data:` 前缀、空行收尾），喂假帧验不到。

## 为什么用标准库 unittest，不引 pytest

`tests/README.md` 里 Python 测试框架一栏仍是「未定」（R19 未闭环）。
在框架定下来之前先引一个依赖，等于替所有者做了个决定，而且以后还要迁一次。
"""

from __future__ import annotations

import contextlib
import http.server
import inspect
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator

from ai.core import config as ai_config
from ai.core import credentials
from ai.core.errors import (
    AuthError,
    ConfigError,
    CredentialError,
    ProtocolError,
    ProviderError,
    RateLimitError,
    ServerError,
    TransportError,
)
from ai.llm import build_provider, collect
from ai.llm.anthropic import AnthropicProvider
from ai.llm.openai_compat import OpenAICompatProvider
from ai.llm.probe import PROBE_MAX_TOKENS, probe_channel
from ai.llm.registry import PROVIDER_NAMES
from ai.llm.transport import SSEEvent, post_sse
from ai.llm.types import ChatChunk, ChatRequest, Message, ToolCall, ToolSpec, Usage


# ======================================================================
# 测试替身与工具
# ======================================================================


class FakeTransport:
    """假的出网口：把预置的帧原样吐出来，并记下收到的请求。

    这是"协议翻译"能被单测覆盖的前提 —— 见 `ai/llm/base.py` 里
    transport 为什么做成可注入的说明。
    """

    def __init__(self, frames: list[SSEEvent]) -> None:
        self.frames = frames
        self.calls: list[dict[str, object]] = []

    def post_sse(
        self,
        url: str,
        *,
        headers: dict[str, str],
        payload: dict[str, object],
        connect_timeout: float,
        read_timeout: float,
        what_i_was_doing: str,
    ) -> Iterator[SSEEvent]:
        self.calls.append(
            {
                "url": url,
                "headers": headers,
                "payload": payload,
                "what_i_was_doing": what_i_was_doing,
            }
        )
        yield from self.frames


def _endpoint(**overrides: object) -> ai_config.LLMEndpoint:
    values: dict[str, object] = {
        "provider": "openai_compat",
        "base_url": "https://api.example.com/v1",
        "model": "test-model",
    }
    values.update(overrides)
    return ai_config.LLMEndpoint(**values)  # type: ignore[arg-type]


def _openai_frame(delta: dict[str, object], finish: str | None = None) -> SSEEvent:
    choice: dict[str, object] = {"delta": delta}
    if finish is not None:
        choice["finish_reason"] = finish
    return SSEEvent("message", json.dumps({"choices": [choice]}))


def _anthropic_frame(kind: str, **fields: object) -> SSEEvent:
    return SSEEvent(kind, json.dumps({"type": kind, **fields}))


# ======================================================================
# 第 1 层：配置
# ======================================================================


class TestEndpointConfig(unittest.TestCase):
    """通道配置的加载与校验（多通道 + 旧格式兼容）。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, relative: pathlib.Path, payload: dict[str, object]) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def _default_channels(self) -> dict[str, object]:
        return {
            "default_channel": "main",
            "channels": {
                "main": {
                    "provider": "openai_compat",
                    "base_url": "https://default.example/v1",
                    "model": "default-model",
                    "temperature": 0.3,
                    "max_tokens": 4096,
                },
            },
        }

    def test_loads_default_template(self) -> None:
        self._write(ai_config.DEFAULT_RELATIVE_PATH, self._default_channels())
        channels = ai_config.load_channels(self.root)
        self.assertEqual(len(channels), 1)
        endpoint = channels.default()
        self.assertEqual(endpoint.provider, "openai_compat")
        self.assertEqual(endpoint.channel_id, "main")
        self.assertEqual(endpoint.base_url, "https://default.example/v1")
        self.assertEqual(endpoint.model, "default-model")

    def test_display_name_defaults_to_channel_id(self) -> None:
        """没填 `display_name` 时用通道 id 兜底 —— 列表上不能出现空名字。"""
        self._write(ai_config.DEFAULT_RELATIVE_PATH, self._default_channels())
        self.assertEqual(ai_config.load_channels(self.root).default().display_name, "main")

        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "display_name": "主力通道"},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        self.assertEqual(ai_config.load_channels(self.root).default().display_name, "主力通道")

    def test_local_state_can_add_a_channel_and_switch_default(self) -> None:
        """本机状态可以新增通道、切默认通道；默认模板里的通道原样保留。"""
        self._write(ai_config.DEFAULT_RELATIVE_PATH, self._default_channels())
        self._write(
            ai_config.LOCAL_RELATIVE_PATH,
            {
                "default_channel": "backup",
                "channels": {
                    "backup": {
                        "provider": "anthropic",
                        "base_url": "https://backup.example",
                        "model": "claude-x",
                    },
                },
            },
        )
        channels = ai_config.load_channels(self.root)
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels.default_id, "backup")
        self.assertEqual(channels.default().provider, "anthropic")
        self.assertEqual(channels.get("main").model, "default-model")

    def test_top_level_scalars_merge_but_channels_replace_wholesale(self) -> None:
        """两种合并语义并存：顶层标量按键合并；通道按 id **整体替换**。

        半更新的通道配置最难查 —— "只改了 model 忘了抄 base_url"如果被字段级
        合并悄悄补上默认值，用户会以为配好了。整体替换让这种错误当场报错。
        """
        self._write(
            ai_config.DEFAULT_RELATIVE_PATH,
            {
                "default_channel": "main",
                "channels": {
                    "main": {
                        "provider": "openai_compat",
                        "base_url": "https://default.example/v1",
                        "model": "default-model",
                    },
                    "backup": {
                        "provider": "openai_compat",
                        "base_url": "https://backup.example/v1",
                        "model": "backup-model",
                    },
                },
            },
        )
        # 只切默认通道，通道本身一字不动
        self._write(ai_config.LOCAL_RELATIVE_PATH, {"default_channel": "backup"})
        channels = ai_config.load_channels(self.root)
        self.assertEqual(channels.default_id, "backup")
        self.assertEqual(channels.get("main").model, "default-model")

        # 通道块只写一半 → 当场报错，而不是静默回落默认模板的 base_url
        self._write(
            ai_config.LOCAL_RELATIVE_PATH,
            {"channels": {"main": {"provider": "openai_compat", "model": "changed"}}},
        )
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("base_url", str(ctx.exception))

    def test_missing_config_is_an_error_not_a_silent_default(self) -> None:
        """两份配置都没有时**必须报错**，不能静默用内置默认值。

        静默回退会让人以为"我配好了"，其实用的是别人替你选的服务商 ——
        这类"看起来正常"的错误比直接报错难查得多。
        """
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("想加载 AI 模型服务配置", str(ctx.exception))

    def test_unknown_provider_is_rejected(self) -> None:
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "provider": "no_such_vendor"},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("no_such_vendor", str(ctx.exception))

    def test_base_url_must_be_http(self) -> None:
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "base_url": "api.example.com"},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

    def test_broken_json_reports_line_and_column(self) -> None:
        """配置写坏了要说清**第几行第几列** —— 否则用户面对一大坨 JSON 无从下手。"""
        path = self.root / ai_config.DEFAULT_RELATIVE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"channels": {"main": {},,}}', encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("行", str(ctx.exception))

    def test_temperature_out_of_range_is_rejected(self) -> None:
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "temperature": 5},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

    def test_price_must_be_a_number_or_null(self) -> None:
        """单价：不填 / null = 不折算花费；填了必须是非负数字（bool 不算数字）。"""
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "price_input_per_mtok": "很贵"},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "price_input_per_mtok": -1},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

    def test_thinking_must_be_bool(self) -> None:
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "thinking": "yes"},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

        payload["channels"] = {  # type: ignore[assignment]
            "main": {**self._default_channels()["channels"]["main"], "thinking": True},  # type: ignore[index]
        }
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        self.assertTrue(ai_config.load_channels(self.root).default().thinking)

    def test_invalid_channel_id_is_rejected(self) -> None:
        """通道 id 只当内部标识；人看的名字走 display_name，不受这个限制。"""
        payload = self._default_channels()
        payload["channels"] = {"OpenAI Main": payload["channels"]["main"]}  # type: ignore[assignment,index]
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError):
            ai_config.load_channels(self.root)

    def test_default_channel_must_exist(self) -> None:
        payload = self._default_channels()
        payload["default_channel"] = "ghost"
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("ghost", str(ctx.exception))

    def test_missing_default_channel_with_multiple_channels_is_an_error(self) -> None:
        """通道多于一个时 `default_channel` 不能省 —— 省了就没人说得清对话用谁。"""
        payload = self._default_channels()
        payload["channels"] = {  # type: ignore[assignment]
            "main": payload["channels"]["main"],  # type: ignore[index]
            "backup": {
                "provider": "openai_compat",
                "base_url": "https://backup.example/v1",
                "model": "backup-model",
            },
        }
        del payload["default_channel"]
        self._write(ai_config.DEFAULT_RELATIVE_PATH, payload)
        with self.assertRaises(ConfigError) as ctx:
            ai_config.load_channels(self.root)
        self.assertIn("default_channel", str(ctx.exception))

    def test_old_flat_schema_is_treated_as_one_default_channel(self) -> None:
        """旧的单端点格式（无 `channels`）按一个匿名通道 `default` 对待 —— 不要求迁移。"""
        self._write(
            ai_config.DEFAULT_RELATIVE_PATH,
            {"provider": "openai_compat", "base_url": "https://a.example/v1", "model": "m1"},
        )
        channels = ai_config.load_channels(self.root)
        self.assertEqual(channels.default_id, ai_config.DEFAULT_CHANNEL_ID)
        self.assertEqual(channels.default().model, "m1")

    def test_load_endpoint_returns_the_default_channel(self) -> None:
        """`load_endpoint` 是兼容旧调用方的入口，等价于 `load_channels().default()`。"""
        self._write(ai_config.DEFAULT_RELATIVE_PATH, self._default_channels())
        endpoint = ai_config.load_endpoint(self.root)
        self.assertEqual(endpoint.channel_id, "main")

    def test_local_raw_roundtrip(self) -> None:
        """界面写入与读取走同一对函数 —— 形状从这里钉住。"""
        payload = {"default_channel": "main", "channels": {}}
        path = ai_config.write_local_raw(self.root, payload)
        self.assertTrue(path.exists())
        self.assertEqual(ai_config.read_local_raw(self.root), payload)

    def test_provider_whitelist_matches_the_registry(self) -> None:
        """配置层认的 provider 与适配层注册的必须**完全一致**。

        分叉的症状是：配置里能填一个名字，填了之后运行时报"不认识的 provider"，
        或者反过来 —— 注册了却不让填。两者都是"两个地方各有一份事实"的老毛病。
        """
        self.assertEqual(set(ai_config.SUPPORTED_PROVIDERS), set(PROVIDER_NAMES))


# ======================================================================
# 第 1 层：凭据
# ======================================================================


class TestCredentials(unittest.TestCase):
    """按通道的密钥读取、写入、删除与权限。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.data = self.root / "data"
        self._saved_env = os.environ.pop(credentials.ENV_VAR, None)

    def tearDown(self) -> None:
        if self._saved_env is not None:
            os.environ[credentials.ENV_VAR] = self._saved_env
        else:
            os.environ.pop(credentials.ENV_VAR, None)
        self._tmp.cleanup()

    def test_env_var_wins_over_store_for_the_default_channel(self) -> None:
        credentials.save_channel_key(self.data, "main", "from-store")
        os.environ[credentials.ENV_VAR] = "from-env"
        self.assertEqual(
            credentials.load_channel_key(self.data, "main", is_default=True), "from-env"
        )

    def test_env_var_does_not_apply_to_non_default_channels(self) -> None:
        """环境变量只有一把，通道有多把 —— 它只能无歧义地对应默认通道。"""
        os.environ[credentials.ENV_VAR] = "from-env"
        self.assertEqual(
            credentials.load_channel_key(self.data, "other", is_default=False, required=False),
            "",
        )

    def test_store_is_the_fallback(self) -> None:
        credentials.save_channel_key(self.data, "main", "from-store")
        self.assertEqual(
            credentials.load_channel_key(self.data, "main", is_default=True), "from-store"
        )

    def test_per_channel_keys_are_isolated(self) -> None:
        credentials.save_channel_key(self.data, "main", "sk-main")
        credentials.save_channel_key(self.data, "backup", "sk-backup")
        self.assertEqual(credentials.load_channel_key(self.data, "main"), "sk-main")
        self.assertEqual(credentials.load_channel_key(self.data, "backup"), "sk-backup")

    def test_delete_channel_key(self) -> None:
        credentials.save_channel_key(self.data, "main", "sk-main")
        self.assertTrue(credentials.delete_channel_key(self.data, "main"))
        self.assertEqual(credentials.load_channel_key(self.data, "main", required=False), "")
        self.assertFalse(credentials.delete_channel_key(self.data, "main"))

    def test_legacy_file_fallback_only_for_the_default_channel(self) -> None:
        """上一批的 `data/runtime/ai.key` 只读兼容：默认通道读得到，别的通道不沾光。"""
        legacy = self.data / "runtime" / "ai.key"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("legacy-key\n", encoding="utf-8")

        self.assertEqual(
            credentials.load_channel_key(self.data, "main", is_default=True), "legacy-key"
        )
        self.assertEqual(
            credentials.load_channel_key(self.data, "other", is_default=False, required=False),
            "",
        )

        # 新存储优先于旧文件 —— 不存在"两把钥匙都说不清哪把生效"的状态
        credentials.save_channel_key(self.data, "main", "from-store")
        self.assertEqual(
            credentials.load_channel_key(self.data, "main", is_default=True), "from-store"
        )

    def test_missing_key_says_the_channel_and_how_to_fix(self) -> None:
        """缺密钥的报错必须带通道名、**两条**修法与"想做什么" —— 项目硬约定。"""
        with self.assertRaises(CredentialError) as ctx:
            credentials.load_channel_key(self.data, "main")
        text = str(ctx.exception)
        self.assertIn("main", text)
        self.assertIn("想准备通过通道", text)
        self.assertIn("模型配置", text)
        self.assertIn("--set-key", text)

        # 默认通道额外提示环境变量；非默认通道**不许**提（它不吃环境变量）
        with self.assertRaises(CredentialError) as ctx:
            credentials.load_channel_key(self.data, "backup")
        self.assertNotIn(credentials.ENV_VAR, str(ctx.exception))

    def test_required_false_returns_empty_instead_of_raising(self) -> None:
        """`required=False` 是给"只想看看配置对不对"的场景用的。

        那种场景下密钥没配好不是错误，只是还没配。
        """
        self.assertEqual(
            credentials.load_channel_key(self.data, "main", required=False), ""
        )

    def test_store_file_is_0600(self) -> None:
        """密钥落盘必须是 0600 —— 照 `core/internal/audit/key.go` 的先例。"""
        path = credentials.save_channel_key(self.data, "main", "sk-abc")
        mode = path.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600, f"实际权限 {mode:04o}")

    def test_blank_key_is_rejected(self) -> None:
        with self.assertRaises(CredentialError):
            credentials.save_channel_key(self.data, "main", "   ")

    def test_multiline_key_is_rejected(self) -> None:
        """复制密钥时容易多带内容。这里直接拦掉，而不是写进去再让读取端困惑。"""
        with self.assertRaises(CredentialError):
            credentials.save_channel_key(self.data, "main", "sk-abc\nextra")

    def test_trailing_newline_is_stripped_not_rejected(self) -> None:
        credentials.save_channel_key(self.data, "main", "sk-abc\n")
        self.assertEqual(credentials.load_channel_key(self.data, "main"), "sk-abc")

    def test_source_never_reveals_the_key(self) -> None:
        """来源描述**不许**回显密钥 —— 这段文字会进界面、终端历史、日志、截图。"""
        secret = "sk-super-secret-value-should-never-appear"
        credentials.save_channel_key(self.data, "main", secret)
        described = credentials.channel_key_source(self.data, "main")
        self.assertNotIn(secret, described)
        self.assertIn("0600", described)
        self.assertEqual(credentials.channel_key_source(self.data, "none"), "未配置")


# ======================================================================
# 第 2 层：OpenAI 兼容协议的翻译
# ======================================================================


class TestOpenAICompatProtocol(unittest.TestCase):
    """请求体构造与 SSE 帧翻译。"""

    def _provider(
        self, frames: list[SSEEvent], **endpoint_overrides: object
    ) -> tuple[OpenAICompatProvider, FakeTransport]:
        transport = FakeTransport(frames)
        provider = OpenAICompatProvider(
            _endpoint(**endpoint_overrides), "sk-test", transport=transport
        )
        return provider, transport

    def test_request_shape_and_tool_translation(self) -> None:
        provider, transport = self._provider([SSEEvent("message", "[DONE]")])
        request = ChatRequest(
            messages=(
                Message(role="system", content="你是安全助手"),
                Message(role="user", content="你好"),
            ),
            model="m1",
            tools=(
                ToolSpec(
                    name="scan_ports",
                    description="扫描端口",
                    parameters={"type": "object", "properties": {}},
                ),
            ),
        )
        list(provider.chat_stream(request))

        call = transport.calls[0]
        self.assertTrue(str(call["url"]).endswith("/chat/completions"))
        headers = call["headers"]
        assert isinstance(headers, dict)
        self.assertEqual(headers["Authorization"], "Bearer sk-test")

        payload = call["payload"]
        assert isinstance(payload, dict)
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["model"], "m1")
        self.assertEqual(
            payload["messages"][0], {"role": "system", "content": "你是安全助手"}
        )
        tools = payload["tools"]
        assert isinstance(tools, list)
        self.assertEqual(tools[0]["type"], "function")
        self.assertEqual(tools[0]["function"]["name"], "scan_ports")
        self.assertIn("parameters", tools[0]["function"])

    def test_does_not_send_stream_options(self) -> None:
        """不发 `stream_options`。

        它是 OpenAI 的扩展字段，开了才能在流式下拿到真实用量，
        但**不是所有兼容实现都支持**，不支持时直接 400。
        为了"换一家就能用"这个更重要的目标，这里不发。
        """
        provider, transport = self._provider([SSEEvent("message", "[DONE]")])
        list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        self.assertNotIn("stream_options", payload)

    def test_streams_text_deltas_in_order(self) -> None:
        provider, _ = self._provider(
            [
                _openai_frame({"content": "当前项目"}),
                _openai_frame({"content": "共有 26 个资产"}),
                _openai_frame({}, finish="stop"),
                SSEEvent("message", "[DONE]"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="?"),), model="m")))
        self.assertEqual(reply.text, "当前项目共有 26 个资产")
        self.assertEqual(reply.finish_reason, "stop")

    def test_fragmented_tool_calls_are_merged_by_index(self) -> None:
        """工具调用在流式下是分片的，必须按 `index` 归并。

        按到达顺序硬拼在"一次决定调两个工具"时会串台 —— 而且串得看不出来。
        """
        provider, _ = self._provider(
            [
                _openai_frame(
                    {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "function": {"name": "scan_ports", "arguments": ""},
                            }
                        ]
                    }
                ),
                _openai_frame(
                    {"tool_calls": [{"index": 0, "function": {"arguments": '{"target"'}}]}
                ),
                _openai_frame(
                    {"tool_calls": [{"index": 0, "function": {"arguments": ': "example.com"}'}}]}
                ),
                _openai_frame({}, finish="tool_calls"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="扫一下"),), model="m")))
        self.assertEqual(len(reply.tool_calls), 1)
        self.assertEqual(reply.tool_calls[0].id, "call_1")
        self.assertEqual(reply.tool_calls[0].name, "scan_ports")
        self.assertEqual(reply.tool_calls[0].arguments, '{"target": "example.com"}')
        self.assertEqual(reply.finish_reason, "tool_calls")

    def test_two_tool_calls_do_not_cross_contaminate(self) -> None:
        """一次回复里决定调两个工具时，参数不许串台。"""
        provider, _ = self._provider(
            [
                _openai_frame(
                    {"tool_calls": [{"index": 0, "id": "a", "function": {"name": "t1", "arguments": '{"x":1}'}}]}
                ),
                _openai_frame(
                    {"tool_calls": [{"index": 1, "id": "b", "function": {"name": "t2", "arguments": '{"y":2}'}}]}
                ),
                _openai_frame({}, finish="tool_calls"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual([c.name for c in reply.tool_calls], ["t1", "t2"])
        self.assertEqual(reply.tool_calls[0].arguments, '{"x":1}')
        self.assertEqual(reply.tool_calls[1].arguments, '{"y":2}')

    def test_non_json_heartbeat_is_skipped_not_fatal(self) -> None:
        """有的服务商会往流里插非 JSON 心跳行。

        跳过而不是中断 —— 心跳不代表出错，中断会把一次本来正常的回答变成失败。
        """
        provider, _ = self._provider(
            [
                SSEEvent("message", "keep-alive"),
                _openai_frame({"content": "好"}),
                SSEEvent("message", "[DONE]"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(reply.text, "好")

    def test_empty_stream_is_reported_not_silently_empty(self) -> None:
        """一帧都没有时要说"base_url 可能指错了"，不能静默返回一条空回复。

        静默返回空回复的症状是"AI 说了空话"，根因却在配置里 —— 很难查。
        """
        provider, _ = self._provider([])
        with self.assertRaises(ProtocolError) as ctx:
            list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertIn("base_url", str(ctx.exception))

    def test_tool_result_message_shape(self) -> None:
        """工具结果回填给模型时，OpenAI 那边是一条 `role=tool` + `tool_call_id`。"""
        provider, transport = self._provider([SSEEvent("message", "[DONE]")])
        request = ChatRequest(
            messages=(
                Message(role="user", content="扫一下"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(id="call_1", name="scan_ports", arguments='{"target":"x"}'),),
                ),
                Message(role="tool", content="完成，开了 2 个端口", tool_call_id="call_1"),
            ),
            model="m",
        )
        list(provider.chat_stream(request))
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        messages = payload["messages"]
        self.assertEqual(messages[1]["role"], "assistant")
        self.assertIsNone(messages[1]["content"])  # 只调工具不说话时 content 必须是 null
        self.assertEqual(messages[1]["tool_calls"][0]["function"]["name"], "scan_ports")
        self.assertEqual(messages[2]["role"], "tool")
        self.assertEqual(messages[2]["tool_call_id"], "call_1")

    def test_empty_request_model_falls_back_to_endpoint(self) -> None:
        """请求里没写模型名时回落到配置里的 —— 不该带着空模型名去发请求。"""
        provider, transport = self._provider(
            [SSEEvent("message", "[DONE]")], model="from-config"
        )
        list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="")))
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        self.assertEqual(payload["model"], "from-config")


# ======================================================================
# 第 2 层：Anthropic 协议的翻译
# ======================================================================


class TestAnthropicProtocol(unittest.TestCase):
    """与 OpenAI 的三处形状差异，是这一组用例的重点。"""

    def _provider(
        self, frames: list[SSEEvent], **endpoint_overrides: object
    ) -> tuple[AnthropicProvider, FakeTransport]:
        transport = FakeTransport(frames)
        overrides: dict[str, object] = {"provider": "anthropic", "base_url": "https://api.anthropic.com"}
        overrides.update(endpoint_overrides)
        provider = AnthropicProvider(_endpoint(**overrides), "sk-ant", transport=transport)
        return provider, transport

    def _payload(self, transport: FakeTransport) -> dict[str, object]:
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        return payload

    def test_system_goes_to_top_level_not_messages(self) -> None:
        """system 必须抽到顶层 `system` 字段 —— 留在 messages 里会 400。"""
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(
            provider.chat_stream(
                ChatRequest(
                    messages=(
                        Message(role="system", content="你是安全助手"),
                        Message(role="user", content="你好"),
                    ),
                    model="claude-x",
                )
            )
        )
        payload = self._payload(transport)
        self.assertEqual(payload["system"], "你是安全助手")
        messages = payload["messages"]
        assert isinstance(messages, list)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")

    def test_max_tokens_is_always_sent(self) -> None:
        """`max_tokens` 在 Anthropic 是**必填**，不给直接 400。"""
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertIn("max_tokens", self._payload(transport))

    def test_tool_definition_uses_input_schema(self) -> None:
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(
            provider.chat_stream(
                ChatRequest(
                    messages=(Message(role="user", content="x"),),
                    model="m",
                    tools=(ToolSpec(name="scan", description="扫描", parameters={"type": "object"}),),
                )
            )
        )
        tools = self._payload(transport)["tools"]
        assert isinstance(tools, list)
        self.assertEqual(tools[0]["name"], "scan")
        self.assertIn("input_schema", tools[0])
        self.assertNotIn("parameters", tools[0])  # 不是 OpenAI 那个形状

    def test_tool_result_is_wrapped_as_user_block(self) -> None:
        """工具结果要包成 `role=user` 的 `tool_result` 块。

        这是与 OpenAI 最大的形状差异：OpenAI 是一条独立的 `role=tool` 消息，
        Anthropic 必须塞进 user 消息的 content 块里。
        """
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(
            provider.chat_stream(
                ChatRequest(
                    messages=(
                        Message(role="user", content="扫一下"),
                        Message(
                            role="assistant",
                            content="",
                            tool_calls=(ToolCall(id="toolu_1", name="scan", arguments='{"t":"x"}'),),
                        ),
                        Message(role="tool", content="完成", tool_call_id="toolu_1"),
                    ),
                    model="m",
                )
            )
        )
        messages = self._payload(transport)["messages"]
        assert isinstance(messages, list)
        assistant = messages[1]
        self.assertEqual(assistant["content"][0]["type"], "tool_use")
        self.assertEqual(assistant["content"][0]["input"], {"t": "x"})
        tool_result = messages[2]
        self.assertEqual(tool_result["role"], "user")
        self.assertEqual(tool_result["content"][0]["type"], "tool_result")
        self.assertEqual(tool_result["content"][0]["tool_use_id"], "toolu_1")

    def test_broken_tool_arguments_do_not_crash_the_turn(self) -> None:
        """参数不是合法 JSON 时给空对象，**不抛异常**。

        抛异常会让整轮对话直接失败；给空对象则模型会看到"参数是空的"并自己纠正。
        """
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(
            provider.chat_stream(
                ChatRequest(
                    messages=(
                        Message(
                            role="assistant",
                            content="",
                            tool_calls=(ToolCall(id="t1", name="scan", arguments="{不合法"),),
                        ),
                    ),
                    model="m",
                )
            )
        )
        messages = self._payload(transport)["messages"]
        assert isinstance(messages, list)
        self.assertEqual(messages[0]["content"][0]["input"], {})

    def test_streams_text_and_usage(self) -> None:
        provider, _ = self._provider(
            [
                _anthropic_frame("message_start", message={"usage": {"input_tokens": 120}}),
                _anthropic_frame(
                    "content_block_start", index=0, content_block={"type": "text", "text": ""}
                ),
                _anthropic_frame(
                    "content_block_delta", index=0, delta={"type": "text_delta", "text": "收到"}
                ),
                _anthropic_frame(
                    "message_delta",
                    delta={"stop_reason": "end_turn"},
                    usage={"output_tokens": 7},
                ),
                _anthropic_frame("message_stop"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(reply.text, "收到")
        self.assertEqual(reply.finish_reason, "stop")  # end_turn 已翻成统一口径
        assert reply.usage is not None
        self.assertEqual(reply.usage.prompt_tokens, 120)
        self.assertEqual(reply.usage.completion_tokens, 7)
        self.assertEqual(reply.usage.total_tokens, 127)

    def test_tool_use_stop_reason_maps_to_tool_calls(self) -> None:
        provider, _ = self._provider(
            [
                _anthropic_frame("content_block_start", index=0, content_block={"type": "tool_use", "id": "t1", "name": "scan"}),
                _anthropic_frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": '{"a"'},),
                _anthropic_frame("content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": ":1}"}),
                _anthropic_frame("message_delta", delta={"stop_reason": "tool_use"}, usage={"output_tokens": 9}),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(reply.finish_reason, "tool_calls")
        self.assertEqual(reply.tool_calls[0].name, "scan")
        self.assertEqual(reply.tool_calls[0].arguments, '{"a":1}')

    def test_unknown_stop_reason_passes_through(self) -> None:
        """认不得的取值**原样透出** —— 不猜、不吞（项目约定）。

        显示一个陌生英文词，至少能看出"服务端有了新取值、界面还没跟上"。
        """
        provider, _ = self._provider(
            [_anthropic_frame("message_delta", delta={"stop_reason": "brand_new_reason"}, usage={"output_tokens": 1})]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(reply.finish_reason, "brand_new_reason")

    def test_v1_suffix_in_base_url_is_tolerated(self) -> None:
        """base_url 末尾带 `/v1` 时不该拼成 `/v1/v1/messages`。

        Anthropic 的惯例是不带版本段，但用惯 OpenAI 的人会顺手写上 ——
        这是可预期的错误，值得用一行代码挡住。
        """
        provider, transport = self._provider(
            [SSEEvent("message", "{}")], base_url="https://api.anthropic.com/v1"
        )
        list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(transport.calls[0]["url"], "https://api.anthropic.com/v1/messages")

    def test_error_event_is_classified_by_type(self) -> None:
        """流中途的 error 事件要按类型分类 —— 因为**重试策略不同**。

        `overloaded_error`（服务端过载）值得重试；`invalid_request_error` 重试没意义。
        """
        cases = [
            ("overloaded_error", ServerError, True),
            ("rate_limit_error", RateLimitError, True),
            ("invalid_request_error", ProviderError, False),
            ("authentication_error", AuthError, False),
        ]
        for error_type, expected, retryable in cases:
            with self.subTest(error_type=error_type):
                provider, _ = self._provider(
                    [
                        SSEEvent(
                            "error",
                            json.dumps({"type": "error", "error": {"type": error_type, "message": "x"}}),
                        )
                    ]
                )
                with self.assertRaises(expected) as ctx:
                    list(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
                self.assertEqual(ctx.exception.retryable, retryable)

    def test_ping_is_ignored(self) -> None:
        provider, _ = self._provider(
            [
                _anthropic_frame("ping"),
                _anthropic_frame("content_block_delta", index=0, delta={"type": "text_delta", "text": "好"}),
                _anthropic_frame("message_stop"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(messages=(Message(role="user", content="x"),), model="m")))
        self.assertEqual(reply.text, "好")


# ======================================================================
# 第 2 层：把流折叠成整段
# ======================================================================


class _CloseSpy:
    """带 close 账本的流替身：collect 的中止检查必须主动 close（关到连接）。"""

    def __init__(self, chunks: list[ChatChunk]) -> None:
        self._it = iter(chunks)
        self.closed = False

    def __iter__(self) -> Any:
        return self

    def __next__(self) -> ChatChunk:
        return next(self._it)

    def close(self) -> None:
        self.closed = True


class TestCollect(unittest.TestCase):
    def test_empty_stream_yields_empty_reply_with_default_finish_reason(self) -> None:
        reply = collect(iter([]))
        self.assertEqual(reply.text, "")
        self.assertEqual(reply.tool_calls, ())
        self.assertEqual(reply.finish_reason, "stop")

    def test_usage_takes_the_last_non_none_value(self) -> None:
        reply = collect(
            iter(
                [
                    ChatChunk(delta="a", usage=Usage(1, 1, 2)),
                    ChatChunk(delta="b"),
                    ChatChunk(usage=Usage(10, 20, 30)),
                ]
            )
        )
        self.assertEqual(reply.text, "ab")
        assert reply.usage is not None
        self.assertEqual(reply.usage.total_tokens, 30)

    def test_should_stop_aborts_and_closes_the_stream(self) -> None:
        """中止检查（10-27 bug 审查 #7）：对端放弃就停止读取并**主动 close** ——
        GeneratorExit 关到 HTTP 连接，模型侧产出当场断流，不再为没人等的
        回复继续烧 token。已收到的增量照常折叠。"""

        seen = {"n": 0}
        def stop() -> bool:
            seen["n"] += 1
            return seen["n"] > 1  # 第一个块照常折叠，第二个块触发中止

        spy = _CloseSpy([ChatChunk(delta="前半"), ChatChunk(delta="后半"),
                        ChatChunk(finish_reason="stop")])
        reply = collect(spy, should_stop=stop)
        self.assertEqual(reply.text, "前半")
        self.assertTrue(spy.closed, "必须主动 close 流生成器（关到 HTTP 连接）")

    def test_deadline_in_the_past_aborts_immediately(self) -> None:
        # 硬期限兜底（老核心不发取消帧时的第二道闸）
        spy = _CloseSpy([ChatChunk(delta="不该被读"), ChatChunk(finish_reason="stop")])
        reply = collect(spy, deadline=time.monotonic() - 1)
        self.assertEqual(reply.text, "")
        self.assertTrue(spy.closed)


# ======================================================================
# 第 2 层：思考增量（第十一批·思考折叠）
# ======================================================================


class TestOpenAICompatThinking(unittest.TestCase):
    """OpenAI 兼容端的思考增量：解析两种字段名，请求不发私有参数。"""

    def _provider(self, frames: list[SSEEvent]) -> tuple[OpenAICompatProvider, FakeTransport]:
        transport = FakeTransport(frames)
        provider = OpenAICompatProvider(
            _endpoint(), "sk-test", transport=transport
        )
        return provider, transport

    def test_reasoning_content_is_parsed_as_thinking(self) -> None:
        """DeepSeek / 智谱 / 硅基流动口径：delta.reasoning_content。"""
        provider, _ = self._provider(
            [
                _openai_frame({"reasoning_content": "先查资产"}),
                _openai_frame({"reasoning_content": "清单"}),
                _openai_frame({"content": "共 3 个资产"}),
                _openai_frame({}, finish="stop"),
                SSEEvent("message", "[DONE]"),
            ]
        )
        chunks = list(provider.chat_stream(
            ChatRequest(messages=(Message(role="user", content="?"),), model="m")))
        thoughts = [c.thinking_delta for c in chunks if c.thinking_delta]
        self.assertEqual(thoughts, ["先查资产", "清单"])
        reply = collect(iter(chunks))
        self.assertEqual(reply.thinking, "先查资产清单")
        self.assertEqual(reply.text, "共 3 个资产")

    def test_reasoning_field_is_the_fallback(self) -> None:
        """OpenRouter 等口径：delta.reasoning —— 认到哪个算哪个。"""
        provider, _ = self._provider(
            [
                _openai_frame({"reasoning": "想一想"}),
                _openai_frame({"content": "答案"}),
                SSEEvent("message", "[DONE]"),
            ]
        )
        reply = collect(provider.chat_stream(
            ChatRequest(messages=(Message(role="user", content="?"),), model="m")))
        self.assertEqual(reply.thinking, "想一想")
        self.assertEqual(reply.text, "答案")

    def test_thinking_request_adds_no_private_params(self) -> None:
        """开关打开也**不发** enable_thinking 之类的私有字段 ——
        未知字段在严格的兼容实现上直接 400，思考是否出现取决于模型本身。"""
        provider, transport = self._provider([SSEEvent("message", "[DONE]")])
        list(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="?"),), model="m", thinking=True)))
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        self.assertNotIn("enable_thinking", payload)
        self.assertNotIn("reasoning", payload)


class TestAnthropicThinking(unittest.TestCase):
    """Anthropic 思考模式：请求带参数、增量带签名、历史原样回传。"""

    def _provider(self, frames: list[SSEEvent], **overrides: object) -> tuple[AnthropicProvider, FakeTransport]:
        transport = FakeTransport(frames)
        overrides.setdefault("provider", "anthropic")
        overrides.setdefault("base_url", "https://api.anthropic.com")
        provider = AnthropicProvider(_endpoint(**overrides), "sk-ant", transport=transport)
        return provider, transport

    def _payload(self, transport: FakeTransport) -> dict[str, object]:
        payload = transport.calls[0]["payload"]
        assert isinstance(payload, dict)
        return payload

    def test_thinking_true_adds_param_and_drops_temperature(self) -> None:
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="x"),), model="m",
            max_tokens=4096, temperature=0.3, thinking=True)))
        payload = self._payload(transport)
        thinking = payload["thinking"]
        assert isinstance(thinking, dict)
        self.assertEqual(thinking["type"], "enabled")
        # 预算 ≥1024 且 < max_tokens
        budget = thinking["budget_tokens"]
        assert isinstance(budget, int)
        self.assertGreaterEqual(budget, 1024)
        self.assertLess(budget, 4096)
        self.assertNotIn("temperature", payload)  # 思考模式只接受 1，索性不发

    def test_thinking_false_sends_nothing(self) -> None:
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="x"),), model="m")))
        self.assertNotIn("thinking", self._payload(transport))

    def test_small_max_tokens_cannot_enable_thinking(self) -> None:
        """max_tokens ≤1024 时预算放不下 —— 不发参数也不报错（与通道配置注释同口径）。"""
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="x"),), model="m",
            max_tokens=1024, thinking=True)))
        self.assertNotIn("thinking", self._payload(transport))

    def test_thinking_deltas_and_signed_blocks(self) -> None:
        """思考文本分帧到达；content_block_stop 时凑成**带签名**的完整块。"""
        provider, _ = self._provider(
            [
                _anthropic_frame("message_start", message={"usage": {"input_tokens": 10}}),
                SSEEvent("message", json.dumps({"type": "content_block_start", "index": 0,
                                                "content_block": {"type": "thinking"}})),
                SSEEvent("message", json.dumps({"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "thinking_delta",
                                                          "thinking": "先查清单"}})),
                SSEEvent("message", json.dumps({"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "signature_delta",
                                                          "signature": "sig=="}})),
                SSEEvent("message", json.dumps({"type": "content_block_stop", "index": 0})),
                SSEEvent("message", json.dumps({"type": "content_block_start", "index": 1,
                                                "content_block": {"type": "text"}})),
                SSEEvent("message", json.dumps({"type": "content_block_delta", "index": 1,
                                                "delta": {"type": "text_delta", "text": "共 3 个"}})),
                _anthropic_frame("message_delta", delta={"stop_reason": "end_turn"},
                                 usage={"output_tokens": 5}),
                _anthropic_frame("message_stop"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="?"),), model="m", thinking=True)))
        self.assertEqual(reply.thinking, "先查清单")
        self.assertEqual(reply.text, "共 3 个")
        self.assertEqual(len(reply.thinking_blocks), 1)
        block = reply.thinking_blocks[0]
        self.assertEqual(block["type"], "thinking")
        self.assertEqual(block["thinking"], "先查清单")
        self.assertEqual(block["signature"], "sig==")  # 没签名的块回传会被拒

    def test_assistant_history_replays_thinking_blocks_first(self) -> None:
        """工具循环的硬要求：带 tool_use 的 assistant 回合以思考块开头（含签名）。"""
        provider, transport = self._provider([SSEEvent("message", "{}")])
        list(provider.chat_stream(ChatRequest(
            messages=(
                Message(role="user", content="扫一下"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(id="toolu_1", name="scan", arguments='{"t":"x"}'),),
                    thinking_blocks=({"type": "thinking", "thinking": "先想", "signature": "sig=="},),
                ),
                Message(role="tool", content="完成", tool_call_id="toolu_1"),
            ),
            model="m",
            thinking=True,
        )))
        messages = self._payload(transport)["messages"]
        assert isinstance(messages, list)
        assistant = messages[1]
        # 思考块在最前，tool_use 随后
        self.assertEqual(assistant["content"][0]["type"], "thinking")
        self.assertEqual(assistant["content"][0]["signature"], "sig==")
        self.assertEqual(assistant["content"][1]["type"], "tool_use")

    def test_unsigned_thinking_block_is_not_produced_by_stream(self) -> None:
        """采集端的质量闸：流里来的思考块没有签名就**不产出** ——
        回传通道只走原样证据，坏块根本进不了历史（回传本身是哑管道，见下一组用例）。"""
        provider, _ = self._provider(
            [
                _anthropic_frame("message_start", message={"usage": {"input_tokens": 1}}),
                SSEEvent("message", json.dumps({"type": "content_block_start", "index": 0,
                                                "content_block": {"type": "thinking"}})),
                SSEEvent("message", json.dumps({"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "thinking_delta",
                                                          "thinking": "没签名的思考"}})),
                SSEEvent("message", json.dumps({"type": "content_block_stop", "index": 0})),
                _anthropic_frame("message_delta", delta={"stop_reason": "end_turn"},
                                 usage={"output_tokens": 1}),
                _anthropic_frame("message_stop"),
            ]
        )
        reply = collect(provider.chat_stream(ChatRequest(
            messages=(Message(role="user", content="?"),), model="m", thinking=True)))
        # 思考文本照样显示（给用户看的部分不受影响），但块证据不产出
        self.assertEqual(reply.thinking, "没签名的思考")
        self.assertEqual(reply.thinking_blocks, ())


# ======================================================================
# 第 2 层：通道探测（界面「测试」按钮与 selftest --live 共用）
# ======================================================================


class _FailingTransport:
    """让 post_sse 直接抛业务错误的假出网口 —— 模拟密钥被拒等失败。"""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def post_sse(self, *args: object, **kwargs: object) -> Iterator[SSEEvent]:
        raise self._exc
        yield  # pragma: no cover —— 让 Python 把它当成生成器函数


class TestProbe(unittest.TestCase):
    def test_success_reports_reply_usage_and_probe_parameters(self) -> None:
        transport = FakeTransport(
            [
                _openai_frame({"content": "收到"}),
                _openai_frame(
                    {}, finish="stop"
                ),
                SSEEvent("message", "[DONE]"),
            ]
        )
        endpoint = _endpoint(model="probe-model")
        outcome = probe_channel(endpoint, "sk-test", transport=transport)

        self.assertTrue(outcome.ok)
        self.assertIn("收到", outcome.detail)
        self.assertEqual(outcome.error_code, "")

        # 探测请求本身要"小"：上限固定、温度 0 —— 花钱少、答案确定
        call = transport.calls[0]
        payload = call["payload"]
        assert isinstance(payload, dict)
        self.assertEqual(payload["max_tokens"], PROBE_MAX_TOKENS)
        self.assertEqual(payload["temperature"], 0.0)
        self.assertEqual(payload["model"], "probe-model")

    def test_success_carries_usage_when_the_server_reports_it(self) -> None:
        transport = FakeTransport(
            [
                _openai_frame(
                    {}, finish="stop"
                ),
                SSEEvent("message", "[DONE]"),
            ]
        )
        # 给收尾帧补上 usage：openai 的 usage 挂在最后一个 chunk 上
        transport.frames[0] = SSEEvent(
            "message",
            json.dumps(
                {
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
                }
            ),
        )
        outcome = probe_channel(_endpoint(), "sk-test", transport=transport)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.total_tokens, 7)
        self.assertIn("7", outcome.detail)

    def test_failure_is_an_honest_outcome_not_an_exception(self) -> None:
        """探测是把失败**翻译成结果**而不是让异常炸到界面 —— 调用方不用 try/except。"""
        transport = _FailingTransport(
            AuthError("密钥被拒", what_i_was_doing="测试通道连通")
        )
        outcome = probe_channel(_endpoint(), "sk-bad", transport=transport)

        self.assertFalse(outcome.ok)
        self.assertEqual(outcome.error_code, "AI_AUTH_REJECTED")
        self.assertIn("想测试通道连通", outcome.detail)


# ======================================================================
# 第 3 层：真 HTTP + 真 SSE
# ======================================================================


class _FakeModelHandler(http.server.BaseHTTPRequestHandler):
    """一个假的"模型服务"，用来验证 transport 在**真 socket** 上的行为。"""

    status = 200
    body = ""
    frames: list[str] = []
    last_path = ""

    def log_message(self, *args: object) -> None:  # 静音，别让访问日志淹没测试输出
        pass

    def do_POST(self) -> None:  # noqa: N802 —— BaseHTTPRequestHandler 规定的名字
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        type(self).last_path = self.path

        if type(self).status >= 400:
            payload = type(self).body.encode("utf-8")
            self.send_response(type(self).status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in type(self).frames:
            self.wfile.write(frame.encode("utf-8"))
            self.wfile.flush()


@contextlib.contextmanager
def _fake_model_service(
    *, frames: tuple[str, ...] = (), status: int = 200, body: str = ""
) -> Iterator[str]:
    _FakeModelHandler.frames = list(frames)
    _FakeModelHandler.status = status
    _FakeModelHandler.body = body
    server = http.server.HTTPServer(("127.0.0.1", 0), _FakeModelHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class TestTransportOverRealHTTP(unittest.TestCase):
    """为什么不能只靠 FakeTransport：它替换掉的正是最容易写错的那一段。

    分帧、粘包、`data:` 前缀、空行收尾 —— 这些只有在真 socket 上才验得到。
    """

    def _collect_events(self, base: str) -> list[SSEEvent]:
        return list(
            post_sse(
                f"{base}/chat/completions",
                headers={"Content-Type": "application/json"},
                payload={"model": "m", "stream": True},
                connect_timeout=5,
                read_timeout=5,
                what_i_was_doing="跑自检",
            )
        )

    def test_frames_are_parsed_over_a_real_socket(self) -> None:
        with _fake_model_service(
            frames=(
                'data: {"a":1}\n\n',
                'event: ping\ndata: {"b":2}\n\n',
                "data: [DONE]\n\n",
            )
        ) as base:
            events = self._collect_events(base)
        self.assertEqual([e.data for e in events], ['{"a":1}', '{"b":2}', "[DONE]"])
        self.assertEqual(events[1].event, "ping")
        self.assertEqual(events[0].event, "message")  # 没写 event: 时按规范取 message

    def test_multi_line_data_is_joined_with_newline(self) -> None:
        """多行 `data:` 要按规范用换行连接，不能只取最后一行。"""
        with _fake_model_service(frames=("data: line1\ndata: line2\n\n",)) as base:
            events = self._collect_events(base)
        self.assertEqual(events[0].data, "line1\nline2")

    def test_comment_lines_are_ignored(self) -> None:
        with _fake_model_service(frames=(": this is a comment\n\ndata: x\n\n",)) as base:
            events = self._collect_events(base)
        self.assertEqual([e.data for e in events], ["x"])

    def test_missing_trailing_blank_line_still_flushes(self) -> None:
        """流没有以空行收尾时，最后一帧不能丢 —— 有的服务商就是这么发的。"""
        with _fake_model_service(frames=('data: {"x":1}\n',)) as base:
            events = self._collect_events(base)
        self.assertEqual([e.data for e in events], ['{"x":1}'])

    def test_401_becomes_auth_error(self) -> None:
        with _fake_model_service(status=401, body='{"error":{"message":"bad key"}}') as base:
            with self.assertRaises(AuthError) as ctx:
                self._collect_events(base)
        self.assertIn("401", str(ctx.exception))
        self.assertIn("想跑自检", str(ctx.exception))
        self.assertFalse(ctx.exception.retryable)

    def test_429_becomes_retryable_rate_limit_error(self) -> None:
        with _fake_model_service(status=429, body="slow down") as base:
            with self.assertRaises(RateLimitError) as ctx:
                self._collect_events(base)
        self.assertTrue(ctx.exception.retryable)

    def test_500_becomes_retryable_server_error(self) -> None:
        with _fake_model_service(status=500, body="boom") as base:
            with self.assertRaises(ServerError) as ctx:
                self._collect_events(base)
        self.assertTrue(ctx.exception.retryable)

    def test_400_becomes_non_retryable_provider_error(self) -> None:
        with _fake_model_service(status=400, body='{"error":"bad model"}') as base:
            with self.assertRaises(ProviderError) as ctx:
                self._collect_events(base)
        self.assertFalse(ctx.exception.retryable)

    def test_connection_refused_becomes_retryable_transport_error(self) -> None:
        """连不上（端口没人听）要归到 `TransportError`，且**可重试**。

        做法：先起一个服务拿到端口，再关掉它 —— 这样能确定拿到一个
        "刚刚还在、现在没人听"的端口，比猜一个端口可靠。
        """
        server = http.server.HTTPServer(("127.0.0.1", 0), _FakeModelHandler)
        port = server.server_port
        server.server_close()

        with self.assertRaises(TransportError) as ctx:
            self._collect_events(f"http://127.0.0.1:{port}")
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("想跑自检", str(ctx.exception))

    def test_end_to_end_through_the_provider(self) -> None:
        """最后一条：真 socket + 真协议翻译，走完整条链路。

        前几组要么换了 transport、要么只看帧；这一组把两头都接上，
        验的是"用户真跑起来会看到什么"。
        """
        frames = (
            'data: {"choices":[{"delta":{"content":"收到"}}]}\n\n',
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            "data: [DONE]\n\n",
        )
        with _fake_model_service(frames=frames) as base:
            endpoint = _endpoint(base_url=base, model="fake-model")
            provider = build_provider(endpoint, "sk-test")
            reply = collect(
                provider.chat_stream(
                    ChatRequest(messages=(Message(role="user", content="你好"),), model="fake-model")
                )
            )
        self.assertEqual(reply.text, "收到")
        self.assertEqual(reply.finish_reason, "stop")
        self.assertTrue(_FakeModelHandler.last_path.endswith("/chat/completions"))


# ======================================================================
# 结构性约束
# ======================================================================


class TestBoundaries(unittest.TestCase):
    def test_only_transport_module_touches_the_network(self) -> None:
        """`ai/` 下只允许两个文件直接碰网络（出网口选项②，2026-10-03 所有者拍板）。

        - `ai/llm/transport.py` —— **对话**出网的唯一出口；
        - `ai/embedding/download.py` —— **模型下载**的唯一出口（向量批新建）。

        这条是**结构性**约束，不是风格偏好：出网口归属是所有者拍板的裁定
        （❌ 不收进 transport.py、❌ 不走 Go 核心出口），改动范围必须只落在这两个文件。
        一旦有人在别处写了 `httpx`，那个承诺就悄悄失效了 —— 而没人会注意到。
        huggingface_hub（下载侧网络库）同理 —— 它只许出现在下载模块。

        ⚠️ 断言必须匹配**真的会出网的那种写法**（import），而不是裸词 ——
        否则文件里提一句"不要用 httpx"都会把它判红。
        """
        package = pathlib.Path(ai_config.repo_root()) / "ai"
        allowed = {"llm/transport.py", "embedding/download.py"}
        offenders: list[str] = []
        needles = ("import httpx", "import requests", "import socket", "import urllib",
                   "from urllib",
                   # huggingface_hub 是下载侧的网络库（A4/A5）：只许出现在下载模块
                   "import huggingface_hub", "from huggingface_hub")

        for path in sorted(package.rglob("*.py")):
            if str(path.relative_to(package)) in allowed:
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    continue
                if any(needle in stripped for needle in needles):
                    offenders.append(f"{path.relative_to(package)}:{lineno} {stripped}")

        self.assertEqual(
            offenders, [],
            f"除 transport.py（对话）与 embedding/download.py（模型下载）外不许直接出网：{offenders}")

    def test_transport_exposes_exactly_the_two_swap_points(self) -> None:
        """A-3 的承诺是"改动范围只有 transport.py 的两个函数"。

        所以真正该守的是**这个结构**：两个函数都在，且签名里带着
        换实现时需要的东西（url / headers / payload / 两个超时 / what_i_was_doing）。

        ⚠️ 刻意**不去**断言"某处写了 A-3 三个字" —— 文字谁都能加，
        而它证明不了任何事。要验的是那个承诺的结构还在。
        """
        from ai.llm import transport as transport_module

        expected = (
            "url",
            "headers",
            "payload",
            "connect_timeout",
            "read_timeout",
            "what_i_was_doing",
        )
        for name in ("post_sse", "post_json"):
            with self.subTest(function=name):
                func = getattr(transport_module, name, None)
                self.assertIsNotNone(func, f"transport 缺少 {name}")
                params = inspect.signature(func).parameters  # type: ignore[arg-type]
                for required in expected:
                    self.assertIn(required, params, f"{name} 缺少参数 {required}")


if __name__ == "__main__":
    unittest.main()
