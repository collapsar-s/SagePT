"""SagePT Design System —— 组合部件库，同时作为组件库的统一出口。

**文件归属**（按粒度分两个抽屉，见设计方案 V6.2 §3.7.3）：
    - 单个、不可再分的基础控件 → `../widgets/`（按钮 / 徽标 / 输入 / 开关 / 页签 / 分页 …）
    - 由多个基础控件组合而成、或承载业务语义的部件 → 本目录（卡片 / 表格 / 图表 / 流程条 …）

**本文件的作用**：为了不打断已有的 `from ...components import Xxx` 写法，
这里同时把 `widgets` 的名字一并导出，作为组件库的统一出口。
新代码请按控件实际所在位置引用（`...widgets.button` / `...components.card`），本出口只作兼容。

所有业务页面必须复用这里的组件，不允许自行重写视觉。
"""

from ..widgets.badge import BadgeSpec, Chip, Dot, StatusBadge, Tag, make_badge_spec, severity_spec
from ..widgets.banner import Banner
from ..widgets.base import IconBox, IconLabel, divider, hbox, spacer, stretch_spacer, text_label, vbox
from ..widgets.button import (
    Button,
    DangerButton,
    GhostButton,
    IconButton,
    LinkButton,
    PrimaryButton,
    SecondaryButton,
    SoftButton,
)
from .card import Card, CardHeader, MiniCard
from ..widgets.check_tile import CheckTile
from .chat import ChatInput, ChatMessage, ToolResultCard, TypingIndicator
from .markdown_block import MarkdownBlock
from .mention_menu import MentionItem, MentionMenu
from .code_block import CodeBlock
from .charts import DonutChart, DonutLegend, LineChart, LineLegend
from .descriptions import Descriptions
from .dialog import ConfirmDialog, InfoDialog, ModalDialog
from ..widgets.empty_state import EmptyState, LoadingState
from .forms import FormField, FormRow, FormSection, SettingRow
from ..widgets.inputs import FieldLabel, SearchBox, Select, TextArea, TextInput
from .lists import ActivityList, QuickAction, QuickActionGrid, StatusList
from ..widgets.meter import Meter
from .page import PageHeader, PageScroll, SectionTitle, v_divider
from ..widgets.pagination import Pagination
from .pipeline import PipelineStep, PipelineSteps
from ..widgets.rail import CollapsedRail, VerticalLabel
from ..widgets.segmented import SegmentedControl
from .stats import StatCard, StatGrid, StatTile, build_stat_cards, build_stat_grid
from ..widgets.switch import Switch
from .three_column import ThreeColumn
from .table import Column, DataTable, DictTableModel
from ..widgets.tabs import Tabs
from .toolbar import Toolbar

__all__ = [
    # badge
    "BadgeSpec", "Chip", "Dot", "StatusBadge", "Tag", "make_badge_spec", "severity_spec",
    # banner
    "Banner",
    # base
    "IconBox", "IconLabel", "divider", "hbox", "spacer", "stretch_spacer", "text_label", "vbox",
    # button
    "Button", "DangerButton", "GhostButton", "IconButton", "LinkButton",
    "PrimaryButton", "SecondaryButton", "SoftButton",
    # card
    "Card", "CardHeader", "MiniCard",
    # check tile
    "CheckTile",
    # code block
    "CodeBlock",
    # chat
    "ChatInput", "ChatMessage", "ToolResultCard", "TypingIndicator",
    "MarkdownBlock", "MentionItem", "MentionMenu",
    # charts
    "DonutChart", "DonutLegend", "LineChart", "LineLegend",
    # descriptions
    "Descriptions",
    # dialog
    "ConfirmDialog", "InfoDialog", "ModalDialog",
    # empty
    "EmptyState", "LoadingState",
    # forms
    "FormField", "FormRow", "FormSection", "SettingRow",
    # inputs
    "FieldLabel", "SearchBox", "Select", "TextArea", "TextInput",
    # lists
    "ActivityList", "QuickAction", "QuickActionGrid", "StatusList",
    # meter
    "Meter",
    # page
    "PageHeader", "PageScroll", "SectionTitle", "v_divider",
    # pagination
    "Pagination",
    # pipeline
    "PipelineStep", "PipelineSteps",
    # rail
    "CollapsedRail", "VerticalLabel",
    # segmented
    "SegmentedControl",
    # stats
    "StatCard", "StatGrid", "StatTile", "build_stat_cards", "build_stat_grid",
    # switch
    "Switch",
    # three column
    "ThreeColumn",
    # table
    "Column", "DataTable", "DictTableModel",
    # tabs
    "Tabs",
    # toolbar
    "Toolbar",
]
