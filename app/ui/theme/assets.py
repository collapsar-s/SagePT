"""QSS 所需的 PNG 图标资源缓存。

QSS 的 `image: url(...)` 只能引用磁盘文件，无法内联 SVG，因此这里把
Design System 里的矢量图标按需渲染成 PNG 落盘缓存，供样式表引用
（复选框对勾、下拉箭头、表头排序箭头等）。
"""

from __future__ import annotations

import hashlib

from ...core import config
from . import icons

_cache: dict[tuple[str, str, int], str] = {}


def asset(name: str, color: str, size: int = 14) -> str:
    """把图标渲染为 PNG 并返回可用于 QSS 的路径（POSIX 风格）。"""
    key = (name, color, size)
    cached = _cache.get(key)
    if cached:
        return cached

    config.QSS_ASSET_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(f"{name}|{color}|{size}".encode()).hexdigest()[:12]
    path = config.QSS_ASSET_DIR / f"{name}-{digest}.png"

    if not path.exists():
        pm = icons.pixmap(name, color, size, stroke_width=2.0)
        pm.save(str(path), "PNG")

    posix = path.as_posix()
    _cache[key] = posix
    return posix


def clear() -> None:
    _cache.clear()
