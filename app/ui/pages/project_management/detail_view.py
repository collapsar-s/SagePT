"""项目管理 · 项目详情视图（Stage 2）。

详情通过内部 Tab 承载：概览 / 资产 / 漏洞 / 任务 / 工作流 / 报告 / 操作记录。

注意：SagePT 是单操作者工具，不存在账号、角色与权限划分，
因此详情里没有"成员 / 角色"相关的 Tab。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...widgets.badge import CodeChip, StatusBadge, make_badge_spec, severity_spec
from ...widgets.base import FlowLayout, divider, stretch_spacer
from ...widgets.button import GhostButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...components.card import Card, CardHeader
from ...components.descriptions import Descriptions
from ...components.dialog import ModalDialog
from ...components.lists import ActivityList
from ...components.page import PageScroll, ScrollPane
from ...components.stats import build_stat_grid
from ...components.table import Column, DataTable
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.rpc.client import CoreUnavailable
from ....infrastructure.providers.specs.vulns import (
    SEVERITY_KEY as _SEVERITY_KEY,
    VULN_STATUS_TONE as _VULN_STATUS_TONE,
)
from ....infrastructure.providers.specs.assets import ASSET_STATUS_TONE, TYPE_ICON
# 运行状态的色调：与工作流执行记录页**同一个出处**（两处各写一份会漂移）
from ....infrastructure.providers.specs.workflows import RUN_STATUS_TONE
from ....infrastructure.providers.specs.projects import STATUS_TONE
from ...theme import tokens
from . import export as project_export

TAB_TITLES = [
    "概览", "资产", "漏洞", "任务", "工作流", "报告", "操作记录",
]

#: 「操作记录」页签的位置。概览页的「查看全部」用它跳转 ——
#: 写死数字会在页签增删时静默失效（`Tabs.set_current` 越界不报错，只 return）。
_AUDIT_TAB_INDEX = TAB_TITLES.index("操作记录")

#: 严重程度与漏洞状态的色调从 `specs/vulns.py` 取（唯一出处，别名成 `_` 前缀
#: 是为了与文件内其它私有常量写法一致）。这里曾各有一份副本 —— 漏洞状态改名
#: （C-34）时正是这种副本最容易漏改。
_TASK_STATUS_TONE = {
    "已完成": "success", "进行中": "primary", "等待中": "warning",
    "失败": "danger", "已取消": "neutral",
}

#: 报告校验结论的色调（2026-10-01 报告批次）。**四态**，与
#: `mapping.REPORT_VERIFY_STATUS` 同源 —— 「文件不见了」和「文件被改过」
#: 处置不同，不能合并成一句"校验失败"。
_REPORT_VERIFY_TONE = {
    "ok": "success",
    "file_missing": "danger",
    "hash_mismatch": "danger",
    "hmac_mismatch": "danger",
    "": "neutral",
}


def clear_layout(layout) -> None:
    """递归清空布局（用于按 Tab 重建内容）。"""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def _chips(items: list[str], state: str = "neutral") -> QWidget:
    holder = QWidget()
    holder.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    flow = FlowLayout(holder, h_spacing=8, v_spacing=8)
    for text in items:
        flow.addWidget(CodeChip(text, state=state))
    return holder


#: 「校验」的三种坏结论 —— 是要人处置的事，必须弹窗说清，不能只靠一条
#: 2.6s 即逝的 toast（2026-10-05 真机验收："点校验像没反应"的根因之一）。
_VERIFY_BAD_STATUSES = ("file_missing", "hash_mismatch", "hmac_mismatch")


def show_verify_problem(parent: QWidget | None, title: str,
                        result: dict[str, Any]) -> None:
    """「校验」发现坏结论时的告知弹窗。

    ⚠️ 刻意做成**模块级函数**：e2e / 单测经模块属性替换本函数即可驱动
    校验编排（模态弹窗会把脚本卡死，与 `exporter.ask_save_path` 同一先例）。
    结论为 ok 时不进这里 —— 徽标就地变绿即够（所有者 2026-10-05 拍板）。
    """
    dialog = ModalDialog(
        "报告完整性校验：发现问题",
        subtitle=f"「{title}」当场复核没有通过",
        submit_text="知道了",
        cancel_text="关闭",
        parent=parent,
    )
    advice = {
        "file_missing": "报告文件不在台账记录的位置（可能被移动或删除）。",
        "hash_mismatch": "报告文件的内容与生成时不一致（文件被改动过）。",
        "hmac_mismatch": "报告文件的防伪签名对不上（完整性存疑）。",
    }.get(str(result.get("verify_status")), "")
    dialog.add(Descriptions([
        ("结论", str(result.get("verify_text") or "未知结论")),
        ("文件", str(result.get("file_path") or "（台账未记录路径）")),
        ("说明", advice or "文件完整性校验未通过。"),
        ("建议", "如需以当前项目数据为准，请点该报告行的「重新生成」；"
                "如文件是被正常移动的，请把它放回原位置后再校验。"),
    ], columns=1))
    dialog.exec()


class ProjectDetailView(ScrollPane):
    """单个项目的详情。"""

    backRequested = pyqtSignal()
    #: 编辑 / 归档 / 恢复：编排（弹窗 / 确认 / 刷新）在页面层做，这里只报项目 id
    editRequested = pyqtSignal(str)
    archiveRequested = pyqtSignal(str)
    restoreRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        # margins=0：留白由页面外壳提供
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._detail: dict[str, Any] | None = None
        self._tab_index = 0
        # 「校验」当场算出的结论（report_id → (verify_status, 人话)）。台账
        # **不存**校验结论（每次都是当场复核），所以这一列平时恒显示「尚未校验」；
        # 本会话里算过的结论记在这里，重画台账行时就地显示 —— 2026-10-05 修复
        # "点校验像没反应"：此前唯一反馈是一条 2.6s 即逝的 toast。进程重启后
        # 自然清空，界面回到「尚未校验」—— 那是如实（结论本来就只对当场算那刻负责）。
        self._verify_overlay: dict[str, tuple[str, str]] = {}
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_overview,
            self._tab_assets,
            self._tab_vulns,
            self._tab_tasks,
            self._tab_workflows,
            self._tab_reports,
            self._tab_audit,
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

        back = GhostButton("返回项目列表", icon="chevron-left")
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
        self._status_holder = QWidget()
        self._status_lay = QHBoxLayout(self._status_holder)
        self._status_lay.setContentsMargins(0, 0, 0, 0)
        title_row.addWidget(self._status_holder, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addWidget(stretch_spacer())
        text_box.addLayout(title_row)

        self._meta = QLabel("")
        self._meta.setObjectName("DetailMeta")
        text_box.addWidget(self._meta)
        lay.addLayout(text_box, 1)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(8)
        edit_btn = SecondaryButton("编辑项目", icon="edit")
        edit_btn.clicked.connect(self._emit_edit)
        actions.addWidget(edit_btn)
        more_btn = SecondaryButton("更多", icon="chevron-down")
        more_btn.clicked.connect(lambda: self._show_more_menu(more_btn))
        actions.addWidget(more_btn)
        lay.addLayout(actions)
        return box

    def _current_project_id(self) -> str:
        if self._detail is None:
            return ""
        return (self._detail.get("project") or {}).get("id", "")

    def _emit_edit(self) -> None:
        pid = self._current_project_id()
        if pid:
            self.editRequested.emit(pid)

    # -----------------------------------------------------------------
    # 数据装载
    # -----------------------------------------------------------------
    def load(self, project_id: str) -> None:
        detail = services.project.detail(project_id)
        if detail is None:
            self._notify(f"未找到项目 {project_id}")
            return
        self._detail = detail
        project = detail["project"]

        self._title.setText(project["name"])
        self._meta.setText(
            f"{project['id']}   ·   创建于 {project['created']}   ·   周期 {project['period']}"
        )
        while self._status_lay.count():
            item = self._status_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._status_lay.addWidget(
            StatusBadge(project["status"], tone_name=STATUS_TONE.get(project["status"], "neutral"))
        )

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

    # -----------------------------------------------------------------
    # 通用块
    # -----------------------------------------------------------------
    def _placeholder_card(self, title: str, icon: str, description: str) -> Card:
        """无数据源区块的统一占位：标题骨架 + 「功能未完成开发」。

        用在这里而不是"共 0 条"的空表格 —— **没做过和做过是 0 条是两件事**。
        """
        card = Card(title=title, icon=icon,
                    icon_color=tokens.PALETTE["primary"], spacing=10)
        card.add(EmptyState(title="功能未完成开发", description=description))
        card.add_stretch(1)
        return card

    def _table_card(
        self,
        title: str,
        icon: str,
        columns: list[Column],
        rows: list[dict[str, Any]],
        *,
        subtitle: str | None = None,
        footer_text: str | None = None,
        on_activate: Callable[[int], None] | None = None,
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
        header = CardHeader(
            title, icon=icon, icon_color=tokens.PALETTE["primary"], subtitle=subtitle
        )
        head_lay.addWidget(header)
        lay.addWidget(head_wrap)

        table = DataTable(columns, rows, row_height=46, header_height=38,
                          table_id=title)
        table.setObjectName("TableScroll")
        table.setMinimumHeight(min(120 + 46 * len(rows), 460))
        # ⚠️ 行内动作**必须拿到行号**（2026-09-21 改准）：拿到行号才能定位到
        #    "是哪一条记录"，进而跳到那条记录的详情页。此前只把动作名传下去，
        #    于是所有行内按钮都只能弹一句话 —— 而它们指向的目标页
        #    （资产详情 / 漏洞详情 / 任务详情）**都已经做好了**。
        #    所以各表自己传 `on_action(row_index, action)`，把该做的事做完。
        if on_action is not None:
            table.actionTriggered.connect(on_action)
        else:
            table.actionTriggered.connect(
                lambda _row, action: self._row_action_pending(action)
            )
        if on_activate is not None:
            table.rowActivated.connect(on_activate)
        lay.addWidget(table, 1)

        if footer_text:
            footer = QWidget()
            footer.setObjectName("CardFooter")
            footer_lay = QHBoxLayout(footer)
            footer_lay.setContentsMargins(16, 10, 16, 12)
            footer_lay.setSpacing(6)
            label = QLabel(footer_text)
            label.setObjectName("PaginationTotal")
            footer_lay.addWidget(label)
            footer_lay.addWidget(stretch_spacer())
            lay.addWidget(footer)

        card.add(inner, 1)
        return card

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def _row_action_pending(self, action: str) -> None:
        """**兜底**：某张表没传 `on_action` 时的提示。

        本项目详情的四张表（资产 / 漏洞 / 任务 / 工作流）**都已接线**，
        所以走到这里的只可能是将来新加的表。话术刻意不说「后端未接入」：
        那是"环境坏了"的暗示，而真相是"这个入口还没接线"，两者要修的东西不同。
        """
        self._notify(f"「{action}」：这个入口还没接线")

    def _show_more_menu(self, anchor: QWidget) -> None:
        pid = self._current_project_id()
        if not pid:
            return
        archived = ((self._detail or {}).get("project") or {}).get("status") == "已归档"
        menu = QMenu(self)
        menu.addAction("复制项目")
        menu.addAction("导出项目报告")
        menu.addSeparator()
        menu.addAction("恢复项目" if archived else "归档项目")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is not None:
            self._on_more_action(chosen.text())

    def _on_more_action(self, action: str) -> None:
        """「更多」菜单的编排。

        ⚠️ **与"弹菜单"分开写**：菜单的 `exec()` 是模态的，离屏环境里既点不掉、
        定时器也叫不醒（实测脚本直接卡死）。分开之后，验收能直接驱动这段**真编排**。
        """
        pid = self._current_project_id()
        if action == "归档项目":
            self.archiveRequested.emit(pid)
        elif action == "恢复项目":
            self.restoreRequested.emit(pid)
        elif action == "导出项目报告":
            # 报告是**多块拼的**（概况 + 资产 + 任务 + 漏洞 + 附录），格式三选一。
            project_export.export_report(self, self._detail or {}, self._notify)
            # 生成成功会往台账里加一条 —— 当场把「报告」页签刷出来，
            # 否则切过去看到的还是生成之前的列表（看起来像"没生成成功"）。
            self._reload_reports()
        else:
            # 后台没有对应能力（复制项目）——如实说「尚未实现」而不是「后端未接入」：
            # 后端是连着的，说成"未接入"会把人往"环境坏了"的方向指。
            self._notify(f"{action}：该功能尚未实现")

    def _goto_tab(self, index: int) -> None:
        self.tabs.set_current(index)

    # -----------------------------------------------------------------
    # 各 Tab
    # -----------------------------------------------------------------
    def _tab_overview(self) -> list[QWidget]:
        detail = self._detail or {}
        project = detail["project"]

        info_card = Card(title="项目信息", icon="folder",
                         icon_color=tokens.PALETTE["primary"], spacing=14)
        info_card.add(
            Descriptions(
                [
                    ("项目编号", project["id"]),
                    ("项目状态", StatusBadge(
                        project["status"],
                        tone_name=STATUS_TONE.get(project["status"], "neutral"),
                    )),
                    ("创建时间", project["created"]),
                    ("项目周期", project["period"]),
                    # 资产 / 漏洞数字无从查起（表未建）——显示「—」而不是 0
                    ("资产 / 漏洞", project["assets_vulns_text"]),
                    ("资产标签", _chips(project["tags"])),
                ],
                columns=3,
            )
        )
        info_card.add(divider())
        info_card.add(Descriptions([("项目描述", project["description"])], columns=1))

        stat_card = Card(title="项目统计", icon="chart-pie",
                         icon_color=tokens.PALETTE["primary"], spacing=12)
        stat_card.add(build_stat_grid(detail["stats"], columns=4))
        stat_card.add_stretch(1)

        activity = Card(title="最近操作", icon="activity",
                        icon_color=tokens.PALETTE["primary"], spacing=10)
        if activity.header is not None:
            # 用 TAB_TITLES 里的位置，**不写死数字**：这里原本写的是 6，
            # 而「范围·RoE」页签随门禁移除后只剩 6 个页签（0~5），
            # `Tabs.set_current` 对越界索引是静默 return —— 于是"查看全部"点了没反应。
            # 写位置就不会再随页签增删而漂移。
            activity.header.add_link(
                "查看全部", on_click=lambda: self._goto_tab(_AUDIT_TAB_INDEX))
        audit_rows = detail.get("audit") or []
        if audit_rows:
            activity.add(ActivityList(audit_rows[:5]))
        elif detail.get("audit_ready"):
            # 审计查询接口已接入：空 = 这个项目真的还没有操作记录
            activity.add(EmptyState(
                icon="activity", title="还没有操作记录", compact=True,
                description="这个项目发生的操作会记在这里。",
            ))
        else:
            # 审计读取接口**已接入**（AuditService.QueryAuditLog）。
            # 走到这里只剩一种情况：核心没连上（NotConnectedProvider 给出空形状）——
            # 所以这里用全站统一的空态口径（「功能未完成开发」），
            # 不再说"读取接口尚未接入"（那是过期话）。
            # ⚠️ 2026-10-02 清尾批（T6-4）改了全站口径：**「后端未接入」只许用于"核心没连上"**，
            #    "功能没做"一律说「该功能尚未实现」—— 说成后端未接入会把人往环境问题上指。
            activity.add(EmptyState(
                icon="activity", title="功能未完成开发", compact=True,
                description="该功能的数据由后端提供，后端尚未接入。",
            ))
        activity.add_stretch(1)

        return [info_card, stat_card, activity]

    def _tab_assets(self) -> list[QWidget]:
        detail = self._detail or {}
        if not detail["assets"]:
            if detail.get("assets_ready"):
                # 资产表已建（资产入库第一批）：空 = 这个项目真的还没有资产，
                # 如实说，不再显示「功能未完成开发」
                card = Card(title="资产台账", icon="database",
                            icon_color=tokens.PALETTE["primary"], spacing=10)
                card.add(EmptyState(
                    icon="database", title="该项目还没有资产", compact=True,
                    description="对本项目执行一次扫描任务后，"
                                "扫到的开放端口会自动记到这里。",
                ))
                card.add_stretch(1)
                return [card]
            return [self._placeholder_card(
                "资产台账", "database",
                "资产数据由信息探测发现并标准化入库，后台还没有对应的表与接口。",
            )]
        columns = [
            Column("name", "资产名称", kind="icon_text", stretch=True),
            Column("ip", "IP 地址", kind="muted", width=150),
            Column("type", "类型", kind="text", width=110),
            Column("status", "状态", kind="badge", width=104),
            Column("last_seen", "最近确认", kind="muted", width=150),
            Column("tag", "标签", kind="muted", width=110),
            # ⚠️ 操作列**只有「详情」** —— 原先还有一个「更多」，已于 2026-09-21 删除。
            #    它的菜单项（查看关联漏洞 / 查看变化记录 / 标记为已下线）全部是
            #    "换个地方看这个资产"，而「详情」现在真的会跳到资产详情页 ——
            #    那里本来就有关联漏洞与变化记录两个页签。留着等于同一件事两个入口，
            #    且其中一个还带着没接线的项。
            Column("actions", "操作", kind="actions", width=76, actions=["详情"]),
        ]
        rows = []
        for item in detail["assets"]:
            rows.append({
                "name": {"text": item["name"],
                         "icon": TYPE_ICON.get(item["type"], "box"),
                         "color": tokens.PALETTE["primary"]},
                "ip": item["ip"],
                "type": item["type"],
                "status": make_badge_spec(
                    item["status"], ASSET_STATUS_TONE.get(item["status"], "neutral")
                ),
                "last_seen": item["last_seen"],
                "tag": item["tag"],
                "actions": ["详情"],
                "_id": item["id"],
            })
        return [self._table_card(
            "资产台账", "database", columns, rows,
            subtitle="信息探测发现并标准化后的资产",
            footer_text=f"共 {detail['assets_total']} 个资产，当前展示前 {len(rows)} 条",
            on_activate=lambda idx: self._open_asset_row(rows[idx]) if rows else None,
            on_action=lambda idx, _action: self._open_asset_row(rows[idx]),
        )]

    def _tab_vulns(self) -> list[QWidget]:
        detail = self._detail or {}
        if not detail["vulns"]:
            if detail.get("vulns_ready"):
                # 漏洞域已建成：空 = 这个项目真的还没有漏洞，如实说，
                # 不再显示「功能未完成开发」（与「资产」页签同一口径）。
                card = Card(title="漏洞列表", icon="bug",
                            icon_color=tokens.PALETTE["primary"], spacing=10)
                card.add(EmptyState(
                    icon="bug", title="该项目还没有漏洞", compact=True,
                    description="在漏洞中心登记漏洞时先打开本项目，漏洞会自动归属当前项目，"
                                "就会出现在这里。",
                ))
                card.add_stretch(1)
                return [card]
            return [self._placeholder_card(
                "漏洞列表", "bug",
                "漏洞数据由检测产出，后台还没有对应的表与接口。",
            )]
        columns = [
            Column("name", "漏洞名称", kind="icon_text", stretch=True),
            Column("cve", "CVE 编号", kind="muted", width=150),
            Column("asset", "影响资产", kind="muted", width=130),
            Column("severity", "严重程度", kind="badge", width=100),
            Column("status", "状态", kind="badge", width=100),
            Column("found", "发现时间", kind="muted", width=120),
            # ⚠️ 操作列**只有「详情」** —— 原先还有一个「验证」，已于 2026-09-21 删除。
            #    它引用的是按 C-35 撤掉的「验证」环节（漏洞生命周期已无这一步）。
            Column("actions", "操作", kind="actions", width=76, actions=["详情"]),
        ]
        rows = []
        for item in detail["vulns"]:
            rows.append({
                "name": {"text": item["name"], "icon": "bug",
                         "color": tokens.SEVERITY[_SEVERITY_KEY[item["severity"]]][0]},
                "cve": item["cve"],
                "asset": item["asset"],
                "severity": severity_spec(item["severity"], _SEVERITY_KEY[item["severity"]]),
                "status": make_badge_spec(
                    item["status"], _VULN_STATUS_TONE.get(item["status"], "neutral")
                ),
                "found": item["found"],
                "actions": ["详情"],
                "_id": item["id"],
            })
        return [self._table_card(
            "漏洞列表", "bug", columns, rows,
            subtitle="从发现到确认的完整生命周期",
            footer_text=f"共 {detail['vulns_total']} 个漏洞，当前展示前 {len(rows)} 条",
            on_activate=lambda idx: self._open_vuln_row(rows[idx]) if rows else None,
            on_action=lambda idx, _action: self._open_vuln_row(rows[idx]),
        )]

    def _tab_tasks(self) -> list[QWidget]:
        detail = self._detail or {}
        columns = [
            Column("name", "任务名称", kind="icon_text", stretch=True),
            Column("type", "任务类型", kind="muted", width=140),
            Column("status", "状态", kind="badge", width=104),
            Column("started", "开始时间", kind="muted", width=160),
            Column("cost", "耗时", kind="muted", width=110),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "日志"]),
        ]
        rows = []
        for item in detail["tasks"]:
            rows.append({
                "name": {"text": item["name"], "icon": "tasks",
                         "color": tokens.PALETTE["primary"]},
                "type": item["type"],
                "status": make_badge_spec(
                    item["status"], _TASK_STATUS_TONE.get(item["status"], "neutral")
                ),
                "started": item["started"],
                "cost": item["cost"],
                "actions": ["详情", "日志"],
                "_id": item["id"],
            })
        return [self._table_card(
            "任务列表", "tasks", columns, rows,
            subtitle="本项目下的所有执行任务（统一由任务中心调度）",
            footer_text=f"共 {len(rows)} 个任务",
            # 点行直接跳任务中心对应详情；0 条也是真 0 条（任务是真实数据）
            on_activate=lambda idx: self._open_task(rows[idx]["_id"]) if rows else None,
            # 「详情」落到任务概览，「日志」直接落到「执行日志」页签 —— 两个都真跳
            on_action=lambda idx, action: self._open_task_row(rows[idx], action),
        )]

    # -----------------------------------------------------------------
    # 跨页跳转
    # -----------------------------------------------------------------
    def _goto_page(self, page_key: str):
        """跳到某个页面并返回该页面实例；跳不过去返回 None。

        ⚠️ 优先走 `window.navigate` 而不是直接 `router.navigate`：前者会顺手
        清掉三级导航的挂起状态（`_pending_sub_key`），否则侧边栏高亮会留在旧页面上。
        页面实例一律从 `router.page()` 取 —— 它拿不到就说明这个页面没注册，
        这时**如实说不成**，而不是假装跳过去了。
        """
        router = getattr(self.window_ref, "router", None)
        if router is None:
            return None
        navigate = getattr(self.window_ref, "navigate", None)
        if callable(navigate):
            navigate(page_key)
        elif not router.navigate(page_key):
            return None
        return router.page(page_key)

    def _open_asset_row(self, row: dict[str, Any]) -> None:
        """资产行「详情」：跳到资产中心并打开这条资产。

        目标页早就做好了（资产详情 4 个页签：概览 / 端口与服务 / 关联漏洞 /
        变化记录），缺的只是"从这里跳过去"这一步。
        """
        asset_id = row.get("_id", "")
        page = self._goto_page("asset_center") if asset_id else None
        if page is not None and hasattr(page, "open_asset"):
            page.open_asset(asset_id)
            return
        self._notify("没能打开这条资产：资产编号缺失或资产中心未就绪")

    def _open_vuln_row(self, row: dict[str, Any]) -> None:
        """漏洞行「详情」：跳到漏洞中心并打开这条漏洞。"""
        vuln_id = row.get("_id", "")
        page = self._goto_page("vuln_center") if vuln_id else None
        if page is not None and hasattr(page, "open_vuln"):
            page.open_vuln(vuln_id)
            return
        self._notify("没能打开这条漏洞：漏洞编号缺失或漏洞中心未就绪")

    def _open_task_row(self, row: dict[str, Any], action: str) -> None:
        """任务行「详情」/「日志」：都跳任务中心，后者直接落到「执行日志」页签。

        ⚠️ 页签用**名字**定位（`load(tab=...)` 内部走 `TAB_TITLES.index`），
        不写数字 —— 写死的下标会在页签增删时静默失效。
        """
        task_id = row.get("_id", "")
        if not task_id:
            self._notify("没能打开这条任务：任务编号缺失")
            return
        self._open_task(task_id, tab="执行日志" if action == "日志" else "概览")

    def _open_task(self, task_id: str, *, tab: str = "概览") -> None:
        """跨页跳转：到任务中心打开这条任务的详情（默认停在「概览」页签）。"""
        page = self._goto_page("task_center")
        if page is not None and hasattr(page, "open_task"):
            page.open_task(task_id, tab=tab)
            return
        self._notify("没能打开这条任务：任务中心未就绪")

    def _tab_workflows(self) -> list[QWidget]:
        """本项目上跑过的工作流**执行记录**。

        ⚠️ 这里**不是**"属于本项目的工作流" —— 那个概念在本平台不存在：
        工作流是**全局模板**（`CreateWorkflow` 明确拒绝绑项目），
        绑项目的是"跑一次"这件事（工具节点产生的任务要挂在项目下）。
        所以这一页能列的事实是"**在这个项目上跑过什么**"。

        ⚠️ 原先这里是纯占位，文案写着"后台还没有对应的表与接口" ——
        第二批引擎落地后那句话已经是**假话**（表在、引擎在、运行记录也有）。
        """
        detail = self._detail or {}
        if not detail["workflows"]:
            return [self._placeholder_card(
                "工作流执行记录", "workflow",
                "这个项目还没跑过工作流 —— 到「工作流」里点一次运行，"
                "这里会出现它的执行记录。",
            )]
        columns = [
            Column("name", "工作流", kind="icon_text", stretch=True),
            Column("status", "状态", kind="badge", width=110),
            Column("last", "开始时间", kind="muted", width=170),
            Column("runs", "进度", kind="text", width=110, align="center"),
            Column("actions", "操作", kind="actions", width=96, actions=["详情"]),
        ]
        rows = []
        for item in detail["workflows"]:
            rows.append({
                "name": {"text": item["name"], "icon": "workflow",
                         "color": tokens.PALETTE["purple"]},
                "status": make_badge_spec(
                    item["status"],
                    RUN_STATUS_TONE.get(item["status"], "neutral")
                ),
                "last": item["last"],
                "runs": item["runs"],
                "actions": ["详情"],
                "_id": item["id"],
            })
        return [self._table_card(
            "工作流执行记录", "workflow", columns, rows,
            subtitle="在本项目上跑过的工作流运行（工作流本身是全局模板，不绑项目）",
            footer_text=f"共 {len(rows)} 条运行",
            on_action=lambda idx, action: self._on_workflow_action(rows[idx], action),
        )]

    def _on_workflow_action(self, row: dict[str, Any], _action: str) -> None:
        """执行记录行的「详情」→ 跳到工作流模块打开这条运行的明细。"""
        run_id = row.get("_id", "")
        if not run_id:
            self._notify("没能打开这条执行记录：执行编号缺失")
            return
        page = self._goto_page("workflow")
        if page is not None and hasattr(page, "open_run"):
            page.open_run(run_id)
            return
        self._notify("没能打开这条执行记录：工作流模块未就绪")

    def _tab_reports(self) -> list[QWidget]:
        """本项目出过的报告台账（2026-10-01 报告批次）。

        每份报告：什么时候生成的、什么格式、文件在哪、**当场校验**、以及「重新生成」。

        ⚠️ 校验结论**四态如实**（完整 / 文件不存在 / 内容已被改动 / 签名不符）——
        只写"成功 / 失败"两态会让"文件被删了"和"文件被改过"看起来一样，
        而这两件事的处置完全不同。
        """
        detail = self._detail or {}
        items = detail.get("reports") or []
        if not items:
            if detail.get("reports_ready"):
                # 报告台账已接入：空 = 这个项目真的还没出过报告，如实说
                card = Card(title="报告", icon="file-text",
                            icon_color=tokens.PALETTE["primary"], spacing=10)
                card.add(EmptyState(
                    icon="file-text", title="这个项目还没出过报告", compact=True,
                    description="到右上角「更多 → 导出项目报告」生成一份；"
                                "生成过的报告会连同防伪签名一起留底在这里。",
                ))
                card.add_stretch(1)
                return [card]
            return [self._placeholder_card(
                "报告", "file-text",
                # 接口已接入；走到这里只可能是核心没连上 → 用全站统一口径
                "该功能的数据由后端提供，后端尚未接入。",
            )]
        columns = [
            Column("title", "报告", kind="icon_text", stretch=True),
            Column("format", "格式", kind="text", width=110),
            Column("origin", "来源", kind="text", width=100),
            Column("created", "生成时间", kind="muted", width=150),
            Column("verify", "完整性", kind="badge", width=160),
            Column("actions", "操作", kind="actions", width=160,
                   actions=["校验", "重新生成"]),
        ]
        rows = []
        for item in items:
            # 台账里不存校验结论（那是**当场算**的），平时恒「尚未校验」；
            # 本会话点过「校验」的报告用当场算出的结论覆盖（_verify_overlay，
            # 2026-10-05 修复"点校验像没反应"：结论必须留在它那一列，不能只靠 toast）
            v_status, v_text = self._verify_overlay.get(
                str(item["id"]),
                (str(item.get("verify_status", "")), str(item["verify_text"])),
            )
            rows.append({
                "title": {"text": item["title"], "icon": "file-text",
                          "color": tokens.PALETTE["primary"]},
                "format": item["format"],
                "origin": item.get("origin_text", "界面导出"),
                "created": item["created"],
                "verify": make_badge_spec(
                    v_text,
                    _REPORT_VERIFY_TONE.get(v_status, "neutral"),
                ),
                "actions": ["校验", "重新生成"],
                "_id": item["id"],
            })
        return [self._table_card(
            "报告台账", "file-text", columns, rows,
            subtitle="每份报告都带防伪签名与生成时的操作流水号；"
                     "「校验」当场复核文件有没有被动过",
            footer_text=f"共 {len(rows)} 份报告",
            on_action=lambda idx, action: self._on_report_action(rows[idx], action),
        )]

    def _on_report_action(self, row: dict[str, Any], action: str) -> None:
        """报告行内动作：当场校验 / 重新生成。

        ⚠️ 与"弹菜单"无关，这里只处理**已经选好的动作** —— 验收能直接驱动这段真编排。
        反馈口径（2026-10-05 修复"点校验像没反应"）：
        - 结论**就地写回**该行「完整性」徽标（_verify_overlay + 重画），不只靠 toast；
        - 坏结论（文件缺失/被改动/签名不符）**升级弹窗**说清文件与建议（show_verify_problem）；
        - **任何意外异常都不许静默** —— 以前非 CoreUnavailable 的异常会直接抛出
          Qt 槽被吞掉，界面毫无动静（离屏探针实证过），现在兜底转人话提示。
        """
        if action == "重新生成":
            # 重新生成 = 再走一次生成编排（弹窗 + 另存为 + 核心写文件 + 留底）。
            # 核心刻意**不声明** Re-generate：界面再走一次 GenerateReport 就是它的语义。
            project_export.export_report(self, self._detail or {}, self._notify)
            self._reload_reports()
            return
        report_id = row.get("_id", "")
        if not report_id:
            self._notify("没能校验：报告编号缺失")
            return
        try:
            result = services.project.verify_report(report_id)
        except CoreUnavailable as exc:
            self._notify(f"校验失败：{exc}")
            return
        except Exception as exc:  # noqa: BLE001 —— 意外异常兜底，绝不静默
            self._notify(f"校验出错：{exc}")
            return
        status = str(result.get("verify_status") or "")
        text = str(result.get("verify_text") or status or "未知结论")
        # 结论留给重画：这一列从"尚未校验"就地变成当场算出的结论（四态色调）
        self._verify_overlay[str(report_id)] = (status, text)
        if status in _VERIFY_BAD_STATUSES:
            # 坏结论要人处置：弹窗说清哪个文件、什么问题（先重画再弹，
            # 关掉弹窗那刻台账已经是结论态）
            self._reload_reports()
            show_verify_problem(self, str(row.get("title") or ""), result)
            return
        self._notify(f"「{row.get('title')}」完整性：{text}")
        self._reload_reports()

    def _reload_reports(self) -> None:
        """重取报告台账并就地重画「报告」页签（不整页重取）。"""
        pid = self._current_project_id()
        if not pid or self._detail is None:
            return
        try:
            self._detail["reports"] = services.project.reports(pid)
        except CoreUnavailable:
            # 取不到就保持原样：列表里的旧数据仍然是"上一次的真实结果"，
            # 换成空列表会把"取不到"伪装成"没有报告"。
            return
        self._render_tab(self._tab_index)

    def _tab_audit(self) -> list[QWidget]:
        detail = self._detail or {}
        rows = detail.get("audit") or []
        if not rows:
            if detail.get("audit_ready"):
                # 审计查询接口已接入（AuditService.QueryAuditLog）：空 = 这个项目
                # 真的还没发生过被记录的操作，如实说，不再显示「功能未完成开发」
                card = Card(title="操作记录", icon="activity",
                            icon_color=tokens.PALETTE["primary"], spacing=10)
                card.add(EmptyState(
                    icon="activity", title="该项目还没有操作记录", compact=True,
                    description="新建 / 编辑 / 归档项目、建任务、执行任务、"
                                "登记工具等动作都会记在这里。",
                ))
                card.add_stretch(1)
                return [card]
            return [self._placeholder_card(
                "操作记录", "activity",
                # 接口已接入；走到这里只可能是核心没连上 → 用全站统一口径
                "该功能的数据由后端提供，后端尚未接入。",
            )]
        total = int(detail.get("audit_total") or len(rows))
        # 服务端单次最多给 200 条：被截断时**必须说出来**，
        # 否则使用者会以为"这个项目只发生过这么多事"。
        subtitle = f"共 {total} 条" if total <= len(rows) else \
            f"共 {total} 条，本页显示最近 {len(rows)} 条"
        card = Card(title="操作记录", icon="activity",
                    icon_color=tokens.PALETTE["primary"], spacing=10,
                    subtitle=subtitle)
        card.add(ActivityList(rows))
        card.add_stretch(1)
        return [card]

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
