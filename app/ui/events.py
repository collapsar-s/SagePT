"""核心事件桥 —— 后台 `SubscribeEvents` 流 → 界面自动刷新。

## 设计（"通知"与"取数"分开）

- 后台线程收 gRPC 事件流（`EventService.SubscribeEvents`，**全量**：任务 /
  项目 / 漏洞 / 工具 / 规则库 / 审计降级都由这一条流推），只做一件事：
  把"核心有状态变化"这个事实递到主线程；
- 主线程用 QTimer 节流（默认 1.5 秒），`changed` 信号发出时，**当前页面**
  自行刷新 —— 视图刷新本来就会重新取全量数据（列表 / 详情），
  事件内容只是"该刷新了"的提示，视图层不需要理解事件格式，
  也避免界面上出现两份数据源。

### 为什么订全量流，而不是各订各的（2026-09-21）

此前订的是 `TaskService.WatchTasks`（只管任务）。改订全量流的原因：
**首页的数字与任务 / 漏洞 / 项目 / 规则库都有关系** —— 建一个漏洞、
导入一批规则、登记一个工具，首页的"漏洞总数 / 高风险"就该跟着变，
而 `WatchTasks` 这类专用流**看不到这些变化**。

`WatchTasks` 这个协议方法**保留不动**（删协议方法是破坏性变更；
它也仍是"任务专用流"的正规入口），只是界面现在统一走全量流一条通道 ——
**一条流、一个刷新信号**，比按事件再分一层更不容易漂移。

⚠️ 桥**只发"有变化"，不告诉页面是什么变化**。刻意如此：
把"事件类型 → 该刷哪块"的映射写在桥里，就等于**另造一份会漂移的判据**；
页面自己知道有哪些卡片是活的，刷新时也各自只动自己的活卡片
（首页只就地改数字，不重建）。见 `pages/dashboard.py`。

## 生命周期与可靠性

- 断流自动重连（指数退避，封顶 10 秒）：核心重启、网络抖动都会恢复；
- **断线补拉（★ 2026-10-26）**：重连窗口内（核心已起、这条流还没订上）发布的
  事件，总线不会向新订阅者重放 —— 重连成功后按「最后见过的时间戳」
  `GetRecentEvents` 补拉一次（event_id 去重；首次连接不补拉，那不是"错过"；
  失败不致命，recent 只有进程内缓冲）。没有它，重连前后几秒里的事
  （如「AI 进程不可用」）对界面就永远丢了；
- 核心没连上时安静等待，不报错刷屏；
- 线程是 daemon：进程退出即结束；`stop()` 供优雅停机用
  （会真 cancel 在飞流，且停了可以再 `start()` —— 隔离实验的往返门）。
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ..infrastructure.rpc.gen.core.v1 import event_pb2


class StreamEdge:
    """事件流「断开 ⇄ 恢复」的**边沿检测**（纯状态，无线程，可单测）。

    为什么需要（★ 2026-10-26「核心断开 / 恢复」通知批）：`_run` 的重连循环里，
    "流断了"会在**每次重试失败后**都被看到一次 —— 不能每次都喊"核心断开"，
    那是刷屏。只有**状态翻转**才该发通知：

      · 连上 → 断开：只咬一次（`lost()`）；
      · 断开 → 连上：只咬一次，且**启动后的首次连上不算恢复**（`restore()`）——
        应用启动时核心本来就在跑，"恢复"无从谈起；
      · 应用启动时核心就没连上（client 为 None，循环根本没进 watch）：两边都不咬 ——
        那是"没连上"的正常态，侧栏的灯与页面盖层已经在说它，铃铛再喊是噪音。

    状态机自己不维护"当前是否连着" —— 调用点（`_run`）只在流**真的建立成功**
    或**真的断掉**时各问一次，翻转由 `_lost` 这一个比特表达。
    """

    def __init__(self) -> None:
        self._lost = False

    def lost(self) -> bool:
        """流刚断开且此前未报告过 → True（只咬一次）。"""
        if self._lost:
            return False
        self._lost = True
        return True

    def restore(self) -> bool:
        """此前的「断开」刚被修复 → True；启动首连不算恢复（False）。"""
        if not self._lost:
            return False
        self._lost = False
        return True


class CoreEventBridge(QObject):
    """`SubscribeEvents` 流的界面侧桥。用法见模块 docstring。"""

    #: 核心有状态变化（已按 POLL_MS 节流，主线程信号）
    changed = pyqtSignal()

    #: 收到的**单条**事件（主线程，队列连接）。
    #:
    #: ⚠️ 只给**通知中心**（`app/ui/notifications.py`）这一个消费者用。
    #:    页面**不许**改用它来判断"该刷哪块" —— 那等于在桥里又造一份会漂移的判据，
    #:    正是本模块一开始刻意回避的事（见 docstring）。通知是另一件事：
    #:    它要的就是事件**内容**（哪类、哪个任务、什么原因），不是"要不要刷新"。
    event_received = pyqtSignal(object)

    #: 事件流断开（主线程信号，★ 2026-10-26）。**只在翻转时发一次** ——
    #:    重连循环每次失败不会再发（边沿检测见 `StreamEdge`）。
    #:    消费者：通知中心（「核心断开」提醒）。
    stream_lost = pyqtSignal()

    #: 事件流在断开后恢复（主线程信号）。启动后的首次连上**不算**恢复、不发。
    stream_restored = pyqtSignal()

    #: 节流间隔：事件再密，刷新也最多每 1.5 秒一次（与旧轮询节奏一致）
    POLL_MS = 1500

    #: 断流重连的最大退避（秒）
    RECONNECT_MAX_SECONDS = 10.0

    def __init__(self, client_provider, parent: QObject | None = None):
        """`client_provider` 是无参函数：返回当前核心连接（未连上返回 None）。"""
        super().__init__(parent)
        self._client_provider = client_provider
        self._dirty = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._stream = StreamEdge()
        # 当前在飞的订阅流（★ 2026-10-26）：stop() 要**真的打断它** ——
        # 收流线程阻塞在"等下一个事件"上时是看不见停止标志的，
        # 不 cancel 就会出现"停了桥、线程还吊在旧流上"的假死。
        self._current = None
        # 正在看的客户端对象（看门狗用）：持引用防 GC 后 id 复用假阴性。
        self._watching: Any | None = None
        # 喂过的事件 id（去重，补拉与在飞流可能交出同一条）与最后时间戳
        # （断线补拉的基准）。只由收流线程读写，不需要锁。
        self._seen_ids: deque[str] = deque(maxlen=500)
        self._last_ts: str = ""
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="core-events")
        self._timer = QTimer(self)
        self._timer.setInterval(self.POLL_MS)
        self._timer.timeout.connect(self._flush)
        self._timer.timeout.connect(self._check_client_swap)

    # ------------------------------------------------------------------
    def start(self) -> None:
        """启动事件桥；**stop() 之后可以再 start()**（★ 2026-10-26）。

        线程纪律：收流的线程是一次性的（Thread 不能重启），所以 start 在
        旧线程已退出时换一支新线程接棒。若旧线程还活着（刚 stop 完还没退场），
        **不另起一支** —— 此刻停止标志已被 start 清掉，旧线程会在下一轮循环
        自己恢复干活（`_run` 的循环条件与退避等待都看这个标志），两支并发
        才是事故。⚠️ 因此 stop→start 之间要留出让旧线程退出的间隔
        （最长退避 10 秒）；验收脚本里"停桥做隔离实验、做完再接回去"属于
        预期用法。
        """
        self._stop.clear()
        self._timer.start()
        if self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="core-events")
        self._thread.start()

    def stop(self) -> None:
        """停桥（收流线程退场、节流定时器停）。

        ⚠️ 会**真打断在飞的订阅流**（cancel）：收流线程阻塞在"等下一个事件"
        上时看不见停止标志，不 cancel 它就会吊在旧流上假死 ——
        假死的线程让随后的 start() 误判"还活着"而不接棒，桥就永远沉默。
        停了**可以再启动**（见 `start`）—— 这是给"隔离实验"留的门：
        想单独验兜底轮询时把桥停掉，验完 start() 接回去。
        """
        self._stop.set()
        self._timer.stop()
        stream = self._current
        if stream is not None:
            try:
                stream.cancel()
            except Exception:  # noqa: BLE001 - 没有可取消的形态就算了，尽力而为
                pass

    # ------------------------------------------------------------------
    # 后台线程：收流，只标记"有事件"
    # ------------------------------------------------------------------
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            client = self._client_provider()
            if client is None:
                if self._stop.wait(backoff):
                    return
                backoff = min(backoff * 2, self.RECONNECT_MAX_SECONDS)
                continue
            backoff = 1.0
            try:
                # 阻塞在流上；核心侧每个事件一条，这里只数"有没有"。
                # 走 client.watch()：流式调用与普通调用同一份令牌纪律，
                # 直接调桩会把鉴权头丢了（真机验收抓过这个 bug）。
                # types 留空 = 全部类型（`SubscribeEventsRequest` 的既定语义）。
                _stream = client.watch(
                    client.event.SubscribeEvents,
                    event_pb2.SubscribeEventsRequest())
                self._current = _stream
                self._watching = client
                # ⚠️ 「恢复」要在**流建立成功**这一刻报，不能等第一条事件 ——
                #    核心恢复后可能很久没有事件，等到那时候才喊"已恢复"就晚了。
                if self._stream.restore():
                    self.stream_restored.emit()
                    # 断线补拉（★ 2026-10-26）：重连窗口内（核心已起、这条流
                    # 还没订上）发布的事件，总线不会向新订阅者重放 —— 不补拉，
                    # 那几秒里的事（如「AI 进程不可用」）对界面就永远丢了。
                    # `GetRecentEvents` 正是核心为此准备的（recent 环形缓冲）。
                    self._catch_up(client)
                for _event in _stream:
                    if self._stop.is_set():
                        return
                    # 逐条递给通知中心（队列连接 → 到主线程执行）。
                    # ⚠️ 顺序：先递事件、再标记"该刷新" —— 两者独立，
                    #    就算通知那边出问题，页面刷新也不受牵连。
                    self._deliver(_event)
            except Exception:  # noqa: BLE001 - 断流（含核心重启）一律退避重连
                pass
            finally:
                self._current = None
                self._watching = None
            # 流结束（服务端关流 = 核心退出）与异常共用这一个出口：断开只报一次。
            if self._stream.lost():
                self.stream_lost.emit()
            if self._stop.wait(backoff):
                return
            backoff = min(backoff * 2, self.RECONNECT_MAX_SECONDS)

    def _deliver(self, event: Any) -> None:
        """喂一条事件：投信号 + 记账（去重与补拉的基准都在这里维护）。"""
        # event_id 去重：补拉与在飞流可能在同一瞬间交出同一条（订阅注册与
        # recent 快照之间没有原子性），喂两遍 = 铃铛响两遍。
        eid = getattr(event, "event_id", "") or ""
        if eid and eid in self._seen_ids:
            return
        if eid:
            self._seen_ids.append(eid)
        ts = getattr(event, "timestamp_utc", "") or ""
        if ts > self._last_ts:
            self._last_ts = ts
        self.event_received.emit(event)
        self._mark_dirty()

    def _catch_up(self, client: Any) -> None:
        """断线补拉：把重连窗口内错过的事件从 recent 缓冲捞回来（尽力而为）。

        - 基准 = `_last_ts`（喂过的最后一条的时间戳）。**从未见过事件
          （首次连接）不补拉** —— 那不是"错过"，是还没开始看。
        - 失败不致命：补拉是尽力而为，拉不到就少这几条（recent 只有
          进程内 2000 条，核心重启过就没了 —— 那是设计明示的边界）。
        """
        if not self._last_ts:
            return
        try:
            resp = client.call(
                client.event.GetRecentEvents,
                event_pb2.GetRecentEventsRequest(
                    since_utc=self._last_ts, limit=200),
            )
        except Exception:  # noqa: BLE001 - 补拉失败不致命（见 docstring）
            return
        for e in getattr(resp, "events", []) or []:
            self._deliver(e)

    def _mark_dirty(self) -> None:
        with self._lock:
            self._dirty = True

    def _check_client_swap(self) -> None:
        """主线程看门狗（★ 2026-10-26）：客户端被换过就把旧订阅流取消。

        为什么需要它：收流线程阻塞在"等下一个事件"上，**通道层面发生的事它
        看不见** —— 若旧流因任何原因没断（僵尸流），线程会永远吊在上面，
        连客户端都换了它还在等（表现：桥活着、恢复信号发过、但任何事件都
        收不到）。看门狗在节流心跳里比对身份，换了就 cancel 旧流，
        收流线程立刻醒来走重连。正常路径下 channel.close 会取消在飞 RPC、
        旧流自己断 —— 这是僵尸流的兜底，不是常规重连机制。
        """
        if self._current is None or self._watching is None:
            return
        client = self._client_provider()
        if client is None or client is self._watching:
            return
        try:
            self._current.cancel()
        except Exception:  # noqa: BLE001 - 尽力而为：取消不了就等它自己断
            pass

    # ------------------------------------------------------------------
    # 主线程：节流后发信号
    # ------------------------------------------------------------------
    def _flush(self) -> None:
        with self._lock:
            dirty = self._dirty
            self._dirty = False
        if dirty:
            self.changed.emit()


__all__ = ["CoreEventBridge", "StreamEdge"]
