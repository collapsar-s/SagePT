"""知识库 · 知识管理视图（P4：三类归属 + 项目复制/发布/只读边界）。"""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from ...components.card import Card
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.rpc import mapping

_TYPE_ICON = {"Markdown": "code", "TXT": "file-text", "HTML": "globe"}
_FORMAT_CODES = {v: k for k, v in mapping.KNOWLEDGE_FORMAT_NAME.items()}
_VECTOR_TEXT = {"pending": "待索引", "in_progress": "索引中", "done": "已索引", "failed": "失败"}


def owner_display(row: dict) -> str:
    kind = row.get("owner_kind") or ""
    if kind == "system":
        return "系统只读"
    if kind == "platform":
        version = row.get("version_no") or 0
        return f"平台共享 v{version}" if version else "平台共享"
    if kind == "project":
        if row.get("origin_kind") == "platform":
            return f"本项目（复制自平台 v{row.get('origin_version_no', 0)}）"
        if row.get("origin_kind") == "quarantine":
            return "本项目（迁移归入）"
        return "本项目"
    return "—"


class KnowledgeDocTable(TablePage):
    """当前项目允许集合内的知识文档台账。"""

    deleteRequested = pyqtSignal(str, str)
    detailRequested = pyqtSignal(str)
    copyPlatformRequested = pyqtSignal(str, int)
    publishProjectRequested = pyqtSignal(str)

    EXPORT_COLUMNS = [
        ("name", "文档名称"), ("owner", "归属"), ("type", "类型"),
        ("collection", "集合"), ("chunks", "切片数"), ("updated", "更新时间"),
    ]
    EXPORT_TITLE = "知识文档台账"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        super().__init__(
            self._columns(), stat_specs=[], placeholder="搜索文档标题...",
            search_width=230,
            filters=[("type", ["全部类型", *services.knowledge.doc_types()])],
            row_height=48, parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "文档名称", kind="icon_text", stretch=True),
            Column("owner", "归属", kind="muted", width=170),
            Column("type", "类型", kind="muted", width=86),
            Column("collection", "集合", kind="muted", width=100),
            Column("chunks", "切片数", kind="text", width=70, align="center"),
            Column("updated", "更新时间", kind="muted", width=140),
            Column("actions", "操作", kind="actions", width=182, actions=["详情"]),
        ]

    def refresh(self) -> None:
        self.set_stats(services.knowledge.stats())
        filter_type = self.filter_value("type")
        rows = services.knowledge.docs(
            keyword=self.search_text(),
            file_type=_FORMAT_CODES.get(filter_type, "")
            if filter_type and not filter_type.startswith("全部") else "",
        )
        mapped = []
        for row in rows:
            row = dict(row)
            kind = row.get("owner_kind") or ""
            actions = ["详情"]
            if kind == "project":
                actions.extend(["发布", "删除"])
            elif kind == "platform" and row.get("logical_id") and row.get("version_no"):
                actions.append("复制到项目")
            row["actions"] = actions
            row["owner_text"] = owner_display(row)
            row["vector_text"] = _VECTOR_TEXT.get(row.get("vector_status", ""), row.get("vector_status", "—"))
            mapped.append(row)
        self.set_rows([{
            "name": {"text": row["title"], "icon": _TYPE_ICON.get(row["format_display"], "file-text")},
            "owner": row["owner_text"],
            "type": row["format_display"],
            "collection": row["collection_display"],
            "chunks": str(row["chunk_count"]),
            "updated": row["updated"],
            "actions": row["actions"],
            "_row": row,
        } for row in mapped])

    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if not row:
            return
        data = row.get("_row") or {}
        if action == "详情":
            self.detailRequested.emit(data.get("id", ""))
        elif action == "删除":
            self.deleteRequested.emit(data.get("id", ""), data.get("title", ""))
        elif action == "复制到项目":
            self.copyPlatformRequested.emit(data.get("logical_id", ""), int(data.get("version_no", 0)))
        elif action == "发布":
            self.publishProjectRequested.emit(data.get("id", ""))


class KnowledgeManageView(QWidget):
    deleteRequested = pyqtSignal(str, str)
    detailRequested = pyqtSignal(str)
    copyPlatformRequested = pyqtSignal(str, int)
    publishProjectRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        card = Card(
            title="项目知识管理",
            icon="book",
            subtitle="只显示当前系统只读知识、本项目明确选择的平台发布版本和本项目知识；"
                     "平台资料只读，修改前请先复制到当前项目",
        )
        lay.addWidget(card)
        self.doc_table = KnowledgeDocTable(window)
        self.doc_table.deleteRequested.connect(self.deleteRequested)
        self.doc_table.detailRequested.connect(self.detailRequested)
        self.doc_table.copyPlatformRequested.connect(self.copyPlatformRequested)
        self.doc_table.publishProjectRequested.connect(self.publishProjectRequested)
        lay.addWidget(self.doc_table, 1)

    def on_enter(self) -> None:
        self.doc_table.refresh()
