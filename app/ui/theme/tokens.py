"""SagePT Design Tokens —— 全平台唯一的视觉真相源。

任何页面 / 组件都不允许自行硬编码颜色、圆角、间距。
所有 QSS 与自绘代码都必须从这里取值。

两套主题：
    - **浅色（默认）** —— 参考设计图基准：白色主背景 + 浅灰 + 浅蓝强调
    - **深色** —— 与浅色**同构**，只换值；深灰底 + 同色系提亮强调色

三条硬约束（tools/audit_ui.py 有对应断言）：

1. 两套调色板的 **key 必须完全一致** —— 否则切到深色时某个 token 会静默取到
   浅色值，表现为界面上孤零零一块亮色。
2. `PALETTE` / `SEVERITY` / `STATUS_TONES` / `CHART_SERIES` / `SHADOW`
   一律 **就地变更**（clear + update），**不要重新赋值**。
   原因：自绘组件在 `paintEvent` 里读 `tokens.PALETTE[...]`，
   就地变更能让它们在重绘时自动拿到新值，无需订阅任何信号。
3. 主题切换后，**构造期取色**的组件（图标像素图、内联样式表）必须重建 ——
   这由 `MainWindow.rebuild_for_theme()` 负责，见 app/shell/main_window.py。
"""

from __future__ import annotations

from PyQt6.QtGui import QColor, QFont, QFontDatabase

# =====================================================================
# 1. 调色板（双主题）
# =====================================================================

#: 浅色主题 —— 参考设计图基准
_LIGHT_PALETTE: dict[str, str] = {
    # ---- 品牌主色（浅蓝）----
    "primary": "#2E7CF6",
    "primary_hover": "#1E6BE8",
    "primary_active": "#1A5FD0",
    "primary_soft": "#EAF2FE",
    "primary_soft_hover": "#F3F8FF",
    "primary_border": "#BFD8FD",
    "primary_fg": "#FFFFFF",
    # ---- 背景 ----
    "bg_app": "#F5F7FB",       # ContentArea 底色
    "bg_surface": "#FFFFFF",   # 卡片 / Sidebar / TopBar
    "bg_subtle": "#F7F9FC",    # 表头 / 次级面板
    "bg_muted": "#EEF2F8",     # 输入框 / 未激活 Tab
    "bg_muted_hover": "#E6ECF5",
    "bg_hover": "#F2F5FA",     # hover 态
    "bg_overlay": "rgba(15, 23, 42, 0.32)",
    # ---- 描边 ----
    "border": "#E6EAF2",          # 卡片 / 分隔线
    "border_strong": "#D2DAE7",   # 次级按钮
    "border_input": "#BAC5D6",    # 表单控件（对白底约 1.76:1，1x 下可辨识）
    "divider": "#EEF1F6",
    # ---- 文字 ----
    "text_primary": "#1B2437",
    "text_secondary": "#5A6478",
    "text_tertiary": "#8A93A6",
    "text_disabled": "#B4BBC8",
    "text_inverse": "#FFFFFF",   # 落在主色实底上的文字，两套主题都用白色
    "text_link": "#2E7CF6",
    # ---- 状态色 ----
    "success": "#12A67A",
    "success_soft": "#E6F7F1",
    "success_border": "#BFE8D9",
    "warning": "#E8890C",
    "warning_soft": "#FEF4E6",
    "danger": "#E5484D",
    "danger_hover": "#D93F44",
    "danger_soft": "#FDECEC",
    "danger_border": "#F6C9CB",
    "info": "#2E7CF6",
    "info_soft": "#EAF2FE",
    "neutral": "#8A93A6",
    "neutral_soft": "#F0F2F6",
    # ---- 扩展色（图表 / 标签）----
    "purple": "#6C5CE7",
    "purple_soft": "#EEECFD",
    "teal": "#14B8A6",
    "teal_soft": "#E4F7F5",
    "cyan": "#0EA5E9",
    "cyan_soft": "#E4F4FD",
    "pink": "#EC4899",
    "pink_soft": "#FDECF4",
    "indigo": "#5B6BF0",
    "indigo_soft": "#ECEEFE",
    # ---- 部件专用 ----
    "shadow": "rgba(15, 23, 42, 0.06)",
    "tooltip_bg": "#1B2437",
    "tooltip_fg": "#FFFFFF",
    "scrollbar": "#D3DAE6",
    "scrollbar_hover": "#B9C2D2",
    "switch_knob": "#FFFFFF",
    "code_inline_bg": "#F0F3F9",
    # 对话里的代码围栏固定使用深色证据面板，与正文浅底形成层级
    "code_panel_bg": "#101827",
    "code_panel_header": "#151F2F",
    "code_panel_border": "#243249",
    "code_panel_fg": "#E5EDF7",
    "code_panel_muted": "#93A4BC",
    "segment_active_bg": "#FFFFFF",
    "chart_grid": "#E6EAF2",
    "chart_marker": "#FFFFFF",
    "canvas_dot": "#CBD4E2",
}

#: 深色主题 —— 与浅色同构，只换值
_DARK_PALETTE: dict[str, str] = {
    # ---- 品牌主色（深底上提亮，保证对 bg_surface 仍有足够对比度）----
    "primary": "#4C8DF8",
    "primary_hover": "#6099F9",
    "primary_active": "#3C7AE8",
    "primary_soft": "#17263C",
    "primary_soft_hover": "#1C2E48",
    "primary_border": "#2C4A78",
    "primary_fg": "#FFFFFF",
    # ---- 背景 ----
    "bg_app": "#0E1319",
    "bg_surface": "#161C25",
    "bg_subtle": "#1B222C",
    "bg_muted": "#222A36",
    "bg_muted_hover": "#2A3340",
    "bg_hover": "#1E2631",
    "bg_overlay": "rgba(0, 0, 0, 0.58)",
    # ---- 描边 ----
    "border": "#242D39",
    "border_strong": "#313B49",
    "border_input": "#414D5E",
    "divider": "#1F2733",
    # ---- 文字 ----
    "text_primary": "#E4E9F2",
    "text_secondary": "#A6B0C0",
    "text_tertiary": "#7C8798",
    "text_disabled": "#59616F",
    "text_inverse": "#FFFFFF",
    "text_link": "#4C8DF8",
    # ---- 状态色 ----
    "success": "#2FBF8F",
    "success_soft": "#102A22",
    "success_border": "#1F4A3C",
    "warning": "#E9A23B",
    "warning_soft": "#2C2312",
    "danger": "#F0666B",
    "danger_hover": "#F5797D",
    "danger_soft": "#33191B",
    "danger_border": "#4E2729",
    "info": "#4C8DF8",
    "info_soft": "#17263C",
    "neutral": "#A6B0C0",
    "neutral_soft": "#232B36",
    # ---- 扩展色（深底上整体提亮）----
    "purple": "#8B7BF0",
    "purple_soft": "#241F3D",
    "teal": "#2BBFAD",
    "teal_soft": "#102A28",
    "cyan": "#38B6F0",
    "cyan_soft": "#12283A",
    "pink": "#F0609E",
    "pink_soft": "#331B29",
    "indigo": "#7C89F5",
    "indigo_soft": "#1E2240",
    # ---- 部件专用 ----
    "shadow": "rgba(0, 0, 0, 0.55)",
    "tooltip_bg": "#2A3340",
    "tooltip_fg": "#E4E9F2",
    "scrollbar": "#333D4B",
    "scrollbar_hover": "#465162",
    "switch_knob": "#FFFFFF",
    "code_inline_bg": "#222A36",
    "code_panel_bg": "#0B111B",
    "code_panel_header": "#101827",
    "code_panel_border": "#273449",
    "code_panel_fg": "#E8EEF7",
    "code_panel_muted": "#96A7BE",
    # 深色下"选中段"要比轨道更亮（浅色下是更白），方向相反不能共用一个值
    "segment_active_bg": "#39434F",
    "chart_grid": "#232C38",
    "chart_marker": "#161C25",
    "canvas_dot": "#2A3340",
}

_PALETTES: dict[str, dict[str, str]] = {"light": _LIGHT_PALETTE, "dark": _DARK_PALETTE}

#: 当前主题模式（"light" | "dark"）。默认浅色。
MODE: str = "light"

#: 当前生效的调色板。**就地变更，不要重新赋值**（见文件头约束 2）。
PALETTE: dict[str, str] = dict(_LIGHT_PALETTE)

#: **打印 / 导出物专用**的浅色快照（与主题无关）。
#: 导出的 HTML 报告要落在白纸上 —— 若读当前 `PALETTE`，深色主题下会产出
#: 深底浅字的报告，打印出来不可读。所以这类"离开界面的输出物"固定用浅色。
LIGHT_PALETTE: dict[str, str] = dict(_LIGHT_PALETTE)


def c_light(key: str) -> str:
    """按 token 名取**浅色快照**的色值（给导出物 / 打印件用，见 `LIGHT_PALETTE`）。"""
    return LIGHT_PALETTE[key]


def is_dark() -> bool:
    """当前是否深色主题。"""
    return MODE == "dark"


def palette_keys() -> set[str]:
    """两套调色板 key 的并集（供一致性校验）。"""
    keys: set[str] = set()
    for palette in _PALETTES.values():
        keys |= set(palette)
    return keys


def c(key: str) -> str:
    """按 token 名取色值字符串。"""
    return PALETTE[key]


def qc(key: str, alpha: int | None = None) -> QColor:
    """按 token 名取 QColor（可选 alpha 0-255）。"""
    color = QColor(PALETTE[key])
    if alpha is not None:
        color.setAlpha(alpha)
    return color


# =====================================================================
# 2. 语义色板（同样双主题）
# =====================================================================

#: 漏洞严重程度 → (前景色, 柔和背景色)
_SEVERITY: dict[str, dict[str, tuple[str, str]]] = {
    "light": {
        "critical": ("#E5484D", "#FDECEC"),   # 严重
        "high": ("#F2700C", "#FEF1E6"),       # 高危
        "medium": ("#E8A400", "#FEF7E0"),     # 中危
        "low": ("#2E7CF6", "#EAF2FE"),        # 低危
        "info": ("#8A93A6", "#F0F2F6"),       # 信息
    },
    "dark": {
        "critical": ("#F0666B", "#33191B"),
        "high": ("#F58A3D", "#2E2113"),
        "medium": ("#E9B84B", "#2C2612"),
        "low": ("#4C8DF8", "#17263C"),
        "info": ("#A6B0C0", "#232B36"),
    },
}

#: 通用状态语义 → (前景色, 柔和背景色)
_STATUS_TONES: dict[str, dict[str, tuple[str, str]]] = {
    "light": {
        "primary": ("#2E7CF6", "#EAF2FE"),
        "success": ("#12A67A", "#E6F7F1"),
        "warning": ("#E8890C", "#FEF4E6"),
        "danger": ("#E5484D", "#FDECEC"),
        "info": ("#2E7CF6", "#EAF2FE"),
        "neutral": ("#5A6478", "#F0F2F6"),
        "purple": ("#6C5CE7", "#EEECFD"),
        "teal": ("#14B8A6", "#E4F7F5"),
        "cyan": ("#0EA5E9", "#E4F4FD"),
        "pink": ("#EC4899", "#FDECF4"),
        "indigo": ("#5B6BF0", "#ECEEFE"),
    },
    "dark": {
        "primary": ("#4C8DF8", "#17263C"),
        "success": ("#2FBF8F", "#102A22"),
        "warning": ("#E9A23B", "#2C2312"),
        "danger": ("#F0666B", "#33191B"),
        "info": ("#4C8DF8", "#17263C"),
        "neutral": ("#A6B0C0", "#232B36"),
        "purple": ("#8B7BF0", "#241F3D"),
        "teal": ("#2BBFAD", "#102A28"),
        "cyan": ("#38B6F0", "#12283A"),
        "pink": ("#F0609E", "#331B29"),
        "indigo": ("#7C89F5", "#1E2240"),
    },
}

#: 图表调色序列（深色下整体提亮，避免在深底上发闷）
_CHART_SERIES: dict[str, tuple[str, ...]] = {
    "light": (
        "#2E7CF6",  # blue
        "#6C5CE7",  # purple
        "#14B8A6",  # teal
        "#F2700C",  # orange
        "#EC4899",  # pink
        "#0EA5E9",  # cyan
    ),
    "dark": (
        "#4C8DF8",
        "#8B7BF0",
        "#2BBFAD",
        "#F58A3D",
        "#F0609E",
        "#38B6F0",
    ),
}

#: 当前生效的语义色板（就地变更）
SEVERITY: dict[str, tuple[str, str]] = dict(_SEVERITY["light"])
STATUS_TONES: dict[str, tuple[str, str]] = dict(_STATUS_TONES["light"])
#: 注意：是 list 不是 tuple —— 需要在切换主题时就地变更
CHART_SERIES: list[str] = list(_CHART_SERIES["light"])


def tone(name: str) -> tuple[str, str]:
    """取语义色 (fg, soft_bg)。未知名称回落到 neutral。"""
    return STATUS_TONES.get(name, STATUS_TONES["neutral"])


def set_mode(mode: str) -> str:
    """切换主题调色板（就地变更，见文件头约束 2）。返回实际生效的模式。"""
    global MODE
    if mode not in _PALETTES:
        mode = "light"
    MODE = mode

    PALETTE.clear()
    PALETTE.update(_PALETTES[mode])

    SEVERITY.clear()
    SEVERITY.update(_SEVERITY[mode])

    STATUS_TONES.clear()
    STATUS_TONES.update(_STATUS_TONES[mode])

    CHART_SERIES.clear()
    CHART_SERIES.extend(_CHART_SERIES[mode])

    SHADOW.clear()
    SHADOW.update(_SHADOW[mode])
    return MODE


# =====================================================================
# 3. 尺寸
# =====================================================================

#: 间距刻度（4 的倍数）
SPACE: dict[str, int] = {
    "xxs": 2,
    "xs": 4,
    "sm": 8,
    "md": 12,
    "lg": 16,
    "xl": 20,
    "2xl": 24,
    "3xl": 32,
    "4xl": 40,
}

#: 圆角
RADIUS: dict[str, int] = {
    "xs": 3,
    "sm": 4,
    "md": 6,
    "lg": 8,
    "xl": 10,
    "2xl": 12,
    "pill": 999,
}

#: 控件高度
CONTROL: dict[str, int] = {
    "input": 32,
    "button": 32,
    "button_sm": 26,
    "tab": 30,
    "nav_item": 34,
    "table_header": 38,
    "table_row": 44,
    "badge": 20,
}

#: 阴影参数（QGraphicsDropShadowEffect）—— name: (blur, dx, dy, alpha)
#: 深色下阴影要更重，否则卡片与背景分不开（浅色阴影在深底上几乎不可见）
_SHADOW: dict[str, dict[str, tuple[int, int, int, int]]] = {
    "light": {
        "card": (12, 0, 2, 22),
        "popup": (22, 0, 6, 44),
        "none": (0, 0, 0, 0),
    },
    "dark": {
        "card": (14, 0, 3, 90),
        "popup": (26, 0, 8, 130),
        "none": (0, 0, 0, 0),
    },
}

#: 当前生效的阴影参数（就地变更）
SHADOW: dict[str, tuple[int, int, int, int]] = dict(_SHADOW["light"])


# =====================================================================
# 4. 字体
# =====================================================================

#: 字体候选栈（按优先级）。中文优先 PingFang SC，英文优先 Inter / SF。
FONT_STACK: tuple[str, ...] = (
    "PingFang SC",
    "Inter",
    "SF Pro Text",
    "Helvetica Neue",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "Segoe UI",
    "Arial",
)

#: 字号（px）
FONT_SIZE: dict[str, int] = {
    "tiny": 10,
    "small": 11,
    "caption": 12,
    "body": 13,
    "body_lg": 14,
    "h3": 15,
    "h2": 16,
    "h1": 20,
    "display": 24,
}

#: 字重
FONT_WEIGHT: dict[str, int] = {
    "regular": 400,
    "medium": 500,
    "semibold": 600,
    "bold": 700,
}

_resolved_family: str | None = None
_resolved_mono: str | None = None


def font_family() -> str:
    """返回当前系统实际可用的首选字体族名。"""
    global _resolved_family
    if _resolved_family is not None:
        return _resolved_family

    available = set(QFontDatabase.families())
    for name in FONT_STACK:
        if name in available:
            _resolved_family = name
            return name
    _resolved_family = QFont().defaultFamily()
    return _resolved_family


#: 等宽字体候选栈（树形连接线 / 代码片段必须等宽，否则缩进会错位）
MONO_STACK: tuple[str, ...] = (
    "Menlo",
    "SF Mono",
    "Consolas",
    "JetBrains Mono",
    "DejaVu Sans Mono",
    "Courier New",
)


def mono_family() -> str:
    global _resolved_mono
    if _resolved_mono is not None:
        return _resolved_mono
    available = set(QFontDatabase.families())
    for name in MONO_STACK:
        if name in available:
            _resolved_mono = name
            return name
    _resolved_mono = font_family()
    return _resolved_mono


def make_mono_font(size: str | int = "caption", weight: str | int = "regular") -> QFont:
    return make_font(size, weight, family=mono_family())


def font_qss_stack() -> str:
    """返回可写入 QSS font-family 的字体栈字符串。"""
    return ", ".join(f'"{n}"' for n in FONT_STACK)


def mono_qss_stack() -> str:
    """返回可写入 QSS font-family 的**等宽**字体栈字符串。

    为什么必须有一条 QSS 版的等宽栈：全局 QSS 的 `QWidget { font-family }`
    规则**会覆盖代码里的 `widget.setFont()`** —— 等宽字体写在代码里不生效
    （实测被渲染成比例字体）。要它真的生效，只能写进样式表。
    """
    return ", ".join(f'"{n}"' for n in MONO_STACK)


def make_font(
    size: str | int = "body",
    weight: str | int = "regular",
    *,
    family: str | None = None,
) -> QFont:
    """构造一个符合 Design System 的 QFont。"""
    px = FONT_SIZE[size] if isinstance(size, str) else size
    w = FONT_WEIGHT[weight] if isinstance(weight, str) else weight
    f = QFont(family or font_family())
    f.setPixelSize(px)
    f.setWeight(QFont.Weight(w))
    return f


def qss_font(size: str | int = "body", weight: str | int = "regular") -> QFont:
    """与全局 QSS `QWidget { font-family: $font_stack; font-size: Npx }` **同源**的 QFont。

    为什么必须有它（make_font 不够）：QSS 的 font-family 是**一整条栈**，
    渲染时逐字符回退（真机缺 Inter 时 CJK 落到栈里后面的字体）；
    `make_font` 只认单个 family，量出来的文本宽和真机渲染对不上
    （2026-10-08 两轮真机截图：筛选下拉文字被 chevron 压住）。
    这个构造器把同一条栈交给 QFont（setFamilies），度量与渲染同源。
    ⚠️ QSS 里声明的字体**不会回写**进 `QWidget.font()` —— 控件要量得准，
    就得自己 setFont 成这一份。
    """
    px = FONT_SIZE[size] if isinstance(size, str) else size
    f = QFont()
    f.setFamilies(list(FONT_STACK))
    f.setPixelSize(px)
    f.setWeight(QFont.Weight(FONT_WEIGHT[weight]))
    return f
