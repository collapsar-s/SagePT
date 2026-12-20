"""资产中心 · 资产详情视图。

内部 Tab：概览 / 端口与服务 / 关联漏洞 / 变化记录。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from ...widgets.badge import StatusBadge, Tag, make_badge_spec, severity_spec
from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import GhostButton, SecondaryButton
from ...components.card import Card, CardHeader
from ...components.descriptions import Descriptions
from ...components.lists import ActivityList
from ...components.page import ScrollPane
from ...components.stats import build_stat_grid
from ...components.table import Column, DataTable
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers.specs.assets import (
    ASSET_STATUS_TONE,
    RISK_TONE,
    TYPE_ICON,
)
#: 严重程度与漏洞状态是**漏洞域**的定义，从 `specs/vulns.py` 取（唯一出处）——
#: `specs/assets.py` 里曾各有一份副本，改名时会漏改。
from ....infrastructure.providers.specs.vulns import (
    SEVERITY_KEY,
    VULN_STATUS_TONE,
)
from ...theme import tokens

TAB_TITLES = ["概览", "端口与服务", "关联漏洞", "变化记录"]


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


class AssetDetailView(ScrollPane):
    """单个资产的详情。"""

    backRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        # margins=0：留白由页面外壳提供
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._detail: dict[str, Any] | None = None
        self._tab_index = 0
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_overview,
            self._tab_ports,
            self._tab_vulns,
            self._tab_changes,
        ]
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        self.add(self._build_header())
        self.tabs = Tabs(TAB_TITLES, current=0)
        self.tabs.changed.connect(self._render_tab)
        self.add(self.tabs)

        self._body = QWidget()
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(16)
        self.add(self._body, 1)

    def _build_header(self) -> QWidget:
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        back = GhostButton("返回资产台账", icon="chevron-left")
        back.clicked.connect(self.backRequested.emit)
        lay.addWidget(back, 0, Qt.AlignmentFlag.AlignTop)

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 2, 0, 0)
        text_box.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        self._title = QLabel("—")
        self._title.setObjectName("DetailTitle")
        title_row.addWidget(self._title, 0, Qt.AlignmentFlag.AlignVCenter)
        self._badges = QWidget()
        self._badges_lay = QHBoxLayout(self._badges)
        self._badges_lay.setContentsMargins(0, 0, 0, 0)
        self._badges_lay.setSpacing(6)
        title_row.addWidget(self._badges, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(stretch_spacer())
        text_box.addLayout(title_row)

        self._meta = QLabel("")
        self._meta.setObjectName("DetailMeta")
        text_box.addWidget(self._meta)
        lay.addLayout(text_box, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        # 来源任务按钮：详情数据带 source_task_id 时才出现（load() 里控制）
        self._task_btn = SecondaryButton("查看来源任务", icon="radar")
        self._task_btn.clicked.connect(self._open_source_task)
        self._task_btn.setVisible(False)
        actions.addWidget(self._task_btn)
        vuln_btn = SecondaryButton("查看关联漏洞", icon="bug")
        vuln_btn.clicked.connect(lambda: self._goto_tab(2))
        actions.addWidget(vuln_btn)
        more_btn = SecondaryButton("更多", icon="chevron-down")
        more_btn.clicked.connect(lambda: self._show_more_menu(more_btn))
        actions.addWidget(more_btn)
        lay.addLayout(actions)
        return box

    # -----------------------------------------------------------------
    def load(self, asset_id: str) -> None:
        detail = services.asset.detail(asset_id)
        if detail is None:
            self._notify(f"未找到资产 {asset_id}")
            return
        self._detail = detail
        asset = detail["asset"]

        self._title.setText(asset["name"])
        self._meta.setText(
            f"{asset['id']}   ·   {asset['ip']}   ·   {asset['project']}   ·   "
            f"发现于 {asset['found']}（{asset['source']}）"
        )
        self._source_task_id = asset.get("source_task_id", "")
        self._task_btn.setVisible(bool(self._source_task_id))
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._badges_lay.addWidget(StatusBadge(
            asset["status"], tone_name=ASSET_STATUS_TONE.get(asset["status"], "neutral")
        ))
        self._badges_lay.addWidget(StatusBadge(
            f"{asset['risk']}风险", tone_name=RISK_TONE.get(asset["risk"], "neutral")
        ))

        self.tabs.set_current(self._tab_index)
        self._render_tab(self._tab_index)
        self.scroll_to_top()

    def _render_tab(self, index: int) -> None:
        self._tab_index = index
        clear_layout(self._body_lay)
        if self._detail is None:
            return
        for widget in self._builders[index]():
            self._body_lay.addWidget(widget)
        # 概览页内容固定高度，补一个尾部伸缩，避免卡片被拉伸留出大片空白
        if index == 0:
            self._body_lay.addStretch(1)

    # -----------------------------------------------------------------
    def _table_card(
        self,
        title: str,
        icon: str,
        columns: list[Column],
        rows: list[dict[str, Any]],
        *,
        subtitle: str | None = None,
        footer_text: str | None = None,
        on_action: Callable[[int, str], None] | None = None,
    ) -> Card:
        card = Card(padding=0, spacing=0)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        head_wrap = QWidget()
        head_wrap.setObjectName("CardToolbar")
        head_lay = QHBoxLayout(head_wrap)
        head_lay.setContentsMargins(16, 14, 16, 12)
        head_lay.setSpacing(0)
        head_lay.addWidget(CardHeader(
            title, icon=icon, icon_color=tokens.PALETTE["primary"], subtitle=subtitle
        ))
        lay.addWidget(head_wrap)

        table = DataTable(columns, rows, row_height=46, header_height=38,
                          table_id=title)
        table.setObjectName("TableScroll")
        table.setMinimumHeight(min(120 + 46 * len(rows), 420))
        if on_action is not None:
            table.actionTriggered.connect(on_action)
        else:
            table.actionTriggered.connect(
                lambda _row, action: self._notify(f"「{action}」：未完成开发")
            )
        lay.addWidget(table, 1)

        if footer_text:
            footer = QWidget()
            footer.setObjectName("CardFooter")
            footer_lay = QHBoxLayout(footer)
            footer_lay.setContentsMargins(16, 10, 16, 12)
            footer_lay.addWidget(QLabel(footer_text))
            footer_lay.addWidget(stretch_spacer())
            lay.addWidget(footer)

        card.add(inner, 1)
        return card

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def _show_more_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        menu.addAction("复制资产信息", self._copy_asset_info)
        menu.addAction("加入监控",
                       lambda: self._notify("「加入监控」：未完成开发"))
        menu.addSeparator()
        menu.addAction("标记为已下线",
                       lambda: self._notify("「标记为已下线」：未完成开发"))
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))

    def _copy_asset_info(self) -> None:
        from PyQt6.QtGui import QGuiApplication

        if not self._detail:
            return
        a = self._detail["asset"]
        QGuiApplication.clipboard().setText(
            f"{a['name']}（{a['type']} · {a['status']} · {a['project']}）"
        )
        self._notify(f"已复制「{a['name']}」")

    def _open_source_task(self) -> None:
        """跳任务中心看发现这条资产的任务 —— 资产与发现是同一条事实的两面。"""
        router = getattr(self.window_ref, "router", None)
        task_id = getattr(self, "_source_task_id", "")
        if task_id and router is not None and router.navigate("task_center"):
            router.page("task_center").open_task(task_id)
            return
        self._notify("来源任务详情：该功能尚未实现")

    def _goto_tab(self, index: int) -> None:
        self.tabs.set_current(index)

    # -----------------------------------------------------------------
    # 各 Tab
    # -----------------------------------------------------------------
    def _tab_overview(self) -> list[QWidget]:
        detail = self._detail or {}
        asset = detail["asset"]

        info = Card(title="资产信息", icon="database",
                    icon_color=tokens.PALETTE["primary"], spacing=14)
        info.add(Descriptions([
            ("资产编号", asset["id"]),
            ("资产名称", asset["name"]),
            ("资产类型", Tag(asset["type"], tone_name="primary")),
            ("IP 地址", asset["ip"]),
            ("所属项目", asset["project"]),
            ("资产状态", StatusBadge(
                asset["status"], tone_name=ASSET_STATUS_TONE.get(asset["status"], "neutral")
            )),
            ("风险等级", StatusBadge(
                f"{asset['risk']}风险", tone_name=RISK_TONE.get(asset["risk"], "neutral")
            )),
            ("资产标签", Tag(asset["tag"], tone_name="neutral")),
            ("首次发现", asset["found"]),
            ("发现来源", asset["source"]),
        ], columns=3))

        stats = Card(title="关联统计", icon="chart-pie",
                     icon_color=tokens.PALETTE["primary"], spacing=12)
        stats.add(build_stat_grid([
            {"label": "开放端口", "value": str(len(detail["ports"])), "icon": "scan",
             "tone": "primary"},
            {"label": "关联漏洞", "value": str(len(detail["vulns"])), "icon": "bug",
             "tone": "danger"},
            {"label": "变化记录", "value": str(len(detail["changes"])), "icon": "activity",
             "tone": "info"},
            {"label": "风险等级", "value": asset["risk"], "icon": "alert-triangle",
             "tone": "warning"},
        ], columns=4))

        return [info, stats]

    def _tab_ports(self) -> list[QWidget]:
        detail = self._detail or {}
        columns = [
            Column("port", "端口", kind="icon_text", stretch=True),
            Column("service", "服务", kind="muted", width=160),
            Column("product", "识别产品", kind="muted", width=260),
            Column("state", "状态", kind="badge", width=110),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "验证"]),
        ]
        rows = [{
            "port": {"text": p["port"], "icon": "scan", "color": tokens.PALETTE["primary"]},
            "service": p["service"],
            "product": p["product"],
            "state": make_badge_spec(p["state"], "success"),
            "actions": ["详情", "验证"],
        } for p in detail["ports"]]
        return [self._table_card(
            "端口与服务", "scan", columns, rows,
            subtitle="该资产对外开放的端口与识别到的服务",
            footer_text=f"共 {len(rows)} 个端口",
        )]

    def _tab_vulns(self) -> list[QWidget]:
        detail = self._detail or {}
        # ⚠️ 操作列**只有「详情」** —— 原先还有一个「验证」，已于 2026-09-21 删除。
        #    它引用的是按 C-35 撤掉的「验证」环节（漏洞生命周期已无这一步），
        #    而 `on_action` 对非「详情」返回 `None` → 点了**既不跳转也不提示**，
        #    是界面里唯一一个"点了像卡住"的地方。同批已删的还有漏洞中心的
        #    「验证漏洞」「批量验证」两个菜单项。
        columns = [
            Column("name", "漏洞名称", kind="icon_text", stretch=True),
            Column("cve", "CVE 编号", kind="muted", width=170),
            Column("severity", "严重程度", kind="badge", width=110),
            Column("status", "状态", kind="badge", width=110),
            Column("actions", "操作", kind="actions", width=76, actions=["详情"]),
        ]
        rows = [{
            "name": {"text": v["name"], "icon": "bug",
                     "color": tokens.SEVERITY[SEVERITY_KEY[v["severity"]]][0]},
            "cve": v["cve"],
            "severity": severity_spec(v["severity"], SEVERITY_KEY[v["severity"]]),
            "status": make_badge_spec(
                v["status"], VULN_STATUS_TONE.get(v["status"], "neutral")
            ),
            "actions": ["详情"],
            "_id": v.get("id", ""),
        } for v in detail["vulns"]]
        return [self._table_card(
            "关联漏洞", "bug", columns, rows,
            subtitle="该资产上已发现的漏洞（详见漏洞中心）",
            footer_text=f"共 {len(rows)} 个漏洞",
            on_action=lambda i, action: self._open_vuln_row(rows[i]),
        )]

    def _open_vuln_row(self, row: dict) -> None:
        vuln_id = row.get("_id", "")
        router = getattr(self.window_ref, "router", None)
        if vuln_id and router is not None and router.navigate("vuln_center"):
            router.page("vuln_center").open_vuln(vuln_id)
            return
        self._notify("漏洞详情：该功能尚未实现")

    def _tab_changes(self) -> list[QWidget]:
        detail = self._detail or {}
        columns = [
            Column("type", "变化类型", kind="badge", width=120),
            Column("before", "变化前", kind="muted", width=280),
            Column("after", "变化后", kind="muted", width=280),
            Column("time", "变化时间", kind="muted", width=160),
        ]
        rows = [{
            "type": make_badge_spec(c["type"], "primary"),
            "before": c["before"],
            "after": c["after"],
            "time": c["time"],
        } for c in detail["changes"]]
        return [self._table_card(
            "变化记录", "activity", columns, rows,
            subtitle="该资产的历史变化（新增 / 属性 / 端口 / 状态）",
            footer_text=f"共 {len(rows)} 条记录",
        )]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
