"""项目工作空间 · 仪表盘（当前项目作用域）。"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..components.card import Card
from ..components.charts import DonutChart, DonutLegend
from ..theme import tokens
from ..widgets.badge import StatusBadge
from ..widgets.base import ElidedLabel, IconBox, IconLabel, rich_text, stretch_spacer
from ..widgets.button import LinkButton, PrimaryButton, SecondaryButton
from ..widgets.empty_state import EmptyState
from ...infrastructure.providers import backend as backend_state
from ...services import services
from ...services.workspace import WorkspaceSnapshot
from ..project_context import active_project
from .base import BasePage

_TASK_STATUS_TONE = {
    "运行中": "primary",
    "等待中": "warning",
    "结果待确认": "warning",
    "已完成": "success",
    "失败": "danger",
    "已取消": "neutral",
    "已中断": "danger",
}

_METRIC_DEFS = [
    ("tasks", "进行中任务", "play", "primary"),
    ("vulns", "项目漏洞", "bug", "danger"),
    ("assets", "项目资产", "database", "success"),
    ("knowledge", "项目知识", "book", "purple"),
]


def _severity_colors(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给风险分布每一档补色，颜色唯一出处为 tokens.SEVERITY。"""

    out: list[dict[str, Any]] = []
    for seg in segments:
        fg, _bg = tokens.SEVERITY.get(
            str(seg.get("severity") or "info"), tokens.SEVERITY["info"]
        )
        out.append({**seg, "color": fg})
    return out


class MetricCard(QFrame):
    """仪表盘顶部指标卡。"""

    def __init__(
        self,
        key: str,
        label: str,
        icon: str,
        tone_name: str,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.key = key
        self.setObjectName("MetricCard")
        self.setMinimumHeight(98)

        fg, _bg = tokens.tone(tone_name)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(15, 13, 15, 12)
        lay.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(7)
        icon_frame = QFrame()
        icon_frame.setObjectName("MetricIcon")
        icon_frame.setProperty("tone", tone_name)
        icon_frame.setFixedSize(25, 25)
        icon_lay = QHBoxLayout(icon_frame)
        icon_lay.setContentsMargins(0, 0, 0, 0)
        icon_lay.addWidget(IconLabel(icon, fg, 14), 0, Qt.AlignmentFlag.AlignCenter)
        top.addWidget(icon_frame, 0, Qt.AlignmentFlag.AlignVCenter)
        label_widget = QLabel(label)
        label_widget.setObjectName("MetricLabel")
        top.addWidget(label_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        lay.addLayout(top)

        lay.addSpacing(9)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.value_label = QLabel("—")
        self.value_label.setObjectName("MetricValue")
        row.addWidget(self.value_label, 0, Qt.AlignmentFlag.AlignBaseline)
        self.hint_label = ElidedLabel("")
        self.hint_label.setObjectName("MetricHint")
        row.addWidget(self.hint_label, 1, Qt.AlignmentFlag.AlignBaseline)
        lay.addLayout(row)
        lay.addStretch(1)

    def set_value(self, value: str, hint: str) -> None:
        self.value_label.setText(value)
        self.hint_label.setText(hint)
        self.hint_label.setToolTip(hint)


class _TaskTableHeader(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("TaskTableHeader")
        self.setFixedHeight(30)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 0, 9, 0)
        lay.setSpacing(8)
        specs = [("任务", 0), ("来源", 86), ("状态", 84), ("开始时间", 118)]
        for title, width in specs:
            label = QLabel(title)
            label.setObjectName("TaskHeaderLabel")
            if width:
                label.setFixedWidth(width)
                lay.addWidget(label)
            else:
                lay.addWidget(label, 1)


class _TaskRow(QFrame):
    def __init__(self, row: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("TaskRow")
        self.setMinimumHeight(50)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 6, 9, 6)
        lay.setSpacing(8)

        primary = tokens.tone("primary")
        lay.addWidget(
            IconBox("tasks", primary[0], primary[1], size=28, icon_size=14),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )

        main = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(2)
        title = ElidedLabel(str(row.get("name") or "未命名任务"))
        title.setObjectName("TaskRowTitle")
        main.addWidget(title)
        kind = str(row.get("type") or "任务")
        sub = ElidedLabel(kind)
        sub.setObjectName("TaskRowSub")
        main.addWidget(sub)
        lay.addLayout(main, 1)

        source = QLabel(str(row.get("source") or "—"))
        source.setObjectName("TaskCell")
        source.setFixedWidth(86)
        lay.addWidget(source, 0, Qt.AlignmentFlag.AlignVCenter)

        status_text = str(row.get("status") or "未知状态")
        badge = StatusBadge(
            status_text,
            tone_name=_TASK_STATUS_TONE.get(status_text, "neutral"),
        )
        badge_host = QWidget()
        badge_host.setFixedWidth(84)
        badge_lay = QHBoxLayout(badge_host)
        badge_lay.setContentsMargins(0, 0, 0, 0)
        badge_lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        badge_lay.addStretch(1)
        lay.addWidget(badge_host, 0, Qt.AlignmentFlag.AlignVCenter)

        started = QLabel(str(row.get("started") or "—"))
        started.setObjectName("TaskCell")
        started.setFixedWidth(118)
        lay.addWidget(started, 0, Qt.AlignmentFlag.AlignVCenter)


class DashboardPage(BasePage):
    """项目仪表盘：当前项目真实统计、优先任务、风险分布与作用域说明。"""

    page_key = "dashboard"
    FALLBACK_POLL_MS = 5000

    def __init__(self, window: QWidget | None = None):
        super().__init__(window, margins=(28, 20, 28, 22), spacing=14)
        self._data: dict[str, Any] = {}
        self._metric_cards: dict[str, MetricCard] = {}
        self._risk_donut: DonutChart | None = None
        self._risk_legend: DonutLegend | None = None
        self._tasks: list[dict[str, Any]] = []
        self._offline = not backend_state.BACKEND_READY

        self._build()

        self._fallback = QTimer(self)
        self._fallback.setInterval(self.FALLBACK_POLL_MS)
        self._fallback.timeout.connect(self._on_fallback_tick)
        self._fallback.start()

        self._refresh_all(include_tasks=True)

    # ------------------------------------------------------------------
    def _project_snapshot(self) -> WorkspaceSnapshot | None:
        return active_project(self)

    def _project_name(self) -> str:
        snapshot = self._project_snapshot()
        if snapshot is None:
            return "当前项目"
        return snapshot.project_name or snapshot.project_id or "当前项目"

    # ------------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._build_header())
        self.add(self._build_metrics())
        self.add(self._build_dashboard_body(), 1)

    def _build_header(self) -> QWidget:
        band = QWidget()
        lay = QHBoxLayout(band)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(5)

        self.scope_kicker = QLabel("")
        self.scope_kicker.setObjectName("ScopeKicker")
        copy.addWidget(self.scope_kicker)

        title = QLabel("仪表盘")
        title.setObjectName("WorkspacePageTitle")
        copy.addWidget(title)

        self.scope_subtitle = QLabel("")
        self.scope_subtitle.setObjectName("PageDescription")
        self.scope_subtitle.setWordWrap(True)
        copy.addWidget(self.scope_subtitle)
        lay.addLayout(copy, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(9)
        tasks_btn = SecondaryButton("查看任务中心", icon="tasks")
        tasks_btn.clicked.connect(lambda: self.navigate("task_center"))
        actions.addWidget(tasks_btn)
        new_task_btn = PrimaryButton("新建任务", icon="plus")
        new_task_btn.clicked.connect(self._open_new_task)
        actions.addWidget(new_task_btn)
        lay.addLayout(actions)
        return band

    def _build_metrics(self) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)
        for key, label, icon, tone_name in _METRIC_DEFS:
            card = MetricCard(key, label, icon, tone_name)
            self._metric_cards[key] = card
            lay.addWidget(card, 1)
        return holder

    def _build_dashboard_body(self) -> QWidget:
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        lay.addWidget(self._build_tasks_card(), 3)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(14)
        right_lay.addWidget(self._build_risk_card())
        right_lay.addWidget(self._build_scope_card(), 1)
        lay.addWidget(right, 2)
        return holder

    def _build_tasks_card(self) -> Card:
        card = Card(
            title="优先处理任务",
            icon="tasks",
            icon_color=tokens.PALETTE["primary"],
            subtitle="仅显示当前项目内的任务与状态",
            padding=16,
            spacing=10,
        )
        assert card.header is not None
        card.header.add_link(
            "查看全部", on_click=lambda: self.navigate("task_center")
        )
        card.add(_TaskTableHeader())
        self._task_rows_host = QWidget()
        self._task_rows_lay = QVBoxLayout(self._task_rows_host)
        self._task_rows_lay.setContentsMargins(0, 0, 0, 0)
        self._task_rows_lay.setSpacing(0)
        card.add(self._task_rows_host, 1)
        self._tasks_empty = EmptyState(
            icon="tasks",
            title="当前项目暂无任务",
            description="在信息探测或任务中心创建的任务会出现在这里。",
            compact=True,
        )
        card.add(self._tasks_empty, 1)
        return card

    def _build_risk_card(self) -> Card:
        card = Card(
            title="漏洞风险分布",
            icon="chart-pie",
            icon_color=tokens.PALETTE["primary"],
            subtitle="当前项目 · 严重程度分布",
            padding=16,
            spacing=10,
        )
        self._risk_card = card
        assert card.header is not None
        card.header.add_link(
            "查看详情", on_click=lambda: self.navigate("vuln_center")
        )

        self._risk_stack = QStackedWidget()
        body = QWidget()
        body_lay = QHBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(14)
        self._risk_donut = DonutChart(
            [],
            center_value="—",
            center_label="漏洞总数",
            thickness=22,
            size=128,
        )
        body_lay.addWidget(self._risk_donut, 0, Qt.AlignmentFlag.AlignVCenter)
        self._risk_legend = DonutLegend([])
        body_lay.addWidget(self._risk_legend, 1, Qt.AlignmentFlag.AlignVCenter)
        self._risk_stack.addWidget(body)

        self._risk_empty = EmptyState(
            icon="chart-pie",
            title="暂时无法读取漏洞分布",
            description="核心未返回当前项目的风险分布数据。",
            compact=True,
        )
        self._risk_stack.addWidget(self._risk_empty)
        card.add(self._risk_stack, 1)

        footer = QWidget()
        footer_lay = QHBoxLayout(footer)
        footer_lay.setContentsMargins(0, 6, 0, 0)
        self._risk_footer_left = QLabel("")
        self._risk_footer_left.setObjectName("PanelFooterText")
        footer_lay.addWidget(self._risk_footer_left)
        footer_lay.addWidget(stretch_spacer())
        self._risk_footer_right = QLabel("")
        self._risk_footer_right.setObjectName("PanelFooterText")
        footer_lay.addWidget(self._risk_footer_right)
        card.add(footer)
        return card

    def _build_scope_card(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("ScopePanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(7)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        head.addWidget(IconLabel("shield", tokens.PALETTE["primary"], 16))
        head_text = QLabel("当前作用域")
        head_text.setObjectName("ScopePanelHead")
        head.addWidget(head_text)
        head.addStretch(1)
        lay.addLayout(head)

        self._scope_name = ElidedLabel(self._project_name())
        self._scope_name.setObjectName("ScopePanelTitle")
        lay.addWidget(self._scope_name)

        desc = QLabel(
            "任务、资产、漏洞、知识库与 AI 对话都绑定此项目；不会读取其他项目的任何内容。"
        )
        desc.setObjectName("ScopePanelText")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        tags = QHBoxLayout()
        tags.setContentsMargins(0, 2, 0, 0)
        tags.setSpacing(6)
        for text in ("数据隔离", "AI 上下文隔离", "筛选与草稿不跨项目"):
            tag = QLabel(text)
            tag.setObjectName("ScopeTag")
            tags.addWidget(tag)
        tags.addStretch(1)
        lay.addLayout(tags)
        lay.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(stretch_spacer())
        switch = LinkButton("切换项目", icon="repeat")
        switch.clicked.connect(self._switch_project)
        bottom.addWidget(switch)
        lay.addLayout(bottom)
        return panel

    # ------------------------------------------------------------------
    # 数据加载与刷新
    # ------------------------------------------------------------------
    def _refresh_all(self, *, include_tasks: bool) -> None:
        self._refresh_scope_card()
        self._refresh_overview()
        if include_tasks:
            self._refresh_tasks()

    def _refresh_scope_card(self) -> None:
        name = self._project_name()
        self.scope_kicker.setText(f"当前项目  /  独立作用域  /  {name}")
        self.scope_subtitle.setText(
            rich_text(
                f"以下数据仅来自 **{name}**。切换或退出项目后，页面状态将完全重置。"
            )
        )
        self.scope_subtitle.setTextFormat(Qt.TextFormat.RichText)
        self._scope_name.setText(name)
        self._scope_name.setToolTip(name)

    def _load_overview(self) -> dict[str, Any]:
        if not backend_state.BACKEND_READY:
            return {}
        try:
            data = services.dashboard.overview()
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001 - honest empty state on unavailable core
            return {}

    def _load_knowledge_scope(self) -> dict[str, Any]:
        if not backend_state.BACKEND_READY:
            return {}
        try:
            scope = services.knowledge.scope_summary()
            return scope if isinstance(scope, dict) else {}
        except Exception:  # noqa: BLE001
            return {}

    def _refresh_overview(self) -> None:
        if not backend_state.BACKEND_READY:
            for card in self._metric_cards.values():
                card.set_value("—", "核心未连接，暂无法读取")
            self._set_risk(None)
            return

        data = self._load_overview()
        self._data = data
        overview = data.get("overview", {}) if isinstance(data, dict) else {}
        tasks_specs = overview.get("tasks", []) if isinstance(overview, dict) else []
        security_specs = overview.get("security", []) if isinstance(overview, dict) else []

        def by_label(specs: list[dict], label: str) -> Any:
            for spec in specs:
                if str(spec.get("label") or "") == label:
                    return spec.get("value")
            return None

        running = by_label(tasks_specs, "运行中")
        pending = by_label(tasks_specs, "等待中")
        total_tasks = None
        if tasks_specs and all(
            isinstance(spec.get("value"), (int, float)) for spec in tasks_specs
        ):
            total_tasks = int(sum(spec["value"] for spec in tasks_specs))
        if running is None:
            self._metric_cards["tasks"].set_value("—", "任务统计未返回")
        else:
            hint = "任务统计未返回"
            if pending is not None and total_tasks is not None:
                hint = f"等待中 {pending} · 共 {total_tasks} 条"
            self._metric_cards["tasks"].set_value(str(running), hint)

        vuln_total = by_label(security_specs, "漏洞总数")
        critical = by_label(security_specs, "严重")
        high = by_label(security_specs, "高危")
        if vuln_total is None:
            self._metric_cards["vulns"].set_value("—", "安全统计未返回")
        else:
            hint = (
                f"严重 {critical} · 高危 {high}"
                if critical is not None and high is not None
                else "风险等级未返回"
            )
            self._metric_cards["vulns"].set_value(str(vuln_total), hint)

        assets = by_label(security_specs, "资产总数")
        if assets is None:
            self._metric_cards["assets"].set_value("—", "资产统计未返回")
        else:
            self._metric_cards["assets"].set_value(str(assets), "当前项目资产台账")

        knowledge_scope = self._load_knowledge_scope()
        project_docs = knowledge_scope.get("project_docs")
        if project_docs is None:
            self._metric_cards["knowledge"].set_value("—", "知识范围未返回")
        else:
            shared = knowledge_scope.get("selected_platform_docs")
            hint = (
                f"平台共享 {shared} 篇"
                if isinstance(shared, int)
                else "当前项目知识文档"
            )
            self._metric_cards["knowledge"].set_value(str(project_docs), hint)

        self._set_risk(data.get("risk"))

    def _set_risk(self, risk: Any) -> None:
        if not isinstance(risk, dict) or "segments" not in risk:
            if not backend_state.BACKEND_READY:
                offline_title = backend_state.empty_state_notice()[0]
                self._risk_empty.set_text(
                    offline_title, "核心未连接，暂无法读取当前项目的漏洞分布。"
                )
            else:
                self._risk_empty.set_text(
                    "暂时无法读取漏洞分布",
                    "核心未返回当前项目的风险分布数据。",
                )
            self._risk_stack.setCurrentIndex(1)
            if self._risk_card.header is not None:
                self._risk_card.header.set_subtitle("当前项目 · 严重程度分布")
            self._risk_footer_left.setText("")
            self._risk_footer_right.setText("")
            return

        segments = _severity_colors(risk.get("segments") or [])
        total = int(risk.get("total") or 0)
        if self._risk_donut is not None:
            self._risk_donut.set_segments(segments, center_value=str(total))
        if self._risk_legend is not None:
            self._risk_legend.set_segments(segments)
        if risk.get("segments"):
            self._risk_stack.setCurrentIndex(0)
        else:
            self._risk_stack.setCurrentIndex(1)
        if self._risk_card.header is not None:
            self._risk_card.header.set_subtitle(f"当前项目 · {total} 项漏洞")
        self._risk_footer_left.setText(f"共 {total} 项")
        high_risk = sum(
            int(seg.get("value") or 0)
            for seg in segments
            if seg.get("severity") in ("critical", "high")
        )
        pct = (high_risk / total * 100.0) if total else 0.0
        self._risk_footer_right.setText(f"高危及以上占比 {pct:.1f}%")

    def _refresh_tasks(self) -> None:
        while self._task_rows_lay.count():
            item = self._task_rows_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if not backend_state.BACKEND_READY:
            self._tasks = []
            self._tasks_empty.set_text(
                backend_state.empty_state_notice()[0],
                "核心未连接，暂无法读取当前项目任务。",
            )
            self._tasks_empty.setVisible(True)
            self._task_rows_host.setVisible(False)
            return

        try:
            rows = services.task.tasks()
        except Exception:  # noqa: BLE001
            rows = []
        self._tasks = [row for row in rows if isinstance(row, dict)]
        if not self._tasks:
            self._tasks_empty.set_text(
                "当前项目暂无任务",
                "在信息探测或任务中心创建的任务会出现在这里。",
            )
            self._tasks_empty.setVisible(True)
            self._task_rows_host.setVisible(False)
            return

        self._tasks_empty.setVisible(False)
        self._task_rows_host.setVisible(True)
        for row in self._tasks[:6]:
            self._task_rows_lay.addWidget(_TaskRow(row))
        self._task_rows_lay.addStretch(1)

    # ------------------------------------------------------------------
    def _open_new_task(self) -> None:
        if not self.navigate("recon"):
            return
        router = getattr(self.window_ref, "router", None)
        page = router.current_page() if router is not None else None
        create = getattr(page, "create_task", None)
        if callable(create):
            create()

    def _switch_project(self) -> None:
        switcher = getattr(self.window_ref, "show_project_switcher", None)
        if callable(switcher):
            switcher()

    def on_enter(self) -> None:
        if self._pane is not None:
            self._pane.scroll_to_top()
        self._refresh_all(include_tasks=True)

    def on_core_events(self) -> None:
        if not self.isVisible():
            return
        self._refresh_overview()
        self._refresh_tasks()

    def on_project_changed(self) -> None:
        self._refresh_all(include_tasks=True)

    def _on_fallback_tick(self) -> None:
        if not self.isVisible():
            return
        self._refresh_overview()
