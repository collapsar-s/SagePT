"""SagePT 全局配置常量。

只放"不会随主题变化"的运行时配置。视觉相关的常量一律放在 app/theme/tokens.py。
"""

from __future__ import annotations

import os
from pathlib import Path

# ---------------------------------------------------------------- 应用信息
APP_NAME = "SagePT"
APP_VERSION = "0.1.0"
ORG_NAME = "SagePT"
ORG_DOMAIN = "sagept.local"

# ---------------------------------------------------------------- 路径
#: 项目根目录（SagePT/）
#: ⚠️ 本文件位于 `app/core/config.py`，比原先的 `app/config.py` 深了一层，
#:    因此向上取三层 —— 改动本文件位置时**必须同步核对这个级数**，
#:    否则 `.cache/` 与 `.config/` 会被写到 `app/` 里（界面上不报错，但位置错了）。
ROOT_DIR: Path = Path(__file__).resolve().parent.parent.parent
#: QSS 图标资源缓存目录（运行时自动生成）
CACHE_DIR: Path = ROOT_DIR / ".cache"
QSS_ASSET_DIR: Path = CACHE_DIR / "qss"

#: 用户偏好目录 / 文件（主题等）。
#: 特意与 data/ 分开 —— 数据管理页的"清空业务库"不应把界面偏好一起清掉。
CONFIG_DIR: Path = ROOT_DIR / ".config"
PREFS_FILE: Path = CONFIG_DIR / "preferences.json"

# ---------------------------------------------------------------- 运行时数据目录
#: Go 核心的数据根目录。**界面只读它，不写它**（§7.1 铁律：单写者）。
#:
#: 里面有两样界面需要的东西：
#:   - `runtime/endpoint.json` —— 核心实际监听的地址（端口可能由系统分配，靠它发现）
#:   - `runtime/ipc_token`     —— 本机内部通道的握手令牌
#:
#: 允许用环境变量 `SAGEPT_DATA_ROOT` 覆盖：开发 / 测试时会指向另一个目录，
#: 免得测试数据混进正在用的库里。
DATA_DIR: Path = Path(os.environ.get("SAGEPT_DATA_ROOT") or (ROOT_DIR / "data")).resolve()

#: 核心进程可执行文件的位置。找不到时界面**不会假装已连接**，而是保持"未连接"状态。
#: 查找顺序见 `app/infrastructure/rpc/core_process.py`；这里给的是环境变量覆盖项。
CORE_BIN_ENV = "SAGEPT_CORE_BIN"

# ---------------------------------------------------------------- 窗口
DEFAULT_WINDOW_SIZE = (1440, 900)
MIN_WINDOW_SIZE = (1180, 720)

# ---------------------------------------------------------------- 侧边栏
SIDEBAR_WIDTH = 224
SIDEBAR_COLLAPSED_WIDTH = 64
TOPBAR_HEIGHT = 58

# ---------------------------------------------------------------- 主题
#: 主题模式："light"（默认）| "dark"
#: 这是**首次启动的默认值**；用户切换后的选择会写入 PREFS_FILE，之后以文件为准。
DEFAULT_THEME_MODE = "light"

#: 可选主题（顺序即界面上的呈现顺序）
THEME_MODES = ("light", "dark")

#: 主题在界面上的显示名
THEME_LABELS = {"light": "浅色", "dark": "深色"}
