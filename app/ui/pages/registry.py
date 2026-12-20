"""页面注册表 —— 页面 key 与实现类的映射。

已实现的 13 个二级导航：仪表盘 / AI 助手 / 工作流 / 任务中心 /
项目管理 / 信息探测 / 资产中心 / 漏洞中心 / 知识库 / 技能中心 / 智能体 /
工具与集成 / 系统设置。
占位页当前无页面使用，保留给后续扩展（新模块加入 _REAL_PAGES 即可）。
"""

from __future__ import annotations

from typing import Callable

from PyQt6.QtWidgets import QWidget

from ..navigation import page_keys
from .base import BasePage
from .dashboard import DashboardPage
from .placeholder import PlaceholderPage, UnavailableCapabilityPage
from .project_management import ProjectManagementPage
from .ai_assistant import AIAssistantPage
from .agents import AgentsPage
from .asset_center import AssetCenterPage
from .knowledge import KnowledgePage
from .recon import ReconPage
from .settings import SettingsPage
from .skills import SkillsPage
from .vuln_center import VulnCenterPage
from .task_center import TaskCenterPage
from .tools import ToolsPage
from .workflow import WorkflowPage

#: 已实现的页面
_REAL_PAGES: dict[str, type[BasePage]] = {
    "dashboard": DashboardPage,
    "project_management": ProjectManagementPage,
    "recon": ReconPage,
    "asset_center": AssetCenterPage,
    "vuln_center": VulnCenterPage,
    "knowledge": KnowledgePage,
    "skills": SkillsPage,
    "agents": AgentsPage,
    "tools": ToolsPage,
    "settings": SettingsPage,
    "ai_assistant": AIAssistantPage,
    "workflow": WorkflowPage,
    "task_center": TaskCenterPage,
}

#: Platform-only pages remain reachable without an opened project and never
#: display project-private business data.
PLATFORM_PAGES: frozenset[str] = frozenset({
    "project_management",
    "tools",
    "settings",
})

#: P1 deliberately closed these project domains; P2 keeps their navigation
#: entries and renders an explicit unavailable state instead of rewiring them.
_UNAVAILABLE_PROJECT_PAGES: frozenset[str] = frozenset()


def create_page(page_key: str, window: QWidget | None = None) -> QWidget:
    if page_key in _UNAVAILABLE_PROJECT_PAGES:
        return UnavailableCapabilityPage(page_key, window)
    cls = _REAL_PAGES.get(page_key)
    if cls is not None:
        return cls(window)
    return PlaceholderPage(page_key, window)


def build_factories(window: QWidget | None = None) -> dict[str, Callable[[], QWidget]]:
    """为路由层生成惰性工厂函数表。"""
    return {
        key: (lambda k=key: create_page(k, window))
        for key in page_keys()
    }


def implemented_pages() -> list[str]:
    return list(_REAL_PAGES.keys())
