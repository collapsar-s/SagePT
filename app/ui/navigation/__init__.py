"""SagePT 信息架构定义。"""

from .structure import (
    NAV_GROUPS,
    PLATFORM_NAV_GROUPS,
    PROJECT_NAV_GROUPS,
    breadcrumb,
    default_page,
    find_item,
    find_nav_key_of_page,
    find_page_of,
    iter_all_nodes,
    iter_items,
    page_keys,
    platform_breadcrumb,
)

__all__ = [
    "NAV_GROUPS",
    "PLATFORM_NAV_GROUPS",
    "PROJECT_NAV_GROUPS",
    "breadcrumb",
    "default_page",
    "find_item",
    "find_nav_key_of_page",
    "find_page_of",
    "iter_all_nodes",
    "iter_items",
    "page_keys",
    "platform_breadcrumb",
]
