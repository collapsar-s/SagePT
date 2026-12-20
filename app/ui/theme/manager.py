"""主题管理器 —— 主题模式的唯一持有者与切换入口。

职责边界：
    - 持有当前主题模式（light / dark），默认 **浅色**
    - 切换时：改令牌 → 重生成 QSS + QPalette → 落盘偏好 → 广播 changed
    - **不负责重建界面**。构造期取色的组件必须由 MainWindow.rebuild_for_theme()
      重建，ThemeManager 只发出信号。

为什么切换后必须重建界面（而不是只换样式表）：
    组件取色分两类 ——
    1. **绘制期取色**：`paintEvent` 里读 `tokens.PALETTE[...]`。
       令牌是就地变更的，这类组件重绘即自动换色，无需处理。
    2. **构造期取色**：`icons.pixmap(name, color)` 生成的像素图、
       `setStyleSheet(f"color: {fg}")` 写死的内联样式、模块级 `_STATUS_ICON_COLOR`
       这类字典。它们的颜色在对象创建那一刻就固化了，改令牌不会有任何效果。
    只重设 QSS 会让界面变成"骨架换了色、内容还是浅色"的混合态 —— 比不换更糟。
"""

from __future__ import annotations

import json

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QGuiApplication, QPalette
from PyQt6.QtWidgets import QApplication

from ...core import config
from . import tokens

__all__ = ["ThemeManager", "manager", "build_app_palette", "apply_native_color_scheme"]


def apply_native_color_scheme(mode: str) -> bool:
    """把主题模式同步给**操作系统原生外观**。

    这一条管的是 QSS 与 QPalette 都碰不到的地方：

    - macOS / Windows 的**窗口标题栏**（含红黄绿按钮、标题文字）
    - 系统级右键菜单、原生文件对话框、输入法候选框
    - 未样式化的原生控件

    Qt 6.5+ 提供 `QStyleHints.setColorScheme()`，在 macOS 上它会设置
    `NSApp.appearance`，从而让标题栏跟随应用主题 —— 否则深色界面配一条
    浅色标题栏，顶部会一直亮着（用户一眼就能看出来）。

    返回是否成功下发（平台不支持时返回 False，不影响主题本身）。
    """
    try:
        hints = QGuiApplication.styleHints()
    except (AttributeError, RuntimeError):  # pragma: no cover - 极端环境
        return False

    setter = getattr(hints, "setColorScheme", None)
    if not callable(setter):  # pragma: no cover - Qt < 6.5
        return False

    scheme = Qt.ColorScheme.Dark if mode == "dark" else Qt.ColorScheme.Light
    try:
        setter(scheme)
    except (RuntimeError, TypeError):  # pragma: no cover
        return False
    return True


def build_app_palette() -> QPalette:
    """由当前令牌构造 QPalette。

    QSS 管不到的边角（原生控件、文本光标、选中高亮、非样式化弹窗）
    依赖 QPalette；Fusion 样式下不设置的话，深色主题里会残留白底。
    """
    p = tokens.PALETTE
    palette = QPalette()

    palette.setColor(QPalette.ColorRole.Window, QColor(p["bg_app"]))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(p["text_primary"]))
    palette.setColor(QPalette.ColorRole.Base, QColor(p["bg_surface"]))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(p["bg_subtle"]))
    palette.setColor(QPalette.ColorRole.Text, QColor(p["text_primary"]))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(p["text_tertiary"]))
    palette.setColor(QPalette.ColorRole.Button, QColor(p["bg_surface"]))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(p["text_primary"]))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(p["danger"]))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(p["primary"]))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(p["primary_fg"]))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(p["tooltip_bg"]))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(p["tooltip_fg"]))
    palette.setColor(QPalette.ColorRole.Link, QColor(p["text_link"]))
    palette.setColor(QPalette.ColorRole.Mid, QColor(p["border"]))
    palette.setColor(QPalette.ColorRole.Dark, QColor(p["border_strong"]))
    palette.setColor(QPalette.ColorRole.Shadow, QColor(0, 0, 0, 120))

    for role in (
        QPalette.ColorRole.Text,
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(
            QPalette.ColorGroup.Disabled, role, QColor(p["text_disabled"])
        )
    return palette


class ThemeManager(QObject):
    """主题模式的唯一真相源。"""

    #: 主题已切换 —— (mode)
    changed = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._app: QApplication | None = None
        self._mode = config.DEFAULT_THEME_MODE

    # -----------------------------------------------------------------
    @property
    def mode(self) -> str:
        return self._mode

    def is_dark(self) -> bool:
        return self._mode == "dark"

    # -----------------------------------------------------------------
    def attach(self, app: QApplication, *, mode: str | None = None) -> str:
        """绑定 QApplication 并首次应用主题。

        mode 为 None 时按「偏好文件 > 默认值」的顺序决定。
        """
        self._app = app
        wanted = mode or self.load_preference() or config.DEFAULT_THEME_MODE
        self._mode = tokens.set_mode(wanted)
        self.apply()
        return self._mode

    def apply(self) -> None:
        """把当前令牌应用到 QApplication（QSS + QPalette + 原生外观）。"""
        if self._app is None:
            return
        # 局部导入避免循环：qss 依赖 assets → icons，而本模块被 theme/__init__ 引用
        from . import icons
        from .qss import build_qss

        # 像素图按颜色缓存；不清掉会同时留着两套主题的位图
        icons.clear_cache()
        # 顺序有讲究：先让系统外观就位，再设 QPalette / QSS。
        # 反过来的话，某些平台会在设 appearance 时重置部分 palette 项。
        apply_native_color_scheme(self._mode)
        self._app.setPalette(build_app_palette())
        self._app.setStyleSheet(build_qss())

    # -----------------------------------------------------------------
    def set_mode(self, mode: str, *, persist: bool = True) -> str:
        """切换主题。返回实际生效的模式。"""
        mode = tokens.set_mode(mode)
        if mode == self._mode and self._app is not None:
            # 值相同也要重新 apply —— 首次调用时 QSS 可能还没设过
            self.apply()
            return mode

        self._mode = mode
        self.apply()
        if persist:
            self.save_preference()
        self.changed.emit(mode)
        return mode

    def toggle(self) -> str:
        """在浅色 / 深色之间切换。"""
        return self.set_mode("dark" if self._mode == "light" else "light")

    # -----------------------------------------------------------------
    # 偏好持久化
    # -----------------------------------------------------------------
    def load_preference(self) -> str | None:
        """读取上次选择的主题；文件不存在或损坏时返回 None（回落默认值）。"""
        try:
            raw = json.loads(config.PREFS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        mode = raw.get("theme")
        return mode if mode in config.THEME_MODES else None

    def save_preference(self) -> bool:
        """写入偏好文件。失败不抛异常 —— 存不下偏好不该让界面崩。"""
        try:
            config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            data: dict[str, object] = {}
            if config.PREFS_FILE.exists():
                try:
                    data = json.loads(config.PREFS_FILE.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    data = {}
            data["theme"] = self._mode
            config.PREFS_FILE.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            return True
        except OSError:
            return False


_instance: ThemeManager | None = None


def manager() -> ThemeManager:
    """取全局主题管理器单例。"""
    global _instance
    if _instance is None:
        _instance = ThemeManager()
    return _instance
