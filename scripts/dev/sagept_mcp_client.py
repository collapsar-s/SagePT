#!/usr/bin/env python3
"""SagePT 对外 MCP 的**命令行客户端** —— 把 7 个（高危档开启后 9 个）探测工具接进任何能跑 shell 的会话。

用法（默认连本机 9701，令牌自动从 data/runtime/.mcp_token 读）：

    python3 scripts/dev/sagept_mcp_client.py list
    python3 scripts/dev/sagept_mcp_client.py call dns_records \
        --arg project=test2 --arg target=example.com

    # 复杂参数（端口列表）
    python3 scripts/dev/sagept_mcp_client.py call port_scan \
        --args '{"project":"test2","target":"10.0.0.5","ports":[22,80,443]}'

设计口径（与 core/internal/mcp 对齐，别在这里另造一套）：
  · 传输 = MCP Streamable HTTP（POST /mcp，JSON-RPC 2.0）
  · 会话 = 每次调用 initialize → notifications/initialized → 目标方法，用法与 curl 手搓一致
  · 返回 = result.content[].text 拼接输出；isError=true 视为**工具层失败**，退出码 1
  · 不吞原始响应：--json 原样打印 JSON-RPC 信封，便于排查

令牌解析顺序（前一个命中即用）：
  --token  >  环境变量 SAGEPT_MCP_TOKEN  >  --token-file  >  <仓库>/data/runtime/.mcp_token
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_URL = "http://127.0.0.1:9701/mcp"
DEFAULT_TOKEN_FILE = REPO_ROOT / "data" / "runtime" / ".mcp_token"
DEFAULT_TIMEOUT = 300.0  # 业务层会建任务并等终态；给足时间，别让客户端先断
PROTOCOL_VERSION = "2024-11-05"


class McpError(RuntimeError):
    """传输层 / 协议层失败（区别于工具自己的 isError）。"""


# ---------------------------------------------------------------- 令牌与地址


def resolve_token(args) -> str:
    token = getattr(args, "token", None)
    if token:
        return token.strip()
    env = os.environ.get("SAGEPT_MCP_TOKEN", "").strip()
    if env:
        return env
    token_file = getattr(args, "token_file", None)
    path = Path(token_file) if token_file else DEFAULT_TOKEN_FILE
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    raise McpError(
        f"找不到 MCP 令牌：未传 --token/SAGEPT_MCP_TOKEN，且 {path} 不存在或为空。\n"
        "提示：核心需在界面「工具 → 对外 MCP」里启用后才会落下该文件。"
    )


def resolve_url(args) -> str:
    return (getattr(args, "url", None) or os.environ.get("SAGEPT_MCP_URL") or DEFAULT_URL).strip()


# ---------------------------------------------------------------- HTTP 传输


class Client:
    def __init__(self, url: str, token: str, timeout: float = DEFAULT_TIMEOUT):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.session_id: str | None = None
        self._next_id = 0

    def _post(self, body: dict) -> tuple[int, dict, str]:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, method="POST")
        req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        if self.session_id:
            req.add_header("Mcp-Session-Id", self.session_id)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers or {}), exc.read().decode("utf-8", "replace")
        except urllib.error.URLError as exc:
            raise McpError(f"连不上 {self.url}：{exc.reason}") from exc

    @staticmethod
    def _body_text(raw: str, headers: dict) -> str:
        """把响应体还原成 JSON 文本：兼容 application/json 与 text/event-stream。"""
        ctype = ""
        for k, v in headers.items():
            if k.lower() == "content-type":
                ctype = (v or "").lower()
                break
        if "text/event-stream" not in ctype:
            return raw
        # SSE：取最后一条带 data 的事件（服务端可能先推 progress 通知）
        payloads = [
            line[len("data:"):].strip()
            for line in raw.splitlines()
            if line.startswith("data:")
        ]
        return payloads[-1] if payloads else ""

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        body = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params is not None:
            body["params"] = params
        status, headers, raw = self._post(body)
        if status >= 400:
            raise McpError(f"HTTP {status}（{method}）：{raw[:600]}")
        text = self._body_text(raw, headers)
        if not text:
            # 通知型方法（如 notifications/initialized）可能返回 202 空体
            return {}
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError as exc:
            raise McpError(f"{method} 返回的不是 JSON：{raw[:600]}") from exc
        if "error" in envelope:
            err = envelope["error"] or {}
            raise McpError(f"JSON-RPC 错误 {err.get('code')}：{err.get('message')}")
        return envelope

    def open(self) -> dict:
        """initialize + notifications/initialized，拿会话号。"""
        self._next_id += 1
        body = {
            "jsonrpc": "2.0",
            "id": self._next_id,
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "sagept-mcp-client", "version": "1.0"},
            },
        }
        status, headers, raw = self._post(body)
        if status >= 400:
            raise McpError(f"initialize 失败 HTTP {status}：{raw[:600]}")
        low = {k.lower(): v for k, v in headers.items()}
        sid = low.get("mcp-session-id")
        if sid:
            self.session_id = sid
        envelope = json.loads(self._body_text(raw, headers) or "{}")
        if "error" in envelope:
            raise McpError(f"initialize 被拒：{envelope['error']}")
        # 通知：无 id，服务端回 202 空体；失败不影响后续（工具列表照样能取）
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return envelope.get("result", {})

    def list_tools(self) -> list[dict]:
        return self._rpc("tools/list").get("result", {}).get("tools", [])

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self._rpc("tools/call", {"name": name, "arguments": arguments}).get("result", {})


# ---------------------------------------------------------------- 输出渲染


def parse_typed(value: str):
    """--arg k=v：能当 JSON 解析就当 JSON（80,443 → 列表；80 → 整数），否则原样字符串。"""
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def collect_arguments(args) -> dict:
    out: dict = {}
    if args.args:
        try:
            out.update(json.loads(args.args))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"--args 不是合法 JSON：{exc}")
    for item in args.arg or []:
        if "=" not in item:
            raise SystemExit(f"--arg 需要 k=v 形式，收到：{item!r}")
        key, value = item.split("=", 1)
        out[key.strip()] = parse_typed(value)
    return out


def render_tools(tools: list[dict]) -> str:
    lines = [f"共 {len(tools)} 个工具："]
    for tool in tools:
        schema = tool.get("inputSchema") or {}
        required = schema.get("required") or []
        props = schema.get("properties") or {}
        params = [f"{p}{'*' if p in required else ''}" for p in props]
        desc = (tool.get("description") or "").strip().splitlines()
        first = desc[0] if desc else ""
        lines.append(f"\n· {tool.get('name')}  参数：{', '.join(params) or '（无）'}")
        lines.append(f"  {first}")
    lines.append("\n（* = 必填）")
    return "\n".join(lines)


def render_call_result(result: dict) -> tuple[str, bool]:
    is_error = bool(result.get("isError"))
    texts = [c.get("text", "") for c in (result.get("content") or []) if c.get("type") == "text"]
    body = "\n".join(texts).strip() or "（工具没有返回文本内容）"
    return body, is_error


# ---------------------------------------------------------------- 入口


def _common_options() -> argparse.ArgumentParser:
    """全局开关放在子命令**前后都认**：argparse 的父子共用靠 default=SUPPRESS 实现。"""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--url", default=argparse.SUPPRESS, help=f"MCP 端点，默认 {DEFAULT_URL}")
    common.add_argument(
        "--token", default=argparse.SUPPRESS, help="Bearer 令牌（默认读 data/runtime/.mcp_token）"
    )
    common.add_argument("--token-file", default=argparse.SUPPRESS, help="令牌文件路径")
    common.add_argument(
        "--timeout",
        type=float,
        default=argparse.SUPPRESS,
        help=f"秒，默认 {DEFAULT_TIMEOUT:.0f}",
    )
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="原样打印 JSON-RPC 信封")
    common.add_argument("--debug", action="store_true", default=argparse.SUPPRESS, help="打印会话号等调试信息")
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _common_options()
    parser = argparse.ArgumentParser(
        description="SagePT 对外 MCP 命令行客户端（默认 7 个探测工具；高危档开启后 9 个）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
        epilog=(
            "例子：\n"
            "  python3 scripts/dev/sagept_mcp_client.py list\n"
            "  python3 scripts/dev/sagept_mcp_client.py call dns_records --arg project=test2 --arg target=example.com\n"
            "  python3 scripts/dev/sagept_mcp_client.py call port_scan "
            "--args '{\"project\":\"test2\",\"target\":\"10.0.0.5\",\"ports\":[22,80]}'\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", parents=[common], help="列出当前档位下可见的工具")
    sub.add_parser("ping", parents=[common], help="只做 initialize，验证端点与令牌")

    call = sub.add_parser("call", parents=[common], help="调用一个工具（会真的建任务并等终态）")
    call.add_argument("tool", help="工具名，见 list")
    call.add_argument("--args", help="整包 JSON 参数")
    call.add_argument("--arg", action="append", metavar="K=V", help="单个参数，可重复")
    return parser


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    url, token = resolve_url(args), resolve_token(args)
    timeout = getattr(args, "timeout", DEFAULT_TIMEOUT)
    want_json = bool(getattr(args, "json", False))
    debug = bool(getattr(args, "debug", False))
    client = Client(url, token, timeout)

    try:
        info = client.open()
        if debug:
            print(f"[debug] url={url} session={client.session_id}", file=sys.stderr)
        if args.command == "ping":
            server = info.get("serverInfo") or {}
            print(
                json.dumps(server, ensure_ascii=False)
                if want_json
                else f"OK · {server.get('name')} {server.get('version')} · 会话 {client.session_id}"
            )
            return 0

        if args.command == "list":
            tools = client.list_tools()
            print(json.dumps(tools, ensure_ascii=False, indent=2) if want_json else render_tools(tools))
            return 0

        arguments = collect_arguments(args)
        result = client.call_tool(args.tool, arguments)
        body, is_error = render_call_result(result)
        if want_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"[{'失败' if is_error else '成功'}] {args.tool}")
            print(body)
        return 1 if is_error else 0
    except McpError as exc:
        print(f"[传输层失败] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
