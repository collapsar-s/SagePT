"""SagePT 分层导航结构 —— 平台模式与项目模式共享同一组 page_key。

两种上下文：
    - 平台模式（当前窗口尚未打开项目）只展示项目中心、工具与集成、系统设置；
    - 项目模式（当前窗口已打开项目）展示该项目专属业务能力与平台管理入口。

约束：
    - 保留全部既有 page_key / nav_key 与路由入口；
    - 平台模式不渲染任何项目业务菜单（不是渲染后置灰）；
    - 侧边栏没有组内展开，所有子页面切换由页面内 Tab 承载。
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------
# 平台模式导航
# ---------------------------------------------------------------------
PLATFORM_NAV_GROUPS: list[dict[str, Any]] = [
    {
        "key": "platform",
        "title": "平台功能",
        "icon": "layers",
        "items": [
            {
                "key": "project_management",
                "title": "项目中心",
                "icon": "folder",
                "page": "project_management",
            },
            {
                "key": "tools",
                "title": "工具与集成",
                "icon": "sliders",
                "page": "tools",
            },
            {
                "key": "preferences",
                "title": "系统设置",
                "icon": "settings-2",
                "page": "settings",
            },
        ],
    },
]

# ---------------------------------------------------------------------
# 项目模式导航
# ---------------------------------------------------------------------
PROJECT_NAV_GROUPS: list[dict[str, Any]] = [
    {
        "key": "workspace",
        "title": "项目工作空间",
        "icon": "layout-dashboard",
        "items": [
            {"key": "dashboard", "title": "仪表盘", "icon": "gauge", "page": "dashboard"},
            {
                "key": "ai_assistant",
                "title": "AI 助手",
                "icon": "message",
                "page": "ai_assistant",
            },
            {
                "key": "workflow",
                "title": "工作流",
                "icon": "workflow",
                "page": "workflow",
            },
            {
                "key": "task_center",
                "title": "任务中心",
                "icon": "tasks",
                "page": "task_center",
            },
        ],
    },
    {
        "key": "security",
        "title": "安全业务",
        "icon": "shield",
        "items": [
            {"key": "recon", "title": "信息探测", "icon": "radar", "page": "recon"},
            {
                "key": "asset_center",
                "title": "资产中心",
                "icon": "database",
                "page": "asset_center",
            },
            {
                "key": "vuln_center",
                "title": "漏洞中心",
                "icon": "bug",
                "page": "vuln_center",
            },
        ],
    },
    {
        "key": "ai",
        "title": "AI 与知识",
        "icon": "sparkles",
        "items": [
            {
                "key": "knowledge",
                "title": "知识库",
                "icon": "book",
                "page": "knowledge",
            },
            {"key": "skills", "title": "技能中心", "icon": "zap", "page": "skills"},
            {"key": "agents", "title": "智能体", "icon": "bot", "page": "agents"},
        ],
    },
    {
        "key": "system",
        "title": "平台管理",
        "icon": "layers",
        "items": [
            {
                "key": "project_management",
                "title": "返回项目中心",
                "icon": "arrow-left",
                "page": "project_management",
                "return_to_platform": True,
            },
            {
                "key": "tools",
                "title": "工具与集成",
                "icon": "sliders",
                "page": "tools",
            },
            {
                "key": "preferences",
                "title": "系统设置",
                "icon": "settings-2",
                "page": "settings",
            },
        ],
    },
]

#: 全平台唯一的信息架构定义（项目模式包含全部页面 key）。
NAV_GROUPS: list[dict[str, Any]] = PROJECT_NAV_GROUPS


# ---------------------------------------------------------------------
# 索引与查询辅助
# ---------------------------------------------------------------------
def iter_items():
    """遍历所有导航项，产出 (group, item)。"""
    for group in NAV_GROUPS:
        for item in group["items"]:
            yield group, item


def iter_all_nodes():
    """遍历所有节点（保留兼容接口）。"""
    for group, item in iter_items():
        yield group, item, None
        for child in item.get("children", []) or []:
            yield group, item, child


def page_keys() -> list[str]:
    """返回所有需要注册的页面 key（去重，保持顺序）。"""
    seen: list[str] = []
    for groups in (PROJECT_NAV_GROUPS, PLATFORM_NAV_GROUPS):
        for group in groups:
            for item in group["items"]:
                if item["page"] not in seen:
                    seen.append(item["page"])
    return seen


def find_item(nav_key: str) -> tuple[dict, dict] | None:
    """按导航 key 查找 (group, item)（优先项目模式分组）。"""
    for group, item in iter_items():
        if item["key"] == nav_key:
            return group, item
    return None


def find_page_of(nav_key: str) -> str | None:
    """按导航 key 取其页面 key。"""
    found = find_item(nav_key)
    return found[1]["page"] if found else None


def find_nav_key_of_page(page_key: str) -> str | None:
    """按页面 key 反查其所属导航 key。"""
    for _group, item in iter_items():
        if item["page"] == page_key:
            return item["key"]
    return None


def breadcrumb(page_key: str) -> tuple[str, str]:
    """返回页面所在分组标题与页面标题（项目模式口径）。"""
    for group, item in iter_items():
        if item["page"] == page_key:
            title = "项目中心" if page_key == "project_management" else item["title"]
            return group["title"], title
    return "项目工作空间", "仪表盘"


def platform_breadcrumb(page_key: str) -> tuple[str, str]:
    """平台模式面包屑：根固定为「平台」。"""
    for group in PLATFORM_NAV_GROUPS:
        for item in group["items"]:
            if item["page"] == page_key:
                return "平台", item["title"]
    return "平台", "项目中心"


def default_page() -> str:
    """默认落地页 —— 取值来自「系统设置 → 基础设置 → 启动时打开」。

    校验后返回；未知页面回落到仪表盘（打开项目后由 Router 再映射到项目内页）。
    """
    from ...core import prefs

    key = prefs.startup_page()
    return key if key in page_keys() else "dashboard"
