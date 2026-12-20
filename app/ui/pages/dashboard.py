"""工作台 / 仪表盘 —— 第一阶段交付的核心页面。

严格对应参考设计图 B：
    页面头（问候 + 当前项目）
    第一行：项目概览 / 安全数据概览 / 任务概览
    第二行：安全态势趋势 / 漏洞风险分布 / 快速操作
    第三行：最近项目 / 最近活动 / 系统状态

## 九块卡片，各自独立决定"显示真数据还是占位"

首页是**九块拼起来**的，每块背后的数据成熟度不一样：项目 / **安全数据** / 任务三块
后台已经有了，时序趋势 / 风险分布 / 活动流还没有。因此这里按块判断，而不是整页统一 ——
"有真数据的显示真数据，没有的照旧写「功能未完成开发」"。
判断依据是数据层有没有返回这一块，见 `_real_card()`。

⚠️ 因此**给某一块接上真数据时，页面这边不用改** —— 数据层填上那个 key，
卡片自动换成真的（「安全数据概览」2026-09-21 就是这么接的）。
唯一要顺手改的是下面 `_SKELETON_BLOCKS` 里那句"将来会显示什么"的说明文案 ——
它写错的话，只有"后端没连上"时才会露出来，最容易长期没人发现。

## 三张数字卡：事件驱动 + 5 秒兜底（设计 §6.1.3 完整落地，2026-09-21）

「项目概览 / 安全数据概览 / 任务概览」这三个数字**自己会变**：

1. **回到首页时重取**（`on_enter()`，T-12 裁定 A）；
2. **核心有变化时立刻重取**（`on_core_events()` —— 事件桥的钩子，
   建项目 / 跑任务 / 报漏洞 / 导规则都会推事件过来）；
3. **没有任何事件时，最多 5 秒也会自己重取一次**（`_on_fallback_tick()`，
   兜底：事件流断了、或变化没产生事件时，数字不会一直停在旧值）。

⚠️ **只改数值、不重建卡片**（走 `StatGrid.set_values`）：设计 §6.1.3 要求
「绝不整页刷新」—— 重建会闪、会丢滚动位置。
⚠️ **本轮只刷这三张数字卡**；「最近活动」仍只在回到首页时重取 ——
它是时间线，而事件流很密（进度事件也推），跟着事件换整张卡会闪。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from PyQt6.QtCore import QPoint, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from ..widgets.badge import make_badge_spec
from ..widgets.base import IconLabel
from ..components.card import Card
from ..components.charts import DonutChart, DonutLegend, LineChart, LineLegend
from ..widgets.inputs import Select
from ..components.lists import ActivityList, QuickActionGrid, StatusList
from ..components.stats import StatGrid, build_stat_grid
from ..components.table import Column, DataTable
from ..widgets.empty_state import EmptyState
from ...services import services
from ...services.session import ALL_PROJECTS
from ...infrastructure.providers import backend as backend_state
from ...infrastructure.providers.backend import CORE_OFFLINE_DESC
from ..theme import icons, tokens
from .base import BasePage

#: 项目状态 → 语义色
_PROJECT_STATUS_TONE = {
    "进行中": "primary",
    "准备中": "warning",
    "已完成": "success",
    "已归档": "neutral",
    "暂停": "neutral",
}


def _greeting() -> str:
    """按时段给出的问候语。

    **这是界面自带文案，不是后端数据** —— 所以由页面自己算，不走数据层。
    （后端没有任何"当前用户"的概念，SagePT 是工具型单用户客户端。）
    """
    hour = datetime.now().hour
    if hour < 6:
        return "凌晨好"
    if hour < 12:
        return "早上好"
    if hour < 14:
        return "中午好"
    if hour < 18:
        return "下午好"
    return "晚上好"


def project_switch_toast(name: str) -> str:
    """切换当前项目后的提示语 —— **两条路共用这一份**（首页卡片 / 顶栏下拉）。

    ⚠️ 两处各写一份的话，改了说法只会改到一处，同一件事两个提示就分叉了。
    特判「全部项目」：它不是真项目，说"当前项目已切换为「全部项目」"会绕；
    直接说清它的语义（= 不筛项目、看全部），与各页筛选随之变成「全部项目」
    的行为对上。
    """
    if name == ALL_PROJECTS:
        return "已切到「全部项目」视角：各页显示全部项目的数据"
    return f"当前项目已切换为「{name}」"


#: 连接状态里的 IP:端口（全/半角括号均可）——排障信息，弱化不删除。
_PORT_RE = re.compile(r"[（(]\s*((?:127\.0\.0\.1|localhost|::1)[:：]\d+)\s*[）)]")


def _weaken_port(hint: str) -> str:
    """把连接状态里的 IP:端口 弱化成浅色小字（方案 D，2026-10-02 所有者确认）。

    一字不删：从括号里拿出来换成 " · " 前导的 text_tertiary 小号字——
    端口是排障信息，日常不该抢第二行的眼；颜色取 tokens（⑰ 禁硬编码），
    无端口（如离线提示）原样返回。
    """
    if not hint:
        return hint
    weak = tokens.PALETTE["text_tertiary"]
    return _PORT_RE.sub(
        f' · <span style="color:{weak}; font-size:11px">\\1</span>', hint)


def _severity_colors(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给「漏洞风险分布」的每一档补上颜色 —— **颜色唯一出处是 `tokens.SEVERITY`**。

    数据层只给"哪一档、几条"，**不给颜色**（数据层去引 `tokens` 会把"数据"与
    "视觉"两个方向绑死；视觉真相源唯一在 `app/ui/theme/`）。
    认不得的档位落到「信息」那支颜色，不另外编一个。

    ⚠️ 建卡（`_risk_card`）与刷新（`_refresh_overview`）**必须走这同一个函数**：
        分成两份写的话，将来改配色只会改到一处 —— 本项目同类事故出过多次
        （"同一件事两个入口就是事故"）。
    """
    out: list[dict[str, Any]] = []
    for seg in segments:
        fg, _bg = tokens.SEVERITY.get(seg["severity"], tokens.SEVERITY["info"])
        out.append({**seg, "color": fg})
    return out


class ShieldDecoration(QWidget):
    """页面头右侧的轻量品牌装饰（浅蓝圆角底 + 盾牌）。"""

    def __init__(self, size: int = 88, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(size, size)

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(0, 0, self.width(), self.height())

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.PALETTE["primary_soft"]))
        painter.drawRoundedRect(rect, 22, 22)

        painter.setBrush(QColor(tokens.PALETTE["primary_border"]))
        inset = rect.adjusted(11, 11, -11, -11)
        painter.drawRoundedRect(inset, 15, 15)

        icon_size = 40
        pm = icons.pixmap("shield-check", tokens.PALETTE["primary"], icon_size, stroke_width=1.6)
        painter.setOpacity(0.85)
        painter.drawPixmap(
            int((self.width() - icon_size) / 2),
            int((self.height() - icon_size) / 2),
            pm,
        )
        painter.end()


class ProjectContextCard(QFrame):
    """当前项目上下文卡片。

    ## 菜单名单**弹出时现取**（2026-10-09）

    此前名单是**构造期快照** —— 归档 / 新建项目后不重建页面就不更新，
    从旧菜单里还能选中已归档项目（那一步会被静默接受），而顶栏同一时刻已经
    找不到它，两边对不上（`待办与未接入.md` §二.88 登记的真缺口）。
    改成**每次弹出菜单现取一次**（`_options()`）——从根上不会陈旧，
    不再需要"归档后记得也刷一下卡片"这种一定会被漏掉一处的补救。
    """

    def __init__(self, project: str, projects: list[str], on_change=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.setFixedWidth(248)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        #: 构造期名单只作**离线回退**（核心没连上时现取为空）——菜单真正读 `_options()`。
        self._projects = projects
        self._current = project
        self._on_change = on_change

        lay = QVBoxLayout(self)
        # 内边距与行距收紧（2026-10-09 红框）：这张卡决定整个页头带的高度，
        # 它矮一点，页头上下的空白就跟着收一截。
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(3)

        caption = QLabel("当前项目")
        caption.setStyleSheet(
            f"color: {tokens.PALETTE['text_tertiary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        lay.addWidget(caption)

        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(6)
        self._name = QLabel(project)
        self._name.setStyleSheet(
            f"color: {tokens.PALETTE['text_primary']};"
            f" font-size: {tokens.FONT_SIZE['body_lg']}px; font-weight: 600;"
        )
        row_lay.addWidget(self._name, 1)
        row_lay.addWidget(
            IconLabel("chevron-down", tokens.PALETTE["text_tertiary"], 14),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        lay.addWidget(row)

        link = QLabel("切换项目  →")
        link.setStyleSheet(
            f"color: {tokens.PALETTE['primary']};"
            f" font-size: {tokens.FONT_SIZE['caption']}px;"
        )
        lay.addWidget(link)

    def _options(self) -> list[str]:
        """菜单选项 = 「全部项目」+ 未归档项目，**现取不缓存**（见类注释）。

        核心没连上时现取为空 → 退回构造期快照（菜单不至于被削成只剩一项）。
        """
        names = [ALL_PROJECTS, *services.project.selectable_names()]
        if len(names) == 1 and self._projects:
            return [ALL_PROJECTS, *self._projects]
        return names

    def set_project(self, name: str) -> None:
        self._current = name
        self._name.setText(name)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        menu = QMenu(self)
        # 选中态**现读服务层**（全软件唯一状态），不用卡片自己记的 `_current` ——
        # 万一哪条路径漏了回填，勾错一项比名字旧更误导。
        current = services.session.current_project() or self._current
        for name in self._options():
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == current)
        chosen = menu.exec(self.mapToGlobal(QPoint(0, self.height() + 6)))
        if chosen is not None:
            # 先回填显示：哪怕选中的就是当前值，也让卡片的字与选择对齐一次。
            self.set_project(chosen.text())
            # 只有真的换了一个值才写服务层（值没变时不发无谓的广播与提示）。
            if chosen.text() != current and self._on_change:
                self._on_change(chosen.text())
        super().mouseReleaseEvent(event)


class DashboardPage(BasePage):
    """工作台仪表盘。"""

    page_key = "dashboard"

    #: 三列布局（宽窗口）：对应参考设计图的 3×3 网格
    _LAYOUT_WIDE: list[tuple[int, int, str]] = [
        (0, 0, "ov_projects"), (0, 1, "ov_security"), (0, 2, "ov_tasks"),
        (1, 0, "trend"), (1, 1, "risk"), (1, 2, "quick"),
        (2, 0, "recent_projects"), (2, 1, "recent_activity"), (2, 2, "system_status"),
    ]
    #: 两列布局（窄窗口）：保证任何尺寸下都不出现内容裁切
    _LAYOUT_NARROW: list[tuple[int, int, str]] = [
        (0, 0, "ov_projects"), (0, 1, "ov_security"),
        (1, 0, "ov_tasks"), (1, 1, "quick"),
        (2, 0, "trend"), (2, 1, "risk"),
        (3, 0, "recent_projects"), (3, 1, "recent_activity"),
        (4, 0, "system_status"),
    ]
    #: 触发两列布局的内容区宽度阈值
    _NARROW_THRESHOLD = 1060

    #: 宽窗口三列的宽度配比 —— **三列必须相等**（2026-10-02 所有者红框裁定
    #: 「三卡不对称」的真正根因之一：右列曾是 28，比左右两列窄约 22%，
    #: 任务概览卡因此装不下 4 个指标格、StatGrid 退回 3 列，孤格换行复发；
    #: 三列等宽后，右卡与左右两卡宽度相同，StatGrid 行为构造上必然一致）。
    _WIDE_COLUMN_STRETCH: tuple[int, int, int] = (1, 1, 1)

    #: 兜底轮询间隔（毫秒）—— 设计 §6.1.3 明写「**5 秒**轮询兜底」。
    #: 与数字一起被 `audit_ui.py` 的断言盯着（间隔改了要能解释为什么）。
    FALLBACK_POLL_MS = 5000

    #: 三张**数字卡**：卡片 key → (数据层 `overview` 里的字段, 标题, 图标, 列数)。
    #: **一处定义、两处用**：建卡（`_real_card`）与回到首页时重取数值
    #: （`_refresh_overview`）—— 分成两份写的话，改了字段名或列数只改一处，
    #: 就会变成"卡是新的、重取读的是旧字段"这种半死不活的状态。
    _OVERVIEW_CARDS: dict[str, tuple[str, str, str, int]] = {
        "ov_projects": ("projects", "项目概览", "folder", 4),
        "ov_security": ("security", "安全数据概览", "shield", 4),
        # 列数三卡必须一致（对称，2026-10-02 所有者红框裁定）：StatGrid 的
        # 列数是上限、随宽度只收不放，任务卡写 3 时 4 个指标在任何宽度
        # 都 3+1 换行，孤格吊在第二排，与左右两卡不对齐。
        "ov_tasks": ("tasks", "任务概览", "tasks", 4),
    }

    #: 后端未接入时的骨架：九块卡片的 key / 标题 / 图标 / 「将来会显示什么」。
    #: key 与 `_LAYOUT_WIDE` / `_LAYOUT_NARROW` 一一对应，
    #: 因此 `_apply_layout()` 与 `resizeEvent()` 在三列 / 两列之间照常切换。
    _SKELETON_BLOCKS: list[tuple[str, str, str, str]] = [
        ("ov_projects", "项目概览", "folder", "项目总数 · 进行中 · 已完成 · 高风险"),
        # ⚠️ 这四格必须与协议 `SecurityStats` 的四个字段**逐一对上**（资产 / 漏洞 / 严重 / 高危），
        # 也与数据层实际填的四个标签一致 —— `audit_ui.py` 有一条跨源断言盯着这一点。
        # 这里原写的是「资产总数 · 新增资产 · 漏洞总数 · 高风险漏洞」：
        # 「新增资产」需要先定「最近多久算新增」（未定义的产品概念，故不实现、不脑补）；
        # 「高风险漏洞」把严重与高危合成一个数、丢掉了信息 —— 一并改准。
        ("ov_security", "安全数据概览", "shield", "资产总数 · 漏洞总数 · 严重 · 高危"),
        ("ov_tasks", "任务概览", "tasks", "运行中 · 等待中 · 已完成 · 失败"),
        ("trend", "安全态势趋势", "chart-line", "资产数 / 漏洞数 / 任务数的走势曲线"),
        ("risk", "漏洞风险分布", "chart-pie",
         "按严重程度的占比：严重 / 高危 / 中危 / 低危 / 信息"),
        ("quick", "快速操作", "zap",
         "创建项目 · 启动扫描 · AI 助手 · 创建任务 · 管理资产 · 查看漏洞"),
        ("recent_projects", "最近项目", "folder", "最近更新的项目及其状态"),
        ("recent_activity", "最近活动", "activity", "最近发生的任务与安全事件"),
        ("system_status", "系统状态", "server", "Go Engine · 工具集 · AI 模型 · RAG · MCP"),
    ]

    def __init__(self, window: QWidget | None = None):
        # 首页页头只有一行问候 + 项目卡，比其他页的「标题+说明」头矮 ——
        # 顶部留白与「页头 ↔ 内容」间距相应收窄（2026-10-09 所有者两轮红框：
        # 页头空白偏多 → 整页要在常见屏幕下一屏放下、不出滚动条），
        # 其余页面的默认留白不受影响。
        super().__init__(window, margins=(20, 10, 20, 14), spacing=10)
        self._data = services.dashboard.overview()
        self._cards: dict[str, Card] = {}
        #: 数字卡 key → (数据字段, 那个卡的统计网格)。回到首页时按它就地更新数值。
        self._overview_grids: dict[str, tuple[str, StatGrid]] = {}
        #: 风险分布卡那两个**自绘**控件 —— 刷新时就地改值（见
        #: `charts.DonutChart.set_segments`）。与数字卡同一批刷新：两处的数字
        #: 同源，只刷一处会出现"上面总数涨了、下面环形图不动"的自相矛盾。
        #: 只在数据层给了 `risk` 这一块时才有值。
        self._risk_donut: DonutChart | None = None
        self._risk_legend: DonutLegend | None = None
        self._columns = 0

        # 兜底心跳（§6.1.3「5 秒轮询兜底」）：**没有事件时**最多 5 秒也重取一次数字。
        # ⚠️ 定时器一直跑、在 tick 里判可见性 —— Qt 的定时器不管控件藏没藏都会响，
        #    不判可见性就会让"没人在看的首页"一直发 RPC（白烧 CPU 与查询）。
        self._fallback = QTimer(self)
        self._fallback.setInterval(self.FALLBACK_POLL_MS)
        self._fallback.timeout.connect(self._on_fallback_tick)
        self._fallback.start()

        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        if not backend_state.BACKEND_READY:
            # 仪表盘整页都依赖后端聚合数据（统计数字 / 趋势图 / 活动流 / 系统状态），
            # 没有任何一块能凭界面自身渲染出来，所以不去读这些数据 ——
            # 否则会在 data["..."] 处 KeyError，那是"界面故障"，与"功能没做"是两回事。
            #
            # 但**不能整页只放一句话**：仪表盘是首页，长期一片空白会让人误以为
            # 项目坏了（真实发生过）。改为保留 3×3 九块卡片骨架 ——
            # 每块照常显示标题与图标，内容区写明"这块将来会显示什么"。
            self._build_skeleton()
            return

        self.add(self._build_header_band())
        self.add(self._build_grid(), 1)
        self._apply_layout(3)

    # -----------------------------------------------------------------
    # 后端未接入时的骨架
    # -----------------------------------------------------------------
    def _build_skeleton(self) -> None:
        self.add(self._build_skeleton_header())
        self.add(self._build_skeleton_grid(), 1)
        self._apply_layout(3)

    def _build_skeleton_header(self) -> QWidget:
        """骨架页头：不显示问候语（那是后端数据），只说明为什么是空的。"""
        band = QWidget()
        band.setMinimumHeight(74)
        lay = QHBoxLayout(band)
        # 与真页头同款：上下零边距、文字块垂直居中（2026-10-09 红框同批修）。
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(16)

        # 方案 D 同款：盾牌在文本块左侧（离线/在线一个摆法）。
        self.shield = ShieldDecoration(64)
        lay.addWidget(self.shield, 0, Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(7)

        title = QLabel("仪表盘")
        title.setObjectName("GreetingTitle")
        text_box.addWidget(title)

        # 骨架态 = **核心没连上**（不是"功能没做"）—— 用核心离线那一条文案，
        # 别让使用者以为是这个功能还没开发（见 backend.empty_state_notice）。
        subtitle = QLabel(CORE_OFFLINE_DESC)
        subtitle.setObjectName("GreetingSubtitle")
        subtitle.setWordWrap(True)
        text_box.addWidget(subtitle)
        text_box.addStretch(1)

        lay.addLayout(text_box, 1)
        lay.setAlignment(text_box, Qt.AlignmentFlag.AlignVCenter)

        # 骨架态**不建项目卡片**：它的选项来自后端项目名单，后端未接入时名单为空，
        # 一个点不动的下拉框比没有更糟。当前项目在顶部栏已有一处入口。
        return band

    def _build_skeleton_grid(self) -> QWidget:
        holder = QWidget()
        self._grid = QGridLayout(holder)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(16)
        # 行距 12：三行卡片的行距略小于列距是常见的紧凑版式；
        # 整页一屏放下（2026-10-09 红框）主要就靠这里 + 各卡最小高度一起收。
        self._grid.setVerticalSpacing(12)

        self._cards = {
            key: self._skeleton_card(title, icon, hint)
            for key, title, icon, hint in self._SKELETON_BLOCKS
        }
        return holder

    @staticmethod
    def _skeleton_card(title: str, icon: str, hint: str) -> Card:
        """一块「这里没有东西可显示」的占位卡。

        ⚠️⚠️ 这个函数被**两条含义相反的路**共用，所以标题**绝不能写死**：

            ① `_build_skeleton()`（整页骨架，由 `if not BACKEND_READY` 守卫）
               —— 核心**没连上** → 该说「核心未连接」；
            ② `_build_grid()` 里的 `self._real_card(key) or self._skeleton_card(...)`
               —— 核心**已连上**，只是这一块还没有数据来源 → 该说「功能未完成开发」。

        回归背景（2026-10-08 真机截图）：2026-10-02 的 `755e81c` 为了修①
        （当时核心起不来，九张卡说「功能没做」与页头说「连不上核心」打架）
        把这里写死成 `CORE_OFFLINE_TITLE`，**没发现②共用同一个函数** ——
        于是真机上核心明明连着（页头写着「已连接本机核心」），
        趋势 / 风险分布 / 快速操作三张卡却谎报「核心未连接」。
        离线态的两条验收断言都抓不到它：`audit_ui` 只在离线跑（那时是对的），
        `check_backend_ui` 那条只验"有没有占位控件"、不验写的是什么字。

        故改为在**构造这一刻**问 `backend_state.empty_state_notice()`（全仓唯一出处），
        由它按当前 `BACKEND_READY` 二选一 —— 两条路各自拿到正确的那一句。
        """
        notice_title, _ = backend_state.empty_state_notice()
        card = Card(title=title, icon=icon, icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=10)
        card.add(
            EmptyState(
                icon=icon,
                title=notice_title,
                description=hint,
                compact=True,
            ),
            1,
        )
        return card

    # -----------------------------------------------------------------
    def _build_header_band(self) -> QWidget:
        data = self._data

        band = QWidget()
        band.setMinimumHeight(74)
        lay = QHBoxLayout(band)
        # 上下不再额外加空（2026-10-09 红框：页头上方空白偏多）——
        # 与顶栏 / 内容区的距离交给页面级 margins 与 spacing 统一控制。
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(16)

        # 方案 D（2026-10-02 所有者选定）：盾牌挪到问候语左侧当视觉锚点、
        # 缩为 64px —— 左"盾牌+问候"成组，右端只留项目卡（骨架页头同款）。
        self.shield = ShieldDecoration(64)
        lay.addWidget(self.shield, 0, Qt.AlignmentFlag.AlignVCenter)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(7)

        # SagePT 为工具型单用户客户端，问候语不携带任何用户身份
        greeting = QLabel(f"{_greeting()} 👋")
        greeting.setObjectName("GreetingTitle")
        text_box.addWidget(greeting)

        # 副标题说明"数据从哪来、连没连上" —— 使用者最需要知道的就是这个；
        # 其中的 IP:端口 弱化为浅色小字（排障信息不删、不抢眼）。
        subtitle = QLabel(_weaken_port(
            data.get("runtime", {}).get("hint") or "已连接本机核心"))
        subtitle.setObjectName("GreetingSubtitle")
        subtitle.setWordWrap(True)
        text_box.addWidget(subtitle)
        text_box.addStretch(1)

        lay.addLayout(text_box, 1)
        # 项目卡比问候语高：余量不再整块堆在文字下方（红框 2），改为
        # 文字块垂直居中，与左侧盾牌、右侧项目卡共享同一视觉中线。
        lay.setAlignment(text_box, Qt.AlignmentFlag.AlignVCenter)

        # ⚠️ 用 `selectable_names()`（**不含已归档**）：这张卡片和顶栏切换器是同一件事
        #    —— "当前在哪个项目里工作"。归档项目不在可选名单里，也不该显示成"当前"
        #    （核心会拒绝在它下面做任何新写入）。**筛选下拉**仍用 `project_names()`。
        #    第一项固定是「全部项目」（默认值；语义 = 不筛项目 / 看全部）。
        names = [ALL_PROJECTS, *services.project.selectable_names()]
        current = services.session.current_project()
        if current not in names:
            # 还没选过 / 值已失效（归档后到主窗口落回之间）→ 默认就是「全部项目」
            current = ALL_PROJECTS
        self.project_card = ProjectContextCard(
            current,
            names,
            on_change=self._on_project_changed,
        )
        lay.addWidget(self.project_card, 0, Qt.AlignmentFlag.AlignVCenter)
        return band

    # -----------------------------------------------------------------
    def _build_grid(self) -> QWidget:
        holder = QWidget()
        self._grid = QGridLayout(holder)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(16)
        self._grid.setVerticalSpacing(12)

        # 九块逐块决定：有真数据用真卡片，没有就沿用占位骨架。
        # key 与 `_LAYOUT_WIDE` / `_LAYOUT_NARROW` 一一对应，布局逻辑不受影响。
        self._cards = {
            key: (self._real_card(key) or self._skeleton_card(title, icon, hint))
            for key, title, icon, hint in self._SKELETON_BLOCKS
        }
        return holder

    def _real_card(self, key: str) -> Card | None:
        """有真数据就返回对应的卡片，没有则返回 None（调用方显示占位）。

        **判断依据是数据层有没有返回这一块**，不是在页面里写死"哪块有哪块没有"。
        因此后台哪天能提供资产 / 漏洞 / 趋势 / 活动流了，只要数据层补上对应字段，
        这里自动换成真卡片，不需要再改页面。
        """
        data = self._data
        overview = data.get("overview", {})

        if key in self._OVERVIEW_CARDS:
            field, title, icon, columns = self._OVERVIEW_CARDS[key]
            if field in overview:
                return self._overview_card(key, title, icon, overview[field], columns)
        if key == "trend" and "trend" in data:
            return self._trend_card()
        if key == "risk" and "risk" in data:
            return self._risk_card()
        if key == "quick" and "quick_actions" in data:
            return self._quick_action_card()
        if key == "recent_projects" and "recent_projects" in data:
            return self._recent_projects_card()
        if key == "recent_activity" and "recent_activities" in data:
            return self._recent_activity_card()
        if key == "system_status" and "system_status" in data:
            return self._system_status_card()
        return None

    def _apply_layout(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns

        for card in self._cards.values():
            self._grid.removeWidget(card)
        for row in range(8):
            self._grid.setRowStretch(row, 0)
        for col in range(3):
            self._grid.setColumnStretch(col, 0)

        spec = self._LAYOUT_WIDE if columns == 3 else self._LAYOUT_NARROW
        for row, col, key in spec:
            self._grid.addWidget(self._cards[key], row, col)
            self._cards[key].show()

        if columns == 3:
            for _col, _stretch in enumerate(self._WIDE_COLUMN_STRETCH):
                self._grid.setColumnStretch(_col, _stretch)
            self._grid.setRowStretch(1, 1)
            self._grid.setRowStretch(2, 1)
        else:
            self._grid.setColumnStretch(0, 1)
            self._grid.setColumnStretch(1, 1)
            self._grid.setRowStretch(3, 1)
            self._grid.setRowStretch(4, 1)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if not self._cards:
            return
        content_width = self.width() - 40
        self._apply_layout(2 if content_width < self._NARROW_THRESHOLD else 3)
        self.shield.setVisible(content_width >= 880)

    # -----------------------------------------------------------------
    def _overview_card(self, key: str, title: str, icon: str,
                       specs: list[dict], columns: int) -> Card:
        """一张数字卡。

        顺手记下"这张卡的数字来自哪个字段"（`_overview_grids`）——
        回到首页时按它就地重取，见 `_refresh_overview()`。
        """
        card = Card(title=title, icon=icon, icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=12)
        grid = card.add(build_stat_grid(specs, columns=columns))
        card.add_stretch(1)
        field = self._OVERVIEW_CARDS[key][0]
        self._overview_grids[key] = (field, grid)
        return card

    #: 趋势三条线的颜色（视觉真相源在 tokens，数据层不带颜色 —— 与风险分布
    #: 环形图同一条纪律）。
    _TREND_COLORS = {"资产": "primary", "漏洞": "danger", "任务": "info"}

    def _trend_series(self, trend: dict[str, Any]) -> list[dict[str, Any]]:
        """数据层的裸序列 → 带颜色的渲染序列（颜色只在界面侧给一次）。"""
        return [
            {**s, "color": tokens.PALETTE.get(self._TREND_COLORS.get(s["name"], ""),
                                             tokens.PALETTE["primary"])}
            for s in trend["series"]
        ]

    def _trend_card(self) -> Card:
        trend = self._data["trend"]
        card = Card(title="安全态势趋势", icon="chart-line",
                    icon_color=tokens.PALETTE["primary"], padding=12, spacing=10)
        assert card.header is not None

        series = self._trend_series(trend)
        card.header.add_extra(LineLegend(series))
        # 范围切换**真生效**（★ 2026-10-26 趋势批）：换档重取数据、就地换图
        #（不重建整卡 —— 卡片在格子里，重建会闪）。
        self._trend_select = Select(["近 7 天", "近 30 天", "近 90 天"],
                                    width=108, variant="filled")
        self._trend_select.setCurrentText(trend["range"])
        self._trend_select.currentTextChanged.connect(self._on_trend_range)
        card.header.add_extra(self._trend_select)

        # y 轴自适应（不用设计稿的 0~1500 固定刻度 —— 那是 mock 值；
        # 真数据的量级由真数据决定，0 基线保留）。
        self._trend_chart = LineChart(trend["labels"], series,
                                      y_min=0, y_ticks=5)
        self._trend_chart.setMinimumHeight(132)
        card.add(self._trend_chart, 1)
        # 点太少（启用第一天）画不成走势：如实说明，不画一条"一个点"的假线。
        self._trend_note = QLabel(self._trend_note_text(trend))
        self._trend_note.setObjectName("SettingDesc")
        self._trend_note.setWordWrap(True)
        self._trend_note.setVisible(trend.get("days_count", 0) < 2)
        card.add(self._trend_note)
        return card

    def _trend_note_text(self, trend: dict[str, Any]) -> str:
        n = trend.get("days_count", 0)
        return (f"趋势从今天开始记（每天一个点，已记 {n} 天）—— 历史不回填，"
                "随着日常使用曲线会长出来。")

    def _on_trend_range(self, value: str) -> None:
        """范围切换：按档位重取 + 就地换图与说明。"""
        days = {"近 7 天": 7, "近 30 天": 30, "近 90 天": 90}.get(value, 7)
        try:
            trend = services.dashboard.trend(days=days)
        except Exception:  # noqa: BLE001 - 取不到保持原图，不闪空白
            self.toast("趋势数据取不到（核心可能刚断开），保持当前范围")
            return
        series = self._trend_series(trend)
        new_chart = LineChart(trend["labels"], series, y_min=0, y_ticks=5)
        new_chart.setMinimumHeight(132)
        lay = self._trend_chart.parentWidget().layout()
        if lay is not None:
            lay.replaceWidget(self._trend_chart, new_chart)
            self._trend_chart.deleteLater()
            self._trend_chart = new_chart
        self._trend_note.setText(self._trend_note_text(trend))
        self._trend_note.setVisible(trend.get("days_count", 0) < 2)
        self.toast(f"趋势范围：{value}")

    def _risk_card(self) -> Card:
        risk = self._data["risk"]
        segments = _severity_colors(risk["segments"])

        card = Card(title="漏洞风险分布", icon="chart-pie",
                    icon_color=tokens.PALETTE["primary"], padding=12, spacing=10)

        body = QWidget()
        lay = QHBoxLayout(body)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(14)

        # 两个控件都记在实例上：回到首页 / 事件到达时要**就地改值**，
        # 不重建（重建会闪，见 `charts.DonutChart.set_segments`）。
        # 环形图 152 → 128（2026-10-09 红框：整页一屏放下；缩小后仍是
        # 该卡的视觉主体，与图例的字号层级保持协调）。
        self._risk_donut = DonutChart(
            segments,
            center_value=str(risk["total"]),
            center_label="漏洞总数",
            thickness=22,
            size=128,
        )
        lay.addWidget(self._risk_donut, 0, Qt.AlignmentFlag.AlignVCenter)

        self._risk_legend = DonutLegend(segments)
        lay.addWidget(self._risk_legend, 1, Qt.AlignmentFlag.AlignVCenter)
        card.add(body, 1)
        return card

    def _quick_action_card(self) -> Card:
        actions = []
        for action in self._data["quick_actions"]:
            item = dict(action)
            page_key = item.pop("page", None)
            item["on_click"] = (
                (lambda key=page_key: self.navigate(key)) if page_key else None
            )
            actions.append(item)

        card = Card(title="快速操作", icon="zap", icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=10)
        card.add(QuickActionGrid(actions, columns=2), 1)
        return card

    def _recent_projects_card(self) -> Card:
        card = Card(title="最近项目", icon="folder", icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=10)
        assert card.header is not None
        card.header.add_link("更多", on_click=lambda: self.navigate("project_management"))

        columns = [
            Column("name", "项目名称", kind="icon_text", stretch=True),
            Column("status", "状态", kind="badge", width=68),
            Column("updated", "更新时间", kind="muted", width=122),
        ]
        rows = []
        for row in self._data["recent_projects"]:
            rows.append(
                {
                    "name": {
                        "text": row["name"],
                        "icon": "folder",
                        "color": tokens.PALETTE["primary"],
                    },
                    "status": make_badge_spec(
                        row["status"], _PROJECT_STATUS_TONE.get(row["status"], "neutral")
                    ),
                    "updated": row["updated"],
                }
            )

        # 行高 38 → 30、表头 34 → 30：本卡的 230 点最小高度曾是整页滚动
        # 的最大单一来源（2026-10-09 红框：整页一屏放下）。最小高度改为
        # **按实际行数现算** —— 行数少时卡片自然更矮，不再常年占满 230。
        row_h, header_h = 30, 30
        table = DataTable(columns, rows, row_height=row_h, header_height=header_h,
                          font_size=tokens.FONT_SIZE["small"])
        table.setMinimumHeight(header_h + len(rows) * row_h)
        table.rowActivated.connect(
            lambda _row: self.navigate("project_management")
        )
        card.add(table, 1)
        return card

    def _recent_activity_card(self) -> Card:
        card = Card(title="最近活动", icon="activity", icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=10)
        assert card.header is not None
        card.header.add_link("更多", on_click=lambda: self.navigate("task_center"))
        items = self._data["recent_activities"]
        if items:
            card.add(ActivityList(items), 1)
        else:
            # 事件是核心内存里的通知，不落库：启动后没动静就是没有，如实说
            card.add(EmptyState(
                icon="activity",
                title="核心启动后暂无新活动",
                description="活动只保留本次运行内的记录：建项目、跑任务等操作会出现在这里。",
                compact=True,
            ), 1)
        return card

    def _system_status_card(self) -> Card:
        card = Card(title="系统状态", icon="server", icon_color=tokens.PALETTE["primary"],
                    padding=12, spacing=10)
        assert card.header is not None
        card.header.add_link(
            # 没有独立的系统状态详情页；版本与审计链状态在侧边栏底部常驻可见
            "更多",
            on_click=lambda: self.toast(
                "核心版本与审计链状态见左侧边栏底部", icon="info"
            ),
        )
        # 列表吃满卡片剩余高度（stretch=1）：卡片本身的高度由**同排最高的那张卡**
        # 决定（「最近项目」里的表格要求 230 点），多出来的余量由 `StatusList`
        # **摊进行与行之间**，不再整块堆在末行下方（2026-10-02 所有者红框裁定，
        # 方案 2 —— 详见 `components/lists.py::StatusList` 的类注释）。
        card.add(StatusList(self._data["system_status"]), 1)
        return card

    # -----------------------------------------------------------------
    def _on_project_changed(self, name: str) -> None:
        setter = getattr(self.window_ref, "set_current_project", None)
        if callable(setter):
            setter(name)
        # 改前写「（Mock 数据，后端接入后生效）」—— 假数据已删除，这句不再成立。
        # 切换当前项目是界面自己的上下文设定，**确实立即生效**，故不加"未接入"的注脚。
        # 取数重取**不在这里做**：状态写进服务层后，由主窗口统一回调
        # `on_project_changed()`（顶栏下拉那条路也要走同一份逻辑）。
        # 提示语与顶栏那条路共用 `project_switch_toast`（唯一出处）。
        self.toast(project_switch_toast(name))

    def on_project_changed(self) -> None:
        """当前项目变了 → 三张数字卡 + 漏洞风险分布按新项目口径重取。

        ⚠️ **必须立刻重取**：这两块显示的分别是"当前项目里有几条资产 / 漏洞"
        与"当前项目按严重程度怎么分布"（口径见 `services.dashboard.overview()`）。
        不重取就会继续显示**上一个项目**的数字 —— 那正是"切了项目、数据没变"
        这个缺陷在界面上的样子（2026-10-08 修）。

        口径对「全部项目」自动成立：它经 `current_project_id()` 出来是空串，
        即"不筛项目"（全平台数字）—— 与"所有信息都显示"的语义一致。

        就地改数值、不重建卡片（`_refresh_overview()`），与事件驱动 / 5 秒兜底
        走**同一条**路径，因此三处行为天然一致。
        「项目概览 / 最近项目 / 系统状态」不随当前项目变（全平台口径），不动。
        """
        self._refresh_overview()

    def _sync_project_card(self) -> None:
        """把卡片显示的"当前项目"对齐到服务层（回到首页时兜一次）。

        为什么需要：项目在**别的页面**被切换（或在项目管理页被归档、主窗口把
        上下文落回默认值）时，主窗口只回填**当前页**的卡片 —— 当时首页不在台前，
        它的卡片会停在旧名字上。回到首页对齐一次，卡片与数字就不会各说各话。

        ⚠️ 离线骨架态**没有这张卡片**（见 `_build_skeleton_header` 的说明），
        所以用 `getattr` 而不是直接摸属性。
        """
        card = getattr(self, "project_card", None)
        if card is None:
            return
        card.set_project(services.session.current_project() or ALL_PROJECTS)

    def on_enter(self) -> None:
        if self._pane is not None:
            self._pane.scroll_to_top()
        self._sync_project_card()
        self._refresh_overview()
        self._refresh_activities()

    # -----------------------------------------------------------------
    # 自动刷新：事件驱动为主（on_core_events）+ 5 秒兜底（_on_fallback_tick）
    # -----------------------------------------------------------------
    def on_core_events(self) -> None:
        """核心有变化 → 立刻重取三张数字卡（设计 §6.1.3「事件驱动刷新为主」）。

        **只重取数字卡**，不碰活动卡、不重建任何卡、不动滚动位置 ——
        事件流很密（任务进度也推进来），整卡重换会闪。
        """
        self._refresh_overview()

    def _on_fallback_tick(self) -> None:
        """5 秒兜底：没有事件到达时也让数字跟上（设计 §6.1.3「轮询兜底」）。

        为什么必须有兜底：事件是**通知**、不落库也不补发，流断过或某次变化
        没产生事件时，只靠事件驱动的数字会**一直停在旧值**上 —— 那正是
        本页当初"数字会说谎"的老毛病。

        ⚠️ 只在**本页当前可见**时才取数：Qt 定时器不管页面藏没藏都会响，
        不判可见性 = 别的页面开着的时候首页也在每 5 秒发一次聚合查询。
        """
        if not self.isVisible():
            return
        self._refresh_overview()

    # -----------------------------------------------------------------
    def _refresh_overview(self) -> None:
        """重取三张数字卡（回到首页 / 事件到达 / 5 秒兜底，三条路径共用）。

        ⚠️ **为什么必须重取**：数字卡原先是**构造期快照** —— 软件开着的时候
        扫出一堆资产 / 漏洞，回到首页看到的还是**启动那一刻的 0**，
        那看起来就是"系统里什么都没有"，而实际上有。

        ⚠️ **为什么只改数值、不重建卡片**：设计 §6.1.3 要求「绝不整页刷新」——
        重建会闪、会丢滚动位置。这里走 `StatGrid.set_values()` **就地**改标签，
        控件树与布局参数一个不动 —— 与 `_refresh_activities()` 的"换卡不入格"同一原则。

        ⚠️ **取不到数据时保持原样**（不把数字清成 0）："取不到"与"真的是 0"
        是两件事，显示 0 会变成一句假结论。

        其余卡片（趋势 / 最近项目 / 系统状态）保持构造期快照：本方法不重建
        它们中的任何一张。趋势自 2026-10-26 起有真数据（每日快照，天级粒度
        跟着 5 秒心跳刷没有意义 —— 今天那一行由核心在读/维护轮现记）；
        最近项目 / 系统状态同样已有真数据，只是不跟着这 5 秒心跳刷新。

        ⚠️ **「风险分布」是例外 —— 它跟着一起刷**：那张卡显示的总数与上面的
        「安全数据概览 · 漏洞总数」来自同一份数据，只刷一处就会出现
        "上面涨了、下面环形图不动"的自相矛盾。刷法是**就地改值**（不重建卡片）。
        """
        if not backend_state.BACKEND_READY or not self._overview_grids:
            return
        data = services.dashboard.overview()
        overview = data.get("overview", {})
        # 新数字**同时写回 `self._data`** —— 否则这个实例存的数据与它显示出来的
        # 数字是两回事，后来的人按 `self._data` 判断"界面上是什么"就会看错。
        self._data["overview"] = overview
        for key, (field, grid) in self._overview_grids.items():
            specs = overview.get(field)
            if not specs:
                # 数据层这次没给这一块 → **保持原样**，不把数字清成 0：
                # "取不到"与"真的是 0"是两件事，显示 0 会变成一句假结论。
                continue
            grid.set_values([str(spec["value"]) for spec in specs])

        # 风险分布跟数字卡同一批刷（理由见 docstring）。同样地，取不到就保持原样。
        risk = data.get("risk")
        if risk and self._risk_donut is not None and self._risk_legend is not None:
            self._data["risk"] = risk
            segments = _severity_colors(risk["segments"])
            self._risk_donut.set_segments(segments, center_value=str(risk["total"]))
            self._risk_legend.set_segments(segments)

    # -----------------------------------------------------------------
    def _refresh_activities(self) -> None:
        """回到首页时重取「最近活动」—— 活动是时间线，陈旧列表没有意义。

        只有活动卡**换整张卡**（活动条数会变，网格里换卡不入格，布局参数照旧）；
        数字卡**不换卡**，只就地改数值（见 `_refresh_overview()`）。

        ⚠️ **这一块刻意不跟着事件流刷**（2026-09-21）：事件很密（任务进度也推），
        每次换整张卡会闪；而"回到首页时看一眼"已经够用。要让它也实时，
        得先把"换卡"改成"就地改列表"，那是另一批活 —— 现在不做，也不假装做了。
        """
        if not backend_state.BACKEND_READY or "recent_activity" not in self._cards:
            return
        activities = services.dashboard.recent_activities()
        if activities is None:
            return
        self._data["recent_activities"] = activities
        old = self._cards["recent_activity"]
        new = self._recent_activity_card()
        self._cards["recent_activity"] = new
        self._grid.replaceWidget(old, new)
        old.deleteLater()
        new.show()
