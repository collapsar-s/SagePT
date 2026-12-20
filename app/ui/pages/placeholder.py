"""占位页面 —— 用于尚未实现的一级/二级导航，保证信息架构完整可点。

⚠️ 占位页只表达"该模块已规划、尚未实现"，不伪造任何业务能力。
"""

from __future__ import annotations

from PyQt6.QtWidgets import QWidget

from ..components.card import Card
from ..widgets.empty_state import EmptyState
from ..navigation import breadcrumb
from .base import BasePage

#: 各模块的图标，让占位页也能传达模块语义
_MODULE_ICONS: dict[str, str] = {
    "ai_assistant": "message",
    "workflow": "workflow",
    "task_center": "tasks",
    "project_management": "folder",
    "recon": "radar",
    "asset_center": "database",
    "vuln_center": "bug",
    "knowledge": "book",
    "skills": "zap",
    "agents": "bot",
    "tools": "sliders",
    "settings": "cog",
}

#: 各模块的一句话职责（取自《模块职责说明》§59 速查表）
_MODULE_DUTY: dict[str, str] = {
    "ai_assistant": "用自然语言与 SagePT 工作：理解当前项目上下文，调用知识库 / 技能 / Agent / 工作流。",
    "workflow": "把多个安全操作编排成固定流程，支持手动 / AI / 定时 / 任务触发与执行监控。",
    "task_center": "管理所有实际执行任务：统一调度、状态管理与结果追溯。",
    "project_management": "定义一次安全作业的业务边界：项目、资产、任务与操作记录。",
    "recon": "发现目标环境中的信息和潜在资产：子域名 / DNS / IP / 端口 / HTTP / 指纹 / 内容发现。",
    "asset_center": "沉淀、管理和追踪安全资产：台账、关系、变化与详情。",
    "vuln_center": "管理漏洞从发现到确认的完整生命周期：证据留存与状态流转。",
    "knowledge": "为 AI 与 Agent 提供专业知识：知识检索 / 知识管理 / 知识库设置（RAG 策略）。",
    "skills": "查看与维护系统可调用的标准化能力（Skill），是工具与 Agent 之间的抽象层。",
    "agents": "自主规划、选择技能、执行任务并分析结果的 AI 执行单元。",
    "tools": "统一管理平台可调用的外部能力：内置工具 / 外部工具 / MCP / 模型 / API Key / 数据源。",
    "settings": "平台自身运行参数：基础设置 / 扫描默认参数 / 日志 / 数据管理 / 关于。",
}


class PlaceholderPage(BasePage):
    """未实现模块的统一占位页。"""

    def __init__(self, page_key: str, window: QWidget | None = None):
        super().__init__(window)
        self.page_key = page_key
        group, item = breadcrumb(page_key)
        icon = _MODULE_ICONS.get(page_key, "box")
        duty = _MODULE_DUTY.get(page_key, "")

        self.add_header(item, description=duty or f"{group} / {item}")

        card = Card()
        card.add(
            EmptyState(
                icon=icon,
                title=f"{item} · 待实现",
                description=(
                    "该模块的信息架构已确定，界面实现排在后续阶段。\n"
                    "当前阶段交付范围：Design System、主框架（Sidebar / TopBar / ContentArea）与工作台仪表盘。"
                ),
            ),
            1,
        )
        self.add(card, 1)


class UnavailableCapabilityPage(BasePage):
    """Explicit P1-disabled capability state inside an opened workspace."""

    def __init__(self, page_key: str, window: QWidget | None = None):
        super().__init__(window)
        self.page_key = page_key
        group, item = breadcrumb(page_key)
        icon = _MODULE_ICONS.get(page_key, "box")
        descriptions = {
            "ai_assistant": (
                "AI 对话与能力上下文在 P1 已关闭；跨进程执行授权与迟到结果"
                "收口属于 P3。本页不重新接线旧对话入口。"
            ),
            "workflow": (
                "工作流与智能体编排在 P1 已关闭；其逐节点项目作用域校验"
                "属于 P3。本页保留入口并明确不可用。"
            ),
            "agents": (
                "智能体运行与工具派发在 P1 已关闭；执行授权收口属于 P3。"
                "本页不开放旧全局运行入口。"
            ),
            "skills": (
                "项目技能写读在 P1 已关闭；技能归属与执行授权属于 P3。"
                "平台预置导入仍可由平台维护流程处理。"
            ),
            "knowledge": (
                "知识检索、导入与向量索引在 P1 已关闭；系统知识、平台共享"
                "知识与项目知识域属于 P4。本页不接入旧全局检索。"
            ),
        }
        self.add_header(
            item,
            description=f"{group} / {item} · 当前项目能力尚未开放",
        )
        card = Card()
        card.add(
            EmptyState(
                icon=icon,
                title=f"{item} · 当前不可用",
                description=descriptions.get(
                    page_key,
                    "该能力在 P1 项目隔离改造中已关闭，P2 不重新接线。",
                ),
            ),
            1,
        )
        self.add(card, 1)


class CapabilityUnavailablePanel(QWidget):
    """Embeddable explicit-unavailable state for a tab or submodule."""

    def __init__(
        self,
        title: str,
        description: str,
        *,
        icon: str = "lock",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        from PyQt6.QtWidgets import QVBoxLayout

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        card = Card()
        card.add(
            EmptyState(icon=icon, title=title, description=description),
            1,
        )
        lay.addWidget(card, 1)

    def refresh(self) -> None:
        pass
