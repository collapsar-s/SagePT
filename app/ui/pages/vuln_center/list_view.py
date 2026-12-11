"""漏洞中心 · 漏洞列表视图。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.button import SecondaryButton
from ...components import exporter
from ...components.stats import StatCard
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....services.session import ALL_PROJECTS
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.vulns import (
    SEVERITIES,
    SEVERITY_KEY,
    VULN_STATUSES,
    VULN_STATUS_TONE,
    VULN_TYPES,
)
from ...theme import tokens
from ...widgets.badge import severity_spec, make_badge_spec
from . import export as vuln_export


class VulnListView(TablePage):
    """漏洞列表。"""

    openRequested = pyqtSignal(str)  # vuln_id

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        super().__init__(
            self._columns(),
            placeholder="搜索漏洞名称、CVE、资产...",
            search_width=220,
            filters=[
                ("severity", ["全部严重程度", *SEVERITIES]),
                ("status", ["全部状态", *VULN_STATUSES]),
                ("project", [ALL_PROJECTS, *services.vuln.projects()]),
                ("type", ["全部类型", *VULN_TYPES]),
            ],
            buttons=[batch_btn],
            row_height=48,
            multi_select=True,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.rowActivated.connect(self._on_row_activated)
        self.actionTriggered.connect(self._on_action)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))
        # 项目筛选跟随当前项目（初始对齐一次 + 订阅切换后同步）。
        self.track_current_project(services.vuln.projects)
        self.refresh()

    # -----------------------------------------------------------------
    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "漏洞名称", kind="icon_text", stretch=True),
            Column("cve", "CVE 编号", kind="muted", width=150),
            Column("asset", "资产", kind="muted", width=130),
            Column("severity", "严重程度", kind="badge", width=104),
            Column("status", "状态", kind="badge", width=100),
            Column("found", "发现时间", kind="muted", width=120),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "更多"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义（漏洞手动录入批次起后端已接）：核心已连时，空列表是**真实状态**
        # （查过了，就是还没有漏洞），不再是「功能未完成开发」—— 后者会让使用者
        # 以为功能没做（本项目最忌讳的"分不清空与没做"）。
        # 核心未连时保持默认占位："没做"和"做过是 0 条"是两件事。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有漏洞",
                "点右上角「报告漏洞」登记第一条。",
            )
        # 统计卡与**列表同一口径**（同一个「项目」筛选值）：不跟的话会出现
        # "卡片说 7 条、下面列表 0 条"的自相矛盾（口径判据只此一处）。
        self.set_stats(services.vuln.stats(project=self.filter_value("project")))
        rows = services.vuln.vulns(
            keyword=self.search_text(),
            severity=self.filter_value("severity"),
            status=self.filter_value("status"),
            project=self.filter_value("project"),
            type=self.filter_value("type"),
        )
        mapped = []
        for row in rows:
            key = SEVERITY_KEY.get(row["severity"], "info")
            mapped.append({
                "name": {
                    "text": row["name"],
                    "icon": "bug",
                    "color": tokens.SEVERITY[key][0],
                },
                "cve": row["cve"],
                "asset": row["asset"],
                "severity": severity_spec(row["severity"], key),
                "status": make_badge_spec(
                    row["status"], VULN_STATUS_TONE.get(row["status"], "neutral")
                ),
                "found": row["found"],
                "actions": ["详情", "更多"],
                "_id": row["id"],
                "_name": row["name"],
            })
        self.set_rows(mapped)

    # -----------------------------------------------------------------
    def _on_row_activated(self, index: int) -> None:
        vuln_id = self.row(index).get("_id")
        if vuln_id:
            self.openRequested.emit(vuln_id)

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        vuln_id = row.get("_id")
        if action == "详情" and vuln_id:
            self.openRequested.emit(vuln_id)
            return
        menu = QMenu(self)
        mark_false = menu.addAction("标记为误报")
        chosen = menu.exec(self.table.action_menu_pos(index, action))
        if chosen is None:
            return
        if chosen == mark_false:
            self._mark_false_positive(row)
            return
        # 走到这里说明菜单加了新项但没接线 —— 如实说"尚未实现"而不是"后端未接入"：
        # 后者会让人去查连接，而后端是连着的（真实原因：功能没写）。
        self._notify(f"「{row.get('_name', '')}」的「{chosen.text()}」：该功能尚未实现")

    def _mark_false_positive(self, row: dict) -> None:
        """列表里直接标误报 —— 与详情页走同一个入口，规则仍在核心。

        能不能标由核心判定（已关闭 / 已经是误报会被拒），界面只把结果如实说出来。
        """
        vuln_id = row.get("_id")
        if not vuln_id:
            return
        result = services.vuln.transition(vuln_id=vuln_id, to_status="误报")
        self._notify(result.message)
        if result.ok:
            self.refresh()

    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        export_act = menu.addAction("批量导出")
        menu.addSeparator()
        mark_false = menu.addAction("批量标记误报")
        chosen = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if chosen is None:
            return
        if chosen == export_act:
            self.export_checked()
        elif chosen == mark_false:
            self.mark_checked_false_positive()

    # -----------------------------------------------------------------
    # 批量操作（作用于**表格里勾选的行**，见 DataTable(multi_select=True)）
    # -----------------------------------------------------------------
    def export_checked(self) -> None:
        """把勾选的行导出去（Markdown / CSV，格式在「另存为」里选）。"""
        rows = self.table.checked_rows()
        if not rows:
            self._notify("请先勾选要导出的漏洞（表格最左侧的方框）")
            return
        chosen = exporter.ask_save_path(
            self.window_ref, vuln_export.default_base_name(len(rows))
        )
        if chosen is None:
            return  # 使用者取消，不是失败
        path, fmt = chosen
        content = vuln_export.build(
            rows, fmt,
            scope_desc="列表里已勾选的漏洞",
            filters_desc=self.filters_description(),
            evidence_of=self.evidence_note,
        )
        try:
            exporter.write_text(path, content)
        except OSError as exc:
            self._notify(f"导出失败：{exc}")
            return
        self._notify(f"已导出 {len(rows)} 条漏洞到 {path}")

    def mark_checked_false_positive(self) -> None:
        """批量标误报 —— **逐条尽力而为**（所有者 2026-09-20 裁定）。

        为什么不"一条不行就整体回滚"：已关闭 / 已经是误报的本来就不该改，
        让一条挡住其余九十条，等于把批量操作变成碰运气。
        结果如实分开报：**成功几条**、**跳过几条**（并点名前几个）。
        能不能改始终由核心判定，这里只汇总。
        """
        rows = self.table.checked_rows()
        if not rows:
            self._notify("请先勾选要标记的漏洞（表格最左侧的方框）")
            return

        ok = 0
        skipped: list[str] = []
        for row in rows:
            vuln_id = row.get("_id")
            if not vuln_id:
                continue
            result = services.vuln.transition(vuln_id=vuln_id, to_status="误报")
            if result.ok:
                ok += 1
            else:
                skipped.append(row.get("_name", vuln_id))

        if ok:
            self.refresh()

        parts = [f"成功 {ok} 条"]
        if skipped:
            shown = "、".join(skipped[:3]) + ("…" if len(skipped) > 3 else "")
            parts.append(f"跳过 {len(skipped)} 条（{shown}）")
        self._notify("批量标记误报：" + "，".join(parts))

    # -----------------------------------------------------------------
    # 导出用的两个小查询
    # -----------------------------------------------------------------
    #: 筛选下拉 → 报告里怎么写（顺序即展示顺序）
    _FILTER_LABELS = (
        ("severity", "严重程度"),
        ("status", "当前状态"),
        ("project", "所属项目"),
        ("type", "漏洞类型"),
    )

    def filters_description(self) -> str:
        """把当前筛选说成人话，写进报告抬头。

        下拉里的第一项是「全部X」——那不是筛选条件，不写进报告
        （否则每份报告都写着"严重程度=全部严重程度"，等于没说）。
        """
        parts: list[str] = []
        keyword = self.search_text().strip()
        if keyword:
            parts.append(f"关键词={keyword}")
        for key, label in self._FILTER_LABELS:
            value = self.filter_value(key)
            if value and not value.startswith("全部"):
                parts.append(f"{label}={value}")
        return " · ".join(parts) if parts else "全部（未筛选）"

    def evidence_note(self, vuln_id: str) -> str:
        """这条漏洞有没有可复现证据 —— 报告里**只说有没有**，不抄原文。

        列表取数不带证据（证据在 `GetVuln` 上），所以这里按条再查一次详情。
        报告的价值有一半在"到底有没有可复现证据"，省掉这一查就只剩一张表。

        ⚠️ 单条读不到**不让整份报告导不出**：返回一句如实说明，继续下一条。
        """
        try:
            detail = services.vuln.detail(vuln_id)
        except Exception:  # noqa: BLE001 —— 见 docstring：单条失败不该毁掉整次导出
            return "读取失败"
        if detail is None:
            return "读取不到"
        blocks = detail.get("evidence") or []
        return f"已留存（{len(blocks)} 项）" if blocks else "未留存"

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)


__all__ = ["VulnListView", "StatCard"]
