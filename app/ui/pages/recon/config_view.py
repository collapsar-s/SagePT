"""信息探测 · 探测配置视图。

配置探测能力开关、默认参数与结果处理规则。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ...widgets.badge import Tag
from ...widgets.base import IconLabel
from ...components.card import Card
from ...components.forms import SettingRow
from ...widgets.inputs import Select, TextInput
from ...components.page import ScrollPane
from ...widgets.switch import Switch
from ....services import services
from ...theme import tokens


class ReconConfigView(ScrollPane):
    """探测配置。"""

    def __init__(self, window: QWidget | None = None, parent: QWidget | None = None):
        super().__init__(margins=(0, 0, 0, 0), parent=parent)
        self.window_ref = window
        self._build()

    # -----------------------------------------------------------------
    def _build(self) -> None:
        # 三张卡片各自经服务层取数，不再把数据源对象传来传去 ——
        # 传对象会让"谁在什么时候取了什么"变得难查，也让卡片与数据源实现耦合。
        self.add(self._capability_card())
        self.add(self._params_card())
        self.add(self._rules_card())

    # -----------------------------------------------------------------
    def _capability_card(self) -> Card:
        card = Card(
            title="探测能力",
            icon="radar",
            icon_color=tokens.PALETTE["primary"],
            subtitle="新建探测任务时可勾选的能力集合；关闭后该能力不会出现在任务选项中",
            spacing=14,
        )
        for capability in services.recon.capabilities():
            card.add(self._capability_row(capability))
        return card

    def _capability_row(self, capability: dict) -> QWidget:
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        lay.addWidget(
            IconLabel(capability["icon"], tokens.PALETTE["primary"], 16),
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )

        text_box = QVBoxLayout()
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)
        name = QLabel(capability["name"])
        name.setObjectName("SettingLabel")
        text_box.addWidget(name)
        desc = QLabel(capability["description"])
        desc.setObjectName("SettingDesc")
        text_box.addWidget(desc)
        lay.addLayout(text_box, 1)

        lay.addWidget(Tag(capability["tool"], tone_name="neutral"), 0,
                      Qt.AlignmentFlag.AlignVCenter)

        switch = Switch(capability["enabled"])
        if not capability.get("toggleable", False):
            # 工具没在核心登记：开关是灰的 —— 启用了也建不出任务，不给假开关
            switch.setEnabled(False)
            switch.setToolTip("该能力的工具尚未在核心注册表登记，暂不可启用")
        switch.toggled.connect(
            lambda checked, name=capability["name"]: self._on_capability_toggled(name, checked)
        )
        lay.addWidget(switch, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _params_card(self) -> Card:
        card = Card(
            title="默认参数",
            icon="sliders",
            icon_color=tokens.PALETTE["primary"],
            subtitle=("新建探测任务的默认值。"
                      "当前是只读展示 —— 界面上还不能改（该功能尚未实现）"),
            spacing=18,
        )
        for param in services.recon.default_params():
            if param["options"]:
                control = Select(param["options"], width=180, variant="filled")
                control.setCurrentText(param["value"])
                # 连在 setCurrentText 之后：否则构造时那次赋值也会弹提示
                control.currentTextChanged.connect(
                    lambda text, label=param["label"]: self._notify(
                        f"「{label}」已改为「{text}」（该功能尚未实现，未真正生效）"
                    )
                )
            else:
                control = TextInput(param["value"], width=180)
                # 用 editingFinished 而不是每敲一个字就弹：光标离开输入框时才说一次
                control.editingFinished.connect(
                    lambda label=param["label"]: self._notify(
                        f"「{label}」改了不会生效（该功能尚未实现），"
                        f"新建任务仍按原默认值"
                    )
                )
            # ⚠️ 原来这里写的是 tooltip「修改后由后端持久化」—— **那句话不成立**：
            #    `recon_default_params()` 在数据源里只有读、没有写（全仓库无 setter），
            #    改了根本留不住。按"不写假话"的纪律删掉，改成上面的实话提示。
            card.add(SettingRow(
                param["label"],
                control,
                description=param["description"],
            ))
        return card

    def _rules_card(self) -> Card:
        card = Card(
            title="结果处理",
            icon="database",
            icon_color=tokens.PALETTE["primary"],
            subtitle="探测结果如何标准化并沉淀到资产中心",
            spacing=18,
        )
        for rule in services.recon.result_rules():
            if isinstance(rule["value"], bool):
                control = Switch(rule["value"])
                control.toggled.connect(
                    lambda checked, label=rule["label"]: self._notify(
                        f"「{label}」已{'开启' if checked else '关闭'}（该功能尚未实现，未真正生效）"
                    )
                )
            else:
                control = Select(rule["options"], width=180, variant="filled")
                control.setCurrentText(rule["value"])
                # 与同一张卡片的布尔开关**同一口径**：改了立刻说实话。
                # 原来这里没连任何信号 —— 改了静默无效，比"明说没接"更糟。
                control.currentTextChanged.connect(
                    lambda text, label=rule["label"]: self._notify(
                        f"「{label}」已改为「{text}」（该功能尚未实现，未真正生效）"
                    )
                )
            card.add(SettingRow(
                rule["label"],
                control,
                description=rule["description"],
            ))
        return card

    # -----------------------------------------------------------------
    def _on_capability_toggled(self, name: str, checked: bool) -> None:
        """能力开关落偏好文件（界面侧），关掉的能力真的从新建任务表单消失。

        执行校验不在这里：就算表单骗过了核心，未登记的工具照样被核心拒绝。
        """
        from ....core import prefs

        disabled = prefs.load().get(prefs.RECON_DISABLED_CAPABILITIES, [])
        if checked:
            disabled = [n for n in disabled if n != name]
            note = "已启用，新建任务表单里重新出现"
        else:
            if name not in disabled:
                disabled = [*disabled, name]
            note = "已停用，新建任务表单里不再出现"
        if prefs.save(prefs.RECON_DISABLED_CAPABILITIES, disabled):
            self._notify(f"探测能力「{name}」{note}")
        else:
            self._notify(f"探测能力「{name}」没能保存（偏好文件写不进去），未生效")

    def _notify(self, text: str) -> None:
        show = getattr(self.window_ref, "show_toast", None)
        if callable(show):
            show(text)
