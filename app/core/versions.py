"""本机真实版本号的**唯一出处**（★ 2026-10-15「关于页版本表接真」批）。

## 为什么要有这个文件

「关于」页的版本表原先是一串**写死的字符串** —— `v0.9.0` / `ChromaDB 0.5.5` /
`Qt 6.8`，与这台机器上真正在跑的东西没有关系。2026-10-15 体检实测：

    · 核心实际是 `0.1.0-phase0`（**侧栏就写着它**），而关于页写 `v0.9.0` ——
      同一屏两个版本号；
    · `app/core/config.py::APP_VERSION` 是 `0.1.0`，关于页写 `v0.9.0（Stage 10）`；
    · ChromaDB 实际 **1.5.9**、写 `0.5.5`；SQLite 实际 **3.53.1**、写 `3.45.1`；
      Qt 实际 **6.11**、写 `6.8`；
    · 还列了 `sentence-transformers`（**根本没装、也不在 `requirements.txt` 里**）。

一页给交付 / 合规看的表写着假数字，比"这一格空着"更糟：它让人以为核实过了。
所以版本号**一律现读**，读不到就**如实说**，绝不写死。

## 三条边界

1. **只读本机已安装的东西** —— 不联网、不问后端。所以核心没连上时，
   本模块照样给得出 PyQt6 / SQLite / ChromaDB 的真实版本。
   （**核心自己的版本**不在这里：它必须问核心，落点在 `spec_provider.about_versions()`。）
2. **不做第二份定义** —— 客户端版本取自 `config.APP_VERSION`，
   不在这里另写一个字面量。
3. **不猜** —— 装不上 / 读不到就回空串，由调用方决定显示什么（本项目口径：
   查不到显示「—」，不显示 0）。

⚠️ 本模块**不 import `infrastructure/`** —— 依赖方向只能是 infrastructure → core，
反向会成环（`providers` 层已经 import 本模块）。
"""

from __future__ import annotations

import importlib.metadata as _md

from . import config

# ---------------------------------------------------------------------------
# 版本来源代号（`specs/settings.py` 用它声明"这一行的版本从哪来"）
# ---------------------------------------------------------------------------

SOURCE_APP = "app"                  # 客户端自身（config.APP_VERSION）
SOURCE_CORE = "core"                # Go 核心 —— **由 spec_provider 处理**（要问后端）
SOURCE_PYQT = "pyqt"                # PyQt6 绑定版本
SOURCE_QT = "qt"                    # Qt 运行期版本（与绑定**不是一回事**）
SOURCE_PYQT_QT = "pyqt_qt"          # 上面两者合并显示（「关于」页那一行用）
SOURCE_SQLITE = "sqlite"
SOURCE_CHROMADB = "chromadb"
SOURCE_ONNXRUNTIME = "onnxruntime"
SOURCE_NUMPY = "numpy"
SOURCE_HF_HUB = "huggingface-hub"
SOURCE_GRPCIO = "grpcio"
SOURCE_HTTPX = "httpx"              # ⚠️ Python 库 httpx（不是 ProjectDiscovery 那个同名工具）
SOURCE_MARKDOWN_IT = "markdown-it-py"

#: **不随本机变化**的两种"没有版本号"——它们不是"读不到"，而是"本来就没有"，
#: 所以**不能**显示成 `—`（那会被读成"查不到 / 坏了"）。两者含义不同，必须分开：
#:
#: · `随客户端`   —— 与客户端同一仓库、同一份发布，**没有独立的版本号**。
#:   （原先写 `v0.9.0` 是**编的**：`ai/` 下根本没有 `__version__`。）
#: · `随本机安装` —— 外挂工具（nmap / nuclei / …）由**使用者自己装**，
#:   平台量不到、也不该替它报一个版本。
FOLLOWS_CLIENT = "随客户端"
INSTALLED_LOCALLY = "随本机安装"

#: **读不到**时显示什么 —— 全平台口径：查不到显示「—」，不显示 0。
#: ⚠️ 与上面两个"本来就没有版本号"的说法**必须分开**：`—` 的意思是
#: "本该有、但这台机器上读不出来"（处置动作完全不同）。
#: ⚠️ 这里自留一份而不 import `api_provider.NOT_AVAILABLE`：**依赖方向**
#: （providers 层已经 import 本模块，反向 import 会成环）。两者同值同口径。
NO_VERSION = "—"

#: 本模块能解析的**本地**来源（不含 `SOURCE_CORE` —— 它要问后端）。
_LOCAL_SOURCES: frozenset[str] = frozenset({
    SOURCE_APP, SOURCE_PYQT, SOURCE_QT, SOURCE_PYQT_QT, SOURCE_SQLITE,
    SOURCE_CHROMADB, SOURCE_ONNXRUNTIME, SOURCE_NUMPY, SOURCE_HF_HUB,
    SOURCE_GRPCIO, SOURCE_HTTPX, SOURCE_MARKDOWN_IT,
})


def _dist(name: str) -> str:
    """已安装 Python 分发包的版本；没装 / 读不到回空串。

    ⚠️ 宽捕获是**有意**的：`importlib.metadata` 在"包装了但元数据坏掉"时会抛
    `PackageNotFoundError` 以外的异常。版本号读不出来**不该**让整页崩 ——
    这一页的价值是"如实"，不是"必须有数"。
    """
    try:
        return str(_md.version(name))
    except Exception:  # noqa: BLE001 - 见 docstring
        return ""


def _pyqt_binding() -> str:
    """PyQt6 **绑定**版本（来自 PyQt6 分发包）。"""
    return _dist("PyQt6")


def _qt_runtime() -> str:
    """**Qt 运行期**版本 —— 实际加载的那套 Qt 库，与绑定版本不是一回事。

    ⚠️ 用 `qVersion()`（运行期）而不是 `QT_VERSION_STR`（编译期）：
    前者才是"这台机器此刻真的在用哪套 Qt"。
    """
    try:
        from PyQt6.QtCore import qVersion  # noqa: PLC0415 - 延迟导入：无 Qt 环境下 import 本模块不该炸
        return str(qVersion() or "")
    except Exception:  # noqa: BLE001
        return ""


def _pyqt_qt() -> str:
    """`PyQt6 绑定 / Qt 运行期` 合并显示。

    两者相等时只显示一个 —— 显示 `6.11.0 / 6.11.0` 会让人以为是拼错了。
    """
    binding = _pyqt_binding()
    runtime = _qt_runtime()
    if binding and runtime and binding != runtime:
        return f"{binding} / {runtime}"
    return binding or runtime


def resolve(source: str) -> str:
    """本机真实版本；`""` = **读不到**（调用方据此显示「—」）。

    ⚠️ `SOURCE_CORE` **不在这里**：核心版本必须问核心（`HealthCheck.version`），
    落点在 `spec_provider.about_versions()`。传进来一律回空串 ——
    **不静默回落**成某个看着像真的数。
    """
    if source == SOURCE_APP:
        return str(config.APP_VERSION or "")
    if source == SOURCE_PYQT:
        return _pyqt_binding()
    if source == SOURCE_QT:
        return _qt_runtime()
    if source == SOURCE_PYQT_QT:
        return _pyqt_qt()
    if source == SOURCE_SQLITE:
        try:
            import sqlite3  # noqa: PLC0415
            return str(sqlite3.sqlite_version or "")
        except Exception:  # noqa: BLE001
            return ""
    if source == SOURCE_CHROMADB:
        return _dist("chromadb")
    if source == SOURCE_ONNXRUNTIME:
        return _dist("onnxruntime")
    if source == SOURCE_NUMPY:
        return _dist("numpy")
    if source == SOURCE_HF_HUB:
        return _dist("huggingface-hub")
    if source == SOURCE_GRPCIO:
        return _dist("grpcio")
    if source == SOURCE_HTTPX:
        return _dist("httpx")
    if source == SOURCE_MARKDOWN_IT:
        return _dist("markdown-it-py")
    return ""


def is_local(source: str) -> bool:
    """这个来源能不能在本机解析（`SOURCE_CORE` 不能）。"""
    return source in _LOCAL_SOURCES
