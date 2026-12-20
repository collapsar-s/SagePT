"""SagePT 应用服务层（统一取数总台）。

## 这一层解决什么问题

改前：**49 个界面文件、79 处**直接调用 `get_provider()` 各自伸手拿数据。
后果是将来接 Go 后端时，数据源接口一变就要改 49 个文件。

改后：界面只跟本层打交道，**换数据来源只改本层一处**。

## 14 个抽屉

按设计方案 §3.8 的「产品域 ↔ 代码目录映射」分抽屉 ——
**13 个业务抽屉与侧边栏那 13 个二级页面一一对应**，另加 1 个全局抽屉。
这样"哪个页面该从哪拿数据"一眼可查，不用另学一套分类。

| 抽屉 | 对应页面 / 职责 | 状态 |
|---|---|---|
| `session` | 全局：当前项目 / 项目名单 / 通知 | ✅ 已落地 |
| `dashboard` | 仪表盘 | ✅ 已落地 |
| `chat` | AI 助手 | ✅ 已落地 |
| `task` | 任务中心 | ✅ 已落地 |
| `workflow` | 工作流 | ✅ 已落地 |
| `project` | 项目管理 | ✅ 已落地 |
| `recon` | 信息探测 | ✅ 已落地 |
| `asset` | 资产中心 | ✅ 已落地 |
| `vuln` | 漏洞中心 | ✅ 已落地 |
| `poc` | POC 库（漏洞中心内的页签） | ✅ 已落地 |
| `knowledge` | 知识库 | ✅ 已落地 |
| `skill` | 技能中心 | ✅ 已落地 |
| `agent` | 智能体 | ✅ 已落地 |
| `tool` | 工具与集成 | ✅ 已落地 |
| `setting` | 系统设置 | ✅ 已落地 |

**15/15 全部落地。** 界面层已无一处直接调用 `get_provider()`。

## 改这个层时要守住的三条

1. **不 import PyQt6** —— `app/ui/` 是唯一允许 import Qt 的地方（见 `app/ui/__init__.py`）。
   需要通知界面时用 `base.Signal`，界面侧自己转成 Qt 信号。
2. **不缓存数据源** —— 每次现取 `get_provider()`，理由见 `base.Service` 的说明。
3. **不在本层写业务规则** —— 本层只做"取数收口 + 跨页面状态"。

## 用法

    from ....services import services

    rows = services.project.list(status="进行中")
    services.session.set_current_project("内网渗透测试")
"""

from __future__ import annotations

from .agent import AgentService
from .plans import PlanService
from .asset import AssetService
from .base import Service, Signal
from .chat import ChatService
from .dashboard import DashboardService
from .knowledge import KnowledgeService
from .project import ProjectService
from .recon import ReconService
from .session import SessionService
from .setting import SettingService
from .skill import SkillService
from .task import TaskService
from .tool import ToolService
from .poc import PocService
from .vuln import VulnService
from .workflow import WorkflowService

__all__ = [
    "AgentService",
    "AssetService",
    "ChatService",
    "DashboardService",
    "KnowledgeService",
    "ProjectService",
    "ReconService",
    "Service",
    "Services",
    "SessionService",
    "SettingService",
    "Signal",
    "SkillService",
    "TaskService",
    "ToolService",
    "PocService",
    "VulnService",
    "WorkflowService",
    "services",
]


class Services:
    """14 个抽屉的总入口。

    先建全部抽屉对象、再逐个填内容：抽屉是**稳定的对外形状**，
    内容按批次补。这样界面侧一次改到位，后续批次只加实现、不动界面。
    """

    def __init__(self) -> None:
        # ---------------- 14/14 全部落地 ----------------
        # 全局
        self.session = SessionService()
        # 工作台
        self.dashboard = DashboardService()
        self.chat = ChatService()
        self.workflow = WorkflowService()
        self.task = TaskService()
        # 安全项目
        self.project = ProjectService()
        self.recon = ReconService()
        self.asset = AssetService()
        self.vuln = VulnService()
        self.poc = PocService()
        # AI 辅助
        self.knowledge = KnowledgeService()
        self.skill = SkillService()
        self.agent = AgentService()
        self.plan = PlanService()
        # 系统管理
        self.tool = ToolService()
        self.setting = SettingService()


#: 全软件唯一的服务层入口
services = Services()
