"""漏洞中心 · 漏洞详情视图。

内部 Tab：基本信息 / 影响资产 / 检测证据。

⚠️ 原为 6 个页签（多「修复建议」「复测记录」）—— 2026-09-20 所有者裁定 **C-35**
去掉「修复」「复测」两个环节，那两个页签与它们的取数一并删除。
登记时填的说明原显示在「修复建议」页签里，已挪到「基本信息」的**漏洞描述**，
**避免登记数据看不见**。

⚠️ 「验证记录」页签随后一并撤掉（同日所有者裁定）：后台从来没有这张表
（`vuln_detail` 里硬编码 `"verify": []`），留着等于挂一个"看着有、点了空"的入口 ——
与已删的「复测管理」同病。**是撤掉而不是接真**：不新增数据表、不新增接口。
"""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from ...widgets.badge import StatusBadge, Tag, make_badge_spec, severity_spec
from ...widgets.base import IconLabel, stretch_spacer
from ...widgets.button import GhostButton, PrimaryButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import FieldLabel, Select, TextArea, TextInput
from ...components import exporter
from ...components.card import Card, CardHeader
from ...components.code_block import CodeBlock
from ...components.descriptions import Descriptions
from ...components.page import ScrollPane
from ...components.table import Column, DataTable
from ...widgets.tabs import Tabs
from ....services import services
from ....infrastructure.providers.specs.vulns import (
    LIFECYCLE,
    SEVERITY_KEY,
    VULN_STATUS_TONE,
)
from ...theme import tokens
from . import export as vuln_export
from .dialogs import VulnFormDialog

TAB_TITLES = ["基本信息", "影响资产", "检测证据"]

#: 漏洞状态 → 生命周期阶段（进度条高亮哪一格）。
#:
#: 去掉「修复」「复测」后剩四个环节：发现 → 确认 → 验证 → 关闭。
#: 「待确认」落在**确认**（正在等人工确认）；「已确认」落在**验证**（人工验证过、
#: 确认有效）—— 这样每一格都有状态落在上面，进度条不会出现永远点不亮的死格。
#: 进度条按"现在实际处于哪个阶段"显示，不按"曾经到过哪里"。
_STATUS_STAGE: dict[str, str] = {
    "新发现": "发现",
    "待确认": "确认",
    "已确认": "验证",
    "已关闭": "关闭",
    "误报": "关闭",
}


def clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def _field(label: str, widget: QWidget) -> QWidget:
    """一个"标签 + 控件"竖排小块（状态流转表单用）。"""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    lay.addWidget(FieldLabel(label))
    lay.addWidget(widget)
    return box


class _LifecycleBar(QWidget):
    """漏洞生命周期进度：发现 → 确认 → 验证 → 关闭（节点取自 `LIFECYCLE`）。

    2026-09-20 去掉「修复」「复测」两格（裁定 C-35）。
    """

    def __init__(self, current: str, parent: QWidget | None = None):
        super().__init__(parent)
        reached = LIFECYCLE.index(current) if current in LIFECYCLE else 0

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        for index, stage in enumerate(LIFECYCLE):
            done = index <= reached
            active = index == reached

            step = QWidget()
            step_lay = QHBoxLayout(step)
            step_lay.setContentsMargins(0, 0, 0, 0)
            step_lay.setSpacing(6)
            step_lay.addWidget(
                IconLabel(
                    "check-circle" if done else "circle-dot",
                    tokens.PALETTE["primary"] if done else tokens.PALETTE["text_disabled"],
                    15,
                ),
                0, Qt.AlignmentFlag.AlignVCenter,
            )
            label = QLabel(stage)
            label.setObjectName("LifecycleActive" if active else
                                ("LifecycleDone" if done else "LifecycleTodo"))
            step_lay.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addWidget(step, 0, Qt.AlignmentFlag.AlignVCenter)

            if index < len(LIFECYCLE) - 1:
                line = QWidget()
                line.setObjectName("LifecycleLineDone" if index < reached
                                   else "LifecycleLineTodo")
                line.setFixedHeight(2)
                line.setMinimumWidth(24)
                lay.addWidget(line, 1, Qt.AlignmentFlag.AlignVCenter)


class VulnDetailView(ScrollPane):
    """单个漏洞的详情。"""

    backRequested = pyqtSignal()

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._detail: dict[str, Any] | None = None
        self._tab_index = 0
        self._builders: list[Callable[[], list[QWidget]]] = [
            self._tab_basic,
            self._tab_affected,
            self._tab_evidence,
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

        back = GhostButton("返回漏洞列表", icon="chevron-left")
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
        # 「发起验证」按钮已随「验证记录」页签一并撤掉（2026-09-20 所有者裁定）。
        # 它本来就只会弹一句"该功能尚未实现（验证记录属后续批次）"——
        # 页签没了之后，连"后续批次"指的那个东西都不存在了，留着是自相矛盾的死按钮。
        #
        # 「编辑」：改**基本信息**（名称 / 严重程度 / 类型 / CVE / 影响资产 / 描述）。
        # ⚠️ 它**改不了状态** —— 状态只能走下面卡片里的「变更状态」（带证据门槛）。
        # 排在「更多」前面：这是这一页第二个常用动作。
        self._edit_btn = SecondaryButton("编辑", icon="edit")
        self._edit_btn.clicked.connect(self._open_edit_dialog)
        actions.addWidget(self._edit_btn)

        more_btn = SecondaryButton("更多", icon="chevron-down")
        more_btn.clicked.connect(lambda: self._show_more_menu(more_btn))
        actions.addWidget(more_btn)
        lay.addLayout(actions)
        return box

    # -----------------------------------------------------------------
    def load(self, vuln_id: str) -> None:
        detail = services.vuln.detail(vuln_id)
        if detail is None:
            self._notify(f"未找到漏洞 {vuln_id}")
            return
        self._detail = detail
        vuln = detail["vuln"]

        self._title.setText(vuln["name"])
        self._meta.setText(
            f"{vuln['id']}   ·   {vuln['cve']}   ·   {vuln['asset']}   ·   "
            f"{vuln['project']}   ·   发现于 {vuln['found']}"
        )
        while self._badges_lay.count():
            item = self._badges_lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._badges_lay.addWidget(StatusBadge(
            vuln["severity"], severity=SEVERITY_KEY.get(vuln["severity"], "info")
        ))
        self._badges_lay.addWidget(StatusBadge(
            vuln["status"], tone_name=VULN_STATUS_TONE.get(vuln["status"], "neutral")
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
        # 只有「基本信息」是卡片堆叠、需要撑一下；带表格的页签自己会撑满。
        # （原为 (0, 4)：0 基本信息 + 4 修复建议 —— 修复建议页签已随 C-35 删除。）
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
        table.setMinimumHeight(min(120 + 46 * len(rows), 400))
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

    def _notify(self, text: str, *, icon: str = "info") -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text, icon=icon)

    # -----------------------------------------------------------------
    def _open_edit_dialog(self) -> None:
        """编辑漏洞的**基本信息**（名称 / 严重程度 / 类型 / CVE / 影响资产 / 描述）。

        ## 回填用 `detail["edit"]`，**不是** `detail["vuln"]`

        后者是**展示用**的：未填的字段显示「—」。拿它回填表单，保存时就会
        **真的把「—」写进库**，而且界面上看起来"有内容"（这种错很难发现）。
        取数层为此另给了一份 `edit`（未填 = 空串），表单只认那一份。

        ## 改不了状态

        弹窗里没有状态栏位，命令层也没有状态参数 —— 状态只能走「变更状态」，
        那条带流转表校验与证据门槛。这里传不进去，不是"传了被忽略"。
        """
        if self._detail is None:
            return
        edit = self._detail.get("edit")
        if not edit:
            self._notify("这条漏洞的基本信息读不到，无法编辑")
            return

        dialog = VulnFormDialog(self.window_ref, vuln=edit)
        if not dialog.exec():
            return

        values = dialog.values()
        # ⚠️ 刻意**不传** project_name：`services.vuln.update()` 不接受它 ——
        # 漏洞不换项目（换项目会打断审计链上的归属）。这一行就是那条约束的落点。
        result = services.vuln.update(
            vuln_id=edit["id"],
            title=values["title"],
            severity=values["severity"],
            vuln_type=values["vuln_type"],
            cve_id=values["cve_id"],
            affected_asset=values["affected_asset"],
            description=values["description"],
        )
        if not result.ok:
            # 原样显示后台给的原因（归档项目 / 没有任何字段变化 / 名称空…），不吞成"操作失败"
            self._notify(result.message)
            return

        # 重新载入：改完立刻看到新值（而不是"提示成功但页面还是旧的"）
        self.load(edit["id"])
        self._notify(result.message, icon="check-circle")

    def _show_more_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        export_act = menu.addAction("导出漏洞详情")
        # 原叫「复制漏洞链接」—— 桌面应用**没有"链接"这回事**（没有网址、没有深链接机制），
        # 那个名字是空承诺。所有者 2026-09-20 裁定复制"编号 + 文字摘要"，
        # 标签也一并改成实际做的事。
        copy_act = menu.addAction("复制漏洞编号与摘要")
        menu.addSeparator()
        mark_false = menu.addAction("标记为误报")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is None:
            return
        if chosen == mark_false:
            self._mark_false_positive()
        elif chosen == export_act:
            self._export_detail()
        elif chosen == copy_act:
            self._copy_summary()

    # -----------------------------------------------------------------
    # 导出 / 复制
    # -----------------------------------------------------------------
    def _detail_row(self) -> dict[str, Any]:
        """把详情里的漏洞字段摊成导出用的那一行（列定义见 `export.py`）。"""
        vuln = (self._detail or {}).get("vuln") or {}
        return {
            "id": vuln.get("id", ""),
            "name": vuln.get("name", ""),
            "cve": vuln.get("cve", ""),
            "type": vuln.get("type", ""),
            "severity": vuln.get("severity", ""),
            "status": vuln.get("status", ""),
            "asset": vuln.get("asset", ""),
            "project": vuln.get("project", ""),
            "found": vuln.get("found", ""),
            "description": vuln.get("description", ""),
        }

    def _export_detail(self) -> None:
        """导出**当前这一条**漏洞（证据已在手上，不用再查一次）。"""
        row = self._detail_row()
        if not row["id"]:
            self._notify("还没有打开任何漏洞")
            return

        blocks = (self._detail or {}).get("evidence") or []
        note = f"已留存（{len(blocks)} 项）" if blocks else "未留存"

        chosen = exporter.ask_save_path(
            self.window_ref, vuln_export.default_base_name(1)
        )
        if chosen is None:
            return  # 使用者取消，不是失败
        path, fmt = chosen
        content = vuln_export.build(
            [row], fmt,
            scope_desc=f"单条漏洞（{row['id']}）",
            filters_desc="—",
            evidence_of=lambda _vuln_id: note,
        )
        try:
            exporter.write_text(path, content)
        except OSError as exc:
            self._notify(f"导出失败：{exc}")
            return
        self._notify(f"已导出到 {path}")

    def _copy_summary(self) -> None:
        """复制漏洞编号 + 一段文字摘要（可直接粘进聊天 / 邮件）。"""
        row = self._detail_row()
        if not row["id"]:
            self._notify("还没有打开任何漏洞")
            return
        text = "\n".join([
            f"{row['name']}（{row['id']}）",
            f"严重程度：{row['severity']}　当前状态：{row['status']}",
            f"CVE 编号：{row['cve']}　漏洞类型：{row['type']}",
            f"影响资产：{row['asset']}　所属项目：{row['project']}",
            f"发现时间：{row['found']}",
        ])
        QGuiApplication.clipboard().setText(text)
        self._notify("已复制漏洞编号与摘要")

    # -----------------------------------------------------------------
    # 各 Tab
    # -----------------------------------------------------------------
    def _tab_basic(self) -> list[QWidget]:
        detail = self._detail or {}
        vuln = detail["vuln"]

        life = Card(title="生命周期", icon="activity",
                    icon_color=tokens.PALETTE["primary"], spacing=14)
        life.add(_LifecycleBar(_STATUS_STAGE.get(vuln["status"], "发现")))

        info = Card(title="基本信息", icon="bug",
                    icon_color=tokens.PALETTE["primary"], spacing=14)
        info.add(Descriptions([
            ("漏洞编号", vuln["id"]),
            ("漏洞名称", vuln["name"]),
            ("CVE 编号", vuln["cve"]),
            ("漏洞类型", Tag(vuln["type"], tone_name="primary")),
            ("严重程度", StatusBadge(
                vuln["severity"], severity=SEVERITY_KEY.get(vuln["severity"], "info")
            )),
            ("当前状态", StatusBadge(
                vuln["status"], tone_name=VULN_STATUS_TONE.get(vuln["status"], "neutral")
            )),
            ("影响资产", vuln["asset"]),
            ("所属项目", vuln["project"]),
            ("发现时间", vuln["found"]),
            # 来源（T-07-B）：人工登记还是扫描扫出来的。
            # **扫出来的漏洞证据是机器留的**，这个区别使用者要看得见。
            ("来源", vuln.get("source", "—")),
            # 扫描来源才有的两样；人工登记的漏洞这里是「—」（它没有规则来源）。
            # 一并显示是**故意的**：让人一眼看出"这条是扫出来的、用的是哪条规则"。
            ("检测规则", vuln.get("poc_id", "—")),
            ("命中表现", vuln.get("poc_result", "—")),
            # 登记时填的说明。原显示在「修复建议」页签里，那个页签随 C-35 删除 →
            # 挪到这里，**避免登记数据看不见**。
            ("漏洞描述", vuln.get("description", "—")),
        ], columns=3))

        return [life, info, self._status_card(detail)]

    def _status_card(self, detail: dict[str, Any]) -> Card:
        """状态流转：把漏洞往前推一步，附证据、留备注。

        ⚠️ **能改成哪几个状态由核心给**（取数时的 `allowed_next`）—— 界面照单
        展示，不自己按规则推。流转规则只有一份（`core/internal/vulnerability`），
        界面复制一份，改规则时就会悄悄分叉。

        证据输入框**常驻**（不做"选了待确认才出现"的动态显示）：动态显隐多一层
        状态，出错时很难查；而常驻 + 标签写明"转待确认时必填"同样清楚。
        """
        vuln = detail["vuln"]
        options = detail.get("allowed_next") or []

        card = Card(title="状态流转", icon="git-branch",
                    icon_color=tokens.PALETTE["primary"], spacing=12)
        hint = QLabel(
            f"当前状态：{vuln['status']}。"
            + ("下面是这一步能改成的状态（由后台的流转规则决定）：" if options
               else "该状态是生命周期终点，不能再变更。")
        )
        hint.setObjectName("SettingDesc")
        hint.setWordWrap(True)
        card.add(hint)
        if not options:
            return card

        self._next_options = options
        self._to_status = Select([o["label"] for o in options], width=180)

        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(10)
        row_lay.addWidget(self._to_status)
        self._transition_btn = PrimaryButton("变更状态", icon="arrow-right")
        self._transition_btn.clicked.connect(self._on_transition)
        row_lay.addWidget(self._transition_btn)
        row_lay.addWidget(stretch_spacer())
        card.add(row)

        self._note_input = TextInput("备注（可选）——会记进操作记录")
        card.add(_field("备注", self._note_input))

        self._raw_req = TextArea(
            "粘贴原始请求，例如：\nPOST /api/v1/user/query HTTP/1.1\nHost: 10.10.10.5", height=96)
        self._raw_resp = TextArea(
            "粘贴原始响应，例如：\nHTTP/1.1 200 OK\nX-Response-Time: 3.021s", height=96)
        card.add(_field("原始请求（转「待确认」时必填）", self._raw_req))
        card.add(_field("原始响应（转「待确认」时必填）", self._raw_resp))
        return card

    def _on_transition(self) -> None:
        """提交状态流转。合法性由核心判定，这里只把选中的值原样递过去。"""
        vuln = (self._detail or {}).get("vuln") or {}
        options = getattr(self, "_next_options", [])
        index = self._to_status.currentIndex()
        if index < 0 or index >= len(options):
            self._notify("请选择要改成的状态")
            return

        result = services.vuln.transition(
            vuln_id=vuln.get("id", ""),
            to_status=options[index]["label"],
            note=self._note_input.text(),
            raw_request=self._raw_req.toPlainText(),
            raw_response=self._raw_resp.toPlainText(),
        )
        self._notify(result.message)
        if result.ok:
            # 重新取数：状态、允许的下一步、证据都可能变了
            self.load(vuln.get("id", ""))

    def _mark_false_positive(self) -> None:
        """「标记为误报」——直接走状态流转，不再问一次。

        不做二次确认的理由：这一步是**可逆**的（误报可以改回待确认，
        见 §6.2.5 的流转表），而且每次变更都写审计链。

        当前状态不允许标误报时（例如已关闭、已经是误报）如实说明，
        不假装成功 —— 能不能改由核心说了算。
        """
        detail = self._detail or {}
        vuln = detail.get("vuln") or {}
        target = next((o for o in (detail.get("allowed_next") or [])
                       if o["label"] == "误报"), None)
        if target is None:
            self._notify(f"当前状态（{vuln.get('status', '—')}）不能标为误报")
            return
        result = services.vuln.transition(
            vuln_id=vuln.get("id", ""), to_status=target["label"])
        self._notify(result.message)
        if result.ok:
            self.load(vuln.get("id", ""))

    def _tab_affected(self) -> list[QWidget]:
        detail = self._detail or {}
        columns = [
            Column("name", "资产名称", kind="icon_text", stretch=True),
            Column("type", "类型", kind="muted", width=110),
            Column("ip", "IP 地址", kind="muted", width=150),
            Column("port", "端口", kind="muted", width=110),
            Column("status", "受影响状态", kind="badge", width=120),
            Column("actions", "操作", kind="actions", width=110, actions=["详情"]),
        ]
        rows = [{
            "name": {"text": a["name"], "icon": "database", "color": tokens.PALETTE["primary"]},
            "type": a["type"],
            "ip": a["ip"],
            "port": a["port"],
            "status": make_badge_spec(
                a["status"], "danger" if a["status"] == "受影响" else "warning"
            ),
            "actions": ["详情"],
            "_id": a.get("id", ""),
        } for a in detail["affected"]]
        return [self._table_card(
            "影响资产", "database", columns, rows,
            subtitle="该漏洞命中的资产及其受影响程度",
            footer_text=f"共 {len(rows)} 个资产受影响",
            on_action=lambda i, action: (
                self._open_asset_row(rows[i]) if action == "详情" else None),
        )]

    def _open_asset_row(self, row: dict) -> None:
        """影响资产的「详情」→ 跳资产中心打开那条资产（关联双向可达）。"""
        asset_id = row.get("_id", "")
        router = getattr(self.window_ref, "router", None)
        if asset_id and router is not None and router.navigate("asset_center"):
            router.page("asset_center").open_asset(asset_id)
            return
        self._notify("资产详情：该功能尚未实现")

    def _tab_evidence(self) -> list[QWidget]:
        detail = self._detail or {}

        if not detail["evidence"]:
            # 没有证据是**真状态**，不是"功能没做"（读取接口已接入，就是空的）
            return [EmptyState(
                icon="file-text",
                title="还没有证据",
                description="转「待确认」时后台强制要求原始请求与响应 —— "
                            "没有可复现证据的漏洞，报告经不起复现。\n"
                            "在「基本信息」页的「状态流转」里填入并提交，证据会存在这里。",
            )]

        # CodeBlock 自带标题栏 + 复制按钮，直接使用，避免再套一层 Card 造成双标题 / 双边框
        blocks = [
            CodeBlock(item["text"], title=item["title"], height=180)
            for item in detail["evidence"]
        ]

        note = Card(title="判定依据", icon="info",
                    icon_color=tokens.PALETTE["primary"], spacing=10)
        text = QLabel(
            (detail.get("evidence_notes") or "").strip()
            or "证据在「状态流转」提交时留存，作为漏洞成立的原始记录。"
        )
        text.setObjectName("SettingDesc")
        text.setWordWrap(True)
        note.add(text)
        return blocks + [note]

    # ⚠️ `_tab_fix`（修复建议）与 `_tab_retest`（复测记录）已随「修复 / 复测」
    # 两个环节删除（裁定 C-35）。登记时填的说明没丢 —— 挪到了「基本信息」的
    # **漏洞描述**；「参考信息」里的 CVE 官方公告链接也没丢，同一个 CVE 编号
    # 就在基本信息里。
    #
    # ⚠️ `_tab_verify`（验证记录）也已撤掉（2026-09-20 所有者裁定）：后台从来没有
    # 这张表（取数是硬编码空数组），页签里的「暂无验证记录」**不是"真的没有"，
    # 而是"功能没做"** —— 那正是本项目最忌讳的"分不清空与没做"。撤掉比留着诚实。

    # -----------------------------------------------------------------
    def on_enter(self) -> None:
        self.scroll_to_top()
