"""把核心进程拉起来、退出时收干净。

## 为什么要界面自己拉起核心（P0-1 选 A）

SagePT 对使用者是一个软件，不是"两个必须分别启动的东西"。让用户自己记得先开核心，
忘了就只会看到"连不上"——那是最容易被误当成软件坏了的一种表现。

## 三条自我约束

1. **别人启动的核心，我不动。** 只有在"确认没有核心在跑"时才由本模块启动；
   关掉的也只关自己启动的那个（`_own` 标记）。否则会出现"两个界面互相把关掉"。
2. **找不到核心程序就如实说"未连接"**，不去 `go build` 现场编译 —— 编译需要
   Go 工具链、要几十秒、还可能失败，那是构建流程的事，不该藏在界面启动里。
3. **找不到核心程序就如实说"未连接"**，不去 `go build` 现场编译 —— 编译需要
   Go 工具链、要几十秒、还可能失败，那是构建流程的事，不该藏在界面启动里。
4. **这里重定向的不是"应用日志"**（★ 2026-10-23 改准）。核心的应用日志由
   核心自己写 `data/logs/core/`（带时间、级别、轮转）；本模块的 `core.log`
   只是**崩溃兜底**：panic 栈、Go runtime 的致命输出、以及将来万一有人又写了
   裸 `fmt.Print`——这些不经过日志包，只能靠重定向接住。
   两件事分开放，理由同设计 §7.1（一个子目录一个写入者）：应用日志的写入者
   是核心，兜底文件的写入者是界面。
   ⚠️ 旧注释写的「核心的日志不写进 `data/`」是**当时那条口径**的产物（那时
   `data/` 只有核心一个写入者，界面代写就算破例）。按 §7.1，「单写者」指的是
   **每个子目录只有一个写入者**，不是"只有核心能写 `data/`" —— 所以
   `data/logs/app/` 由界面写、`data/logs/core/` 由核心写，各自都不破例。
5. **兜底文件建不出来（只读安装目录 / 磁盘满）不许拦核心启动**（★ 2026-10-23）：
   降级到丢弃，核心照常拉起 —— 否则表现成"软件打不开"，而真正的原因只是
   日志目录不可写。
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path

from ...core import config
from .endpoint import EndpointError, process_alive, read_endpoint

#: 等待核心就绪的最长时间（秒）。首次启动要建库 + 跑迁移，留宽一点。
READY_TIMEOUT_SECONDS = 10.0

#: 探测间隔
_POLL_INTERVAL = 0.1


class CoreProcessError(RuntimeError):
    """核心进程相关操作失败。"""


def sha256_file(path: Path) -> str:
    """文件的 SHA-256（64 位小写十六进制）；读不了返回空串。"""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def stale_core_note(core_fingerprint: str, binary_path: Path | None) -> str:
    """跑着的核心与磁盘上的核心程序**不是同一次编译**时，给人话；否则空串。

    判据与出处（2026-10-07 真机踩到：GUI 复用了几天前启动的旧核心进程，
    新方法在它上面全是 unknown method；磁盘二进制却是新的）：

    - 指纹为空 → 进程来自"构建指纹功能之前"的编译，**一定是旧核心**
      （新核心启动时会算定自身哈希并在健康检查里上报，不会是空）；
    - 指纹对不上磁盘文件 → 跑着的多半是旧编译（也可能磁盘被换成更新的 ——
      处置动作相同：重启应用，让界面拉起磁盘上这份）；
    - 都对得上 / 本机找不到核心程序没法比对 → 空串，不加戏。
    """
    if not core_fingerprint:
        return ("核心进程是旧编译（未上报构建指纹）—— "
                "请完全退出并重新打开应用，让界面拉起新核心")
    if binary_path is None:
        return ""
    if sha256_file(binary_path) != core_fingerprint:
        return ("核心进程与本机核心程序不一致（跑着的多半是旧编译）—— "
                "请完全退出并重新打开应用")
    return ""


def find_core_binary() -> Path | None:
    """找到核心可执行文件；找不到返回 None（**不报错**，由调用方决定怎么呈现）。"""
    candidates: list[Path] = []

    override = os.environ.get(config.CORE_BIN_ENV, "").strip()
    if override:
        candidates.append(Path(override))

    candidates += [
        config.ROOT_DIR / "bin" / "sagept-core",       # 正式安装位置
        config.CACHE_DIR / "bin" / "sagept-core",      # 开发构建产物
    ]

    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def core_is_running() -> bool:
    """端点文件在、且里面记的进程真的还活着。"""
    try:
        endpoint = read_endpoint()
    except EndpointError:
        return False
    return process_alive(endpoint.pid)


class CoreProcess:
    """由本界面启动的核心。

    用法：

        proc = CoreProcess()
        proc.start()   # 已有核心在跑则什么都不做
        ...
        proc.stop()    # 只关自己启动的
    """

    def __init__(self) -> None:
        self._popen: subprocess.Popen | None = None

    # ------------------------------------------------------------------
    @property
    def started_by_us(self) -> bool:
        return self._popen is not None

    def start(self) -> bool:
        """确保有一个核心在跑。返回 True 表示"现在有核心可用"。

        已有核心（别人启动的）→ 返回 True，不动它。
        """
        if core_is_running():
            return True

        binary = find_core_binary()
        if binary is None:
            return False

        # 崩溃兜底（**不是应用日志**，见模块头第 4 条）：
        # 核心的应用日志在 `data/logs/core/`，由核心自己写、自己轮转。
        # 这里接的是"不经过日志包的那部分输出"——panic 栈、runtime 致命信息。
        #
        # ⚠️ 建不出来（只读安装目录 / 磁盘满）**降级为丢弃**，绝不拦核心启动：
        #    曾经这里直接 `open()`，失败就抛 CoreProcessError —— 使用者看到的是
        #    "核心起不来"，而真正原因只是日志目录不可写。
        console = subprocess.DEVNULL
        try:
            log_dir = config.CACHE_DIR / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            console = (log_dir / "core.log").open("ab")
        except OSError:
            console = subprocess.DEVNULL

        cmd = [
            str(binary),
            "-data-root", str(config.DATA_DIR),
            "-migrations", str(config.ROOT_DIR / "migrations" / "sqlite"),
        ]
        try:
            self._popen = subprocess.Popen(  # noqa: S603 - 路径来自本仓库/环境变量，非用户输入
                cmd,
                stdout=console,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=str(config.ROOT_DIR),
                start_new_session=True,  # 与界面脱离进程组，界面崩了核心不会连带被信号打断
            )
        except OSError as exc:
            raise CoreProcessError(f"启动核心失败：{exc}") from exc
        finally:
            # 子进程已持有 fd，父进程这份可以关掉
            if console is not subprocess.DEVNULL:
                console.close()

        return self._wait_until_ready()

    def _wait_until_ready(self) -> bool:
        """等核心把端点文件写出来（写完即表示已在监听）。"""
        deadline = time.monotonic() + READY_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if self._popen is not None and self._popen.poll() is not None:
                return False  # 进程自己退了（多半是启动失败），继续等没有意义
            if core_is_running():
                return True
            time.sleep(_POLL_INTERVAL)
        return False

    def stop(self) -> None:
        """终止由本界面启动的核心。别人启动的不动。"""
        popen, self._popen = self._popen, None
        if popen is None:
            return
        if popen.poll() is not None:
            return
        popen.terminate()
        try:
            popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            popen.kill()


__all__ = [
    "READY_TIMEOUT_SECONDS",
    "CoreProcess",
    "CoreProcessError",
    "core_is_running",
    "find_core_binary",
]
