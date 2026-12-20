"""P4 项目知识页 · 平台共享选择视图：显式选择/升级/移除精确发布版本。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...components.card import Card
from ...widgets.button import PrimaryButton, SecondaryButton, SoftButton
from ....services import services
from ....infrastructure.rpc.client import CoreUnavailable


class PlatformSelectionView(QWidget):
    """当前项目显式选择的平台版本 + 可选平台发布版本目录。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)

        self._scope_label = QLabel("")
        self._scope_label.setObjectName("SettingDesc")
        card = Card(
            title="当前项目选择的平台共享版本",
            icon="check-circle",
            subtitle="项目只使用这里明确选择的精确版本；平台发布新版本不会自动改变本项目的依据",
        )
        card.add(self._scope_label)
        self.selected_table = self._make_table(["标题", "逻辑条目", "版本", "状态", "操作"])
        card.add(self.selected_table)
        lay.addWidget(card)

        avail = Card(
            title="平台共享知识目录（已发布版本）",
            icon="layers",
            subtitle="选择后仅当前项目只读可用；修改请先复制到当前项目，不影响平台或其他项目",
        )
        self.available_table = self._make_table(["标题", "逻辑条目", "版本", "内容哈希", "操作"])
        avail.add(self.available_table)
        lay.addWidget(avail, 1)

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    def on_enter(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        try:
            scope = services.knowledge.scope_summary()
            selections = services.knowledge.selections()
            available = services.knowledge.selectable_platform()
        except CoreUnavailable:
            return
        self._scope_label.setText(
            f"系统知识版本：{scope.get('system_release') or '未安装'} · "
            f"系统 {scope.get('system_docs', 0)} 篇 · 已选平台 {scope.get('selected_platform_docs', 0)} 篇 · "
            f"本项目 {scope.get('project_docs', 0)} 篇")
        self._fill_selected(selections)
        self._fill_available(available, selections)

    def _fill_selected(self, rows: list[dict]) -> None:
        table = self.selected_table
        table.setRowCount(len(rows))
        for r, sel in enumerate(rows):
            table.setItem(r, 0, QTableWidgetItem(sel.get("title", "")))
            table.setItem(r, 1, QTableWidgetItem(sel.get("logical_id", "")))
            table.setItem(r, 2, QTableWidgetItem(f"v{sel.get('version_no', 0)}"))
            status = "已下架（仍按所选版本使用）" if sel.get("withdrawn") else (
                f"可升级到 v{sel.get('latest_version_no')}" if sel.get("upgrade_available") else "生效中")
            table.setItem(r, 3, QTableWidgetItem(status))
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(6)
            if sel.get("upgrade_available") and not sel.get("withdrawn"):
                up = SoftButton(f"升级到 v{sel.get('latest_version_no')}")
                up.clicked.connect(lambda _=False, s=sel: self._set(s, "upgrade", s.get("latest_version_no", 0)))
                lay.addWidget(up)
            copy = SoftButton("复制到当前项目")
            copy.clicked.connect(lambda _=False, s=sel: self._copy(s))
            lay.addWidget(copy)
            remove = SoftButton("移除")
            remove.clicked.connect(lambda _=False, s=sel: self._set(s, "remove", s.get("version_no", 0)))
            lay.addWidget(remove)
            table.setCellWidget(r, 4, box)

    def _fill_available(self, rows: list[dict], selected: list[dict]) -> None:
        chosen = {(s.get("logical_id"), s.get("version_no")) for s in selected}
        chosen_logical = {s.get("logical_id") for s in selected}
        table = self.available_table
        table.setRowCount(len(rows))
        for r, ver in enumerate(rows):
            table.setItem(r, 0, QTableWidgetItem(ver.get("title", "")))
            table.setItem(r, 1, QTableWidgetItem(ver.get("logical_id", "")))
            table.setItem(r, 2, QTableWidgetItem(f"v{ver.get('version_no', 0)}"))
            table.setItem(r, 3, QTableWidgetItem((ver.get("content_hash") or "")[:16]))
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(4, 2, 4, 2)
            if (ver.get("logical_id"), ver.get("version_no")) in chosen:
                lay.addWidget(QLabel("已选择"))
            else:
                label = "升级/切换" if ver.get("logical_id") in chosen_logical else "选择"
                btn = PrimaryButton(label)
                btn.clicked.connect(lambda _=False, v=ver: self._set(v, "select", v.get("version_no", 0)))
                lay.addWidget(btn)
            table.setCellWidget(r, 4, box)

    def _toast(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def _set(self, ver: dict, action: str, version_no: int) -> None:
        try:
            services.knowledge.set_selection(ver.get("logical_id", ""), int(version_no), action)
        except CoreUnavailable as exc:
            self._toast(f"调整平台知识选择失败：{exc}")
            return
        self._toast("已移除平台共享选择（平台资料未被删除）" if action == "remove"
                    else f"已记录精确版本 v{version_no}")
        self.refresh()

    def _copy(self, sel: dict) -> None:
        try:
            result = services.knowledge.copy_platform(
                sel.get("logical_id", ""), int(sel.get("version_no", 0)))
        except CoreUnavailable as exc:
            self._toast(f"复制到当前项目失败：{exc}")
            return
        title = (result.get("doc") or {}).get("title", "")
        self._toast(f"已创建独立项目副本「{title}」；平台版本不受影响")
        self.refresh()
