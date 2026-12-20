"""平台项目中心 —— 空态引导 / 项目卡片 / 归档折叠区。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ...components.dialog import InfoDialog
from ...components.page import PageHeader
from ...theme import tokens
from ...widgets.banner import Banner
from ...widgets.base import IconLabel, rich_text, stretch_spacer
from ...widgets.button import LinkButton, PrimaryButton, SecondaryButton
from ...widgets.empty_state import EmptyState
from ...widgets.inputs import SearchBox
from .empty_guide import ProjectEmptyGuide
from .project_card import ProjectCard
from ....services import services


def status_color(status: str) -> str:
    tone = {
        "进行中": "primary",
        "准备中": "warning",
        "已完成": "success",
        "暂停": "neutral",
        "已归档": "neutral",
    }.get(status, "neutral")
    return tokens.tone(tone)[0]


class ProjectStatusTabs(QFrame):
    """紧凑状态页签（全部 / 进行中 / 已完成 / 已归档）。"""

    changed = pyqtSignal(str)

    _ORDER = [
        ("all", "全部"),
        ("active", "进行中"),
        ("done", "已完成"),
        ("archived", "已归档"),
    ]

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ProjectTabs")
        self._value = "all"
        self._buttons: dict[str, QPushButton] = {}

        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        for value, title in self._ORDER:
            btn = QPushButton(f"{title} 0")
            btn.setProperty("role", "project-tab")
            btn.setProperty("active", "true" if value == "all" else "false")
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFlat(True)
            btn.clicked.connect(lambda _=False, v=value: self.set_value(v))
            self._buttons[value] = btn
            lay.addWidget(btn)
        self.setFixedHeight(34)

    def value(self) -> str:
        return self._value

    def set_value(self, value: str, *, emit: bool = True) -> None:
        if value not in self._buttons or value == self._value:
            return
        self._value = value
        for key, btn in self._buttons.items():
            btn.setProperty("active", "true" if key == value else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if emit:
            self.changed.emit(value)

    def set_counts(self, counts: dict[str, int]) -> None:
        for value, title in self._ORDER:
            self._buttons[value].setText(f"{title} {counts.get(value, 0)}")

    def button(self, value: str) -> QPushButton:
        return self._buttons[value]


class WorkspaceNotice(QFrame):
    """已有项目但尚未打开时的隔离提示条。"""

    helpRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("WorkspaceNotice")
        self.setMinimumHeight(58)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)

        icon_box = QFrame()
        icon_box.setObjectName("NoticeIcon")
        icon_box.setFixedSize(32, 32)
        icon_lay = QHBoxLayout(icon_box)
        icon_lay.setContentsMargins(0, 0, 0, 0)
        icon_lay.addWidget(
            IconLabel("info", tokens.PALETTE["primary"], 16),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        lay.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignVCenter)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(2)
        title = QLabel("尚未进入项目工作空间")
        title.setObjectName("NoticeTitle")
        copy.addWidget(title)
        desc = QLabel("请选择一个项目打开。打开前，平台不会加载或展示任何项目的业务数据。")
        desc.setObjectName("NoticeDesc")
        desc.setWordWrap(True)
        copy.addWidget(desc)
        lay.addLayout(copy, 1)

        link = LinkButton("为什么需要先打开项目？", icon="arrow-right")
        link.clicked.connect(self.helpRequested.emit)
        lay.addWidget(link, 0, Qt.AlignmentFlag.AlignVCenter)


class ArchivedToggle(QFrame):
    """已归档项目折叠行。"""

    toggled = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ArchivedToggle")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumHeight(40)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(7)
        self._chevron = IconLabel(
            "chevron-right", tokens.PALETTE["text_tertiary"], 14
        )
        lay.addWidget(self._chevron, 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel("已归档项目")
        title.setObjectName("ArchivedTitle")
        lay.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        self._note = QLabel("")
        self._note.setObjectName("ArchivedNote")
        lay.addWidget(self._note, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(stretch_spacer())
        self._action = QLabel("展开查看")
        self._action.setObjectName("ArchivedAction")
        lay.addWidget(self._action, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_state(self, *, count: int, expanded: bool) -> None:
        self._note.setText(f"{count} 个 · 恢复后才能打开")
        self._chevron.set_icon(
            "chevron-down" if expanded else "chevron-right",
            tokens.PALETTE["text_tertiary"],
        )
        self._action.setText("收起" if expanded else "展开查看")

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.toggled.emit()
        super().mouseReleaseEvent(event)


class ProjectListView(QWidget):
    """平台项目中心：只呈现项目元数据与打开/管理入口。"""

    openRequested = pyqtSignal(str)
    createRequested = pyqtSignal()
    editRequested = pyqtSignal(str)
    archiveRequested = pyqtSignal(str)
    restoreRequested = pyqtSignal(str)
    batchArchiveRequested = pyqtSignal()

    _ACTIVE_STATUSES = frozenset({"进行中", "准备中", "暂停"})

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window_ref = window
        self._rows: list[dict] = []
        self._keyword = ""
        self._tab = "all"
        self._batch_mode = False
        self._selected_ids: set[str] = set()
        self._archived_expanded = False
        self._cards: list[ProjectCard] = []
        self._archived_cards: list[ProjectCard] = []
        self._list_page: QWidget | None = None
        self._cards_host: QWidget | None = None
        self._cards_grid: QGridLayout | None = None
        self._empty_filter: EmptyState | None = None
        self._archived_toggle: ArchivedToggle | None = None
        self._archived_host: QWidget | None = None
        self._archived_grid: QGridLayout | None = None
        self._batch_bar: QFrame | None = None
        self._batch_count: QLabel | None = None
        self.batch_archive_button: SecondaryButton | None = None
        self.tabs: ProjectStatusTabs | None = None
        self.search: SearchBox | None = None
        self.batch_button: SecondaryButton | None = None
        self.count_pill: QLabel | None = None
        self.workspace_notice: WorkspaceNotice | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("ProjectScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        root.addWidget(scroll)

        content = QWidget()
        self._content_lay = QVBoxLayout(content)
        self._content_lay.setContentsMargins(30, 22, 30, 24)
        self._content_lay.setSpacing(14)
        scroll.setWidget(content)

        # 页头
        self.create_button = PrimaryButton("新建项目", icon="plus")
        self.create_button.clicked.connect(self.createRequested.emit)
        self.header = PageHeader(
            "项目中心",
            description="每个项目拥有独立的数据、任务和 AI 上下文。创建或选择一个项目后，即可进入它专属的工作空间。",
            actions=[self.create_button],
        )
        self._content_lay.addWidget(self.header)

        # 作用域失效 / 创建失败等真实原因
        self.notice = Banner("", tone_name="warning")
        self.notice.setVisible(False)
        self._content_lay.addWidget(self.notice)

        self._stack = QStackedWidget()
        self._content_lay.addWidget(self._stack, 1)

        self._build_empty_page()
        self.refresh()

    # ------------------------------------------------------------------
    def _build_empty_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(12)

        self.empty_guide = ProjectEmptyGuide()
        self.empty_guide.createRequested.connect(self.createRequested.emit)
        self.empty_guide.helpRequested.connect(self._show_isolation_help)
        lay.addWidget(self.empty_guide, 1)

        note_row = QWidget()
        note_lay = QHBoxLayout(note_row)
        note_lay.setContentsMargins(2, 0, 2, 0)
        note_lay.setSpacing(8)
        note_lay.addWidget(
            IconLabel("info", tokens.PALETTE["text_tertiary"], 15),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        note = QLabel(
            rich_text(
                "**平台入口只处理项目目录与系统配置。** "
                "在打开项目之前，这里不会展示任何项目内的资产、漏洞、任务或 AI 内容。"
            )
        )
        note.setObjectName("BoundaryNote")
        note.setTextFormat(Qt.TextFormat.RichText)
        note.setWordWrap(True)
        note_lay.addWidget(note, 1)
        lay.addWidget(note_row)
        self._empty_page = page
        self._stack.addWidget(page)

    def _build_list_page(self) -> None:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        self.workspace_notice = WorkspaceNotice()
        self.workspace_notice.helpRequested.connect(self._show_isolation_help)
        lay.addWidget(self.workspace_notice)

        toolbar = QWidget()
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(12)

        title = QLabel("最近项目")
        title.setObjectName("ListTitle")
        bar.addWidget(title)
        self.count_pill = QLabel("0")
        self.count_pill.setObjectName("ProjectCountPill")
        bar.addWidget(self.count_pill)

        self.tabs = ProjectStatusTabs()
        self.tabs.changed.connect(self._on_tab_changed)
        bar.addWidget(self.tabs)
        bar.addWidget(stretch_spacer())

        self.search = SearchBox("搜索项目名称或说明", width=230, height=34)
        self.search.textChanged.connect(self._on_search_changed)
        bar.addWidget(self.search)

        self.batch_button = SecondaryButton("批量管理", icon="check", size="sm")
        self.batch_button.setToolTip("选择项目进行批量归档")
        self.batch_button.clicked.connect(self._toggle_batch_mode)
        bar.addWidget(self.batch_button)
        lay.addWidget(toolbar)

        self._batch_bar = QFrame()
        self._batch_bar.setObjectName("BatchBar")
        batch_lay = QHBoxLayout(self._batch_bar)
        batch_lay.setContentsMargins(12, 8, 12, 8)
        batch_lay.setSpacing(10)
        self._batch_count = QLabel("已选择 0 个项目")
        self._batch_count.setObjectName("BatchCount")
        batch_lay.addWidget(self._batch_count)
        batch_lay.addWidget(stretch_spacer())
        self.batch_archive_button = SecondaryButton("批量归档", size="sm")
        self.batch_archive_button.setEnabled(False)
        self.batch_archive_button.clicked.connect(self.batchArchiveRequested.emit)
        batch_lay.addWidget(self.batch_archive_button)
        self._batch_bar.setVisible(False)
        lay.addWidget(self._batch_bar)

        self._cards_host = QWidget()
        self._cards_grid = QGridLayout(self._cards_host)
        self._cards_grid.setContentsMargins(0, 0, 0, 0)
        self._cards_grid.setHorizontalSpacing(15)
        self._cards_grid.setVerticalSpacing(13)
        lay.addWidget(self._cards_host)

        self._empty_filter = EmptyState(
            icon="folder",
            title="没有匹配的项目",
            description="当前搜索或状态筛选下没有项目。",
            compact=True,
        )
        self._empty_filter.set_action("查看全部项目", self._reset_filters)
        self._empty_filter.setVisible(False)
        lay.addWidget(self._empty_filter)

        self._archived_toggle = ArchivedToggle()
        self._archived_toggle.toggled.connect(self._toggle_archived)
        self._archived_toggle.setVisible(False)
        lay.addWidget(self._archived_toggle)

        self._archived_host = QWidget()
        self._archived_grid = QGridLayout(self._archived_host)
        self._archived_grid.setContentsMargins(0, 0, 0, 0)
        self._archived_grid.setHorizontalSpacing(15)
        self._archived_grid.setVerticalSpacing(13)
        self._archived_host.setVisible(False)
        lay.addWidget(self._archived_host)

        lay.addStretch(1)
        self._list_page = page

    def _ensure_list_page(self) -> None:
        if self._list_page is None:
            self._build_list_page()
        if self._list_page is not None and self._stack.indexOf(self._list_page) < 0:
            self._stack.addWidget(self._list_page)

    def _drop_list_page(self) -> None:
        page, self._list_page = self._list_page, None
        if page is not None:
            self._stack.removeWidget(page)
            page.setParent(None)
            page.deleteLater()
        self._cards_host = None
        self._cards_grid = None
        self._empty_filter = None
        self._archived_toggle = None
        self._archived_host = None
        self._archived_grid = None
        self._batch_bar = None
        self._batch_count = None
        self.batch_archive_button = None
        self.tabs = None
        self.search = None
        self.batch_button = None
        self.count_pill = None
        self.workspace_notice = None

    # ------------------------------------------------------------------
    @staticmethod
    def _clear_grid(layout: QGridLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _reload(self) -> list[dict]:
        rows = services.project.list()
        return [dict(row) for row in rows if row.get("id")]

    def refresh(self) -> None:
        self._rows = self._reload()
        has_projects = bool(self._rows)
        if has_projects:
            self._ensure_list_page()
            self.header.set_description(
                "每个项目拥有独立的数据、任务和 AI 上下文。选择项目后进入它专属的工作空间。"
            )
            self.create_button.setVisible(True)
            self._stack.setCurrentWidget(self._list_page)
            self._render_projects()
        else:
            self._drop_list_page()
            self.header.set_description(
                "每个项目拥有独立的数据、任务和 AI 上下文。创建或选择一个项目后，即可进入它专属的工作空间。"
            )
            self.create_button.setVisible(False)
            self._stack.setCurrentWidget(self._empty_page)
            self._cards = []
            self._archived_cards = []
            self._keyword = ""
            self._tab = "all"
            self._archived_expanded = False
            self._batch_mode = False
            self._selected_ids.clear()

    def _counts(self) -> dict[str, int]:
        active = sum(1 for row in self._rows if row.get("status") in self._ACTIVE_STATUSES)
        done = sum(1 for row in self._rows if row.get("status") == "已完成")
        archived = sum(1 for row in self._rows if row.get("status") == "已归档")
        return {"all": len(self._rows), "active": active, "done": done, "archived": archived}

    def _matches_keyword(self, row: dict) -> bool:
        if not self._keyword:
            return True
        needle = self._keyword.lower()
        return needle in str(row.get("name") or "").lower() or needle in str(
            row.get("description") or ""
        ).lower()

    def _render_projects(self) -> None:
        counts = self._counts()
        self.count_pill.setText(str(counts["all"]))
        self.tabs.set_counts(counts)
        self.tabs.set_value(self._tab, emit=False)

        rows = [row for row in self._rows if self._matches_keyword(row)]
        active = [row for row in rows if row.get("status") != "已归档"]
        archived = [row for row in rows if row.get("status") == "已归档"]
        if self._tab == "all":
            visible = active
        elif self._tab == "active":
            visible = [r for r in active if r.get("status") in self._ACTIVE_STATUSES]
        elif self._tab == "done":
            visible = [r for r in active if r.get("status") == "已完成"]
        else:
            visible = []

        active_ids = {str(r.get("id")) for r in active}
        self._selected_ids &= active_ids

        self._clear_grid(self._cards_grid)
        self._cards: list[ProjectCard] = []
        for index, row in enumerate(visible):
            card = self._make_card(row, archived_section=False)
            self._cards.append(card)
            self._cards_grid.addWidget(card, index // 2, index % 2)
        self._cards_grid.setColumnStretch(0, 1)
        self._cards_grid.setColumnStretch(1, 1)
        self._cards_host.setVisible(bool(visible))

        show_archived = self._tab == "archived" or self._archived_expanded
        self._archived_toggle.setVisible(bool(archived))
        self._archived_toggle.set_state(
            count=len(archived), expanded=show_archived
        )
        self._clear_grid(self._archived_grid)
        self._archived_cards = []
        if show_archived:
            for index, row in enumerate(archived):
                card = self._make_card(row, archived_section=True)
                self._archived_cards.append(card)
                self._archived_grid.addWidget(card, index // 2, index % 2)
        self._archived_grid.setColumnStretch(0, 1)
        self._archived_grid.setColumnStretch(1, 1)
        self._archived_host.setVisible(bool(show_archived and archived))

        no_match = not visible and (self._tab != "all" or not archived)
        self._empty_filter.setVisible(no_match)
        if no_match:
            if self._keyword:
                self._empty_filter.set_text(
                    "没有匹配的项目", f"没有项目匹配「{self._keyword}」，请调整搜索词。"
                )
            elif self._tab == "active":
                self._empty_filter.set_text(
                    "暂无进行中的项目", "可以在「全部」中查看其他状态的项目。"
                )
            elif self._tab == "done":
                self._empty_filter.set_text(
                    "暂无已完成的项目", "可以在「全部」中查看其他状态的项目。"
                )
            else:
                self._empty_filter.set_text(
                    "暂无已归档项目", "归档项目后会出现在这里；恢复后才能重新打开。"
                )

        self._update_batch_ui()

    def _make_card(self, row: dict, *, archived_section: bool) -> ProjectCard:
        del archived_section
        project_id = str(row.get("id") or "")
        card = ProjectCard(
            row,
            batch_mode=self._batch_mode and row.get("status") != "已归档",
            selected=project_id in self._selected_ids,
        )
        card.openRequested.connect(self.openRequested.emit)
        card.editRequested.connect(self.editRequested.emit)
        card.archiveRequested.connect(self.archiveRequested.emit)
        card.restoreRequested.connect(self.restoreRequested.emit)
        card.selectionChanged.connect(self._on_card_selection_changed)
        return card

    # ------------------------------------------------------------------
    def _on_tab_changed(self, value: str) -> None:
        self._tab = value
        if value == "archived":
            self._archived_expanded = True
        self._render_projects()

    def _on_search_changed(self, text: str) -> None:
        self._keyword = (text or "").strip()
        if self._rows:
            self._render_projects()

    def _toggle_archived(self) -> None:
        self._archived_expanded = not self._archived_expanded
        self._render_projects()

    def _reset_filters(self) -> None:
        self._keyword = ""
        self._tab = "all"
        self._archived_expanded = False
        self.search.blockSignals(True)
        self.search.set_text("")
        self.search.blockSignals(False)
        self._render_projects()

    def _toggle_batch_mode(self) -> None:
        self._set_batch_mode(not self._batch_mode)

    def _set_batch_mode(self, enabled: bool) -> None:
        self._batch_mode = bool(enabled)
        self._selected_ids.clear()
        self.batch_button.setText("退出批量" if self._batch_mode else "批量管理")
        self._batch_bar.setVisible(self._batch_mode)
        self._render_projects()

    def set_batch_mode(self, enabled: bool) -> None:
        if self._batch_mode != bool(enabled):
            self._set_batch_mode(enabled)

    def _on_card_selection_changed(self, project_id: str, checked: bool) -> None:
        if checked:
            self._selected_ids.add(project_id)
        else:
            self._selected_ids.discard(project_id)
        self._update_batch_ui()

    def _update_batch_ui(self) -> None:
        selected = len(self._selected_ids)
        self._batch_count.setText(f"已选择 {selected} 个项目")
        self.batch_archive_button.setEnabled(selected > 0)

    # ------------------------------------------------------------------
    def _show_isolation_help(self) -> None:
        dialog = InfoDialog(
            "项目隔离与工作空间",
            [
                (
                    "窗口独立作用域",
                    "每个窗口各自持有并维护一个项目作用域；切换项目会先关闭旧作用域，"
                    "返回项目中心会立即撤销当前作用域。",
                ),
                (
                    "业务数据隔离",
                    "资产、漏洞、任务、工作流、知识库与 AI 对话只在打开的项目作用域内读取，"
                    "不会跨项目展示或检索。",
                ),
                (
                    "平台模式职责",
                    "未打开项目时，平台入口只处理项目目录、工具与集成、系统设置等平台级能力，"
                    "不会加载项目业务数据。",
                ),
                (
                    "归档与恢复",
                    "归档会立即使该项目在所有窗口中的工作空间失效；恢复项目后仍需重新打开才能进入。",
                ),
            ],
            subtitle="为什么需要先打开项目",
            description="项目范围由核心服务强制校验；界面隐藏业务菜单只是呈现方式，不能替代服务端守卫。",
            width=620,
            columns=1,
            close_text="知道了",
            parent=self.window_ref or self,
        )
        dialog.exec()

    # ------------------------------------------------------------------
    def set_workspace_notice(self, reason: str) -> None:
        text = (reason or "").strip()
        if text:
            self.notice.set_tone("warning", text)
        self.notice.setVisible(bool(text))

    def selected_project_ids(self) -> list[str]:
        if not self._selected_ids:
            return []
        return [
            str(row.get("id"))
            for row in self._rows
            if str(row.get("id")) in self._selected_ids
        ]

    def visible_cards(self) -> list[ProjectCard]:
        return list(self._cards)

    def archived_cards(self) -> list[ProjectCard]:
        return list(self._archived_cards)

    def is_zero_state(self) -> bool:
        return self._stack.currentWidget() is self._empty_page

    def page_title(self) -> str:
        return self.header.title_label().text()

    def export_spec(self):
        return None

    def export_filtered(self, notify) -> None:
        del notify

    def on_enter(self) -> None:
        self.refresh()
