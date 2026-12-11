"""发现 Go 核心在哪、暗号是什么。

核心启动时会往 `data/runtime/endpoint.json` 写自己的监听地址：
端口由系统分配时（`127.0.0.1:0`）界面无从猜测，只能靠这个文件发现。

`endpoint.json` 的形状（写入方：`core/internal/server/server.go` 的 `writeEndpoint`）：

    {"endpoint": "127.0.0.1:53124", "started_at": "2026-09-18T12:00:00Z", "pid": "12345"}

暗号（握手令牌）另外放在 `data/runtime/ipc_token`，权限 0600，只有本机当前用户可读。

## 为什么要断言"必须是回环地址"

SagePT 是能对真实网络动手的工具。万一 `endpoint.json` 被改成了外网地址
（配置写错、或有人替换了这个文件），界面照连就等于**把自己的指挥权交给了对面**。
所以这里做一次显式拒绝：**只要不是本机地址，就不连**。
这不是防御配置错误，是防御"能拿到的最大权限被用在错的地方"。
"""

from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ...core import config


class EndpointError(RuntimeError):
    """拿不到可用的端点 / 令牌。调用方据此判定"后端未接入"，而不是当成故障处理。"""


@dataclass(frozen=True)
class Endpoint:
    """核心的可用端点。"""

    address: str  # 形如 127.0.0.1:53124
    pid: str = ""
    started_at: str = ""

    def __str__(self) -> str:  # 便于日志
        return self.address


def runtime_dir() -> Path:
    """核心的运行时目录（令牌与端点文件都在这里）。"""
    return config.DATA_DIR / "runtime"


def is_loopback(address: str) -> bool:
    """判断 `host:port` 的 host 是不是本机地址。

    `localhost` 也算 —— 它解析到回环。但**不解析域名**：只认字面量，
    避免"域名解析到别的机器"这种延迟发生的意外。
    """
    host = address.rsplit(":", 1)[0] if ":" in address else address
    host = host.strip("[]")
    if host in ("localhost", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_endpoint(path: Path | None = None) -> Endpoint:
    """读取端点文件。文件不存在 / 内容不合法 / 地址非本机 —— 一律抛 `EndpointError`。"""
    file = path or (runtime_dir() / "endpoint.json")
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise EndpointError(f"未找到 {file}（核心未启动？）") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise EndpointError(f"端点文件不可读：{file}：{exc}") from exc

    address = str(raw.get("endpoint", "")).strip()
    if not address:
        raise EndpointError(f"端点文件缺少 endpoint 字段：{file}")
    if not is_loopback(address):
        # 见模块头说明：宁可"连不上"，也不连到不是本机的地址上
        raise EndpointError(f"端点不是本机地址，拒绝连接：{address}")

    return Endpoint(
        address=address,
        pid=str(raw.get("pid", "")),
        started_at=str(raw.get("started_at", "")),
    )


def read_token(path: Path | None = None) -> str:
    """读取握手令牌。内容过短视为异常（核心写入的是 64 位十六进制）。"""
    file = path or (runtime_dir() / "ipc_token")
    try:
        token = file.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise EndpointError(f"未找到 {file}（核心未启动？）") from exc
    except OSError as exc:
        raise EndpointError(f"令牌文件不可读：{file}：{exc}") from exc

    if len(token) < 32:
        raise EndpointError(f"令牌内容异常（长度 {len(token)}）：{file}")
    return token


def discover_endpoint() -> tuple[Endpoint, str]:
    """一次把"地址 + 暗号"都拿到；任一缺失即视为后端不可用。"""
    return read_endpoint(), read_token()


def process_alive(pid: str) -> bool:
    """端点文件里记的进程还在不在。

    用途：核心被强杀后 `endpoint.json` 会残留，光看文件会以为"它还活着"。
    这里用 `os.kill(pid, 0)` 做一次存在性探测（不发送任何信号语义）。
    """
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except (OSError, ProcessLookupError):
        return False
    return True


__all__ = [
    "Endpoint",
    "EndpointError",
    "discover_endpoint",
    "is_loopback",
    "process_alive",
    "read_endpoint",
    "read_token",
    "runtime_dir",
]
