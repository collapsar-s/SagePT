"""帧层：4 字节大端长度前缀 + 载荷。

为什么不用分隔符 / 换行：JSON 载荷里什么字符都可能出现，
靠分隔符就得谈转义；长度前缀让"一条消息在哪结束"成为**算术问题**，
没有歧义。与 Go 侧 `aibridge.MaxFrameSize` 保持同一个上限 ——
两边任意一侧超限都直接断线，宁可断也不猜。
"""

from __future__ import annotations

import struct

#: 单帧上限（4MB）。与 Go 侧 `core/internal/aibridge/frame.go` 的 MaxFrameSize 一致。
MAX_FRAME_SIZE = 4 * 1024 * 1024

_PREFIX = struct.Struct(">I")


class FrameError(Exception):
    """帧层协议故障（超限 / 坏前缀）。出现它就该断线，而不是继续读。"""


class FrameEOF(Exception):
    """对端干净关闭（读到 EOF）。不是错误，是专线断开的正常方式。"""


def read_frame(stream) -> bytes:
    """读一帧。EOF / 半截帧抛 FrameEOF；超限抛 FrameError。

    `stream.read(n)` 在二进制缓冲流上会**读满 n 字节或到 EOF**（阻塞语义），
    这正是帧协议需要的 —— 不会读到一半的长度前缀当载荷。
    """
    prefix = stream.read(_PREFIX.size)
    if len(prefix) < _PREFIX.size:
        raise FrameEOF
    (length,) = _PREFIX.unpack(prefix)
    if length > MAX_FRAME_SIZE:
        raise FrameError(f"对端声明帧长 {length} 超过上限 {MAX_FRAME_SIZE}（协议故障，断线）")
    payload = stream.read(length)
    if len(payload) < length:
        raise FrameEOF
    return payload


def write_frame(stream, payload: bytes) -> None:
    """写一帧。**调用方负责串行化**（并发写会撕碎帧 —— serve 内部有锁）。

    只写不 flush 不是完整的一次写：stdout 通常带缓冲，忘了 flush
    对端就永远等不到这帧 —— 这里统一 flush，调用方不用记。
    """
    if len(payload) > MAX_FRAME_SIZE:
        raise FrameError(f"帧长 {len(payload)} 超过上限 {MAX_FRAME_SIZE}（拒绝发送）")
    stream.write(_PREFIX.pack(len(payload)))
    stream.write(payload)
    stream.flush()
