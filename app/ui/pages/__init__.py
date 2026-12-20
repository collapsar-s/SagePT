"""业务页面。"""

from .base import BasePage
from .dashboard import DashboardPage
from .placeholder import PlaceholderPage
from .registry import build_factories, create_page, implemented_pages

__all__ = [
    "BasePage",
    "DashboardPage",
    "PlaceholderPage",
    "build_factories",
    "create_page",
    "implemented_pages",
]
