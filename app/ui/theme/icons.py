"""SagePT 图标系统。

所有图标都是内联 SVG（24x24 viewBox，线性描边风格），运行时按需着色渲染成
QPixmap / QIcon，因此：
    - 不需要任何图片资源文件
    - 支持任意颜色（跟随 Design Token）
    - 天然适配 HiDPI（按 devicePixelRatio 渲染）
"""

from __future__ import annotations

import functools

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QIcon, QPainter, QPixmap

try:  # pragma: no cover - QtSvg 属于 PyQt6 标准模块
    from PyQt6.QtSvg import QSvgRenderer

    _HAS_SVG = True
except ImportError:  # pragma: no cover
    _HAS_SVG = False


# ---------------------------------------------------------------------
# 图标定义：name -> SVG 内部片段（不含 <svg> 外壳）
# 统一使用 24x24 坐标系、无填充、圆头描边。
# ---------------------------------------------------------------------
ICONS: dict[str, str] = {
    # ---------------- 导航分组 ----------------
    "layout-dashboard": (
        '<rect x="3" y="3" width="7.5" height="8.5" rx="1.6"/>'
        '<rect x="13.5" y="3" width="7.5" height="5.5" rx="1.6"/>'
        '<rect x="13.5" y="11.5" width="7.5" height="9.5" rx="1.6"/>'
        '<rect x="3" y="14.5" width="7.5" height="6.5" rx="1.6"/>'
    ),
    "shield": '<path d="M12 3.2 19 5.9v5.7c0 4.3-2.9 7.4-7 8.9-4.1-1.5-7-4.6-7-8.9V5.9z"/>',
    "sparkles": (
        '<path d="M12 3.2 13.6 8 18.4 9.6 13.6 11.2 12 16 10.4 11.2 5.6 9.6 10.4 8z"/>'
        '<path d="M18.6 15.2 19.4 17.4 21.6 18.2 19.4 19 18.6 21.2 17.8 19 15.6 18.2 17.8 17.4z"/>'
    ),
    "cog": (
        '<circle cx="12" cy="12" r="2.7"/>'
        '<path d="M10.4 2.8h3.2l.5 2.4 1.9 1.1 2.3-.8 1.6 2.8-1.8 1.6v2.2l1.8 1.6-1.6 2.8-2.3-.8'
        '-1.9 1.1-.5 2.4h-3.2l-.5-2.4-1.9-1.1-2.3.8-1.6-2.8 1.8-1.6v-2.2L4.1 8.3l1.6-2.8 2.3.8 1.9-1.1z"/>'
    ),
    # ---------------- 工作台 ----------------
    "gauge": '<path d="M3.6 18.4a9.6 9.6 0 1 1 16.8 0"/><path d="M12 14.4 15.8 9"/>',
    # ---------------- 主题 ----------------
    # 太阳 / 月亮：TopBar 主题切换与系统设置共用。
    # 图标本身代表"要切换到的目标"还是"当前状态"很容易搞混，
    # 本项目统一约定：**显示的是点击后会切换到的那个模式**（见 TopBar 注释）。
    "sun": (
        '<circle cx="12" cy="12" r="4.1"/>'
        '<path d="M12 2.4v2.3M12 19.3v2.3M4.2 4.2l1.63 1.63M18.17 18.17l1.63 1.63'
        'M2.4 12h2.3M19.3 12h2.3M4.2 19.8l1.63-1.63M18.17 5.83l1.63-1.63"/>'
    ),
    "moon": '<path d="M20.5 14.4A8.7 8.7 0 1 1 9.6 3.5a6.95 6.95 0 0 0 10.9 10.9z"/>',
    "message": (
        '<path d="M20.5 11.6c0 4.2-3.8 7.6-8.5 7.6-1 0-2-.15-2.9-.43L4 20.5l1.2-3.7'
        'A7.2 7.2 0 0 1 3.5 11.6C3.5 7.4 7.3 4 12 4s8.5 3.4 8.5 7.6z"/>'
        '<path d="M9 11.6h.01M12 11.6h.01M15 11.6h.01"/>'
    ),
    "workflow": (
        '<circle cx="6" cy="18" r="2.6"/><circle cx="18" cy="6" r="2.6"/>'
        '<path d="M18 8.6a8.4 8.4 0 0 1-8.4 8.4"/><path d="M6 3v12"/>'
    ),
    "tasks": (
        '<path d="M3.5 6.5 5 8l2.5-2.5M3.5 12.5 5 14l2.5-2.5M3.5 18.5 5 20l2.5-2.5"/>'
        '<path d="M11 6.5h9.5M11 12.5h9.5M11 18.5h9.5"/>'
    ),
    # ---------------- 安全项目 ----------------
    "folder": (
        '<path d="M3.2 6.8a2 2 0 0 1 2-2h3.4l2 2.2h8.2a2 2 0 0 1 2 2v8.2a2 2 0 0 1-2 2H5.2a2 2 0 0 1-2-2z"/>'
    ),
    "radar": (
        '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.4"/>'
        '<path d="M12 12 18.4 5.6"/>'
    ),
    "database": (
        '<ellipse cx="12" cy="6" rx="7.6" ry="3"/>'
        '<path d="M4.4 6v12c0 1.66 3.4 3 7.6 3s7.6-1.34 7.6-3V6"/>'
        '<path d="M4.4 12c0 1.66 3.4 3 7.6 3s7.6-1.34 7.6-3"/>'
    ),
    "bug": (
        '<rect x="7" y="8" width="10" height="12" rx="5"/>'
        '<path d="M9.4 5.6 11 8M14.6 5.6 13 8M3.4 11H7M17 11h3.6M3.4 16H7M17 16h3.6M12 13v6"/>'
    ),
    # ---------------- AI 辅助 ----------------
    "book": (
        '<path d="M4.2 5.2A2 2 0 0 1 6.2 3.2h11.6v17.6H6.2a2 2 0 0 1-2-2z"/>'
        '<path d="M8.2 3.2v17.6"/>'
    ),
    "book-open": (
        '<path d="M12 6.6C10.4 5.2 8.3 4.4 5.6 4.4H3.6v13.4h2c2.7 0 4.8.8 6.4 2.2 1.6-1.4 3.7-2.2 6.4-2.2h2V4.4h-2c-2.7 0-4.8.8-6.4 2.2z"/>'
        '<path d="M12 6.6v13.4"/>'
    ),
    "zap": '<path d="M13.4 2.6 4.8 13.6h5.6l-1 7.8 8.8-11.2h-5.6z"/>',
    "bot": (
        '<rect x="4" y="8" width="16" height="12" rx="2.6"/>'
        '<path d="M12 8V4.6M9 3h6"/>'
        '<path d="M9.4 13.2h.01M14.6 13.2h.01M9.6 16.8h4.8"/>'
    ),
    "brain": (
        '<path d="M12 5.2a3 3 0 0 0-5.6 1.4A3 3 0 0 0 4.6 12a3 3 0 0 0 1.9 5.1A3 3 0 0 0 12 18.8z"/>'
        '<path d="M12 5.2a3 3 0 0 1 5.6 1.4A3 3 0 0 1 19.4 12a3 3 0 0 1-1.9 5.1A3 3 0 0 1 12 18.8z"/>'
        '<path d="M12 5.2v13.6"/>'
    ),
    # ---------------- 系统管理 ----------------
    "sliders": (
        '<path d="M4 8h16M4 16h16"/>'
        '<circle cx="9.4" cy="8" r="2.4"/><circle cx="15" cy="16" r="2.4"/>'
    ),
    "shield-lock": (
        '<path d="M12 3.2 19 5.9v5.7c0 4.3-2.9 7.4-7 8.9-4.1-1.5-7-4.6-7-8.9V5.9z"/>'
        '<circle cx="12" cy="11.2" r="1.6"/><path d="M12 12.8v2.6"/>'
    ),
    "lock": (
        '<rect x="4.6" y="10.4" width="14.8" height="10" rx="2.2"/>'
        '<path d="M8.2 10.4V7.6a3.8 3.8 0 0 1 7.6 0v2.8"/>'
    ),
    "key": (
        '<circle cx="8" cy="15.6" r="3.6"/><path d="M10.6 13 20 3.6M16.4 7.2l2.4 2.4M14 9.6l2.4 2.4"/>'
    ),
    "plug": (
        '<path d="M9 3.4v5.2M15 3.4v5.2"/>'
        '<path d="M6.4 8.6h11.2v3.2a5.6 5.6 0 0 1-11.2 0z"/>'
        '<path d="M12 17.4v3.2"/>'
    ),
    # ---------------- TopBar / 通用 ----------------
    "search": '<circle cx="10.8" cy="10.8" r="6.6"/><path d="M20.2 20.2 15.6 15.6"/>',
    "bell": (
        '<path d="M18.2 9.4a6.2 6.2 0 1 0-12.4 0c0 6.4-2.4 8-2.4 8h17.2s-2.4-1.6-2.4-8z"/>'
        '<path d="M13.8 20.6a2.1 2.1 0 0 1-3.6 0"/>'
    ),
    "help": (
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="M9.4 9.2a2.7 2.7 0 0 1 5.2.9c0 1.8-2.6 2.6-2.6 2.6"/>'
        '<path d="M12 17.2h.01"/>'
    ),
    "chevron-down": '<path d="M6.4 9.2 12 14.8l5.6-5.6"/>',
    "chevron-up": '<path d="M6.4 14.8 12 9.2l5.6 5.6"/>',
    "chevron-right": '<path d="M9.2 6.4 14.8 12l-5.6 5.6"/>',
    "chevron-left": '<path d="M14.8 6.4 9.2 12l5.6 5.6"/>',
    "arrow-right": '<path d="M4.4 12h15.2M13.6 6l6 6-6 6"/>',
    "arrow-left": '<path d="M19.6 12H4.4M10.4 6l-6 6 6 6"/>',
    "arrow-up": '<path d="M12 19.4V4.6M5.6 11 12 4.6 18.4 11"/>',
    "arrow-down": '<path d="M12 4.6v14.8M5.6 13 12 19.4 18.4 13"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "close": '<path d="M6.2 6.2 17.8 17.8M17.8 6.2 6.2 17.8"/>',
    "check": '<path d="M4.8 12.6 9.6 17.4 19.2 6.6"/>',
    "circle": '<circle cx="12" cy="12" r="8.4"/>',
    "check-circle": '<circle cx="12" cy="12" r="9"/><path d="M8.2 12.4 11 15.2l4.9-5.6"/>',
    "x-circle": '<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6M15 9l-6 6"/>',
    "alert-circle": '<circle cx="12" cy="12" r="9"/><path d="M12 7.6v5.2M12 16.4h.01"/>',
    "alert-triangle": (
        '<path d="M10.3 3.9 2.6 17.2a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>'
        '<path d="M12 9v4.2M12 17h.01"/>'
    ),
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 16.4V11M12 7.8h.01"/>',
    "more": (
        '<circle cx="5.4" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="18.6" cy="12" r="1.5"/>'
    ),
    "more-vertical": (
        '<circle cx="12" cy="5.4" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="12" cy="18.6" r="1.5"/>'
    ),
    "refresh": '<path d="M20.4 12a8.4 8.4 0 1 1-2.8-6.3"/><path d="M20.6 4.2v5.6h-5.6"/>',
    "filter": '<path d="M3.6 5.4h16.8l-6.6 7.8v5.6l-3.6 1.8v-7.4z"/>',
    "settings-2": (
        '<path d="M4 7h6M14 7h6M4 17h4M12 17h8"/>'
        '<circle cx="12" cy="7" r="2.4"/><circle cx="10" cy="17" r="2.4"/>'
    ),
    "download": '<path d="M12 3.6v11.2M7.6 10.4 12 14.8l4.4-4.4"/><path d="M4.4 18.4h15.2"/>',
    "upload": '<path d="M12 15.4V4.2M7.6 8.6 12 4.2l4.4 4.4"/><path d="M4.4 18.4h15.2"/>',
    "external-link": (
        '<path d="M14 4.4h5.6V10"/><path d="M19.6 4.4 11 13"/>'
        '<path d="M18 14.4v4.2a2 2 0 0 1-2 2H5.6a2 2 0 0 1-2-2V8.2a2 2 0 0 1 2-2h4.2"/>'
    ),
    "eye": (
        '<path d="M2.4 12S5.8 5.6 12 5.6 21.6 12 21.6 12 18.2 18.4 12 18.4 2.4 12 2.4 12z"/>'
        '<circle cx="12" cy="12" r="3"/>'
    ),
    "edit": (
        '<path d="M11.4 4.6H5.6a2 2 0 0 0-2 2v11.8a2 2 0 0 0 2 2h11.8a2 2 0 0 0 2-2v-5.8"/>'
        '<path d="M17.4 3.4a2.1 2.1 0 0 1 3 3l-8.6 8.6-3.8.8.8-3.8z"/>'
    ),
    "trash": (
        '<path d="M4.4 6.6h15.2M9.4 6.6V4.4h5.2v2.2"/>'
        '<path d="M6.6 6.6 7.6 20a1.4 1.4 0 0 0 1.4 1.3h6a1.4 1.4 0 0 0 1.4-1.3l1-13.4"/>'
        '<path d="M10.4 10.6v6.6M13.6 10.6v6.6"/>'
    ),
    "play": '<path d="M7.6 4.8 19 12 7.6 19.2z"/>',
    "pause": '<path d="M9 4.8v14.4M15 4.8v14.4"/>',
    "stop": '<rect x="6.4" y="6.4" width="11.2" height="11.2" rx="2"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 6.8V12l3.6 2.2"/>',
    "calendar": (
        '<rect x="3.6" y="5.2" width="16.8" height="15.2" rx="2.2"/>'
        '<path d="M3.6 9.8h16.8M8.4 3.4v3.6M15.6 3.4v3.6"/>'
    ),
    "users": (
        '<circle cx="9.4" cy="8" r="3.6"/>'
        '<path d="M2.8 20.4a6.6 6.6 0 0 1 13.2 0"/>'
        '<path d="M16.4 5.2a3.6 3.6 0 0 1 0 6.8M17.6 14.6a6.6 6.6 0 0 1 3.6 5.8"/>'
    ),
    "user": '<circle cx="12" cy="8" r="3.8"/><path d="M4.6 20.6a7.4 7.4 0 0 1 14.8 0"/>',
    "layers": (
        '<path d="M12 2.8 21 7.4 12 12 3 7.4z"/><path d="M3 12.4 12 17l9-4.6"/><path d="M3 16.8 12 21.4l9-4.6"/>'
    ),
    "globe": (
        '<circle cx="12" cy="12" r="9"/><path d="M3.2 12h17.6"/>'
        '<path d="M12 3a14 14 0 0 1 0 18 14 14 0 0 1 0-18z"/>'
    ),
    "server": (
        '<rect x="3.4" y="3.6" width="17.2" height="7" rx="2"/>'
        '<rect x="3.4" y="13.4" width="17.2" height="7" rx="2"/>'
        '<path d="M7.2 7.1h.01M7.2 16.9h.01"/>'
    ),
    "cpu": (
        '<rect x="6.4" y="6.4" width="11.2" height="11.2" rx="2.2"/>'
        '<rect x="10" y="10" width="4" height="4" rx="1"/>'
        '<path d="M9.6 2.8v3.6M14.4 2.8v3.6M9.6 17.6v3.6M14.4 17.6v3.6M2.8 9.6h3.6M2.8 14.4h3.6M17.6 9.6h3.6M17.6 14.4h3.6"/>'
    ),
    "network": (
        '<circle cx="12" cy="4.6" r="2.6"/><circle cx="4.6" cy="19.4" r="2.6"/><circle cx="19.4" cy="19.4" r="2.6"/>'
        '<path d="M12 7.2v3.6M12 10.8 5.8 17.4M12 10.8l6.2 6.6"/>'
    ),
    "activity": '<path d="M3.2 12h4l2.8 7.6L14.4 4.4l2.8 7.6h3.6"/>',
    "chart-line": '<path d="M3.6 3.6v16.8h16.8"/><path d="M7.2 15.6 11 11l3 3 5-6.4"/>',
    "chart-pie": (
        '<path d="M12 3.2a8.8 8.8 0 1 0 8.8 8.8H12z"/><path d="M15.2 3.9a8.8 8.8 0 0 1 4.9 4.9H15.2z"/>'
    ),
    "file-text": (
        '<path d="M13.4 3.2H6.6a2 2 0 0 0-2 2v13.6a2 2 0 0 0 2 2h10.8a2 2 0 0 0 2-2V9.4z"/>'
        '<path d="M13.4 3.2v6.2h6.2"/><path d="M8.6 13h6.8M8.6 16.6h4.4"/>'
    ),
    "target": '<circle cx="12" cy="12" r="8.6"/><circle cx="12" cy="12" r="4.6"/><circle cx="12" cy="12" r="1.2"/>',
    "box": (
        '<path d="M20.4 8.2v7.6L12 20.4 3.6 15.8V8.2L12 3.6z"/>'
        '<path d="M3.6 8.2 12 12.8l8.4-4.6M12 12.8v7.6"/>'
    ),
    "git-branch": (
        '<circle cx="6.4" cy="5.6" r="2.6"/><circle cx="6.4" cy="18.4" r="2.6"/><circle cx="17.6" cy="8.6" r="2.6"/>'
        '<path d="M6.4 8.2v7.6M17.6 11.2c0 3.2-2.6 4.6-5.6 4.6H9"/>'
    ),
    "git-merge": (
        '<circle cx="6.4" cy="5.6" r="2.6"/><circle cx="6.4" cy="18.4" r="2.6"/><circle cx="17.6" cy="12" r="2.6"/>'
        '<path d="M6.4 8.2v7.6M17.6 12H12a5.6 5.6 0 0 1-5.6-5.6"/>'
    ),
    "terminal": '<path d="M4.4 5.6h15.2a2 2 0 0 1 2 2v8.8a2 2 0 0 1-2 2H4.4a2 2 0 0 1-2-2V7.6a2 2 0 0 1 2-2z"/><path d="M7.2 10.4 9.8 13l-2.6 2.6M12.4 15.6h4.4"/>',
    "code": '<path d="M8.6 6.8 3.4 12l5.2 5.2M15.4 6.8 20.6 12l-5.2 5.2"/>',
    "wand": (
        '<path d="M4.4 19.6 15.6 8.4M17.4 3.2l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z"/>'
        '<path d="M6.4 3.6l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6L4.2 5.8l1.6-.6z"/>'
    ),
    "inbox": (
        '<path d="M3.6 12.8 6 4.6h12l2.4 8.2v4.6a2 2 0 0 1-2 2H5.6a2 2 0 0 1-2-2z"/>'
        '<path d="M3.6 12.8h4.8l1.2 2.6h5.2l1.2-2.6h4.4"/>'
    ),
    "star": '<path d="m12 3.4 2.7 5.5 6 .9-4.4 4.2 1.1 6-5.4-2.9-5.4 2.9 1.1-6L3.3 9.8l6-.9z"/>',
    "star-filled": (
        '<path fill="{color}" stroke="none" d="m12 3.4 2.7 5.5 6 .9-4.4 4.2 1.1 6-5.4-2.9-5.4 2.9 1.1-6L3.3 9.8l6-.9z"/>'
    ),
    "flag": '<path d="M5.2 21V3.6M5.2 4.6h12.2l-2 4 2 4H5.2"/>',
    "tag": (
        '<path d="M11.4 3.4H20v8.6l-8.8 8.8a1.6 1.6 0 0 1-2.3 0L3.6 15.5a1.6 1.6 0 0 1 0-2.3z"/>'
        '<circle cx="16.2" cy="7.8" r="1.3"/>'
    ),
    "link": (
        '<path d="M9.6 14.4a3.6 3.6 0 0 1 0-5.1l2.8-2.8a3.6 3.6 0 0 1 5.1 5.1l-1.4 1.4"/>'
        '<path d="M14.4 9.6a3.6 3.6 0 0 1 0 5.1l-2.8 2.8a3.6 3.6 0 0 1-5.1-5.1l1.4-1.4"/>'
    ),
    "mail": '<rect x="3" y="5.2" width="18" height="13.6" rx="2.2"/><path d="m3.6 6.6 8.4 6 8.4-6"/>',
    "wrench": (
        '<path d="M14.7 6.3a4.2 4.2 0 0 1-5.6 5.6L4.2 16.8a2 2 0 0 0 2.8 2.8l4.9-4.9a4.2 4.2 0 0 1 5.6-5.6l-2.6 2.6-2-2z"/>'
    ),
    "split": (
        '<path d="M6 4v6a4 4 0 0 0 4 4h8"/><path d="M15 11l3 3-3 3"/>'
        '<path d="M6 20v-6"/>'
    ),
    "copy": (
        '<rect x="9" y="9" width="11.4" height="11.4" rx="2"/>'
        '<path d="M5.4 15H4.6A2 2 0 0 1 2.6 13V4.6a2 2 0 0 1 2-2H13a2 2 0 0 1 2 2v.8"/>'
    ),
    "filter-list": '<path d="M4 6.4h16M7.2 12h9.6M10 17.6h4"/>',
    "list": '<path d="M8.4 6.4h12M8.4 12h12M8.4 17.6h12M4 6.4h.01M4 12h.01M4 17.6h.01"/>',
    "grid": (
        '<rect x="3.6" y="3.6" width="7" height="7" rx="1.6"/><rect x="13.4" y="3.6" width="7" height="7" rx="1.6"/>'
        '<rect x="3.6" y="13.4" width="7" height="7" rx="1.6"/><rect x="13.4" y="13.4" width="7" height="7" rx="1.6"/>'
    ),
    "folder-plus": (
        '<path d="M3.2 6.8a2 2 0 0 1 2-2h3.4l2 2.2h8.2a2 2 0 0 1 2 2v8.2a2 2 0 0 1-2 2H5.2a2 2 0 0 1-2-2z"/>'
        '<path d="M12 11v5M9.5 13.5h5"/>'
    ),
    "play-circle": '<circle cx="12" cy="12" r="9"/><path d="M10 8.4 16 12l-6 3.6z"/>',
    "shield-check": (
        '<path d="M12 3.2 19 5.9v5.7c0 4.3-2.9 7.4-7 8.9-4.1-1.5-7-4.6-7-8.9V5.9z"/>'
        '<path d="M8.8 11.8 11.2 14.2 15.4 9.8"/>'
    ),
    "scan": (
        '<path d="M3.6 8.4V6a2.4 2.4 0 0 1 2.4-2.4h2.4M15.6 3.6H18A2.4 2.4 0 0 1 20.4 6v2.4'
        'M20.4 15.6V18a2.4 2.4 0 0 1-2.4 2.4h-2.4M8.4 20.4H6A2.4 2.4 0 0 1 3.6 18v-2.4"/>'
        '<path d="M3.6 12h16.8"/>'
    ),
    "fingerprint": (
        '<path d="M5.6 9.4a6.4 6.4 0 0 1 12.8 0v3.2"/>'
        '<path d="M8.6 10.2a3.4 3.4 0 0 1 6.8 0v5.6a3 3 0 0 0 .6 1.8"/>'
        '<path d="M12 10.6v4.2a4.6 4.6 0 0 1-1 2.9"/>'
        '<path d="M5.8 13.6v3.4M8.6 18.4a6 6 0 0 0 .8-2.8"/>'
    ),
    "hard-drive": (
        '<path d="M3.6 13.4 6.2 5.2h11.6l2.6 8.2v4a2 2 0 0 1-2 2H5.6a2 2 0 0 1-2-2z"/>'
        '<path d="M3.6 13.4h16.8"/><path d="M7.4 16.4h.01M10.6 16.4h.01"/>'
    ),
    "monitor": (
        '<rect x="2.8" y="4" width="18.4" height="12.8" rx="2.2"/>'
        '<path d="M8.4 20.4h7.2M12 16.8v3.6"/>'
    ),
    "cloud": '<path d="M7.2 18.6a4.6 4.6 0 0 1-.5-9.2 6 6 0 0 1 11.5 1.4 4 4 0 0 1-.6 7.8z"/>',
    "package": (
        '<path d="M20.4 8.2v7.6L12 20.4 3.6 15.8V8.2L12 3.6z"/>'
        '<path d="M3.6 8.2 12 12.8l8.4-4.6M12 12.8v7.6M7.8 5.9l8.4 4.6"/>'
    ),
    "circle-dot": '<circle cx="12" cy="12" r="8.4"/><circle cx="12" cy="12" r="2.6" fill="{color}" stroke="none"/>',
    "dot": '<circle cx="12" cy="12" r="4" fill="{color}" stroke="none"/>',
}


# ---------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------

_SVG_SHELL = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
    'fill="none" stroke="{color}" stroke-width="{width}" '
    'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)


def _render_svg(body: str, color: str, size: int, stroke_width: float, ratio: float) -> QPixmap:
    # ⚠️ body 里也允许带 {color}/{width} 占位符（凡**内部自带填色**的图标：
    # dot、circle-dot 的中心点、star-filled）—— 占位符只替换外壳的话，
    # body 里的 "{color}" 会原样进 SVG，渲染器画出一幅**全透明的空图**
    # （2026-10-11 探针实证：同一图形 ink=0 → 替换后 ink=24）。先替换 body
    # 再套外壳；大多数 body 没有占位符，这一步是空操作。
    body = body.format(color=color, width=stroke_width)
    svg = _SVG_SHELL.format(color=color, width=stroke_width, body=body)
    px = max(1, int(round(size * ratio)))
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    if _HAS_SVG:
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter, QRectF(0, 0, px, px))
        painter.end()
    pm.setDevicePixelRatio(ratio)
    return pm


@functools.lru_cache(maxsize=1024)
def _pixmap_cached(name: str, color: str, size: int, stroke_width: float) -> QPixmap:
    body = ICONS.get(name)
    if body is None:
        body = ICONS["circle-dot"]
    return _render_svg(body, color, size, stroke_width, 2.0)


def pixmap(name: str, color: str | None = None, size: int = 18,
           stroke_width: float = 1.7) -> QPixmap:
    """渲染一个图标为 QPixmap（按 2x 渲染以适配 HiDPI）。

    color 传 None 时取当前主题的次级文字色。
    **颜色解析必须放在缓存之外** —— 否则 color=None 会以 None 为 key 被缓存，
    主题切换后仍返回旧颜色的像素图（缓存 key 里没有主题信息）。
    """
    from . import tokens  # 局部导入：避免与 theme/__init__ 的导入顺序耦合

    return _pixmap_cached(name, color or tokens.PALETTE["text_secondary"],
                          size, stroke_width)


def icon(name: str, color: str | None = None, size: int = 18,
         stroke_width: float = 1.7) -> QIcon:
    """渲染一个图标为 QIcon。"""
    return QIcon(pixmap(name, color, size, stroke_width))


def clear_cache() -> None:
    """清空像素图缓存。主题切换时调用，避免堆积另一套主题的像素图。"""
    _pixmap_cached.cache_clear()


def has(name: str) -> bool:
    return name in ICONS
