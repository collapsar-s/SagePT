"""界面通知中心 —— 本次运行期间的站内通知（顶栏铃铛的唯一数据源）。

## 它是什么

把核心推来的**事件**翻译成"人能看的一句提醒"，攒在内存里，供顶栏铃铛显示。
2026-10-21 之前铃铛里恒为空（`DataProvider.notifications()` 没实现、也永远会是空的），
现在它有了真实来源。

| | 谁负责 |
|---|---|
| **产生事件** | 核心（`core/internal/event` 总线，19 类；`task_failed` / `audit_degraded` / `mcp_call_rejected` 立即推） |
| **搬运事件** | `app/ui/events.py::CoreEventBridge`（已有：断线重连 + 1.5 秒节流） |
| **判断"要不要提醒"** | **本文件**（事件类型 → 通知种类 → 四个开关） |
| **显示** | `app/ui/shell/topbar.py` 的铃铛 |

## 三条要紧的口径

**① 只报"终态"，不报进度。**
`task_status_changed` 在每次进度推进时都会发（执行器里每个探测循环都调 `publish`），
照单全收会让铃铛被同一个任务刷屏。所以这里**只认 `succeeded`**（→ 完成提醒），
运行中 / 等待中的状态变化一律不产生通知。

**② 不落盘。**
所有者 2026-10-21 裁定：通知**不保留**，关掉软件再开就是新的。
所以这里是 `deque`（内存），不是数据库 —— 不要在这里加"持久化"，
那会与"不保留"的裁定冲突（要改先重新拍板）。

**③ 不是安全边界。**
开关只决定"本机看不看这条提醒"。关掉「出站被拒绝」不会让被拒的调用变成允许，
事件照样推、审计照样记。与探测能力开关同一条口径。

## 跳转

每条通知带一个 `page_key`（目前都是 `task_center`）。点它只做"跳到那一页"，
**不做"定位到具体那一条任务"** —— 任务中心没有"按 id 直接打开详情"的入口，
假装能跳到一个不存在的深链比不给跳更糟。要做得先给任务中心加深链。
"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timezone
from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal

from ..core import prefs
from ..infrastructure.rpc import mapping

#: 最多留多少条（纯内存，防长跑任务把内存撑大）。超出丢最旧的。
MAX_ITEMS = 200

#: 通知种类（= 四个开关各管一类）。
KIND_TASK_DONE = "task_done"
KIND_TASK_FAILED = "task_failed"
KIND_DENIED = "denied"
KIND_SYSTEM = "system"

#: 种类 → 它是哪个开关管的（**唯一对应表**，加种类必须加这里）。
KIND_PREF: dict[str, str] = {
    KIND_TASK_DONE: prefs.NOTIFY_TASK_DONE,
    KIND_TASK_FAILED: prefs.NOTIFY_TASK_FAILED,
    KIND_DENIED: prefs.NOTIFY_DENIED,
    KIND_SYSTEM: prefs.NOTIFY_SYSTEM,
}

#: 种类 → 点它跳到哪一页。
KIND_PAGE: dict[str, str] = {
    KIND_TASK_DONE: "task_center",
    KIND_TASK_FAILED: "task_center",
    KIND_DENIED: "tools",          # 对外 MCP 在「工具与集成」
    KIND_SYSTEM: "settings",       # 审计链状态在「系统设置 → 数据管理」
}

#: 客户端自产通知的 `type` 代号（★ 2026-10-26：核心断开 / 恢复）。
#: ⚠️ 只用于排查时分辨"这条是核心推的还是界面自己产的"，
#:    不参与"该不该提醒"的判断 —— 那在 `push_system` 的开关上。
CLIENT_STREAM_TYPE = "client_stream"


def _now_stamp() -> str:
    """客户端自产通知的时间戳（与核心事件同口径：RFC 3339 UTC 字符串，
    显示层换算交给 `mapping.format_time`，这里不自己格式化）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(event: Any) -> dict[str, Any]:
    """事件的 `payload` 是 JSON 串（可能为空 / 坏掉）→ 一律退回空字典。"""
    raw = getattr(event, "payload", "") or ""
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _short(task_id: str) -> str:
    """任务号太长，界面上只显示前 8 位（够区分，也不会把菜单撑开）。"""
    tid = (task_id or "").strip()
    return tid[:8] if tid else "未知编号"


def build_item(event: Any) -> dict[str, Any] | None:
    """把一条事件翻译成通知；**不产生通知的事件返回 None**（进度类都走这里）。

    返回的字段就是顶栏菜单要用的那几个，不多塞（多塞的字段没人读，等于死数据）。
    """
    kind_type = getattr(event, "type", "") or ""
    payload = _payload(event)
    task_id = getattr(event, "task_id", "") or ""
    stamp = mapping.format_time(getattr(event, "timestamp_utc", "") or "")

    if kind_type == "task_failed":
        return {
            "kind": KIND_TASK_FAILED,
            "type": kind_type,
            "title": "任务失败",
            "text": f"任务 {_short(task_id)} · 失败",
            "time": stamp,
            "page_key": KIND_PAGE[KIND_TASK_FAILED],
            "task_id": task_id,
        }

    if kind_type == "task_status_changed":
        # ⚠️ 只在**终态**提醒。进度类事件每个探测循环都发一次，
        #    照单全收会让同一个任务把铃铛刷满（见模块 docstring ①）。
        if str(payload.get("status", "")) != "succeeded":
            return None
        return {
            "kind": KIND_TASK_DONE,
            "type": kind_type,
            "title": "任务完成",
            "text": f"任务 {_short(task_id)} · 已完成",
            "time": stamp,
            "page_key": KIND_PAGE[KIND_TASK_DONE],
            "task_id": task_id,
        }

    if kind_type == "mcp_call_rejected":
        tool = str(payload.get("tool", "") or "").strip() or "未知工具"
        reason = str(payload.get("reason", "") or "").strip()
        return {
            "kind": KIND_DENIED,
            "type": kind_type,
            "title": "MCP 调用被拒",
            "text": f"{tool} 被拒" + (f"：{reason}" if reason else ""),
            "time": stamp,
            "page_key": KIND_PAGE[KIND_DENIED],
            "task_id": "",
        }

    if kind_type == "audit_degraded":
        reason = str(payload.get("reason", "") or "").strip()
        return {
            "kind": KIND_SYSTEM,
            "type": kind_type,
            "title": "审计链降级",
            "text": reason or "审计链写入异常，需要关注",
            "time": stamp,
            "page_key": KIND_PAGE[KIND_SYSTEM],
            "task_id": "",
        }

    if kind_type == "ai_unavailable":
        # ★ 2026-10-26 通知接真：监督者状态沿（aibridge.OnStateChange）→ 核心事件。
        # 核心只对「曾 ready 的进程退出」发这条 —— 启动失败 / 降级不产生事件，
        # 那些在启动现场（健康组件 / 模型弹窗）已经如实可见，铃铛不替它们刷屏。
        reason = str(payload.get("reason", "") or "").strip()
        return {
            "kind": KIND_SYSTEM,
            "type": kind_type,
            "title": "AI 进程不可用",
            "text": reason or "AI 进程已退出，正在自动重启",
            "time": stamp,
            "page_key": KIND_PAGE[KIND_SYSTEM],
            "task_id": "",
        }

    if kind_type == "ai_restored":
        model = str(payload.get("model", "") or "").strip()
        return {
            "kind": KIND_SYSTEM,
            "type": kind_type,
            "title": "AI 进程恢复",
            "text": f"AI 进程已重新就绪（模型 {model}）" if model else "AI 进程已重新就绪",
            "time": stamp,
            "page_key": KIND_PAGE[KIND_SYSTEM],
            "task_id": "",
        }

    # 其余事件（项目 / 漏洞 / POC / 工作流 / 任务进度）**不产生通知** ——
    # 它们该在各自的页面里看，塞进铃铛只会让重要提醒被淹掉。
    return None


class NotificationCenter(QObject):
    """通知列表 + 未读数。**线程纪律**：`feed()` 只在主线程调用。

    事件在后台线程收（`CoreEventBridge` 的 worker），但信号是队列连接过来的，
    所以这里拿到的一定是主线程 —— 不要为了"省一次排队"改成直接调。
    """

    #: 列表或未读数有变化（顶栏据此刷新角标）
    changed = pyqtSignal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._items: deque[dict[str, Any]] = deque(maxlen=MAX_ITEMS)
        self._unread = 0
        self._project_id = ""

    def set_project(self, project_id: str) -> None:
        """Bind notifications to one project; switching clears old-project items."""

        current = (project_id or "").strip()
        if current == self._project_id:
            return
        self._project_id = current
        self.clear()

    # ------------------------------------------------------------------
    def feed(self, event: Any) -> None:
        """收一条事件：该提醒就提醒，不该提醒就当没看见。"""
        event_project = str(getattr(event, "project_id", "") or "")
        if self._project_id and event_project and event_project != self._project_id:
            return
        item = build_item(event)
        if item is None:
            return
        item["project_id"] = self._project_id
        # ⚠️ 开关在**生成时**判断，不是在显示时判断 ——
        #    这样"关掉开关"之后旧通知还在（用户自己刚看过的内容不该凭空消失），
        #    只是不再新增。这也是所有通知中心的通行做法。
        if not prefs.notify_enabled(KIND_PREF[item["kind"]]):
            return
        self._items.appendleft(item)
        self._unread += 1
        self.changed.emit()

    def push_system(self, title: str, text: str) -> None:
        """客户端**自产**的系统类通知（★ 2026-10-26：核心断开 / 恢复）。

        与 `feed()` 的差别只在**事件来源**：核心推的事件走 `feed()`（`build_item`
        翻译），而「核心断了」这件事恰恰**推不出事件** —— 只能由客户端自己观察
        （`CoreEventBridge` 的事件流状态，边沿检测见 `events.StreamEdge`），
        从这里进来。开关纪律与 `feed()` 一致：「系统状态异常」在**生成时**判断；
        去重纪律也一致：同一次断开 / 恢复由边沿检测保证只递一次，这里不再判重。
        """
        if not prefs.notify_enabled(prefs.NOTIFY_SYSTEM):
            return
        self._items.appendleft({
            "kind": KIND_SYSTEM,
            "type": CLIENT_STREAM_TYPE,
            "title": title,
            "text": text,
            "time": mapping.format_time(_now_stamp()),
            "page_key": KIND_PAGE[KIND_SYSTEM],
            "task_id": "",
            "project_id": "",
        })
        self._unread += 1
        self.changed.emit()

    def items(self) -> list[dict[str, Any]]:
        """当前通知（新的在前）。"""
        return list(self._items)

    def unread(self) -> int:
        return self._unread

    def mark_all_read(self) -> None:
        """把未读数清零（点开铃铛就算看过了 —— 没有"单条已读"这种粒度）。"""
        if self._unread:
            self._unread = 0
            self.changed.emit()

    def clear(self) -> None:
        """清空（目前没有界面入口，留给"换项目 / 退出登录"这类将来场景）。"""
        if self._items or self._unread:
            self._items.clear()
            self._unread = 0
            self.changed.emit()


__all__ = [
    "NotificationCenter",
    "build_item",
    "KIND_PREF",
    "KIND_TASK_DONE",
    "KIND_TASK_FAILED",
    "KIND_DENIED",
    "KIND_SYSTEM",
    "MAX_ITEMS",
]
