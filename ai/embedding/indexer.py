"""作用域向量索引的运行进度事实（只读状态，不持有索引/查询逻辑）。

向量写入只发生在 `ai.rag.search.index_scoped_documents`：核心按当前允许范围
推送明确文档与作用域集合名，本模块只记录“这一轮跑到哪了”，供 `vector.status`
如实回传。这里没有任何全局集合、全库文档查询或旧的无作用域上报路径。
"""

from __future__ import annotations

import threading
import time
from typing import Any

_RUN_LOCK = threading.Lock()
_RUN: dict[str, Any] = {
    "active": False,
    "total": 0,
    "done": 0,
    "title": "",
    "progress_at": 0.0,
}


def begin_run(total: int) -> None:
    """一轮作用域索引发跑：记下本轮待处理篇数与起点基准时刻。"""
    now = time.time()
    with _RUN_LOCK:
        _RUN["active"] = True
        _RUN["total"] = int(total)
        _RUN["done"] = 0
        _RUN["title"] = ""
        _RUN["progress_at"] = now


def end_run() -> None:
    """一轮收工（成功 / 失败 / 异常都走这里）：清掉“在算”标记与旧数字。"""
    with _RUN_LOCK:
        _RUN["active"] = False
        _RUN["total"] = 0
        _RUN["done"] = 0
        _RUN["title"] = ""
        _RUN["progress_at"] = 0.0


def note_current(title: str) -> None:
    with _RUN_LOCK:
        _RUN["title"] = str(title or "")


def note_progress(done: int) -> None:
    """记录已处理篇数（只在增长时刷新静默基准）。"""
    with _RUN_LOCK:
        if int(done) > int(_RUN["done"]):
            _RUN["done"] = int(done)
            _RUN["progress_at"] = time.time()


def is_running() -> bool:
    with _RUN_LOCK:
        return bool(_RUN["active"])


def current_run() -> dict[str, Any]:
    """本轮建索引事实；没在算时全部为 0/空，界面据此整块不显示。"""
    with _RUN_LOCK:
        active = bool(_RUN["active"])
        total = int(_RUN["total"])
        done = int(_RUN["done"])
        title = str(_RUN["title"])
        progress_at = float(_RUN["progress_at"])
    if not active:
        return {
            "index_running": False,
            "index_run_total": 0,
            "index_run_done": 0,
            "index_stalled_seconds": 0,
            "index_current_title": "",
        }
    stalled = int(max(0.0, time.time() - progress_at)) if progress_at > 0 else 0
    return {
        "index_running": True,
        "index_run_total": total,
        "index_run_done": done,
        "index_stalled_seconds": stalled,
        "index_current_title": title,
    }


__all__ = [
    "begin_run",
    "current_run",
    "end_run",
    "is_running",
    "note_current",
    "note_progress",
]
