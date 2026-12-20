"""界面进程的应用日志（`data/logs/app/`）。

## 为什么界面也要写日志

改造前界面**一行日志都不留**：崩了就是窗口没了，用户只会说"它闪退了"，
我们手上什么都没有。本模块先解决"留痕"，不追求"全量追踪"——只记三类：

  1. 启动与后端连接结果（每次启动一行，能看出"那天是不是核心没连上"）；
  2. 未捕获异常（`install_excepthook`：界面崩了至少留下堆栈）；
  3. 各模块显式 `logger.warning/error` 的部分。

## 与核心日志的关系

**两个进程、两个文件、互不写入**（设计 §7.1 硬规则 2：`logs/core/`、`logs/ai/`、
`logs/app/` 各自独立，禁止两个进程写同一个日志文件）。本模块**只碰 `app/`**，
不扫也不清核心与 AI 的目录。

## 三条自我约束

  1. **初始化失败不许拦启动**：日志是增强件。目录建不出来（只读安装目录 /
     磁盘满）就降级为"只打终端"，返回值给调用方去如实提示。
  2. **不记敏感内容**：模型 Key、IPC 令牌、审计密钥一律不进这里（它们是
     `0600` 落文件或者干脆只存在内存里的）。
  3. **格式与核心对齐**：`2026-10-23T12:00:00+08:00 INFO  消息`。
     同一个日志页里并排看两家的文件，格式不一样会很别扭。
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

from ..core import config, prefs

#: 日志器名字。全界面共用一个（`logging.getLogger("sagept.app")`），
#: 各模块取同一份即可 —— 不要各自 `basicConfig`，那样会互相覆盖 handler。
LOGGER_NAME = "sagept.app"

#: 保留天数（P0 写死，与核心的 `DefaultKeepDays` 同值）。
#: ⚠️ 将来接设置时两处要一起改；现在先不摆开关（没读取方的开关 = 假入口）。
KEEP_DAYS = 7

_initialized = False


def log_dir() -> Path:
    """界面日志目录（`data/logs/app`）。"""
    return config.DATA_DIR / "logs" / "app"


class _DailyFileHandler(logging.Handler):
    """按天切文件：`app-YYYY-MM-DD.log`，并在切换时清掉超期文件。

    为什么不用标准库的 `TimedRotatingFileHandler`：它把"当前文件"固定叫
    `app.log`、旧文件叫 `app.log.2026-10-22` —— 与核心的
    `core-2026-10-23.log` 两套命名，日志页并排显示时一眼就乱。
    这里统一成 `<前缀>-<日期>.log`，与核心逐字同构。
    """

    def __init__(self, dir_path: Path, prefix: str = "app", keep_days: int = KEEP_DAYS):
        super().__init__()
        self._dir = dir_path
        self._prefix = prefix
        self._keep_days = keep_days
        self._day = ""
        self._fh = None

    # ---------------------------------------------------------------- 内部
    def _path_for(self, day: str) -> Path:
        return self._dir / f"{self._prefix}-{day}.log"

    def _reopen(self, day: str) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        self._dir.mkdir(parents=True, exist_ok=True)
        # 追加打开：界面一天开好几次很正常，不能把当天已经写的内容冲掉。
        self._fh = self._path_for(day).open("a", encoding="utf-8")
        self._day = day
        self._purge(day)

    def _purge(self, today: str) -> None:
        """删掉超过保留天数的 `前缀-日期.log`；只认自己前缀，别的一律不动。"""
        if self._keep_days <= 0:
            return
        try:
            cutoff = time.mktime(time.strptime(today, "%Y-%m-%d")) - self._keep_days * 86400
        except ValueError:
            return
        for item in self._dir.glob(f"{self._prefix}-*.log"):
            stamp = item.stem[len(self._prefix) + 1:][:10]
            try:
                when = time.mktime(time.strptime(stamp, "%Y-%m-%d"))
            except ValueError:
                continue
            if when < cutoff:
                try:
                    item.unlink()
                except OSError:
                    pass

    # ---------------------------------------------------------------- Handler
    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = time.strftime("%Y-%m-%d")
            if self._fh is None or day != self._day:
                self._reopen(day)
            assert self._fh is not None
            self._fh.write(self.format(record) + "\n")
            self._fh.flush()
        except Exception:  # noqa: BLE001 - 日志写失败绝不能再抛（会打断业务线程）
            self.handleError(record)

    def close(self) -> None:
        try:
            if self._fh is not None:
                self._fh.close()
                self._fh = None
        finally:
            super().close()


class _LineFormatter(logging.Formatter):
    """与核心逐字同构的行格式：`2026-10-23T12:00:00+08:00 INFO  消息`。

    两处细节标准库默认给不了，只能自己来：
      · `%z` 出的是 `+0800`，核心出的是 `+08:00`（ISO 8601 要冒号）；
      · `WARNING` 是 7 个字，核心写 `WARN `（5 个字）—— 不对齐就一眼看出是两家写的。
    """

    _LEVELS = {
        "DEBUG": "DEBUG", "INFO": "INFO ", "WARNING": "WARN ",
        "ERROR": "ERROR", "CRITICAL": "ERROR",
    }

    def formatTime(self, record, datefmt=None):  # noqa: N802 - 覆盖标准库方法名
        t = time.localtime(record.created)
        offset = time.strftime("%z", t) or "+0000"
        return f"{time.strftime('%Y-%m-%dT%H:%M:%S', t)}{offset[:3]}:{offset[3:]}"

    def format(self, record):
        record.levelname = self._LEVELS.get(record.levelname, record.levelname)
        return super().format(record)


def init() -> str:
    """初始化界面日志，返回**正在写的文件路径**；失败返回空串（降级只打终端）。

    幂等：重复调用只生效一次（`main.py` 与测试都可能调到）。
    """
    global _initialized

    logger = logging.getLogger(LOGGER_NAME)
    if _initialized:
        for h in logger.handlers:
            if isinstance(h, _DailyFileHandler):
                return str(h._path_for(h._day)) if h._day else ""

    logger.setLevel(level_of(prefs.log_level()))
    logger.propagate = False  # 不往 root 冒泡（root 没配 handler 时会被丢掉）

    handler = _DailyFileHandler(log_dir())
    handler.setFormatter(_LineFormatter("%(asctime)s %(levelname)s %(message)s"))
    try:
        handler._reopen(time.strftime("%Y-%m-%d"))
    except OSError:
        # 目录建不出来 / 没权限：**不抛**，让界面照常启动（见模块头第 1 条）。
        return ""

    logger.handlers = [handler]
    _initialized = True
    return str(handler._path_for(handler._day))


def get_logger() -> logging.Logger:
    """各模块取日志器用这个（不要自己 `basicConfig`）。"""
    return logging.getLogger(LOGGER_NAME)


def level_of(name: str) -> int:
    """级别代号（`DEBUG` / `INFO` / `WARN` / `ERROR`）→ 标准库的级别常量。

    认不出的代号按 INFO —— 与核心 `logging.ParseLevel` 同一条口径：
    一个拼错的级别名不该让界面起不来。
    """
    return getattr(logging, str(name).strip().upper(), logging.INFO)


def set_level(name: str) -> None:
    """**立刻**改当前进程的日志级别（★ 2026-10-23 T3）。

    界面这一条与核心 / AI 那两条**生效时机不同，这是刻意的**：
      · 核心 / AI：存核心 `settings`，改完**重启核心**才生效（读方在核心启动装配处）；
      · 界面：存客户端偏好，改完**立刻**生效 —— 因为过滤发生在每次 `emit`，
        而界面进程自己就是写日志的那个人，没有任何"另一侧"需要重启。
    页面上两处必须分别写清，不许含糊成一句"改完生效"。
    """
    get_logger().setLevel(level_of(name))


def install_excepthook() -> None:
    """把**未捕获异常**写进日志。

    改造前界面崩了什么都不留。这里补上，同时**保留原行为**（照样打到 stderr）——
    开发期在终端里看得到，交付后翻文件也查得到。
    """
    logger = get_logger()

    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.error("未捕获异常：%s", exc_type.__name__, exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook


__all__ = [
    "LOGGER_NAME",
    "KEEP_DAYS",
    "get_logger",
    "init",
    "install_excepthook",
    "level_of",
    "log_dir",
    "set_level",
]
