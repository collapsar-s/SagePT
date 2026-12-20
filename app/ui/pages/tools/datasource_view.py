"""工具与集成 · 第三方数据源视图（2026-10-12 接真）。

## 这一页管什么

外部情报服务的**台账**：登记 / 编辑 / 启停 / 删除，外加设计 §6.4.2 硬约束 2
要求的「禁止使用第三方数据源」总开关。

## ⚠️ 本批**没有同步**，所以界面上不能有"同步"相关的东西

平台还没有"真去拉数据"这条代码路径（那要按提供方各写一个适配器、要限流、
要出站记账）。因此：

  · **「立即同步」按钮与行内「同步」动作都删掉了** —— 留着必然是"点了没反应"，
    而按本项目纪律，留一个点了没反应的入口比没有这个入口更糟；
  · **状态只有「已启用 / 已停用」两态**，筛选下拉里**没有**「已同步 / 同步中 /
    同步失败 / 未同步」—— 那四个值本批永远产生不出来，是死选项；
  · 统计卡只保留能算出来的三张（数据源 / 已启用 / 已停用）；
  · 「最近同步」列恒为「从未同步」—— 这是**实话**，不是"取不到数据"
    （后者才显示「—」）。后续批次接上同步后，这一列自然变成真时间。
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from ...widgets.badge import make_badge_spec
from ...widgets.banner import Banner
from ...widgets.button import PrimaryButton
from ...widgets.switch import Switch
from ...components.dialog import ConfirmDialog, InfoDialog
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.providers.specs.tools import SOURCE_STATUS_TONE, SOURCE_TYPE_NAMES
from ...theme import tokens
from .dialogs import DataSourceDialog

_TYPE_ICON = {
    "威胁情报": "shield",
    "IP 情报": "globe",
    "域名情报": "network",
    "漏洞情报": "bug",
    "资产情报": "database",
}

_SOURCE_TYPE_TONE = {
    "威胁情报": "danger",
    "IP 情报": "cyan",
    "域名情报": "info",
    "漏洞情报": "purple",
    "资产情报": "primary",
}


class DataSourceTable(TablePage):
    """第三方数据源台账。"""

    #: 导出列（见 `TablePage.export_spec`）。这里**没有**密钥值 ——
    #: 关联的是密钥编号，密钥本体在核心侧、界面拿不到。
    EXPORT_COLUMNS = [
        ("name", "数据源"),
        ("type", "类型"),
        ("vendor", "提供方"),
        ("status", "状态"),
        ("frequency", "同步频率"),
        ("last_sync", "最近同步"),
        ("coverage", "数据覆盖"),
    ]
    EXPORT_TITLE = "第三方数据源台账"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window

        add_btn = PrimaryButton("添加数据源", icon="plus")
        super().__init__(
            self._columns(),
            # 统计卡构造期不给（同 API Key 页）：数字要等取到真数据才填，
            # 传 None 而不是一排 0 ——「0 个数据源」是个**结论**。
            stat_specs=None,
            placeholder="搜索数据源名称、提供方...",
            search_width=240,
            filters=[
                ("type", ["全部类型", *SOURCE_TYPE_NAMES]),
                ("status", ["全部状态", *SOURCE_STATUS_TONE]),
            ],
            buttons=[add_btn],
            row_height=52,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        add_btn.clicked.connect(self._create)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "数据源", kind="icon_text", stretch=True),
            Column("type", "类型", kind="badge", width=110),
            Column("vendor", "提供方", kind="muted", width=120),
            Column("status", "状态", kind="badge", width=104),
            Column("frequency", "同步频率", kind="muted", width=120),
            Column("last_sync", "最近同步", kind="muted", width=140),
            Column("actions", "操作", kind="actions", width=152,
                   actions=["详情", "编辑", "更多"]),
        ]

    # -----------------------------------------------------------------
    @staticmethod
    def _stat_specs(rows: list[dict]) -> list[dict]:
        enabled = sum(1 for r in rows if r["status"] == "已启用")
        return [
            {"label": "数据源", "value": str(len(rows)), "icon": "cloud",
             "tone": "primary"},
            {"label": "已启用", "value": str(enabled), "icon": "check-circle",
             "tone": "success"},
            {"label": "已停用", "value": str(len(rows) - enabled), "icon": "pause",
             "tone": "neutral"},
        ]

    def _fetch(self) -> list[dict]:
        """取全量（不过滤）—— 统计卡要基于全量算，不被筛选条件带偏。"""
        return services.tool.data_sources()

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        # 空态语义：后端已接时，空列表是**真实状态**（还没登记过数据源），
        # 不再是「功能未完成开发」；掉线时保持默认占位。
        if backend_state.BACKEND_READY:
            self.set_empty_text(
                "还没有登记数据源",
                "点右上角「添加数据源」，填入外部情报服务的名称与提供方。"
                "本批只做登记与启停 —— 平台还不会真的去拉数据。",
            )

        all_rows = self._fetch()
        self.set_stats(self._stat_specs(all_rows))

        rows = services.tool.data_sources(
            keyword=self.search_text(),
            type=self.filter_value("type"),
            status=self.filter_value("status"),
        )
        self.set_rows([{
            "name": {
                "text": row["name"],
                "icon": _TYPE_ICON.get(row["type"], "cloud"),
                "color": tokens.tone(
                    _SOURCE_TYPE_TONE.get(row["type"], "primary"))[0],
            },
            "type": make_badge_spec(
                row["type"], _SOURCE_TYPE_TONE.get(row["type"], "neutral")
            ),
            "vendor": row["vendor"],
            "status": make_badge_spec(
                row["status"], SOURCE_STATUS_TONE.get(row["status"], "neutral")
            ),
            "frequency": row["frequency"],
            "last_sync": row["last_sync"],
            "actions": ["详情", "编辑", "更多"],
            # 平铺键：验收脚本与后续逻辑直读用（与台账页同一惯例）
            "_id": row["id"],
            "_name": row["name"],
            "_status": row["status"],
            "_enabled": row["enabled"],
            "_type": row["type"],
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
        if action == "编辑":
            self._edit(row)
            return
        self._show_row_menu(row, index, action)

    def _create(self) -> None:
        dialog = DataSourceDialog(self.window_ref, keys=services.tool.api_keys())
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.save_data_source(
            name=values["name"], type=values["type"], vendor=values["vendor"],
            frequency=values["frequency"], coverage=values["coverage"],
            key_id=values["key_id"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _edit(self, row: dict) -> None:
        dialog = DataSourceDialog(self.window_ref, source=row,
                                  keys=services.tool.api_keys())
        if not dialog.exec():
            return
        values = dialog.values()
        result = services.tool.save_data_source(
            source_id=values["source_id"], name=values["name"], type=values["type"],
            vendor=values["vendor"], frequency=values["frequency"],
            coverage=values["coverage"], key_id=values["key_id"],
        )
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _show_row_menu(self, row: dict, index: int, action: str) -> None:
        menu = QMenu(self)
        toggle_act = menu.addAction("停用" if row.get("enabled") else "启用")
        menu.addSeparator()
        remove_act = menu.addAction("删除")
        picked = menu.exec(self.table.action_menu_pos(index, action))
        if picked is toggle_act:
            result = services.tool.set_data_source_state(
                source_id=row["id"], enabled=not row.get("enabled"), name=row["name"])
            self._toast_result(result)
            if result.ok:
                self.refresh()
        elif picked is remove_act:
            self._remove(row)

    def _remove(self, row: dict) -> None:
        dialog = ConfirmDialog(
            f"删除数据源「{row['name']}」？",
            "删除后它不再出现在列表里，关联的密钥不会被删除。"
            "这次操作会记入审计链。",
            confirm_text="删除",
            danger=True,
            parent=self.window_ref,
        )
        if not dialog.exec():
            return
        result = services.tool.delete_data_source(source_id=row["id"], name=row["name"])
        self._toast_result(result)
        if result.ok:
            self.refresh()

    def _show_detail(self, row: dict) -> None:
        # 「关联密钥」在详情里显示**名字**而不是编号 —— 编号对使用者没有意义。
        key_label = "未关联"
        if row.get("key_id"):
            key_label = next(
                (k["name"] for k in services.tool.api_keys()
                 if k["id"] == row["key_id"]),
                f"（已失效）{row['key_id']}",
            )
        dialog = InfoDialog(
            row["name"],
            [
                ("数据源编号", row["id"]),
                ("类型", row["type"]),
                ("提供方", row["vendor"]),
                ("状态", row["status"]),
                ("同步频率", row["frequency"]),
                ("最近同步", row["last_sync"]),
                ("数据覆盖", row["coverage"]),
                ("关联密钥", key_label),
                ("最近更新", row["updated"]),
            ],
            subtitle="第三方数据源信息",
            description="本批只做登记与启停：平台还不会真的去拉数据，"
                        "其它模块也还没有消费它 —— 那两件事在后续批次。",
            parent=self.window_ref,
        )
        dialog.exec()

    # -----------------------------------------------------------------
    def _toast_result(self, result: Any, icon: str | None = None) -> None:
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


class DataSourcesView(QWidget):
    """第三方数据源：说明 + 总开关 + 数据源台账。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        lay.addWidget(Banner(
            "第三方数据源在这里统一登记（名称 / 类型 / 提供方 / 关联密钥），"
            "供信息探测、资产中心、漏洞中心与 AI 助手共用同一份配置。"
            "**本批只做登记与启停**：平台还不会真的去拉数据，其它模块也还没有消费它。",
            tone_name="info",
            icon="cloud",
        ))
        lay.addWidget(self._switch_row())

        self.table_page = DataSourceTable(window)
        lay.addWidget(self.table_page, 1)

    # -----------------------------------------------------------------
    def _switch_row(self) -> QWidget:
        """「禁止使用第三方数据源」总开关（设计 §6.4.2 硬约束 2）。

        ⚠️ 文案要说实话：**本批只记录开关状态**。平台现在没有任何"调用第三方
        数据源"的代码路径，所以"关掉之后会被拒绝"这件事还没发生 ——
        写成"已阻断"就是把将来时当现在时说（本项目最忌的那种话）。
        """
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.third_party_switch = Switch(checked=True)
        self.third_party_switch.toggled.connect(self._on_third_party_toggled)
        row.addWidget(self.third_party_switch)
        row.addWidget(QLabel("禁止使用第三方数据源"))
        hint = QLabel("（本批只记录开关状态；真正的「拒绝调用」随后续批次生效）")
        hint.setObjectName("MutedHint")
        row.addWidget(hint)
        row.addStretch(1)
        return box

    def _on_third_party_toggled(self, checked: bool) -> None:
        result = services.tool.set_third_party_enabled(enabled=not checked)
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(result.message,
                 icon="check-circle" if result.ok else "alert-triangle")
        if not result.ok:
            # 写失败就把开关拨回去 —— 让控件状态与后台状态一致，
            # 否则使用者会以为"关掉了"，而实际没关。
            self._sync_switch()

    def _sync_switch(self) -> None:
        """把开关拨到后台记录的状态。**屏蔽信号**：这是程序性改值，
        不屏蔽的话 `setChecked` 会反过来再发一次保存请求（来回打架）。"""
        enabled = services.tool.third_party_enabled()
        self.third_party_switch.blockSignals(True)
        self.third_party_switch.setChecked(not enabled)
        self.third_party_switch.blockSignals(False)

    def refresh(self) -> None:
        self.table_page.refresh()

    def on_enter(self) -> None:
        self._sync_switch()
        self.refresh()
