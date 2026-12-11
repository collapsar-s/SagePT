"""SagePT 界面基础控件库。

这里放「单个、不可再分」的基础控件：按钮、徽标、输入、开关、页签、分页、空状态等。
它们不承载业务语义，只保证视觉与行为一致。

由多个基础控件组合而成的「部件」（卡片、表格、图表、流程条、三栏布局）在 `../components/`。
业务页面必须复用这里的控件，不允许自行重写视觉。
"""

from .badge import BadgeSpec, Chip, Dot, StatusBadge, Tag, make_badge_spec, severity_spec
from .banner import Banner
from .base import IconBox, IconLabel, divider, hbox, spacer, stretch_spacer, text_label, vbox
from .button import (
    Button,
    DangerButton,
    GhostButton,
    IconButton,
    LinkButton,
    PrimaryButton,
    SecondaryButton,
    SoftButton,
)
from .check_tile import CheckTile
from .empty_state import EmptyState, LoadingState
from .inputs import FieldLabel, SearchBox, Select, TextArea, TextInput
from .meter import Meter
from .pagination import Pagination
from .rail import CollapsedRail, VerticalLabel
from .segmented import SegmentedControl
from .switch import Switch
from .tabs import Tabs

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
    # check tile
    "CheckTile",
    # empty
    "EmptyState", "LoadingState",
    # inputs
    "FieldLabel", "SearchBox", "Select", "TextArea", "TextInput",
    # meter
    "Meter",
    # pagination
    "Pagination",
    # rail
    "CollapsedRail", "VerticalLabel",
    # segmented
    "SegmentedControl",
    # switch
    "Switch",
    # tabs
    "Tabs",
]
