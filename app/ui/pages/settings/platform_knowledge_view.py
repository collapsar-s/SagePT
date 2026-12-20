"""系统设置 · 平台知识管理（项目之外的明确平台入口）。

只管理平台共享知识的逻辑条目、草稿与不可变发布版本；不能浏览项目知识。
"""

from __future__ import annotations

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ....services import services
from ....infrastructure.providers import backend as backend_state
from ....infrastructure.rpc.client import CoreUnavailable
from ...components.card import Card
from ...widgets.button import PrimaryButton, SecondaryButton, SoftButton


class _DraftDialog(QDialog):
    def __init__(self, parent: QWidget | None, entry: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("平台知识草稿")
        self.resize(720, 520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.title_edit = QLineEdit((entry or {}).get("title", ""))
        self.collection_edit = QLineEdit((entry or {}).get("collection", "user_notes"))
        self.meta_edit = QLineEdit(((entry or {}).get("draft") or {}).get("meta", '{"format":"md"}'))
        self.content_edit = QPlainTextEdit(((entry or {}).get("draft") or {}).get("content", ""))
        form.addRow("标题", self.title_edit)
        form.addRow("集合", self.collection_edit)
        form.addRow("元数据 JSON", self.meta_edit)
        form.addRow("正文", self.content_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class PlatformKnowledgeView(QWidget):
    """平台共享知识：草稿 → 不可变发布版本；下架/删除受引用保护。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        self._entries: list[dict] = []
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        header = QHBoxLayout()
        self._status = QLabel("")
        self._status.setObjectName("SettingDesc")
        header.addWidget(self._status, 1)
        refresh = SecondaryButton("刷新")
        refresh.clicked.connect(self.refresh)
        new_btn = PrimaryButton("新建草稿")
        new_btn.clicked.connect(self._new_draft)
        rebuild = SecondaryButton("重建平台索引")
        rebuild.clicked.connect(self._rebuild_index)
        header.addWidget(refresh)
        header.addWidget(new_btn)
        header.addWidget(rebuild)
        lay.addLayout(header)

        entries_card = Card(
            title="平台知识逻辑条目与发布版本",
            icon="layers",
            subtitle="平台发布新版本不会改变已选择旧版本的项目；被项目固定引用的版本只能下架，不能硬删除",
        )
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["标题", "逻辑条目", "集合", "版本", "草稿", "操作"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        entries_card.add(self.table)
        lay.addWidget(entries_card)

        versions_card = Card(title="所选条目的发布版本", icon="git-branch",
                             subtitle="操作只影响平台共享版本；已选项目在显式升级/移除前继续使用原版本")
        self.versions_table = QTableWidget(0, 6)
        self.versions_table.setHorizontalHeaderLabels(
            ["版本", "标题", "内容哈希", "创建时间", "状态", "操作"])
        self.versions_table.verticalHeader().setVisible(False)
        self.versions_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.versions_table.horizontalHeader().setStretchLastSection(True)
        versions_card.add(self.versions_table)
        lay.addWidget(versions_card, 1)
        self._current_logical = ""
        self.table.itemSelectionChanged.connect(self._on_selection)

    def _toast(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)

    def on_enter(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        try:
            data = services.knowledge.platform_entries()
        except CoreUnavailable:
            return
        self._entries = list(data.get("entries") or [])
        self._status.setText(
            f"共 {data.get('total', len(self._entries))} 个逻辑条目 · "
            f"平台目录同步投影 {data.get('catalog_projection_docs', 0)} 篇（只读平台目录）")
        self.table.setRowCount(len(self._entries))
        for r, entry in enumerate(self._entries):
            versions = entry.get("versions") or []
            latest = f"v{max((v.get('version_no', 0) for v in versions), default=0)}" if versions else "未发布"
            self.table.setItem(r, 0, QTableWidgetItem(entry.get("title", "")))
            self.table.setItem(r, 1, QTableWidgetItem(entry.get("logical_id", "")))
            self.table.setItem(r, 2, QTableWidgetItem(entry.get("collection", "")))
            self.table.setItem(r, 3, QTableWidgetItem(latest))
            self.table.setItem(r, 4, QTableWidgetItem("有草稿" if entry.get("draft") else "无"))
            box = QWidget()
            row = QHBoxLayout(box)
            row.setContentsMargins(4, 2, 4, 2)
            row.setSpacing(6)
            edit = SoftButton("编辑草稿")
            edit.clicked.connect(lambda _=False, i=r: self._edit_draft(i))
            row.addWidget(edit)
            pub = SoftButton("发布新版本")
            pub.clicked.connect(lambda _=False, i=r: self._publish(i))
            row.addWidget(pub)
            self.table.setCellWidget(r, 5, box)
        if self._entries:
            self.table.selectRow(0)
            self._on_selection()
        else:
            self.versions_table.setRowCount(0)

    def _on_selection(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._entries):
            self.versions_table.setRowCount(0)
            return
        entry = self._entries[row]
        self._current_logical = entry.get("logical_id", "")
        versions = entry.get("versions") or []
        self.versions_table.setRowCount(len(versions))
        for r, v in enumerate(versions):
            self.versions_table.setItem(r, 0, QTableWidgetItem(f"v{v.get('version_no', 0)}"))
            self.versions_table.setItem(r, 1, QTableWidgetItem(v.get("title", "")))
            self.versions_table.setItem(r, 2, QTableWidgetItem((v.get("content_hash") or "")[:16]))
            self.versions_table.setItem(r, 3, QTableWidgetItem(v.get("created_at", "")))
            state = ("已下架：" + (v.get("withdrawn_reason") or "")) if v.get("withdrawn") else (
                "被项目引用（不可硬删）" if v.get("in_use") else "可清理")
            self.versions_table.setItem(r, 4, QTableWidgetItem(state))
            box = QWidget()
            row_lay = QHBoxLayout(box)
            row_lay.setContentsMargins(4, 2, 4, 2)
            row_lay.setSpacing(6)
            if not v.get("withdrawn"):
                wd = SoftButton("下架")
                wd.clicked.connect(lambda _=False, x=v: self._withdraw(x))
                row_lay.addWidget(wd)
            if not v.get("in_use"):
                rm = SoftButton("删除")
                rm.clicked.connect(lambda _=False, x=v: self._delete_version(x))
                row_lay.addWidget(rm)
            self.versions_table.setCellWidget(r, 5, box)

    def _new_draft(self) -> None:
        if not backend_state.BACKEND_READY and not backend_state.backend_ready():
            self._toast("未连接核心，无法保存平台草稿")
            return
        dlg = _DraftDialog(self.window_ref)
        if not dlg.exec():
            return
        try:
            services.knowledge.save_platform_draft(
                title=dlg.title_edit.text(), collection=dlg.collection_edit.text().strip(),
                content=dlg.content_edit.toPlainText(), meta=dlg.meta_edit.text())
        except CoreUnavailable as exc:
            self._toast(f"保存草稿失败：{exc}")
            return
        self._toast("平台知识草稿已保存（尚未发布）")
        self.refresh()

    def _edit_draft(self, index: int) -> None:
        entry = self._entries[index]
        dlg = _DraftDialog(self.window_ref, entry)
        if not dlg.exec():
            return
        try:
            services.knowledge.save_platform_draft(
                logical_id=entry.get("logical_id", ""), title=dlg.title_edit.text(),
                collection=dlg.collection_edit.text().strip(),
                content=dlg.content_edit.toPlainText(), meta=dlg.meta_edit.text())
        except CoreUnavailable as exc:
            self._toast(f"保存草稿失败：{exc}")
            return
        self._toast("草稿已更新；已发布版本保持不变，需显式发布新版本")
        self.refresh()

    def _publish(self, index: int) -> None:
        entry = self._entries[index]
        if not entry.get("draft"):
            self._toast("该条目还没有草稿，不能发布")
            return
        try:
            result = services.knowledge.publish_platform(entry.get("logical_id", ""))
        except CoreUnavailable as exc:
            self._toast(f"发布失败：{exc}")
            return
        v = result.get("version") or {}
        self._toast(f"已发布不可变版本 v{v.get('version_no', 0)}；旧版本保持可用")
        self.refresh()

    def _withdraw(self, version: dict) -> None:
        try:
            services.knowledge.withdraw_platform_version(
                version.get("logical_id", ""), int(version.get("version_no", 0)),
                reason="平台停止新选择")
        except CoreUnavailable as exc:
            self._toast(f"下架失败：{exc}")
            return
        self._toast("版本已下架：停止新选择，已选项目仍按原版本使用")
        self.refresh()

    def _delete_version(self, version: dict) -> None:
        try:
            services.knowledge.delete_platform_version(
                version.get("logical_id", ""), int(version.get("version_no", 0)))
        except CoreUnavailable as exc:
            self._toast(f"删除失败：{exc}")
            return
        self._toast("未被引用的平台版本已清理")
        self.refresh()

    def _rebuild_index(self) -> None:
        try:
            result = services.knowledge.rebuild_platform_index()
        except CoreUnavailable as exc:
            self._toast(f"触发平台索引重建失败：{exc}")
            return
        self._toast(str(result.get("detail") or "已请求平台索引重建"))
