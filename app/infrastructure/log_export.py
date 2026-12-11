"""把 `data/logs/` 打成一个 zip（系统设置 → 日志 → 导出日志）。

## 为什么在界面侧做，而不加一个核心 RPC

导出是**读文件 + 写文件**，没有任何"必须由核心裁决"的东西（不像审计链要校验哈希）。
界面读 `data/logs/` 不算破单写者 —— 设计 §7.1 约束的是**写**
（一个子目录一个写入者）；只读不改，与「打开目录」同性质。

再加一个 RPC 的代价是：proto + 生成物 + 核心实现 + 进度流式（大文件要进度），
而收益是零 —— 核心与界面读的是同一批文件。

## 为什么不带审计链

`data/audit/` **不在** `logs/` 下，所以天然不会被带上。
这是刻意的：审计链是只追加、不可清理的合规留痕，把它混进"随便发出去的日志包"里，
等于让它在外面多出一份不可控的副本。

## 体积

当前日志规模是"每天每组件一个文件、单文件上限 50 MB、保留 7 天"，
最坏情况约 1 GB。打包是同步的（会占住界面线程），所以这里有一道**防呆上限**：
超过 `MAX_BYTES` 就不打包，如实让使用者直接用「打开目录」——
这比"点一下界面卡住两分钟然后可能失败"好。
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..core import config

#: 打包的防呆上限（1.5 GB）。超过它就不打，直接告诉使用者"太大了，用打开目录"。
MAX_BYTES: int = 1_500_000_000
#: 单次最多打多少个文件（防呆：异常堆积时别让界面去遍历几万个文件）。
MAX_FILES: int = 5_000


@dataclass(frozen=True)
class LogExportResult:
    """导出结果。

    ⚠️ `ok=False` 时 `reason` **必须**是给人看的人话（"目录还没建"/"没权限"…），
    不能只有一句"导出失败" —— 那等于把故障原因藏起来。
    """

    ok: bool
    reason: str = ""
    path: str = ""
    files: int = 0
    bytes: int = 0


def logs_root() -> Path:
    """日志根目录（与核心 `ListLogFiles` 返回的 root 同一个位置）。"""
    return config.DATA_DIR / "logs"


def export_logs(dest: Path | str) -> LogExportResult:
    """把 `data/logs/**/*.log` 打成 zip。

    `dest` 是使用者选的目标路径；后缀不是 `.zip` 时自动补（对话框已保证是 .zip，
    这一步只是兜底，避免生成一个"看着像 zip、其实是裸流"的文件）。

    zip 内部的路径是 `logs/core/core-2026-10-24.log` —— **保留组件目录这一层**，
    解压出来就能看出哪份是谁写的（压平的话三个 `xxx-日期.log` 会混在一处）。
    """
    root = logs_root()
    if not root.is_dir():
        return LogExportResult(False, reason="日志目录还没建 —— 还没有日志可导出")

    try:
        files = sorted(p for p in root.rglob("*.log") if p.is_file())
    except OSError as exc:
        return LogExportResult(False, reason=f"读取日志目录失败：{exc}")
    if not files:
        return LogExportResult(False, reason="日志目录里还没有文件")

    if len(files) > MAX_FILES:
        return LogExportResult(
            False,
            reason=f"日志文件太多（{len(files)} 个，上限 {MAX_FILES}）—— 请用「打开目录」直接取",
        )

    try:
        total = sum(p.stat().st_size for p in files)
    except OSError as exc:
        return LogExportResult(False, reason=f"统计日志大小失败：{exc}")
    if total > MAX_BYTES:
        return LogExportResult(
            False,
            reason=f"日志太大（约 {total // 1_000_000} MB，上限 {MAX_BYTES // 1_000_000} MB）"
                   "—— 请用「打开目录」直接取",
        )

    target = Path(dest)
    if target.suffix.lower() != ".zip":
        target = target.with_suffix(".zip")

    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for item in files:
                # 保留 `logs/<组件>/` 这一层（见 docstring）。
                arc = Path("logs") / item.relative_to(root)
                zf.write(item, arcname=str(arc))
    except OSError as exc:
        return LogExportResult(False, reason=f"写压缩包失败：{exc}")
    except zipfile.BadZipFile as exc:  # 目标被别的程序占着 / 不是合法 zip
        return LogExportResult(False, reason=f"写压缩包失败：{exc}")

    return LogExportResult(True, path=str(target), files=len(files), bytes=total)


__all__ = ["MAX_BYTES", "MAX_FILES", "LogExportResult", "export_logs", "logs_root"]
