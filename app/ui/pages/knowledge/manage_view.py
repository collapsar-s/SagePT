"""知识库 · 知识管理视图。

管理进入知识库的原始知识数据（《功能架构》§18）。
第一批（2026-09-29）：上传（MD/TXT/HTML）→ 核心"解析/清洗/切片/索引"同事务
→ 台账真数据；删除走页面层二次确认（连带切片，G-5）。
台账导出（2026-10-26）：通用导出件 `EXPORT_COLUMNS`（技能中心同一条路），
导的是当前筛选出的文档清单，**不含正文**。

⚠️ 构造期一律不取数（见文件头口径）：`on_enter` 才 `refresh`。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from ...widgets.base import IconLabel
from ...widgets.button import SecondaryButton
from ...components.card import Card
from ...components.pipeline import PipelineSteps
from ...components.table import Column
from ...components.table_page import TablePage
from ....services import services
from ....infrastructure.rpc import mapping
from ...theme import tokens

_TYPE_ICON = {
    "Markdown": "code",
    "TXT": "file-text",
    "HTML": "globe",
}

#: 显示名 → 落库代号（与 `mapping.KNOWLEDGE_FORMAT_NAME` 同一份词表翻转而来）。
_FORMAT_CODES = {v: k for k, v in mapping.KNOWLEDGE_FORMAT_NAME.items()}


class KnowledgeDocTable(TablePage):
    """文档台账（真数据）。"""

    deleteRequested = pyqtSignal(str, str)   # doc_id, title（确认弹窗文案要用名字）
    detailRequested = pyqtSignal(str)

    #: 导出列（见 `TablePage.export_spec`），与表格列一一对应。
    #: 台账里只有文档的"目录信息"——标题/格式/集合/切片数，**不含正文**：
    #: 正文要拿原文走「详情」，导出清单冒充不了原文。
    EXPORT_COLUMNS = [
        ("name", "文档名称"),
        ("type", "类型"),
        ("collection", "集合"),
        ("chunks", "切片数"),
        ("updated", "更新时间"),
    ]
    EXPORT_TITLE = "知识文档台账"

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        self.window_ref = window
        super().__init__(
            self._columns(),
            stat_specs=[],
            placeholder="搜索文档标题...",
            search_width=250,
            filters=[("type", ["全部类型", *services.knowledge.doc_types()])],
            row_height=48,
            parent=parent,
        )
        self.filterChanged.connect(self.refresh)
        self.actionTriggered.connect(self._on_action)
        self.refresh()

    @staticmethod
    def _columns() -> list[Column]:
        return [
            Column("name", "文档名称", kind="icon_text", stretch=True),
            Column("type", "类型", kind="muted", width=110),
            Column("collection", "集合", kind="muted", width=110),
            Column("chunks", "切片数", kind="text", width=80, align="center"),
            Column("updated", "更新时间", kind="muted", width=152),
            Column("actions", "操作", kind="actions", width=126, actions=["详情", "删除"]),
        ]

    # -----------------------------------------------------------------
    def refresh(self) -> None:
        self.set_stats(services.knowledge.stats())

        rows = services.knowledge.docs(
            keyword=self.search_text(),
            # 「全部类型」或认不得的显示名 → 空代号之外的都要翻回代号；
            # 翻不出 = 不筛（类型下拉里只有产品定义过的那几项，翻不出即"全部"）。
            file_type=_FORMAT_CODES.get(self.filter_value("type"), "")
            if not self.filter_value("type").startswith("全部") else "",
        )
        self.set_rows([{
            "name": {
                "text": row["title"],
                "icon": _TYPE_ICON.get(row["format_display"], "file-text"),
                "color": tokens.PALETTE["primary"],
            },
            "type": row["format_display"],
            "collection": row["collection_display"],
            "chunks": str(row["chunk_count"]),
            "updated": row["updated"],
            "actions": ["详情", "删除"],
            "_id": row["id"],
            "_title": row["title"],
        } for row in rows])

    # -----------------------------------------------------------------
    def _on_action(self, index: int, action: str) -> None:
        row = self.row(index)
        if action == "详情":
            self.detailRequested.emit(row.get("_id", ""))
            return
        if action == "删除":
            # 只发信号：确认弹窗与删除调用由**页面层**编排（视图不自己弹窗、不自己调命令）。
            self.deleteRequested.emit(row.get("_id", ""), row.get("_title", ""))


class KnowledgeManageView(QWidget):
    """知识管理：入库流程 + 文档台账。"""

    deleteRequested = pyqtSignal(str, str)
    detailRequested = pyqtSignal(str)

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        lay.addWidget(self._ingest_card())
        self.doc_table = KnowledgeDocTable(window)
        self.doc_table.deleteRequested.connect(self.deleteRequested)
        self.doc_table.detailRequested.connect(self.detailRequested)
        lay.addWidget(self.doc_table, 1)

    # -----------------------------------------------------------------
    def _ingest_card(self) -> Card:
        card = Card(
            title="入库流程",
            icon="git-branch",
            icon_color=tokens.PALETTE["primary"],
            subtitle="上传后在核心一个事务里完成四步（失败整篇回滚，不留半截数据）；"
                     "向量索引由后台状态机异步补齐",
            spacing=12,
        )
        card.add(PipelineSteps(services.knowledge.ingest_pipeline()))

        formats = QWidget()
        from PyQt6.QtWidgets import QHBoxLayout, QLabel
        from PyQt6.QtCore import Qt as _Qt

        from ...widgets.badge import Tag
        from ...widgets.base import stretch_spacer

        fmt_lay = QHBoxLayout(formats)
        fmt_lay.setContentsMargins(0, 0, 0, 0)
        fmt_lay.setSpacing(8)
        fmt_lay.addWidget(
            IconLabel("layers", tokens.PALETTE["text_tertiary"], 14), 0,
            _Qt.AlignmentFlag.AlignVCenter,
        )
        caption = QLabel("支持的格式")
        caption.setObjectName("KbStatLabel")
        fmt_lay.addWidget(caption, 0, _Qt.AlignmentFlag.AlignVCenter)
        for fmt in services.knowledge.doc_types():
            fmt_lay.addWidget(Tag(fmt, tone_name="neutral"), 0, _Qt.AlignmentFlag.AlignVCenter)
        note = QLabel("（PDF / Word 随后续批次开放）")
        note.setObjectName("SettingDesc")
        fmt_lay.addWidget(note, 0, _Qt.AlignmentFlag.AlignVCenter)
        fmt_lay.addWidget(stretch_spacer())
        card.add(formats)
        return card
