"""平台项目中心 · 零项目引导态。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...theme import tokens
from ...widgets.base import IconLabel
from ...widgets.badge import StatusBadge
from ...widgets.button import PrimaryButton, SecondaryButton


class _GuideStep(QWidget):
    def __init__(self, number: str, title: str, detail: str, parent: QWidget | None = None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        badge = QLabel(number)
        badge.setObjectName("JourneyStepNum")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(26, 26)
        lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        title_label = QLabel(title)
        title_label.setObjectName("JourneyStepTitle")
        lay.addWidget(title_label, 0, Qt.AlignmentFlag.AlignVCenter)

        detail_label = QLabel(detail)
        detail_label.setObjectName("JourneyStepDesc")
        detail_label.setWordWrap(True)
        lay.addWidget(detail_label, 1, Qt.AlignmentFlag.AlignVCenter)


class _DemoModule(QFrame):
    def __init__(self, icon: str, text: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("DemoModule")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 0)
        lay.setSpacing(8)
        lay.addWidget(IconLabel(icon, tokens.PALETTE["primary"], 15))
        label = QLabel(text)
        label.setObjectName("DemoModuleText")
        lay.addWidget(label, 1)
        self.setFixedHeight(42)


class _GhostProject(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("HeroGhostCard")
        self.setFixedWidth(148)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(7)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(IconLabel("folder", tokens.PALETTE["text_tertiary"], 14))
        label = QLabel("其他项目")
        label.setObjectName("HeroGhostText")
        top.addWidget(label)
        top.addStretch(1)
        lay.addLayout(top)
        for width in (82, 52):
            line = QFrame()
            line.setObjectName("HeroGhostLine")
            line.setFixedSize(width, 5)
            lay.addWidget(line)


class _IsolationVisual(QFrame):
    """隔离概念示意：不承载任何真实项目数据。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("HeroVisual")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 22)
        lay.setSpacing(10)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(_GhostProject())
        top.addStretch(1)
        top.addWidget(self._chip("shield-check", "独立作用域"))
        lay.addLayout(top)

        lay.addStretch(1)

        card = QFrame()
        card.setObjectName("DemoWorkspaceCard")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(18, 16, 18, 14)
        card_lay.setSpacing(12)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(10)
        folder = QFrame()
        folder.setObjectName("DemoFolder")
        folder.setFixedSize(40, 40)
        folder_lay = QHBoxLayout(folder)
        folder_lay.setContentsMargins(0, 0, 0, 0)
        folder_lay.addWidget(
            IconLabel("folder", tokens.PALETTE["text_inverse"], 20),
            0,
            Qt.AlignmentFlag.AlignCenter,
        )
        head.addWidget(folder, 0, Qt.AlignmentFlag.AlignVCenter)

        copy = QVBoxLayout()
        copy.setContentsMargins(0, 0, 0, 0)
        copy.setSpacing(2)
        title = QLabel("你的项目工作空间")
        title.setObjectName("DemoTitle")
        copy.addWidget(title)
        sub = QLabel("只属于这个项目的一组能力")
        sub.setObjectName("DemoSub")
        copy.addWidget(sub)
        head.addLayout(copy, 1)
        head.addWidget(StatusBadge("已隔离", tone_name="success"))
        card_lay.addLayout(head)

        modules = QGridLayout()
        modules.setContentsMargins(0, 0, 0, 0)
        modules.setHorizontalSpacing(8)
        modules.setVerticalSpacing(8)
        specs = [
            ("database", "资产与漏洞"),
            ("tasks", "任务与报告"),
            ("message", "AI 对话"),
            ("book", "项目知识"),
        ]
        for index, (icon, text) in enumerate(specs):
            modules.addWidget(_DemoModule(icon, text), index // 2, index % 2)
        card_lay.addLayout(modules)

        boundary = QFrame()
        boundary.setObjectName("DemoBoundary")
        boundary_lay = QHBoxLayout(boundary)
        boundary_lay.setContentsMargins(10, 8, 10, 8)
        boundary_lay.setSpacing(7)
        boundary_lay.addWidget(IconLabel("shield-check", tokens.PALETTE["primary"], 15))
        text = QLabel("打开项目后才会加载它的业务数据")
        text.setObjectName("DemoBoundaryText")
        text.setWordWrap(True)
        boundary_lay.addWidget(text, 1)
        card_lay.addWidget(boundary)

        lay.addWidget(card)
        lay.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.addWidget(self._chip("lock", "不跨项目检索"))
        bottom.addStretch(1)
        bottom.addWidget(_GhostProject())
        lay.addLayout(bottom)

    @staticmethod
    def _chip(icon: str, text: str) -> QFrame:
        chip = QFrame()
        chip.setObjectName("FloatChip")
        lay = QHBoxLayout(chip)
        lay.setContentsMargins(9, 7, 9, 7)
        lay.setSpacing(6)
        lay.addWidget(IconLabel(icon, tokens.PALETTE["primary"], 14))
        label = QLabel(text)
        label.setObjectName("FloatChipText")
        lay.addWidget(label)
        return chip


class ProjectEmptyGuide(QFrame):
    """零项目时的唯一主引导卡。"""

    createRequested = pyqtSignal()
    helpRequested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("ProjectEmptyHero")
        self.setMinimumHeight(440)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(42, 34, 30, 30)
        left_lay.setSpacing(0)
        left_lay.addStretch(1)

        eyebrow = QFrame()
        eyebrow.setObjectName("HeroEyebrow")
        eyebrow_lay = QHBoxLayout(eyebrow)
        eyebrow_lay.setContentsMargins(10, 5, 10, 5)
        eyebrow_lay.setSpacing(6)
        eyebrow_lay.addWidget(IconLabel("sparkles", tokens.PALETTE["primary"], 14))
        eyebrow_text = QLabel("从一个独立项目开始")
        eyebrow_text.setObjectName("HeroEyebrowText")
        eyebrow_lay.addWidget(eyebrow_text)
        eyebrow.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        left_lay.addWidget(eyebrow, 0, Qt.AlignmentFlag.AlignLeft)
        left_lay.addSpacing(16)

        title = QLabel("创建你的第一个\n项目工作空间")
        title.setObjectName("HeroTitle")
        title.setWordWrap(True)
        left_lay.addWidget(title)
        left_lay.addSpacing(12)

        desc = QLabel(
            "项目之间彼此隔离。进入某个项目后，你只会看到它的资产、漏洞、任务、"
            "知识与 AI 对话，不会混入其他项目的数据。"
        )
        desc.setObjectName("HeroDesc")
        desc.setWordWrap(True)
        left_lay.addWidget(desc)
        left_lay.addSpacing(22)

        journey = QVBoxLayout()
        journey.setContentsMargins(0, 0, 0, 0)
        journey.setSpacing(10)
        journey.addWidget(_GuideStep("01", "新建项目", "填写名称和说明"))
        journey.addWidget(_GuideStep("02", "进入项目工作空间", "创建后直接打开"))
        journey.addWidget(_GuideStep("03", "在项目内开展安全运营", "所有结果仅归属当前项目"))
        left_lay.addLayout(journey)
        left_lay.addSpacing(24)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(10)
        self.create_button = PrimaryButton("新建第一个项目", icon="plus")
        self.create_button.setMinimumHeight(40)
        self.create_button.clicked.connect(self.createRequested.emit)
        actions.addWidget(self.create_button)
        self.help_button = SecondaryButton("了解项目隔离", icon="book-open")
        self.help_button.setMinimumHeight(40)
        self.help_button.clicked.connect(self.helpRequested.emit)
        actions.addWidget(self.help_button)
        actions.addStretch(1)
        left_lay.addLayout(actions)
        left_lay.addSpacing(14)

        trust = QHBoxLayout()
        trust.setContentsMargins(0, 0, 0, 0)
        trust.setSpacing(6)
        trust.addWidget(IconLabel("shield-check", tokens.PALETTE["text_tertiary"], 13))
        trust_text = QLabel("项目范围由核心服务强制校验，不由界面选择器切换")
        trust_text.setObjectName("HeroTrust")
        trust.addWidget(trust_text)
        trust.addStretch(1)
        left_lay.addLayout(trust)
        left_lay.addStretch(1)

        root.addWidget(left, 1)
        root.addWidget(_IsolationVisual(), 1)
