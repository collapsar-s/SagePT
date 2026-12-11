"""SagePT Design System —— 主题、令牌、图标、样式表。

对外只有两个入口：
    - `apply_theme(app)`  启动时应用主题（默认浅色）
    - `theme()`           取主题管理器，用于切换 / 查询当前主题

主题切换的完整链路：
    theme().toggle()
        → tokens.set_mode()          就地变更调色板
        → apply_native_color_scheme() 同步系统原生外观（标题栏 / 原生对话框）
        → QSS + QPalette 重设         绘制期取色的组件自动生效
        → ThemeManager.changed        广播
        → MainWindow.rebuild_for_theme()   构造期取色的组件靠重建换色
"""

from __future__ import annotations

from PyQt6.QtWidgets import QApplication

from . import assets, effects, icons, tokens
from .manager import (
    ThemeManager,
    apply_native_color_scheme,
    build_app_palette,
)
# 注意：这里**不要**把 `manager` 这个名字导进来 ——
# 它是 manager.py 里的一个函数，会覆盖掉包属性 `app.theme.manager`（子模块本身），
# 导致 `import app.theme.manager` / `from app.theme import manager` 拿到函数而不是模块。
# 别名成 `_manager` 只在本模块内部用。
from .manager import manager as _manager
from .qss import build_qss

__all__ = [
    "assets",
    "effects",
    "icons",
    "tokens",
    "build_qss",
    "apply_theme",
    "theme",
    "ThemeManager",
    "build_app_palette",
    "apply_native_color_scheme",
]


def apply_theme(app: QApplication, *, mode: str | None = None) -> str:
    """把 Design System 应用到整个应用（字体 + QPalette + 全局 QSS）。

    mode 为 None 时按「偏好文件 > config.DEFAULT_THEME_MODE」决定。
    返回实际生效的主题模式。
    """
    # 提前解析可用字体族，避免 QSS 里声明的字体在部分环境回退失败
    tokens.font_family()
    return _manager().attach(app, mode=mode)


def theme() -> ThemeManager:
    """取全局主题管理器。"""
    return _manager()
