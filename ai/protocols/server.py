"""serve 循环：AI 进程的主消息泵 + 出站调用（Python → Go）。

两条铁律在这里落成代码，不靠文档约定：

1. **只能响应登记过的方法**（`serve` 的 handlers）：没登记的请求回
   METHOD_NOT_FOUND —— "声明了但没实现"在这里结构上不可能。
2. **出站白名单（fail-closed）**（`PeerCaller`）：Python 层不得调用任何写入类
   方法（§8.2 铁律 3）。白名单检查发生在**写线之前** —— 违规调用连一个字节
   都发不出去，而不是"发出去再拦"。

并发模型：serve 在读循环线程里读帧；请求 handler 在**独立线程**里跑
（handler 将来可能阻塞 —— 例如 tool.invoke 要等任务终态），响应经写锁回线；
出站响应由读循环线程送达等待者。谁都不阻塞读循环，线就不会互相卡死。
"""

from __future__ import annotations

import itertools
import sys
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from .framing import FrameEOF, FrameError, read_frame, write_frame
from .messages import (
    CODE_INTERNAL_ERROR,
    CODE_METHOD_NOT_FOUND,
    RPCError,
    error_response,
    notification,
    parse_message,
    request,
    result_response,
)

Handler = Callable[[dict[str, Any], "PeerCaller"], Any]
"""handler 签名：(参数, 出站调用器)。

第二个参数从第一天就给 —— 将来 `llm.chat` 的 handler 要在处理中途调
`tool.invoke`（AI 调工具走唯一路径），现在收成双参签名，免得将来改签名
等于改所有 handler 的破坏性变更。用不上就忽略它。"""

# 取消登记表（10-27 bug 审查 #7）：请求号 → 取消事件。桥接层放弃等待时发
# cancel 通知帧，这里把对应 handler 的取消事件 set 掉 —— handler 在自己的
# 间隙查（RequestPeer.cancelled）。handler 结束（含失败）即注销，迟到的
# cancel 对不上号就忽略。放模块级：serve 的读循环与 _answer 的工作线程
# 都要碰它（_answer 不是 serve 的闭包）。
_CANCEL_MU = threading.Lock()
_CANCELS: dict[int, threading.Event] = {}


class RequestCancelled(Exception):
    """父请求已取消，且取消帧已经发给对端。"""


def register_cancel(msg_id: int) -> threading.Event:
    ev = threading.Event()
    with _CANCEL_MU:
        _CANCELS[msg_id] = ev
    return ev


def release_cancel(msg_id: int) -> None:
    with _CANCEL_MU:
        _CANCELS.pop(msg_id, None)


def take_cancel_event(req_id: Any) -> threading.Event | None:
    """查一个请求号的取消事件（不注销 —— 注销只发生在 handler 收尾）。"""
    if not isinstance(req_id, int):
        return None
    with _CANCEL_MU:
        return _CANCELS.get(req_id)


class PeerCaller:
    """Python → Go 方向的出站调用器（含白名单闸门）。

    `outbound_allowed` 是 Python 侧**允许调用**的方法集合。
    ⚠️ 当前默认为空：`tool.invoke` 随工具批次加入 —— 届时只改这一处集合，
    闸门代码不动。写入类方法（建 / 改 / 删业务数据）**永远**不该出现在这里；
    这条由 `tests/unit/test_ai_protocols.py` 的白名单用例钉住。
    """

    def __init__(self, write_fn: Callable[[bytes], None], *, outbound_allowed: Iterable[str] = ()) -> None:
        self._write = write_fn
        self._allowed = frozenset(outbound_allowed)
        self._mu = threading.Lock()
        self._pending: dict[int, threading.Event] = {}
        self._results: dict[int, tuple[Any, RPCError | None]] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------------
    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 10.0,
        cancel_when: Callable[[], bool] | None = None,
    ) -> Any:
        """调对端方法并等响应。

        白名单检查在**写线之前**：不在名单里的调用连一个字节都发不出去。

        cancel_when 用于把父请求的取消传到一次出站长调用：父对话已经放弃等待
        时，这里先给对端发 `cancel {req_id}`，再抛 RequestCancelled —— 否则
        Python 虽然不再等，Core 里的能力仍可能继续生成报告/草稿或启动运行。
        """
        if method not in self._allowed:
            raise PermissionError(
                f"Python 层不允许调用「{method}」：不在出站白名单（fail-closed，写入类方法永远不放行）"
            )
        with self._mu:
            msg_id = next(self._ids)
            done = threading.Event()
            self._pending[msg_id] = done
        self._write(request(msg_id, method, params))
        if cancel_when is None:
            if not done.wait(timeout):
                with self._mu:
                    self._pending.pop(msg_id, None)
                    self._results.pop(msg_id, None)
                raise TimeoutError(f"等待核心响应「{method}」超过 {timeout}s")
        else:
            deadline = time.monotonic() + max(0.0, timeout)
            while not done.wait(min(0.05, max(0.0, deadline - time.monotonic()))):
                if cancel_when():
                    with self._mu:
                        self._pending.pop(msg_id, None)
                        self._results.pop(msg_id, None)
                    try:
                        self._write(notification("cancel", {"req_id": msg_id}))
                    except Exception:  # noqa: BLE001 —— 线已断时无需二次报错
                        pass
                    raise RequestCancelled(
                        f"父请求已取消，已停止等待核心响应「{method}」")
                if time.monotonic() >= deadline:
                    with self._mu:
                        self._pending.pop(msg_id, None)
                        self._results.pop(msg_id, None)
                    raise TimeoutError(f"等待核心响应「{method}」超过 {timeout}s")
        with self._mu:
            self._pending.pop(msg_id, None)
            result, err = self._results.pop(msg_id, (None, RPCError(CODE_INTERNAL_ERROR, "响应丢失")))
        if err is not None:
            raise err
        return result

    # ------------------------------------------------------------------
    def deliver(self, msg: dict[str, Any]) -> bool:
        """读循环把"响应"消息送到这里。返回 False 表示没有等待者（对不上号的响应）。"""
        msg_id = msg.get("id")
        if not isinstance(msg_id, int):
            return False
        with self._mu:
            done = self._pending.get(msg_id)
            if done is None:
                return False
            err = None
            if msg.get("error") is not None:
                raw = msg["error"]
                err = RPCError(int(raw.get("code", CODE_INTERNAL_ERROR)),
                               str(raw.get("message", "对端未说明原因")))
            self._results[msg_id] = (msg.get("result"), err)
            done.set()
        return True


class RequestPeer:
    """handler 眼里的对端（一次请求的门面）：

    - `call(...)` 转发给共享的 PeerCaller（白名单闸门在那边）；
    - `notify(method, params)` 发**通知帧**，自动带上本请求的 `req_id` ——
      流式增量（llm.chunk / tool.call / tool.result）靠它与请求严格配对。
    写帧经 serve 的串行锁（handler 在工作线程里，裸写会撕碎帧）。
    """

    def __init__(self, caller: PeerCaller, write_fn: Callable[[bytes], None], req_id: int,
                 *, cancelled: Callable[[], bool] | None = None) -> None:
        self._caller = caller
        self._write = write_fn
        self._req_id = req_id
        self._cancelled = cancelled

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 10.0) -> Any:
        return self._caller.call(method, params, timeout=timeout)

    def call_cancellable(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 10.0,
    ) -> Any:
        """本请求可取消的出站调用；取消时向 Core 发对端请求的 cancel 帧。"""
        return self._caller.call(
            method, params, timeout=timeout, cancel_when=self.cancelled)

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"req_id": self._req_id}
        if params:
            payload.update(params)
        self._write(notification(method, payload))

    def cancelled(self) -> bool:
        """本请求是否已被对端放弃（桥接层的 cancel 通知帧）。

        长活的 handler 在**间隙**查它（模型调用之间、执行工具之前）：
        对端放弃等待后继续烧 token / 继续发 tool.invoke，等于"没人等
        的回复照样花钱、取消的对话照样建任务"（10-27 bug 审查 #7）。
        没接取消登记（单测直构造门面）时恒 False —— 行为与原来一致。
        """
        return bool(self._cancelled is not None and self._cancelled())


def serve(
    in_stream,
    out_stream,
    handlers: dict[str, Handler],
    *,
    outbound_allowed: Iterable[str] = (),
    on_ready: Callable[[PeerCaller], None] | None = None,
) -> None:
    """主消息泵：读帧 → 分类 → 分发，直到对端关闭（FrameEOF）或协议故障。

    - 请求：在独立线程里调 handler，handler 返回值即 result；handler 抛 RPCError
      则按错误应答，抛其它异常按内部错误应答（并打到 stderr —— 吞了没法排障）。
    - 通知：打到 stderr（现在只有对端将来会推 llm.chunk，通知本身不该被静默丢）。
    - 响应：交给 PeerCaller.deliver 送达出站等待者。
    - on_ready：读循环开始**前**在守护线程里调一次（拿到共享的 PeerCaller）——
      给"进程起来就该后台干的活"一个不阻塞专线的入口（向量批的启动自检用）；
      它抛什么异常都只记 stderr，绝不拦住专线。
    """
    write_lock = threading.Lock()

    def locked_write(payload: bytes) -> None:
        # handler 在工作线程里写帧，读循环也在写 —— 不串行化会撕碎帧边界
        with write_lock:
            write_frame(out_stream, payload)

    peer = PeerCaller(locked_write, outbound_allowed=outbound_allowed)
    if on_ready is not None:
        def _ready() -> None:
            try:
                on_ready(peer)
            except Exception as exc:  # noqa: BLE001 —— 后台启动活不许弄死专线
                print(f"⚠️ on_ready 后台启动失败（专线不受影响）：{exc}", file=sys.stderr)
        threading.Thread(target=_ready, name="on-ready", daemon=True).start()
    while True:
        try:
            payload = read_frame(in_stream)
        except FrameEOF:
            return
        try:
            msg = parse_message(payload)
        except RPCError as exc:
            # 解析层判定协议故障：有状态的对线撑不起"跳过坏帧"，断开是唯一正确姿势
            raise FrameError(f"协议故障，断线：{exc}") from exc

        kind = msg["kind"]
        if kind == "response":
            if not peer.deliver(msg):
                # ⚠️ stderr 的行会被核心统一加 [ai] 前缀搬运 —— 这里别自己加
                print(f"⚠️ 收到对不上号的响应（id={msg.get('id')}），丢弃", file=sys.stderr)
        elif kind == "notification":
            if msg["method"] == "cancel":
                raw = msg.get("params") or {}
                req_id = raw.get("req_id")
                ev = take_cancel_event(req_id)
                if ev is not None:
                    ev.set()
                else:
                    print(f"收到 cancel 通知但没有在跑的请求（req_id={req_id}），忽略",
                          file=sys.stderr)
            else:
                print(f"收到通知帧 method={msg['method']}（已记录，暂无处理器）", file=sys.stderr)
        elif kind == "request":
            _answer(locked_write, peer, msg, handlers)
        # serve 自己发出的响应不会再被读到（读的是 stdin）


def _answer(write_fn: Callable[[bytes], None], peer: PeerCaller,
            msg: dict[str, Any], handlers: dict[str, Handler]) -> None:
    """应答一条请求。在独立线程里跑：handler 阻塞不许拖死读循环。"""
    msg_id = msg["id"]
    method = msg["method"]
    handler = handlers.get(method)
    if handler is None:
        # 白名单的另一面：只回答登记过的方法 —— "声明了但没实现"结构上不可能
        write_fn(error_response(
            msg_id, CODE_METHOD_NOT_FOUND, f"AI 进程没有实现「{method}」"))
        return

    # 请求门面：handler 里 notify 自动带 req_id，call 过白名单闸门；
    # cancelled() 查本请求的取消事件（登记在 handler 结束时注销）
    cancel_ev = register_cancel(msg_id)
    facade = RequestPeer(peer, write_fn, msg_id, cancelled=cancel_ev.is_set)

    def run() -> None:
        try:
            result = handler(msg.get("params") or {}, facade)
        except RPCError as exc:
            write_fn(error_response(msg_id, exc.code, exc.message))
            return
        except Exception as exc:  # noqa: BLE001 —— 未预期的异常也要变成**有内容**的错误应答
            print(f"⚠️ 处理「{method}」时发生未预期异常：{exc!r}", file=sys.stderr)
            write_fn(error_response(msg_id, CODE_INTERNAL_ERROR, f"处理「{method}」时发生内部错误：{exc}"))
            return
        finally:
            release_cancel(msg_id)
        try:
            write_fn(result_response(msg_id, result))
        except (FrameError, OSError) as exc:
            print(f"⚠️ 回写「{method}」的响应失败（线可能已断）：{exc}", file=sys.stderr)

    # 出站调用器交给 handler（经 peer）—— 白名单在 PeerCaller.call 里强制
    threading.Thread(target=run, name=f"ai-rpc-{method}", daemon=True).start()
