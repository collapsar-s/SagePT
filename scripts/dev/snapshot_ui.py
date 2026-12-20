# -*- coding: utf-8 -*-
"""界面「零变化」对照脚本 —— 收口改造的行为基线。

## 为什么需要它

本轮"把页面各自伸手拿数据收口到统一总台"的唯一目标是 **界面一点没变**。
但界面上本来就没有数据（后端未接入），所以"改前"与"改后"在肉眼、
甚至在现有验收脚本里都**无法区分** —— 两者都是空表、都是"功能未完成开发"。

本脚本用两种手段把它变成可证伪的：

| 手段 | 抓什么 | 抓不到什么 |
|---|---|---|
| ① 逐页截图 | 布局、间距、颜色、控件增减等一切可见差异 | 把 A 数据接成 B 数据（两者都返回空时画面相同） |
| ② 调用轨迹 | 每页实际向数据源要了哪些数据、各要了几次 | 数据内容本身的正确性（那要等后端接入） |

**②比①更关键**：如果某处把"资产列表"接成了"资产所属项目"，两边现在
都返回空列表，截图一模一样，但调用轨迹会立刻暴露。

## 用法（在 SagePT/ 下执行）

    # 改动前：记录基线
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/snapshot_ui.py record

    # 改动后：与基线比对（不一致时以非零码退出）
    QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/snapshot_ui.py compare

基线落在 `.cache/ui_snapshot/`（本地态、不入库、可随时重录）。
**重录不会删掉上一版** —— 旧的那份会被移进 `.cache/ui_snapshot/previous/`，
录错了可以整份退回去。`compare` 只认 `ui_snapshot/` 根下的文件，不受影响。
"""
from __future__ import annotations

import collections
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import app.infrastructure.providers as providers  # noqa: E402
from app.core import config  # noqa: E402
from app.core import prefs  # noqa: E402
from app.ui.navigation import page_keys  # noqa: E402
from app.ui.pages.registry import PLATFORM_PAGES  # noqa: E402
from app.ui.shell import MainWindow  # noqa: E402
from app.ui.theme import apply_theme, theme  # noqa: E402
from app.services.workspace import (  # noqa: E402
    WorkspaceState,
    _WindowGeneration,
)
from app.infrastructure.rpc.scope import RpcScope  # noqa: E402


#: 界面偏好文件（`.config/preferences.json`）的原文 —— 见 `_backup_prefs()`。
_PREFS_RAW = None


def _backup_prefs() -> None:
    """抄一份界面偏好原文（收尾写回）。"""
    global _PREFS_RAW
    try:
        _PREFS_RAW = config.PREFS_FILE.read_text(encoding="utf-8")
    except OSError:
        _PREFS_RAW = None


def _restore_prefs() -> None:
    """把界面偏好写回原文。

    ⚠️ **本脚本为什么也要管它**：逐页截图必然要切遍所有页面，而
    `MainWindow._on_page_changed` 每次切页都会记一次 `last_page`
    （供「启动时打开 = 上次停留的页面」）。偏好文件**不随沙箱走**，
    不还原就会改到使用者真实的偏好 —— 与 `audit_ui` 的 ⑱ 是同一条纪律：
    **跑一次验收不许改变使用者的偏好**（2026-09-20 已因同类问题修过一次）。
    """
    if _PREFS_RAW is None:
        return
    try:
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config.PREFS_FILE.write_text(_PREFS_RAW, encoding="utf-8")
    except OSError:
        pass
    prefs.refresh()

SNAP_DIR = config.CACHE_DIR / "ui_snapshot"
TRACE_FILE = SNAP_DIR / "trace.json"
WINDOW_SIZE = (1440, 856)

#: 每页进入后等多少轮事件循环。取固定值 —— 事件轮数不同会让布局
#: 处于不同阶段，截图与轨迹都会产生假差异。
SETTLE = 10


class TraceProxy:
    """包在数据源外面，记录每次被调用的方法名与次数。

    为什么不去 monkeypatch 页面里的 `get_provider` 名字：页面用的是
    `from ... import get_provider`，导入那一刻就握住了函数对象，
    改模块属性影响不到它们。而 `get_provider()` 每次返回的都是模块级
    的那个 `_provider` —— **换掉它就等于换掉了所有页面拿到的东西**，
    一处生效，无需碰 49 个文件。
    """

    def __init__(self, inner):
        self._inner = inner
        self.calls: collections.Counter = collections.Counter()

    def reset(self) -> None:
        self.calls.clear()

    def snapshot(self) -> dict[str, int]:
        return dict(sorted(self.calls.items()))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        target = getattr(self._inner, name)

        def _logged(*args, **kwargs):
            self.calls[name] += 1
            return target(*args, **kwargs)

        return _logged


def _image_diff(a, b) -> float:
    """两张图逐像素比对，返回差异像素占比（隔 2 像素采样，与验收脚本口径一致）。"""
    if a.size() != b.size():
        return 1.0
    diff = total = 0
    for y in range(0, a.height(), 2):
        for x in range(0, a.width(), 2):
            total += 1
            if a.pixelColor(x, y) != b.pixelColor(x, y):
                diff += 1
    return diff / max(1, total)


def _activate_test_workspace(window: MainWindow) -> None:
    """Offline UI-only scope so business page screenshots remain measurable.

    It does not bypass core enforcement: no RPC is sent (the provider remains
    the offline empty provider) and normal P2 route/scope tests use a real core.
    """

    class _NoopClient:
        def close(self):
            pass

    scope = RpcScope("snapshot-scope", window.workspace.window_id, "snapshot-project", 1)
    window.workspace._state = WorkspaceState.OPEN  # noqa: SLF001
    window.workspace._generation = 1  # noqa: SLF001
    window.workspace._project_id = "snapshot-project"  # noqa: SLF001
    window.workspace._project_name = "快照项目"  # noqa: SLF001
    window.workspace._scope_id = "snapshot-scope"  # noqa: SLF001
    window.workspace._active = _WindowGeneration(  # noqa: SLF001
        generation=1,
        scope=scope,
        core_client=_NoopClient(),
        rpc_client=None,
        provider=None,
        commands=None,
        project_name="快照项目",
        expires_at=None,
    )
    window._apply_workspace_chrome()  # noqa: SLF001


def measure() -> tuple[dict[str, dict[str, int]], dict[str, object], dict[str, int]]:
    """走一遍全部页面，产出 (调用轨迹, 页面截图, 汇总数字)。

    **每页用一个全新的窗口量**，而不是复用同一个窗口逐页切过去。
    原因：相当一部分页面只在 `__init__` 里取一次数，之后进入不再取。
    复用窗口时，第二次进入这些页面的轨迹是空的 —— 等于没量到东西
    （首次实现即踩到此坑：仪表盘那一页轨迹为 0 项）。
    新建窗口能保证每一页都是"首次构造"，取数动作必然被记下来。
    """
    app = QApplication.instance() or QApplication([])
    from app.ui.shell.workspace_context import install_workspace_event_context
    install_workspace_event_context(app)
    app.setStyle("Fusion")
    apply_theme(app)

    # 固定为浅色基准。主题是持久化偏好，若上次退出是深色，
    # 不强制回来的话截图基准会整体变色（验收脚本踩过同样的坑）。
    theme().set_mode("light", persist=False)

    # 必须在建窗口之前装 —— 部分页面在 __init__ 里就把数据源握住了。
    # `_provider` 是懒初始化的（首次 get_provider() 才建出来），
    # 所以要先主动取一次，否则拿到的还是 None。
    providers.get_provider()
    proxy = TraceProxy(providers._provider)  # noqa: SLF001
    providers._provider = proxy  # noqa: SLF001

    traces: dict[str, dict[str, int]] = {}
    images: dict[str, object] = {}

    for key in ["__startup__", *page_keys()]:
        proxy.reset()
        window = MainWindow()
        window.resize(*WINDOW_SIZE)
        window.show()
        for _ in range(SETTLE):
            app.processEvents()

        # 启动轨迹 = 窗口构造期发生的一切（P2 改为项目入口 + 平台目录）。
        # 业务页在离线夹具中获得窗口级测试作用域后构造并导航；平台页保持
        # 未打开项目状态，截图同时覆盖项目入口与平台边界。
        if key != "__startup__":
            proxy.reset()
            if key not in PLATFORM_PAGES:
                _activate_test_workspace(window)
            window.navigate(key)
            for _ in range(SETTLE):
                app.processEvents()

        traces[key] = proxy.snapshot()
        images[key] = window.grab().toImage()

        window.setParent(None)
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for _ in range(4):
            app.processEvents()

    summary = {"pages": len(page_keys()), "window": list(WINDOW_SIZE)}
    return traces, images, summary


def do_record() -> int:
    traces, images, summary = measure()
    SNAP_DIR.mkdir(parents=True, exist_ok=True)

    # 重录前先把上一版基线**移**到 previous/（同名覆盖，不做删除）。
    #
    # 为什么不是就地 unlink()：重录是"整份判据换掉"的动作，万一录错了、
    # 或中途被打断，必须还能整份退回去。2026-09-19 就真踩到过 ——
    # 就地删除被环境的"批量删除保护"拦在半路，留下**残缺的基线**
    # （截图少几张、trace.json 还是旧的），compare 会报一堆假差异，
    # 而且已经删掉的那几张无从还原（那次靠事先打的 tar 包才救回来）。
    previous = SNAP_DIR / "previous"
    # ⚠️ 先判存在再 mkdir，不要只写 `mkdir(exist_ok=True)`：沙箱给路径操作套了代理，
    # 对**已存在的目录**调 mkdir 会被直接拒（`PermissionError: EEXIST`，
    # 2026-09-20 实测 —— 第二次重录基线就卡在这里）。判断一次就绕开了。
    if not previous.exists():
        previous.mkdir(parents=True)
    for stale in [*SNAP_DIR.glob("*.png"), TRACE_FILE]:
        if stale.exists():
            stale.replace(previous / stale.name)

    for name, image in images.items():
        image.save(str(SNAP_DIR / f"{name}.png"))

    TRACE_FILE.write_text(
        json.dumps({"summary": summary, "traces": traces}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("=" * 78)
    print("已记录基线")
    print("=" * 78)
    print(f"页面截图 {len(images)} 张 + 启动轨迹 1 条 → {SNAP_DIR}")
    print(f"调用轨迹总条目 {sum(len(v) for v in traces.values())} 项")
    print(f"上一版基线已移到 {previous}（整份可退回，不是删除）")
    print()
    print("【启动轨迹】（侧边栏 / 顶部栏 / P2 项目入口首屏）")
    for name, count in traces["__startup__"].items():
        print(f"    {name:<28} ×{count}")
    print()
    print("【各页取数动作数】")
    for key in page_keys():
        n = sum(traces[key].values())
        kinds = len(traces[key])
        print(f"    {key:<20} {n:>2} 次 / {kinds:>2} 种")
    return 0


def do_compare() -> int:
    if not TRACE_FILE.exists():
        print("没有基线。请先跑：snapshot_ui.py record")
        return 2

    base = json.loads(TRACE_FILE.read_text(encoding="utf-8"))
    traces, images, _summary = measure()

    problems: list[str] = []

    # ---- ① 调用轨迹 ----
    trace_bad = []
    for name, want in base["traces"].items():
        got = traces.get(name, {})
        if want != got:
            only_want = {k: v for k, v in want.items() if got.get(k) != v}
            only_got = {k: v for k, v in got.items() if want.get(k) != v}
            trace_bad.append(
                f"{name}: 应有 {only_want or '—'} / 实际 {only_got or '—'}"
            )
    if trace_bad:
        problems.append("调用轨迹不一致")

    # ---- ② 逐页截图 ----
    pixel_bad = []
    worst = (0.0, "-")
    for key in page_keys():
        path = SNAP_DIR / f"{key}.png"
        if not path.exists():
            pixel_bad.append(f"{key}: 缺少基线截图")
            continue
        from PyQt6.QtGui import QImage

        before = QImage(str(path))
        ratio = _image_diff(before, images[key])
        if ratio > worst[0]:
            worst = (ratio, key)
        if ratio > 0.0005:
            pixel_bad.append(f"{key}={ratio * 100:.3f}%")
    if pixel_bad:
        problems.append("页面像素不一致")

    # ---- 输出 ----
    print()
    print("=" * 78)
    print("界面「零变化」对照结果")
    print("=" * 78)
    trace_note = ("；".join(trace_bad) if trace_bad
                  else f"共 {len(base['traces'])} 组轨迹逐项相同")
    pixel_note = ("；".join(pixel_bad) if pixel_bad
                  else f"{len(images)} 个页面；最大差异 {worst[1]} {worst[0] * 100:.4f}%")

    print(f"{'检查项':<34}{'结果':<10}说明")
    print("-" * 78)
    print(f"{'① 调用轨迹与基线一致':<34}"
          f"{'✅ 通过' if not trace_bad else '❌ 不一致':<10}{trace_note}")
    print(f"{'② 页面截图与基线一致':<34}"
          f"{'✅ 通过' if not pixel_bad else '❌ 不一致':<10}{pixel_note}")
    print("=" * 78)
    print("总体：", "界面一点没变 ✅" if not problems else "存在差异 ❌ " + "、".join(problems))
    return 0 if not problems else 1


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode in ("record", "compare"):
        # 收口在这里做，两种模式都覆盖到；`finally` 保证异常退出也还原。
        _backup_prefs()
        try:
            return do_record() if mode == "record" else do_compare()
        finally:
            _restore_prefs()
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
