"""工具与集成 · 外部工具视图（外部工具批次 A 起接真数据）。

重点解决：SagePT 如何**安全、统一地**调用外部工具（《功能架构》§27）。

P0 定案（2026-09-19）后这一页的真实口径：
  · 第一批工具三种：subfinder / httpx / nmap；
  · 平台**不自动下载**，使用者自装，这里只做「登记 + 现场检测」；
  · 旧设计图上的「接入方式 / 调用次数 / 最近调用」没有真数据来源，
    已随假数据一起撤掉 —— 不编造。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QMenu, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.button import PrimaryButton, SecondaryButton
from ...components.dialog import ConfirmDialog, InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ...theme import tokens
from .dialogs import EXTERNAL_KINDS, ExternalToolDialog
from .nuclei_guide import NucleiGuideCard, nuclei_registered

#: 状态 → 色调（显示词由 api_provider 统一翻译，这里只配色）
_STATUS_TONE: dict[str, str] = {
    "正常": "success",
    "未安装": "danger",
    "检测异常": "warning",
    "未检测": "neutral",
    "已禁用": "neutral",
}

#: 状态 → 行首图标颜色（运行时从令牌取，勿在模块级固化）
_STATUS_PALETTE_KEY: dict[str, str] = {
    "正常": "success",
    "未安装": "danger",
    "检测异常": "warning",
    "未检测": "text_disabled",
    "已禁用": "text_disabled",
}


class ExternalToolsView(TablePage):
    """外部工具：使用者自装的 subfinder / httpx / nmap 的登记与检测。"""

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    EXPORT_COLUMNS = [
        ("name", "工具名称"),
        ("kind", "类型"),
        ("command", "命令路径"),
        ("version", "版本"),
        ("status", "状态"),
        ("updated", "最近更新"),
    ]
    EXPORT_TITLE = "外部工具登记"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        add_btn = PrimaryButton("添加外部工具", icon="plus")
        batch_btn = SecondaryButton("批量操作", icon="chevron-down")
        super().__init__(
            self._columns(),
            stat_specs=self._stat_specs(services.tool.external()),
            placeholder="搜索工具名称、命令路径...",
            search_width=240,
            filters=[
                ("kind", ["全部类型", *EXTERNAL_KINDS]),
                ("status", ["全部状态", "正常", "未安装", "检测异常", "未检测", "已禁用"]),
            ],
            buttons=[add_btn, batch_btn],
            row_height=52,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        add_btn.clicked.connect(self._add_tool)
        batch_btn.clicked.connect(lambda: self._show_batch_menu(batch_btn))

        # Nuclei 引导卡（需求 REQ-VULN-02 的 F1）：**空态与非空态都要看得到** ——
        # 所以它挂在工具条下面，而不是塞进空态说明里
        # （塞进空态的话，表里一有数据引导就消失了，可"没接上"这件事并没有消失）。
        # ⚠️ 这里只**建**、不取数；显隐由 `refresh()` 按**已经取到的那份数据**决定 ——
        #    构造期多一次取数会让界面基线的①调用轨迹报"不一致"（本项目既有坑）。
        self._nuclei_guide = NucleiGuideCard(
            on_register=lambda: self._add_tool(default_kind="nuclei"),
        )
        self.set_notice(self._nuclei_guide)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "工具名称", kind="icon_text", stretch=True),
            Column("kind", "类型", kind="muted", width=110),
            Column("command", "命令路径", kind="muted", stretch=True),
            Column("version", "版本", kind="muted", width=88),
            Column("status", "状态", kind="badge", width=100),
            Column("updated", "最近更新", kind="muted", width=152),
            Column("actions", "操作", kind="actions", width=152,
                   actions=["详情", "测试", "更多"]),
        ]

    # -----------------------------------------------------------------
    @staticmethod
    def _stat_specs(rows: list[dict]) -> list[dict]:
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        return [
            {"label": "外部工具", "value": str(len(rows)), "icon": "wrench",
             "tone": "primary"},
            {"label": "正常", "value": str(counts.get("正常", 0)), "icon": "check-circle",
             "tone": "success"},
            {"label": "未安装 / 异常", "value": str(
                counts.get("未安装", 0) + counts.get("检测异常", 0)),
             "icon": "alert-triangle", "tone": "warning"},
            {"label": "已禁用", "value": str(counts.get("已禁用", 0)), "icon": "pause",
             "tone": "neutral"},
        ]

    def _fetch(self) -> list[dict]:
        """取全量（不过滤）—— 统计卡要基于全量算，不被筛选条件带偏。"""
        return services.tool.external()

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：后端已接时，空列表是**真实状态**（还没登记过工具），
        # 不再是「功能未完成开发」；掉线时保持默认占位。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有登记外部工具",
                "点右上角「添加外部工具」，填入你本机已安装的 "
                "subfinder / httpx / nmap / nuclei 的可执行文件路径"
                "（nuclei 只服务漏洞扫描，怎么接见下面的引导）。",
            )

        # ⚠️ 一次取数供三处用（统计卡 / 引导卡显隐 / 列表）——
        #    多取一次会在界面上看不出来，但会让"零变化"基线的调用轨迹对不上。
        all_rows = self._fetch()
        self.set_stats(self._stat_specs(all_rows))
        # 引导卡：**没登记过 nuclei** 才露（判据见 `nuclei_registered`）。
        # ⚠️ 后端没连上一律不露 —— 那时点「去登记 nuclei」必然失败，是假入口。
        self._nuclei_guide.setVisible(
            backend_state.BACKEND_READY and not nuclei_registered(all_rows)
        )

        kind = self.filter_value("kind")
        rows = services.tool.external(
            keyword=self.search_text(),
            status=self.filter_value("status"),
        )
        if kind and not kind.startswith("全部"):
            rows = [r for r in rows if r["kind"] == kind]

        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": "terminal",
                "color": tokens.PALETTE[
                    _STATUS_PALETTE_KEY.get(row["status"], "primary")],
            },
            "kind": row["kind"],
            "command": row["command"],
            "version": row["version"],
            "status": make_badge_spec(
                row["status"], _STATUS_TONE.get(row["status"], "neutral")
            ),
            "updated": row["updated"],
            "actions": ["详情", "测试", "更多"],
            # 平铺键：验收脚本与后续逻辑直读用（与台账页同一惯例）
            "_id": row["id"],
            "_name": row["name"],
            "_status": row["status"],
            "_version": row["version"],
            "_enabled": row["enabled"],
            "_row": row,
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index).get("_row", {})
        if not row:
            return
        if action == "详情":
            self._show_detail(row)
            return
        if action == "测试":
            self._detect(row)
            return
        self._show_row_menu(row, index, action)

    def _add_tool(self, *, default_kind: str = "") -> None:
        """添加外部工具。`default_kind` 供**引导卡**用（走 Nuclei 引导时预选 nuclei）。"""
        dialog = ExternalToolDialog(self.window_ref, default_kind=default_kind)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.register_external(
            name=values["name"], kind=values["kind"],
            command=values["command"], note=values["note"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _edit_tool(self, row: dict) -> None:
        dialog = ExternalToolDialog(self.window_ref, tool=row)
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.register_external(
            tool_id=values["tool_id"], name=values["name"], kind=values["kind"],
            command=values["command"], note=values["note"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _detect(self, row: dict) -> None:
        """行内「测试」：真的让后台跑一次现场检测，结论如实显示。"""
        result = services.tool.detect_external(tool_id=row["id"], name=row["name"])
        icon = "check-circle"
        if not result.ok or result.data.get("detect_state") != "ok":
            icon = "alert-triangle"
        self._toast_result(result, icon=icon)
        self.refresh()  # 无论结论如何都刷新：版本号 / 状态已落库

    def _show_row_menu(self, row: dict, index: int, action: str) -> None:
        menu = QMenu(self)
        edit_act = menu.addAction("编辑")
        toggle_act = menu.addAction("禁用" if row.get("enabled") else "启用")
        menu.addSeparator()
        remove_act = menu.addAction("移除")
        picked = menu.exec(self.table.action_menu_pos(index, action))
        if picked is edit_act:
            self._edit_tool(row)
        elif picked is toggle_act:
            result = services.tool.set_external_state(
                tool_id=row["id"], enabled=not row.get("enabled"), name=row["name"])
            self._toast_result(result)
            if result.ok:
                self.refresh()
        elif picked is remove_act:
            self._remove_tool(row)

    def _remove_tool(self, row: dict) -> None:
        dialog = ConfirmDialog(
            f"移除外部工具「{row['name']}」？",
            "移除后它不再出现在列表里，也不能再被任务选用；"
            "这次操作会记入审计链。工具本体不会被卸载（平台从不替你装，也不替你删）。",
            confirm_text="移除",
            danger=True,
            parent=self.window_ref,
        )
        if not dialog.exec():
            return
        result = services.tool.remove_external(tool_id=row["id"], name=row["name"])
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _show_detail(self, row: dict) -> None:
        dialog = InfoDialog(
            row["name"],
            [
                ("工具编号", row["id"]),
                ("工具类型", row["kind"]),
                ("命令路径", row["command"]),
                ("版本", row["version"]),
                ("状态", row["status"]),
                ("最近更新", row["updated"]),
            ],
            subtitle="外部工具信息",
            description=row["note"] or "（未填写备注）",
            description_tone="warning" if row["status"] != "正常" else "info",
            parent=self.window_ref,
        )
        dialog.exec()


    # -----------------------------------------------------------------
    def _show_batch_menu(self, anchor: QWidget) -> None:
        menu = QMenu(self)
        check_act = menu.addAction("批量检查可用性")
        enable_act = menu.addAction("批量启用")
        disable_act = menu.addAction("批量禁用")
        picked = menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height() + 6)))
        if picked is check_act:
            self._batch_detect()
        elif picked is enable_act:
            self._batch_state(True)
        elif picked is disable_act:
            self._batch_state(False)

    def _batch_detect(self) -> None:
        rows = self._fetch()
        if not rows:
            self._notify("还没有可检测的外部工具")
            return
        ok = 0
        for r in rows:
            res = services.tool.detect_external(tool_id=r["id"], name=r["name"])
            if res.ok and res.data.get("detect_state") == "ok":
                ok += 1
        self._notify(f"批量检测完成：{ok}/{len(rows)} 可用",
                     icon="check-circle" if ok == len(rows) else "alert-triangle")
        self.refresh()

    def _batch_state(self, enabled: bool) -> None:
        rows = [r for r in self._fetch() if r["enabled"] != enabled]
        if not rows:
            self._notify("所有工具已处于该状态")
            return
        ok = sum(1 for r in rows
                 if services.tool.set_external_state(
                     tool_id=r["id"], enabled=enabled, name=r["name"]).ok)
        self._notify(f"批量{'启用' if enabled else '禁用'}完成：{ok}/{len(rows)} 成功",
                     icon="check-circle" if ok == len(rows) else "alert-triangle")
        self.refresh()

    # -----------------------------------------------------------------
    def _toast_result(self, result, icon: str | None = None) -> None:
        if icon is None:
            icon = "check-circle" if result.ok else "alert-triangle"
        self._notify(result.message, icon=icon)

    def _notify(self, text: str, icon: str = "") -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            if icon:
                show(text, icon=icon)
            else:
                show(text)

