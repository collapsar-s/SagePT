"""平台项目中心 · 项目元数据卡片。"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from ...theme import tokens
from ...widgets.base import ElidedLabel, IconLabel
from ...widgets.badge import StatusBadge
from ...widgets.button import IconButton, SoftButton
from ....infrastructure.providers.specs.projects import STATUS_TONE


class ProjectCard(QFrame):
    """只展示项目元数据（名称/说明/状态/更新时间）与操作入口。"""

    openRequested = pyqtSignal(str)
    editRequested = pyqtSignal(str)
    archiveRequested = pyqtSignal(str)
    restoreRequested = pyqtSignal(str)
    selectionChanged = pyqtSignal(str, bool)

    def __init__(
        self,
        row: dict,
        *,
        batch_mode: bool = False,
        selected: bool = False,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.row = dict(row)
        self.project_id = str(row.get("id") or "")
        self.status = str(row.get("status") or "")
        self.archived = self.status == "已归档"

        self.setObjectName("ProjectCard")
        self.setProperty("archived", "true" if self.archived else "false")
        self.setMinimumHeight(132)

        root = QVBoxLayout(self)
        root.setContentsMargins(15, 14, 15, 13)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(11)

        icon_box = QFrame()
        icon_box.setObjectName("ProjectCardIcon")
        icon_box.setFixedSize(36, 36)
        icon_lay = QHBoxLayout(icon_box)
        icon_lay.setContentsMargins(0, 0, 0, 0)
        icon_lay.addWidget(
            IconLabel("folder", tokens.PALETTE["primary"], 18),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        top.addWidget(icon_box, 0, Qt.AlignmentFlag.AlignTop)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(3)
        name = str(row.get("name") or "未命名项目")
        self.name_label = ElidedLabel(name)
        self.name_label.setObjectName("ProjectCardTitle")
        copy.addWidget(self.name_label)
        description = str(row.get("description") or "").strip()
        self.desc_label = ElidedLabel(description or "暂无项目说明")
        self.desc_label.setObjectName("ProjectCardDesc")
        copy.addWidget(self.desc_label)
        top.addLayout(copy, 1)

        self.checkbox: QCheckBox | None = None
        self.more_button: IconButton | None = None
        if batch_mode:
            self.checkbox = QCheckBox()
            self.checkbox.setToolTip("选择用于批量操作")
            self.checkbox.setChecked(bool(selected))
            self.checkbox.toggled.connect(
                lambda checked: self.selectionChanged.emit(
                    self.project_id, bool(checked)
                )
            )
            top.addWidget(
                self.checkbox, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight
            )
        else:
            self.more_button = IconButton(
                "more", size=26, icon_size=16, tooltip="更多操作"
            )
            self.more_button.clicked.connect(self._show_more_menu)
            top.addWidget(
                self.more_button,
                0,
                Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
            )

        root.addLayout(top)
        root.addStretch(1)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(8)

        self.status_badge = StatusBadge(
            self.status or "未知状态",
            tone_name=STATUS_TONE.get(self.status, "neutral"),
        )
        foot.addWidget(self.status_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        updated = str(row.get("updated") or "").strip()
        updated_text = f"更新于 {updated}" if updated else "更新时间未知"
        self.updated_label = ElidedLabel(updated_text)
        self.updated_label.setObjectName("ProjectCardUpdated")
        foot.addWidget(self.updated_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.open_button: SoftButton | None = None
        self.restore_button: SoftButton | None = None
        if self.archived:
            self.restore_button = SoftButton("恢复项目", icon="refresh", size="sm")
            self.restore_button.clicked.connect(
                lambda: self.restoreRequested.emit(self.project_id)
            )
            foot.addWidget(self.restore_button, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.open_button = SoftButton(
                "打开工作空间", icon="arrow-right", size="sm"
            )
            self.open_button.clicked.connect(
                lambda: self.openRequested.emit(self.project_id)
            )
            foot.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addLayout(foot)

    def build_more_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("编辑项目")
        menu.addSeparator()
        menu.addAction("恢复项目" if self.archived else "归档项目")
        return menu

    def _show_more_menu(self) -> None:
        anchor = self.more_button or self
        menu = self.build_more_menu()
        chosen = menu.exec(
            anchor.mapToGlobal(QPoint(0, anchor.height() + 4))
        )
        if chosen is None:
            return
        if chosen.text() == "编辑项目":
            self.editRequested.emit(self.project_id)
        elif chosen.text() in {"归档项目", "恢复项目"}:
            if self.archived:
                self.restoreRequested.emit(self.project_id)
            else:
                self.archiveRequested.emit(self.project_id)
