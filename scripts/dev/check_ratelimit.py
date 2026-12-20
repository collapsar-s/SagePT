#!/usr/bin/env python3
"""「全平台速率上限」真机耗时对照（★ 2026-10-13 第四批：限速接真）。

## 它证明什么（三件，缺一件这个功能就不算落地）

1. **限速真的会让扫描变慢** —— 把速率设成 1 次/秒，跑一次 6 端口的扫描，
   耗时应当≈5 秒；而默认档（500/s）下是"瞬间"。
2. **"重启核心才生效"是真的**（不是文档里的一句话）——
   在同一个核心进程里改完设置再跑，耗时**不变**。
3. **改了并重启之后才变** —— 这才叫"生效口径如实"。

## 为什么必须单独一个脚本

`check_backend_ui.py` 的核心里跑着一整套别的用例，改一次限速档位会把它们全部拖慢
（6 秒起步）；而"重启核心对比两次耗时"这件事本身也不适合塞进那个长脚本。
本脚本**自带沙箱数据目录**（`/tmp/...`），**不碰使用者的库**。

用法：`QT_QPA_PLATFORM=offscreen .venv/bin/python3 scripts/dev/check_ratelimit.py`
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

CORE_BIN = ROOT / ".cache" / "bin" / "sagept-core"
MIGRATIONS = ROOT / "migrations" / "sqlite"
PROBE_ROOT = pathlib.Path("/tmp/sagept_ratelimit_probe")

PORTS = "50001,50002,50003,50004,50005,50006"
RATE_SLOW = "1"
SLOW_MIN_SECONDS = 4.0   # 6 端口 / 1 每秒 ≈ 5 秒；给一点余量
FAST_MAX_SECONDS = 3.0   # 不限速时应当快到量不出来

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, ok, detail))
    print(f"{'✅ 通过' if ok else '❌ 失败'}    {name}    {detail}")


def start_core() -> subprocess.Popen:
    proc = subprocess.Popen(
        [str(CORE_BIN), "-data-root", str(PROBE_ROOT),
         "-migrations", str(MIGRATIONS)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    endpoint = PROBE_ROOT / "runtime" / "endpoint.json"
    for _ in range(80):
        if endpoint.exists():
            break
        time.sleep(0.25)
    if not endpoint.exists():
        raise RuntimeError("核心没起来（等 endpoint.json 超时）")
    time.sleep(0.8)  # 服务就绪
    return proc


def stop_core(proc: subprocess.Popen) -> None:
    """⚠️ **按 PID 停**，不用 `pkill -f` —— 那个模式会把使用者正在用的核心一起杀掉。"""
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def run_one_scan(label: str) -> float:
    """建一个新任务、跑完、返回耗时（秒）。"""
    from app.services import services

    before = {t["id"] for t in services.task.tasks()}
    services.recon.create_task(
        project_name="限速验收", type_code="port_scan",
        tool="内置 portscan", target="127.0.0.1", ports_text=PORTS,
    )
    fresh = [t for t in services.task.tasks() if t["id"] not in before]
    if not fresh:
        raise RuntimeError("新任务没建出来")
    task = fresh[0]
    started = time.monotonic()
    services.task.control(task_id=task["id"], action="开始执行")
    cur = task
    for _ in range(1200):
        cur = next(t for t in services.task.tasks() if t["id"] == task["id"])
        if cur["status"] in ("已完成", "失败", "已取消"):
            break
        time.sleep(0.1)
    elapsed = time.monotonic() - started
    print(f"    · {label}：状态={cur['status']} 耗时={elapsed:.2f}s")
    return elapsed


def main() -> int:
    if not CORE_BIN.exists():
        print(f"缺少核心二进制 {CORE_BIN} —— 先 `go build -o ../.cache/bin/sagept-core ./cmd/sagept-core`")
        return 2

    shutil.rmtree(PROBE_ROOT, ignore_errors=True)
    PROBE_ROOT.mkdir(parents=True, exist_ok=True)
    os.environ["SAGEPT_DATA_ROOT"] = str(PROBE_ROOT)

    from app.infrastructure import bootstrap
    from app.services import services
    from app.core import core_settings

    print(f"沙箱数据目录：{PROBE_ROOT}（不碰使用者的库）")

    # ---- 第一段：默认档（500/s）+ 同进程内改设置 → 都应当"快到量不出来" ----
    proc = start_core()
    try:
        print(bootstrap.connect_backend())
        services.project.create(name="限速验收", description="真机耗时对照")

        fast_a = run_one_scan("① 默认档（出厂 500/s，接了限速但档位很宽）")
        check(f"默认档下扫描快到量不出来（< {FAST_MAX_SECONDS}s）",
              fast_a < FAST_MAX_SECONDS,
              f"耗时={fast_a:.2f}s")

        wrote = services.setting.save_core_setting(core_settings.KEY_RATE_GLOBAL, RATE_SLOW)
        check(f"能把速率改成 {RATE_SLOW} 次/秒（写进核心）", wrote, f"键={core_settings.KEY_RATE_GLOBAL}")

        fast_b = run_one_scan(f"② 同一进程内改成 {RATE_SLOW}/s 之后（**未重启**）")
        check("改完**没有重启**时扫描速度不变 —— 「重启才生效」是真的",
              fast_b < FAST_MAX_SECONDS,
              f"耗时={fast_b:.2f}s（若已变慢，说明生效口径与界面文案不符）")
    finally:
        stop_core(proc)

    # ---- 第二段：重启核心（同一数据目录）→ 同一档位应当真的慢下来 ----
    proc2 = start_core()
    try:
        boot2 = bootstrap.connect_backend()
        print(boot2)
        slow_c = run_one_scan(f"③ 重启核心之后（档位仍是 {RATE_SLOW}/s）")
        check(f"重启后限速**真的生效**（6 端口 / {RATE_SLOW} 每秒 ≈ {SLOW_MIN_SECONDS}s 以上）",
              slow_c >= SLOW_MIN_SECONDS,
              f"耗时={slow_c:.2f}s（不限速时是 <1s 级）")
    finally:
        stop_core(proc2)

    failed = [n for n, ok, _ in _results if not ok]
    print("=" * 70)
    print(f"共 {len(_results)} 项，通过 {len(_results) - len(failed)}，失败 {len(failed)}")
    if failed:
        print("未通过：" + " / ".join(failed))
        return 1
    print("总体：全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
